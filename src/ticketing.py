"""Local ticket workflow; incident activation uses the trusted local engine."""
from datetime import datetime, timezone
import uuid
from .database import connect
from .learner import load_learner_name, validate_learner_name
from .ticket_numbers import setup_number_table, format_number, attach_ticket_databases, allocate_numbers

SERVICES = ("S3", "IAM", "EC2", "VPC", "CloudWatch", "CloudTrail", "Multi-service")
PRIORITIES = ("low", "medium", "high", "critical")
DIFFICULTIES = ("Beginner", "Intermediate", "Advanced")
STATUS_LABELS = {"open": "Assigned", "in_progress": "In progress", "resolved": "Completed"}


class TicketError(ValueError):
    pass


class TicketNotFound(TicketError):
    pass


def setup_tickets(path):
    """Add metadata without rewriting the existing ticket or infrastructure tables."""
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ticket_details (
                ticket_id TEXT PRIMARY KEY REFERENCES tickets(id) ON DELETE CASCADE,
                service TEXT NOT NULL CHECK(service IN ('S3','IAM','EC2','VPC','CloudWatch','CloudTrail','Multi-service')),
                difficulty TEXT NOT NULL CHECK(difficulty IN ('Beginner','Intermediate','Advanced')),
                assignee TEXT NOT NULL,
                expected_outcome TEXT NOT NULL,
                assigned_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                investigation_notes TEXT NOT NULL DEFAULT '',
                scenario_key TEXT,
                scenario_variant TEXT
            )
        """)
        setup_number_table(conn)
        # Upgrade Stage A databases in place. SQLite cannot add a column with IF NOT EXISTS.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(ticket_details)")}
        if "started_at" not in columns:
            conn.execute("ALTER TABLE ticket_details ADD COLUMN started_at TEXT")
        for column in ("scenario_key", "scenario_variant"):
            if column not in columns:
                conn.execute(f"ALTER TABLE ticket_details ADD COLUMN {column} TEXT")


def _required(value, label, limit):
    if not isinstance(value, str):
        raise TicketError(f"{label} must be text.")
    value = value.strip()
    if not value or len(value) > limit:
        raise TicketError(f"{label} must contain 1–{limit} characters.")
    return value


def validate_fields(*, title, description, priority, service, difficulty, expected_outcome):
    """Validate the same professional fields for local and inbox assignments."""
    title = _required(title, "Title", 120)
    description = _required(description, "Description", 4000)
    expected_outcome = _required(expected_outcome, "Expected outcome", 2000)
    if priority not in PRIORITIES:
        raise TicketError("Select a valid priority.")
    if service not in SERVICES:
        raise TicketError("Select a valid service.")
    if difficulty not in DIFFICULTIES:
        raise TicketError("Select a valid difficulty.")
    fields = dict(title=title, description=description, priority=priority, service=service,
                  difficulty=difficulty, expected_outcome=expected_outcome)
    for value in fields.values():
        if "\x00" in value:
            raise TicketError("Ticket fields must not contain null characters.")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise TicketError("Ticket fields must be valid Unicode text.") from None
    return fields


def validate_scenario_reference(service, key, variant):
    """Accept only a trusted recipe and named variant matching the service."""
    if key in (None, ""):
        if variant not in (None, "", "default"):
            raise TicketError("Select an incident scenario before selecting a variation.")
        return None, None
    # Lazy import avoids a cycle: the engine's readable error is a TicketError.
    from .scenarios import SCENARIOS
    if not isinstance(key, str) or key not in SCENARIOS:
        raise TicketError("Select a supported incident scenario.")
    recipe = SCENARIOS[key]
    if recipe.service != service:
        raise TicketError("Incident scenario must match the selected Service.")
    if not isinstance(variant, str) or variant not in recipe.variants:
        raise TicketError("Select a supported scenario variation.")
    return key, variant


def insert_assignment(conn, schema, ticket_id, assigned_at, fields, *, assignee):
    """Insert a new Assigned record inside the caller's transaction."""
    if schema not in ("main", "corporate"):
        raise ValueError("Unknown internal database schema.")
    assignee = validate_learner_name(assignee)
    conn.execute(
        f"INSERT INTO {schema}.tickets (id,title,priority,status,description) VALUES (?,?,?,'open',?)",
        (ticket_id, fields["title"], fields["priority"], fields["description"]))
    conn.execute(f"""
        INSERT INTO {schema}.ticket_details
        (ticket_id,service,difficulty,assignee,expected_outcome,assigned_at,scenario_key,scenario_variant)
        VALUES (?,?,?,?,?,?,?,?)
    """, (ticket_id, fields["service"], fields["difficulty"], assignee,
          fields["expected_outcome"], assigned_at, fields.get("scenario_key"), fields.get("scenario_variant")))


class TicketStore:
    def __init__(self, database_path, *, paths=None):
        self.database_path = database_path
        self.paths = paths

    _SELECT = """
        SELECT t.*, d.service, d.difficulty, d.assignee, d.expected_outcome,
               d.assigned_at, d.started_at, d.completed_at, d.investigation_notes,
               d.scenario_key, d.scenario_variant, n.number AS incident_number
        FROM tickets t LEFT JOIN ticket_details d ON d.ticket_id=t.id
        LEFT JOIN ticket_numbers n ON n.ticket_id=t.id
    """

    @staticmethod
    def _record(row):
        record = dict(row)
        record["display_id"] = format_number(record["incident_number"]) if record["incident_number"] else record["id"]
        return record

    def list(self):
        with connect(self.database_path) as conn:
            return [self._record(row) for row in conn.execute(
                self._SELECT + " ORDER BY d.assigned_at DESC, t.id DESC")]

    def get(self, ticket_id):
        with connect(self.database_path) as conn:
            row = conn.execute(self._SELECT + " WHERE t.id=?", (ticket_id,)).fetchone()
        if row is None:
            raise TicketNotFound("Ticket not found in this environment.")
        return self._record(row)

    def catalog(self, *, search="", status="", service="", priority="", difficulty=""):
        if not isinstance(search, str) or len(search) > 120:
            raise TicketError("Ticket search must be at most 120 characters.")
        for value, allowed, label in (
            (status, STATUS_LABELS, "status"), (service, SERVICES, "service"),
            (priority, PRIORITIES, "priority"), (difficulty, DIFFICULTIES, "difficulty")
        ):
            if value and value not in allowed:
                raise TicketError(f"Select a valid ticket {label} filter.")
        query = search.strip().casefold()
        all_rows = self.list()
        matches = [
            row for row in all_rows
            if (not query or query in row["id"].casefold() or query in row["display_id"].casefold() or query in row["title"].casefold())
            and (not status or row["status"] == status)
            and (not service or row["service"] == service)
            and (not priority or row["priority"] == priority)
            and (not difficulty or row["difficulty"] == difficulty)
        ]
        return matches, len(all_rows)

    def create(self, *, title, description, priority, service, difficulty, expected_outcome,
               scenario_key=None, scenario_variant=None):
        fields = validate_fields(title=title, description=description, priority=priority,
                                 service=service, difficulty=difficulty, expected_outcome=expected_outcome)
        key, variant = validate_scenario_reference(service, scenario_key, scenario_variant)
        fields.update(scenario_key=key, scenario_variant=variant)
        ticket_id = "CLD-" + uuid.uuid4().hex[:12].upper()
        assigned_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        assignee = load_learner_name(self.paths["sandbox"] if self.paths else self.database_path)
        if self.paths:
            schema = "main" if self.database_path == self.paths["sandbox"] else "corporate"
            with connect(self.paths["sandbox"]) as conn:
                attach_ticket_databases(conn, self.paths)
                conn.execute("BEGIN IMMEDIATE")
                insert_assignment(conn, schema, ticket_id, assigned_at, fields, assignee=assignee)
                allocate_numbers(conn, ("main", "corporate"))
        else:
            with connect(self.database_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                insert_assignment(conn, "main", ticket_id, assigned_at, fields, assignee=assignee)
                allocate_numbers(conn)
        return ticket_id


    def update(self, ticket_id, action, *, notes="", resolution=""):
        """Enforce a one-way lifecycle and keep the local record consistent atomically."""
        if action not in ("start", "save_notes", "complete"):
            raise TicketError("Unknown ticket action.")
        with connect(self.database_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("""
                SELECT t.status, d.ticket_id AS detail_id, d.scenario_key, d.scenario_variant FROM tickets t
                LEFT JOIN ticket_details d ON d.ticket_id=t.id WHERE t.id=?
            """, (ticket_id,)).fetchone()
            if row is None:
                raise TicketNotFound("Ticket not found in this environment.")
            if row["detail_id"] is None:
                raise TicketError("Legacy ticket records are read-only.")
            status = row["status"]
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if action == "start":
                if status != "open":
                    raise TicketError("Only an Assigned ticket can be started.")
                if row["scenario_key"]:
                    from .incidents import activate_in_transaction
                    activate_in_transaction(conn, ticket_id, row["scenario_key"], row["scenario_variant"])
                else:
                    conn.execute("UPDATE tickets SET status='in_progress' WHERE id=?", (ticket_id,))
                    conn.execute("UPDATE ticket_details SET started_at=? WHERE ticket_id=?", (stamp, ticket_id))
            elif action == "save_notes":
                if status != "in_progress":
                    raise TicketError("Investigation notes can only be edited while a ticket is In progress.")
                if not isinstance(notes, str) or len(notes) > 8000:
                    raise TicketError("Investigation notes must be text of at most 8000 characters.")
                conn.execute("UPDATE ticket_details SET investigation_notes=? WHERE ticket_id=?",
                             (notes.strip(), ticket_id))
            elif action == "complete":
                if status != "in_progress":
                    raise TicketError("Only an In progress ticket can be completed.")
                resolution = _required(resolution, "Resolution summary", 4000)
                from .incident_guard import has_active_incident
                if row["scenario_key"] or has_active_incident(conn, ticket_id):
                    from .incident_validation import verify_and_finish
                    verify_and_finish(conn, ticket_id, stamp)
                conn.execute("UPDATE tickets SET status='resolved', resolution=? WHERE id=?",
                             (resolution, ticket_id))
                conn.execute("UPDATE ticket_details SET completed_at=? WHERE ticket_id=?", (stamp, ticket_id))
