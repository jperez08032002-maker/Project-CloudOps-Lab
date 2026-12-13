"""Local incident preparation. Only built-in recipes can create training fixtures.

Incident recipes are activated only by an explicit ticket start.
No command execution, resource reset, or arbitrary remote mutation is supported.
"""
import sqlite3
import uuid

from .database import connect
from .s3 import now
from .scenarios import FixtureBuilder, IncidentError, SCENARIOS
from .ticket_numbers import format_number


def setup_incidents(path):
    """Add incident records without changing or seeding existing lab data."""
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS incident_runs (
                id TEXT PRIMARY KEY,
                ticket_id TEXT NOT NULL UNIQUE REFERENCES ticket_details(ticket_id),
                scenario_key TEXT NOT NULL,
                scenario_variant TEXT NOT NULL DEFAULT 'default',
                started_at TEXT NOT NULL,
                finished_at TEXT,
                CHECK(finished_at IS NULL OR finished_at >= started_at)
            )
        """)
        # Stage A databases did not record a variant. The original pilot is
        # the default variant. Record it additively without rebuilding runs.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(incident_runs)")}
        if "scenario_variant" not in columns:
            conn.execute("ALTER TABLE incident_runs ADD COLUMN scenario_variant TEXT NOT NULL DEFAULT 'default'")
        # Each environment has its own database. Enforce the active-run limit
        # in SQLite as well as in the engine, including concurrent requests.
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_incident
                ON incident_runs ((1)) WHERE finished_at IS NULL
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS incident_resources (
                run_id TEXT NOT NULL REFERENCES incident_runs(id),
                purpose TEXT NOT NULL,
                kind TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                display_name TEXT NOT NULL,
                PRIMARY KEY(run_id, purpose),
                UNIQUE(kind, resource_id)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS incident_validations (
                run_id TEXT PRIMARY KEY REFERENCES incident_runs(id),
                validated_at TEXT NOT NULL,
                checks_json TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS incident_hint_progress (
                run_id TEXT PRIMARY KEY REFERENCES incident_runs(id),
                revealed_count INTEGER NOT NULL CHECK(revealed_count BETWEEN 1 AND 3)
            )
        """)


def activate_incident(path, ticket_id, scenario_key, variant="default"):
    """Internal/test wrapper for the same atomic start operation as the UI."""
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return activate_in_transaction(conn, ticket_id, scenario_key, variant)


def activate_in_transaction(conn, ticket_id, scenario_key, variant="default"):
    """Prepare and start using the caller's write transaction.

    TicketStore selects only persisted scenario metadata, never POST-supplied
    recipe settings. A savepoint also protects callers that catch an error.
    """
    if not conn.in_transaction:
        raise IncidentError("Incident preparation requires an active transaction.")
    if not isinstance(scenario_key, str) or scenario_key not in SCENARIOS:
        raise IncidentError("Unknown training scenario.")
    scenario = SCENARIOS[scenario_key]
    if not isinstance(variant, str) or variant not in scenario.variants:
        raise IncidentError("Unknown training scenario variation.")
    settings = scenario.variants[variant]
    conn.execute("SAVEPOINT incident_start")
    try:
        ticket = conn.execute("""
            SELECT t.status,d.service,n.number FROM tickets t
            JOIN ticket_details d ON d.ticket_id=t.id
            LEFT JOIN ticket_numbers n ON n.ticket_id=t.id WHERE t.id=?
        """, (ticket_id,)).fetchone()
        if ticket is None:
            raise IncidentError("Assigned ticket with metadata not found in this environment.")
        if ticket["status"] != "open":
            raise IncidentError("Only an Assigned ticket can start an incident.")
        if ticket["service"] != scenario.service:
            raise IncidentError("Ticket service does not match the training scenario.")
        if conn.execute(
            "SELECT 1 FROM incident_runs WHERE finished_at IS NULL"
        ).fetchone():
            raise IncidentError("An incident is already active in this environment.")
        run_id = uuid.uuid4().hex
        stamp = now()
        conn.execute("""
            INSERT INTO incident_runs (id,ticket_id,scenario_key,scenario_variant,started_at)
            VALUES (?,?,?,?,?)
        """, (run_id, ticket_id, scenario_key, variant, stamp))
        number = ticket["number"]
        if number is None:
            raise IncidentError("Ticket number is not assigned. Restart the lab and try again.")
        scenario.build(FixtureBuilder(conn, run_id, settings, ticket_number=format_number(number)))
        conn.execute("UPDATE tickets SET status='in_progress' WHERE id=?", (ticket_id,))
        conn.execute("UPDATE ticket_details SET started_at=? WHERE ticket_id=?", (stamp, ticket_id))
    except BaseException as exc:
        conn.execute("ROLLBACK TO incident_start")
        conn.execute("RELEASE incident_start")
        if isinstance(exc, sqlite3.Error):
            raise IncidentError("Incident could not be prepared. No changes were committed.") from None
        raise
    conn.execute("RELEASE incident_start")
    return run_id


def get_incident(path, ticket_id):
    """Read persisted incident metadata and fixture references, with no writes."""
    with connect(path) as conn:
        row = conn.execute("SELECT * FROM incident_runs WHERE ticket_id=?", (ticket_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["resources"] = [dict(r) for r in conn.execute("""
            SELECT purpose,kind,resource_id,display_name FROM incident_resources
            WHERE run_id=? ORDER BY purpose
        """, (row["id"],))]
        return data

def incident_context(run):
    """Learner-visible requirements, without recipe titles or fault answers."""
    if not run:
        return []
    recipe = SCENARIOS.get(run["scenario_key"])
    if not recipe or run["scenario_variant"] not in recipe.variants:
        return []
    settings = recipe.variants[run["scenario_variant"]]
    if "key" in settings:
        return [("Required object key", settings["key"])]
    if "prefix" in settings:
        return [("Required write scope", settings["prefix"] + "/*"),
                ("Example object key", settings["prefix"] + "/incident.log")]
    if "port" in settings:
        return [("Required connection", f"Client to server · TCP {settings['port']}"),
                ("Approved source subnet", "10.42.1.0/24")]
    if "required_threshold" in settings:
        return [("Approved CPU alarm threshold", f"{settings['required_threshold']}%")]
    return []
