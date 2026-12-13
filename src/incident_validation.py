"""Objective, read-only resolution checks for the supported local recipes.

Preview reads one SQLite snapshot. Completion evaluates on the caller's
BEGIN IMMEDIATE transaction, then records the successful check results and
closes the run. No IAM audit writes, network probes with side effects, real
requests, resource mutations, cached approvals, or learner-supplied results.
"""
import ipaddress
import json

from .database import connect
from .ec2 import QUERY, _row
from .iam import ACTIONS, bucket_arn, evaluate, object_arn, wildcard
from .networking import Network, NetworkError
from .s3 import ENCRYPTIONS, now
from .scenarios import IncidentError, SCENARIOS


def _fetch_run(conn, ticket_id):
    return conn.execute("SELECT * FROM incident_runs WHERE ticket_id=?", (ticket_id,)).fetchone()


class Checks:
    def __init__(self, conn, run):
        self.conn = conn
        self.run = run
        self.resources = {
            row["purpose"]: dict(row) for row in conn.execute(
                "SELECT * FROM incident_resources WHERE run_id=?", (run["id"],))
        }
        self.results = []

    def add(self, label, passed, detail):
        self.results.append({"label": label, "passed": bool(passed), "detail": detail})
        return passed

    def resource(self, purpose, kind):
        row = self.resources.get(purpose)
        if not row or row["kind"] != kind:
            raise IncidentError("A required incident resource reference is missing.")
        return row["resource_id"]

    def bucket(self, purpose):
        bid = self.resource(purpose, "S3")
        row = self.conn.execute("SELECT * FROM resources WHERE id=? AND service='S3'", (bid,)).fetchone()
        if not row:
            raise IncidentError("A required incident bucket is missing.")
        return dict(row), json.loads(row["config_json"])

    def instance(self, purpose):
        iid = self.resource(purpose, "EC2")
        row = self.conn.execute(QUERY + " WHERE r.id=?", (iid,)).fetchone()
        if not row:
            raise IncidentError("A required incident instance is missing.")
        vm = _row(row)
        self.add("Instance is running", vm["state"] == "running", "Current state: " + vm["state"])
        self.add("System status check passes", vm["system_check"] == "Passed", vm["system_check"])
        self.add("Instance status check passes", vm["instance_check"] == "Passed", vm["instance_check"])
        return vm

    def version(self, purpose, bid, key, content):
        vid = self.resource(purpose, "S3Version")
        row = self.conn.execute("""SELECT * FROM s3_objects
            WHERE version_id=? AND bucket_id=? AND object_key=? AND delete_marker=0""",
            (vid, bid, key)).fetchone()
        return vid, bool(row and row["content"] == content)

    def bucket_protection(self, config):
        self.add("Versioning is enabled", config.get("versioning") == "Enabled",
                 "Current setting: " + str(config.get("versioning", "Unknown")))
        self.add("Default encryption remains enabled", config.get("encryption") in ENCRYPTIONS,
                 "Current setting: " + str(config.get("encryption", "Unknown")))
        self.add("Block public access is enabled", config.get("block_public_access") is True,
                 "Public access is blocked." if config.get("block_public_access") is True else "Public access is not blocked.")


def _versioning(c, settings):
    bucket, config = c.bucket("backups")
    c.bucket_protection(config)
    if settings["initial_versioning"] == "Suspended":
        _, retained = c.version("retained-version", bucket["id"], "backup/check.txt", "Fictional backup record.")
        c.add("Existing backup version is retained", retained, "Original backup version and content must remain intact.")


def _recovery(c, settings):
    bucket, config = c.bucket("archive")
    key = settings["key"]
    c.bucket_protection(config)
    vid, retained = c.version("original-version", bucket["id"], key, settings["content"])
    c.add("Original retained version is intact", retained, f"Original content of {key} must remain intact.")
    latest = c.conn.execute("""SELECT version_id,delete_marker FROM s3_objects
        WHERE bucket_id=? AND object_key=? ORDER BY rowid DESC LIMIT 1""", (bucket["id"], key)).fetchone()
    c.add("Original object is current and visible",
          retained and latest is not None and latest["version_id"] == vid and not latest["delete_marker"],
          f"The original retained version of {key} must be the current object, not a replacement or delete marker.")


def _compute(c, settings):
    c.instance(settings["purpose"])


def _permission(c, settings, *, role=False):
    target, tc = c.bucket("application-logs")
    restricted, rc = c.bucket("restricted")
    identity = c.resource("app-role" if role else "developer", "IAMRole" if role else "IAMUser")
    found = c.conn.execute("SELECT 1 FROM iam_identities WHERE name=? AND kind=?",
                           (identity, "role" if role else "user")).fetchone()
    c.add("Required identity exists", found, identity)
    if role:
        vm = c.instance("application")
        c.add("Required IAM role remains associated", vm["role"] == identity, "Application instance must use its assigned incident role.")
    docs = [json.loads(row["document"]) for row in c.conn.execute("""
        SELECT DISTINCT p.document FROM iam_policies p JOIN iam_attachments a ON a.policy=p.name
        WHERE a.identity=? OR a.identity IN (SELECT group_name FROM iam_memberships WHERE user_name=?)
        """, (identity, identity))] if found else []
    prefix = settings["prefix"]
    scope = object_arn(target["name"], prefix + "/*")
    object_base = object_arn(target["name"], prefix + "/")
    key = prefix + "/incident.log"
    arn = object_arn(target["name"], key)
    alternate = object_arn(target["name"], prefix + "/nested/validation.txt")
    c.add("Required scoped write is allowed",
          all(evaluate(docs, "s3:PutObject", a) == "allow" for a in (arn, alternate)),
          f"Simulated s3:PutObject inside {prefix}/* must be allowed.")
    # Conservative scope guard for this bounded recipe: an Allow covering the
    # entire required prefix must exist; every PutObject Allow must stay under
    # that literal prefix, even if a separate Deny masks a broad grant.
    # The simulator does not implement arbitrary policy-language containment.
    write_resources = [resource for doc in docs for rule in doc["Statement"]
                       if rule["Effect"] == "Allow"
                       and any(wildcard(a, "s3:PutObject", True) for a in rule["Action"])
                       for resource in rule["Resource"]]
    c.add("Write grants are limited to the required prefix",
          scope in write_resources and all(r.startswith(object_base) for r in write_resources),
          f"Allow the target bucket's {prefix}/* and do not grant writes outside that scope.")
    # Exact-prefix Allow guarantees coverage; reject any Deny whose fixed
    # leading text could overlap that prefix. Conservative for wildcard-heavy
    # policy documents, but permits disjoint Deny rules in this bounded lab.
    def potentially_overlaps(resource):
        literal = resource.split("*", 1)[0].split("?", 1)[0]
        return object_base.startswith(literal) or literal.startswith(object_base)
    c.add("Required prefix has no overlapping write Deny",
          not any(potentially_overlaps(resource) for doc in docs
                  for rule in doc["Statement"] if rule["Effect"] == "Deny"
                  and any(wildcard(a, "s3:PutObject", True) for a in rule["Action"])
                  for resource in rule["Resource"]),
          "A restrictive policy must not block any part of the approved write prefix.")
    outside = [object_arn(target["name"], "private/secret.log"),
               object_arn(target["name"], "root.log"),
               object_arn(target["name"], prefix + "-other/incident.log"),
               object_arn(restricted["name"], key)]
    c.add("Writes outside approved scope remain denied",
          all(evaluate(docs, "s3:PutObject", a) != "allow" for a in outside),
          "Checked sibling prefix, root object, private prefix and restricted bucket.")
    c.add("Object deletion remains denied",
          all(evaluate(docs, action, a) != "allow"
              for action in ("s3:DeleteObject", "s3:DeleteObjectVersion")
              for a in (arn, alternate, *outside)),
          "The assigned identity must not gain object deletion privileges.")
    allowed_actions = {"s3:ListAllMyBuckets", "s3:ListBucket", "s3:GetBucketLocation",
                       "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration",
                       "s3:GetBucketPublicAccessBlock", "s3:GetObject", "s3:PutObject"}
    c.add("No unrelated actions are newly granted",
          not any(wildcard(pattern, action, True)
                  for doc in docs for rule in doc["Statement"] if rule["Effect"] == "Allow"
                  for pattern in rule["Action"] for action in ACTIONS if action not in allowed_actions),
          "Keep the existing read actions and required scoped write; do not add unrelated lab actions.")
    c.add("Existing read access remains available",
          evaluate(docs, "s3:GetObject", arn) == "allow"
          and evaluate(docs, "s3:ListAllMyBuckets", "*") == "allow"
          and all(evaluate(docs, action, bucket_arn(target["name"])) == "allow"
                  for action in ("s3:ListBucket", "s3:GetBucketLocation",
                                 "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration",
                                 "s3:GetBucketPublicAccessBlock")),
          "The assigned identity must retain target object read, bucket listing and bucket metadata access.")
    c.add("Bucket protection remains enabled",
          all(config.get("versioning") == "Enabled" and config.get("encryption") in ENCRYPTIONS
              and config.get("block_public_access") is True for config in (tc, rc)),
          "Both incident buckets must retain versioning, encryption and blocked public access.")


def _application(c, settings):
    _permission(c, settings, role=True)


def _network(c, settings):
    port = settings["port"]
    network = Network(None)
    src, dst = c.resource("client", "EC2"), c.resource("server", "EC2")
    source, dest = network._instance(c.conn, src), network._instance(c.conn, dst)
    approved = ipaddress.IPv4Network("10.42.1.0/24")
    vpc = c.resource("vpc", "VPC")
    slots = ((source, "client"), (dest, "server"))
    c.add("Both instances retain their private network assignments",
          all(vm["state"] == "running" and vm["vpc_id"] == vpc and
              vm["subnet_id"] == c.resource(label+"-subnet", "Subnet") and
              vm["group_id"] == c.resource(label+"-sg", "SecurityGroup") and
              not vm["public_ip"] and not vm["gateway_id"] for vm, label in slots),
          "Both run-owned instances must be running in their assigned private VPC, subnets and security groups.")
    def probe(s, d, proto, p):
        return network.evaluate_probe(c.conn, s, d, proto, p)["allowed"]
    c.add(f"Required TCP {port} connection is allowed", probe(src, dst, "tcp", port),
          "Evaluated actual client-to-server connectivity.")
    c.add("Existing TCP 80 connection is preserved", probe(src, dst, "tcp", 80),
          "Existing internal HTTP connectivity must remain allowed.")
    rules = c.conn.execute("SELECT * FROM net_rules WHERE group_id=? AND direction='inbound'",
                           (c.resource("server-sg", "SecurityGroup"),)).fetchall()
    def narrow(r):
        return (r["protocol"] == "tcp" and r["first_port"] == r["last_port"]
                and r["first_port"] in (80, port)
                and ipaddress.IPv4Network(r["cidr"]).subnet_of(approved))
    c.add("Ingress stays within the approved ports and client subnet",
          bool(rules) and all(narrow(r) for r in rules)
          and all(any(r["first_port"] == p and r["cidr"] == str(approved) for r in rules)
                  for p in (80, port)),
          f"Server ingress must allow TCP {port} from {approved}, preserve TCP 80, and not open other ports or sources.")
    c.add("Unapproved SSH, UDP and internet connections stay blocked",
          not any((probe(src, dst, "tcp", 22), probe(src, dst, "udp", port),
                   probe("internet", dst, "tcp", port), probe(src, "internet", "tcp", port))),
          "Evaluated negative connectivity checks without generating events.")


def _alarm(c, settings):
    vm = c.instance("monitor")
    alarm = c.conn.execute("SELECT * FROM cpu_alarms WHERE name=?",
                           (c.resource("cpu-alarm", "CloudWatchAlarm"),)).fetchone()
    cpu = c.conn.execute("""SELECT s.cpu FROM cpu_current x JOIN cpu_samples s ON s.id=x.sample_id
        WHERE x.instance_id=? AND s.instance_id=x.instance_id""", (vm["id"],)).fetchone()
    current = cpu["cpu"] if cpu else None
    required = settings["required_threshold"]
    c.add("Alarm retains its assigned instance", alarm and alarm["instance_id"] == vm["id"],
          "Check the original incident alarm's instance association.")
    c.add("CPU alarm threshold matches the approved value", alarm and alarm["threshold"] == required,
          f"Required: {required}%; current: {alarm['threshold'] if alarm else 'missing'}%.")
    c.add("Original synthetic CPU value is preserved", current == settings["cpu"],
          f"Required: {settings['cpu']}%; current: {str(current) + '%' if current is not None else 'no current sample'}.")
    ok = (alarm and alarm["instance_id"] == vm["id"] and current is not None
          and vm["state"] == "running" and current < alarm["threshold"])
    c.add("CPU alarm state is OK", ok, "The assigned alarm must have current data below its threshold.")


VALIDATORS = {
    "s3-versioning-v1": _versioning, "s3-recovery-v1": _recovery,
    "iam-missing-write-v1": _permission, "iam-explicit-deny-v1": _permission,
    "ec2-stopped-v1": _compute, "ec2-status-check-v1": _compute,
    "vpc-ingress-v1": _network, "cloudwatch-threshold-v1": _alarm,
    "multiservice-ec2-s3-v1": _application,
}


def _report(checks, stamp, *, recorded=False):
    return {"checks": checks, "passed": bool(checks) and all(c["passed"] for c in checks),
            "validated_at": stamp, "recorded": recorded}


def _evaluate(conn, run):
    c = Checks(conn, run)
    recipe = SCENARIOS.get(run["scenario_key"])
    validator = VALIDATORS.get(run["scenario_key"])
    if not recipe or not validator or run["scenario_variant"] not in recipe.variants:
        raise IncidentError("No resolution validator is available for this incident.")
    try:
        validator(c, recipe.variants[run["scenario_variant"]])
    except (IncidentError, NetworkError) as exc:
        c.add("Required incident resources are available", False, str(exc))
    return _report(c.results, now())


def preview(path, ticket_id):
    """Read only; do not persist a pass or record an authorization event."""
    with connect(path) as conn:
        conn.execute("BEGIN")
        run = _fetch_run(conn, ticket_id)
        ticket = conn.execute("SELECT status FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not run or run["finished_at"] or not ticket or ticket["status"] != "in_progress":
            raise IncidentError("Start an active incident before checking its resolution.")
        return _evaluate(conn, run)


def completed_report(path, ticket_id):
    """Historical verification, not a live evaluation after completion."""
    with connect(path) as conn:
        row = conn.execute("""SELECT v.* FROM incident_validations v
            JOIN incident_runs r ON r.id=v.run_id WHERE r.ticket_id=? AND r.finished_at IS NOT NULL""",
            (ticket_id,)).fetchone()
        if row:
            return _report(json.loads(row["checks_json"]), row["validated_at"], recorded=True)
    return None


def verify_and_finish(conn, ticket_id, stamp):
    """Caller holds write transaction; failure rolls back the whole completion."""
    if not conn.in_transaction:
        raise IncidentError("Incident completion requires an active transaction.")
    run = _fetch_run(conn, ticket_id)
    if not run or run["finished_at"]:
        raise IncidentError("No active incident is available for completion.")
    result = _evaluate(conn, run)
    if not result["passed"]:
        raise IncidentError("Resolution checks have not passed. Review the failed checks and try again.")
    conn.execute("INSERT INTO incident_validations VALUES (?,?,?)",
                 (run["id"], stamp, json.dumps(result["checks"])))
    conn.execute("UPDATE incident_runs SET finished_at=? WHERE id=?", (stamp, run["id"]))
    return result
