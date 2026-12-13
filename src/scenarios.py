"""Trusted, versioned recipes for isolated fictional incident fixtures.

All recipes run inside the incident engine's SQLite transaction. They only add
new, run-owned resources and evidence; no caller-supplied SQL, target IDs, or
arbitrary settings are accepted. Variant settings are immutable application data.
"""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from types import MappingProxyType
import json

from .ec2 import _insert
from .iam import bucket_arn, object_arn, policy_document, statement, evaluate
from .monitoring import _sample
from .s3 import now, valid_bucket_name
from .ticketing import TicketError


class IncidentError(TicketError):
    """Safe, learner-readable incident preparation error."""


@dataclass(frozen=True)
class Scenario:
    service: str
    title: str
    build: Callable
    variants: Mapping


def _scenario(service, title, build, default, alternate):
    return Scenario(service, title, build, MappingProxyType({
        "default": MappingProxyType(default),
        "alternate": MappingProxyType(alternate),
    }))


class FixtureBuilder:
    """Create and record only fresh fixtures in the supplied transaction."""

    def __init__(self, conn, run_id, settings=None, *, ticket_number):
        self.conn = conn
        self.run_id = run_id
        self.settings = settings or {}
        self.ticket_number = ticket_number.lower()

    def _name(self, purpose):
        return f"northstar-{self.ticket_number}-{purpose}"

    def _id(self, prefix, purpose):
        suffix = sha256(f"{self.run_id}:{purpose}".encode("ascii")).hexdigest()
        return f"{prefix}-{suffix[:17]}"

    def _record(self, purpose, kind, resource_id, name):
        self.conn.execute("""
            INSERT INTO incident_resources
                (run_id,purpose,kind,resource_id,display_name) VALUES (?,?,?,?,?)
        """, (self.run_id, purpose, kind, resource_id, name))

    def _resource_available(self, rid, name):
        if self.conn.execute(
            "SELECT 1 FROM resources WHERE id=? OR name=?", (rid, name)
        ).fetchone():
            raise IncidentError("Training resource already exists. No incident was started.")

    def _event(self, rid, message, severity="info"):
        self.conn.execute("""
            INSERT INTO events (resource_id,severity,message,created_at) VALUES (?,?,?,?)
        """, (rid, severity, message, now()))

    def instance(self, purpose, *, state="running", fault=0, role=None, iid=None,
                 instance_type="t3.micro", image="Amazon Linux 2023"):
        iid = iid or self._id("i", purpose)
        name = self._name(purpose)
        self._resource_available(iid, name)
        # Any role must have been created for this exact run.
        if role is not None and not self.conn.execute("""
            SELECT 1 FROM incident_resources
            WHERE run_id=? AND kind='IAMRole' AND resource_id=?
        """, (self.run_id, role)).fetchone():
            raise IncidentError("Training role does not belong to this incident.")
        _insert(self.conn, iid, name, "us-west-2", instance_type, image, state, fault, role)
        self._record(purpose, "EC2", iid, name)
        self._event(iid, f"{name}: " + (
            "Instance stopped" if state == "stopped" else
            "Instance status check failed" if fault else "Instance running"
        ), "warning" if fault else "info")
        return iid, name

    def stopped_instance(self):
        # Preserve the original pilot instance ID strategy; use the readable name.
        self.instance(self.settings.get("purpose", "worker"), state="stopped",
                      iid="i-" + self.run_id[:17],
                      instance_type=self.settings.get("instance_type", "t3.micro"))

    def bucket(self, purpose, *, versioning="Enabled"):
        bid, name = "s3-" + sha256(f"{self.run_id}:{purpose}".encode()).hexdigest()[:32], self._name(purpose)
        self._resource_available(bid, name)
        if not valid_bucket_name(name):
            raise IncidentError("Invalid built-in training bucket name.")
        config = {"versioning": versioning, "encryption": "SSE-S3", "block_public_access": True}
        self.conn.execute("INSERT INTO resources VALUES (?,?,'S3','us-west-2','healthy',?)",
                          (bid, name, json.dumps(config)))
        self._record(purpose, "S3", bid, name)
        self._event(bid, f"{name}: Bucket created")
        return bid, name

    def version(self, bucket_id, bucket_name, purpose, key, content, *, delete_marker=False):
        if not self.conn.execute("""
            SELECT 1 FROM incident_resources WHERE run_id=? AND kind='S3' AND resource_id=?
        """, (self.run_id, bucket_id)).fetchone():
            raise IncidentError("Training bucket does not belong to this incident.")
        vid = sha256(f"{self.run_id}:{purpose}".encode()).hexdigest()[:32]
        self.conn.execute("INSERT INTO s3_objects VALUES (?,?,?,?,?,?)",
                          (vid, bucket_id, key, content, int(delete_marker), now()))
        kind = "S3DeleteMarker" if delete_marker else "S3Version"
        self._record(purpose, kind, vid, key)
        self._event(bucket_id, f"{bucket_name}: Object {'deleted' if delete_marker else 'written'}: {key}")
        return vid

    def identity(self, purpose, kind):
        name = self._name(purpose)
        self.conn.execute("INSERT INTO iam_identities VALUES (?,?)", (name, kind))
        self._record(purpose, "IAMRole" if kind == "role" else "IAMUser", name, name)
        return name

    def policy(self, purpose, document, identity):
        if not self.conn.execute("""
            SELECT 1 FROM incident_resources WHERE run_id=? AND kind IN ('IAMRole','IAMUser') AND resource_id=?
        """, (self.run_id, identity)).fetchone():
            raise IncidentError("Training identity does not belong to this incident.")
        name = self._name(purpose)
        normalized = policy_document(document)
        self.conn.execute("INSERT INTO iam_policies VALUES (?,?)", (name, json.dumps(normalized)))
        self.conn.execute("INSERT INTO iam_attachments VALUES (?,?)", (identity, name))
        self._record(purpose, "IAMPolicy", name, name)
        return normalized

    def denied_write(self, identity, name, key, documents):
        # Produce genuine evaluated simulated evidence, not a fabricated Allow.
        arn = object_arn(name, key)
        decision = evaluate(documents, "s3:PutObject", arn)
        if decision not in ("implicit deny", "explicit deny"):
            raise IncidentError("Built-in IAM recipe did not produce a denied write.")
        self._event(None, f"IAM {decision.upper()} | {identity} | s3:PutObject | {arn}", "warning")

    def _network_named(self, table, prefix, purpose):
        # Callers are built-in methods only; the table is not an external input.
        if table not in ("net_vpcs", "net_tables", "net_subnets", "net_groups"):
            raise IncidentError("Unknown training network resource.")
        rid, name = self._id(prefix, purpose), self._name(purpose)
        if self.conn.execute(f"SELECT 1 FROM {table} WHERE id=? OR name=?", (rid, name)).fetchone():
            raise IncidentError("Training network resource already exists. No incident was started.")
        return rid, name

    def internal_network(self, port):
        """Two running instances in a private VPC; only destination ingress is missing."""
        vpc, vname = self._network_named("net_vpcs", "vpc", "vpc")
        self.conn.execute("INSERT INTO net_vpcs VALUES (?,?,?,?)",
                          (vpc, vname, "us-west-2", "10.42.0.0/16"))
        self._record("vpc", "VPC", vpc, vname)
        rt, rname = self._network_named("net_tables", "rtb", "route-table")
        self.conn.execute("INSERT INTO net_tables VALUES (?,?,?,NULL,1)", (rt, rname, vpc))
        self._record("route-table", "RouteTable", rt, rname)
        for label, cidr, ip in (("client", "10.42.1.0/24", "10.42.1.4"),
                                ("server", "10.42.2.0/24", "10.42.2.4")):
            sp, gp = f"{label}-subnet", f"{label}-sg"
            subnet, sname = self._network_named("net_subnets", "subnet", sp)
            group, gname = self._network_named("net_groups", "sg", gp)
            self.conn.execute("INSERT INTO net_subnets VALUES (?,?,?,?,?)", (subnet, sname, vpc, cidr, rt))
            self.conn.execute("INSERT INTO net_groups VALUES (?,?,?)", (group, gname, vpc))
            self._record(sp, "Subnet", subnet, sname)
            self._record(gp, "SecurityGroup", group, gname)
            rp = f"{label}-egress"
            rule = self._id("sgr", rp)
            self.conn.execute("INSERT INTO net_rules VALUES (?,?, 'outbound','all',0,65535,'0.0.0.0/0')", (rule, group))
            self._record(rp, "SecurityGroupRule", rule, gname)
            if label == "server":
                # The existing allowed TCP 80 path proves the rest of the
                # network is healthy. The required application port is absent.
                rule = self._id("sgr", "server-http")
                self.conn.execute("INSERT INTO net_rules VALUES (?,?,'inbound','tcp',80,80,'10.42.1.0/24')", (rule, group))
                self._record("server-http", "SecurityGroupRule", rule, gname)
            iid, _ = self.instance(label)
            self.conn.execute("INSERT INTO net_assignments VALUES (?,?,?,?,NULL)", (iid, subnet, group, ip))
        self._event(None, f"VPC · {vname}: application connectivity requires TCP {port} from the client subnet.",
                    "warning")

    def alarm(self, purpose, instance_id, cpu, threshold):
        name = self._name(purpose)
        if not self.conn.execute("""
            SELECT 1 FROM incident_resources WHERE run_id=? AND kind='EC2' AND resource_id=?
        """, (self.run_id, instance_id)).fetchone():
            raise IncidentError("Training instance does not belong to this incident.")
        _sample(self.conn, instance_id, cpu, now())
        self.conn.execute("INSERT INTO cpu_alarms VALUES (?,?,?)", (name, instance_id, threshold))
        self._record(purpose, "CloudWatchAlarm", name, name)
        self._event(instance_id, f"CloudWatch: {name} ALARM (synthetic CPU {cpu}%).", "warning")


def _stopped_worker(b):
    b.stopped_instance()


def _failed_instance(b):
    b.instance(b.settings["purpose"], fault=1, instance_type=b.settings["instance_type"])


def _versioning(b):
    bid, name = b.bucket("backups", versioning=b.settings["initial_versioning"])
    if b.settings["initial_versioning"] == "Suspended":
        # A formerly enabled bucket retains its older version.
        b.version(bid, name, "retained-version", "backup/check.txt", "Fictional backup record.")


def _deleted_object(b):
    bid, name = b.bucket("archive")
    key, content = b.settings["key"], b.settings["content"]
    b.version(bid, name, "original-version", key, content)
    b.version(bid, name, "delete-marker", key, "", delete_marker=True)


def _write_permissions(b, *, explicit_deny=False, role=False):
    _, target = b.bucket("application-logs")
    b.bucket("restricted")
    identity = b.identity("app-role" if role else "developer", "role" if role else "user")
    prefix = b.settings["prefix"]
    # Give exactly enough access for the identity to browse its target bucket
    # and attempt the write. No permission is granted to the decoy bucket.
    base = [
        {"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"},
        {"Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetBucketLocation",
          "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration",
          "s3:GetBucketPublicAccessBlock"], "Resource": bucket_arn(target)},
        {"Effect": "Allow", "Action": "s3:GetObject", "Resource": object_arn(target, "*")},
    ]
    docs = [b.policy("read-access", {"Version": "2012-10-17", "Statement": base}, identity)]
    if explicit_deny:
        scope = object_arn(target, prefix + "/*")
        docs.append(b.policy("write-access", statement("Allow", "s3:PutObject", scope), identity))
        docs.append(b.policy("write-restriction", statement("Deny", "s3:PutObject", scope), identity))
    if role:
        b.instance("application", role=identity)
    b.denied_write(identity, target, prefix + "/incident.log", docs)


def _missing_permission(b):
    _write_permissions(b)


def _explicit_deny(b):
    _write_permissions(b, explicit_deny=True)


def _application_write(b):
    _write_permissions(b, role=True)


def _network_ingress(b):
    b.internal_network(b.settings["port"])


def _alarm_threshold(b):
    iid, _ = b.instance("monitor")
    b.alarm("cpu-alarm", iid, b.settings["cpu"], b.settings["incorrect_threshold"])


# Every variation is a fixed, tested settings record; an inbox will only be
# permitted to select a key and variant by name in Stage C.
SCENARIOS = MappingProxyType({
    "s3-versioning-v1": _scenario("S3", "Bucket versioning not enabled", _versioning,
        {"initial_versioning": "Disabled"}, {"initial_versioning": "Suspended"}),
    "s3-recovery-v1": _scenario("S3", "Recover an accidentally deleted object", _deleted_object,
        {"key": "documents/recovery.txt", "content": "Fictional Northstar recovery record."},
        {"key": "logs/previous-run.log", "content": "INFO: fictional backup verification complete."}),
    "iam-missing-write-v1": _scenario("IAM", "Missing scoped write permission", _missing_permission,
        {"prefix": "logs"}, {"prefix": "reports"}),
    "iam-explicit-deny-v1": _scenario("IAM", "Explicit Deny overrides Allow", _explicit_deny,
        {"prefix": "app"}, {"prefix": "archive"}),
    "ec2-stopped-v1": _scenario("EC2", "Unexpectedly stopped instance", _stopped_worker,
        {"purpose": "worker", "instance_type": "t3.micro"}, {"purpose": "web", "instance_type": "t3.small"}),
    "ec2-status-check-v1": _scenario("EC2", "Transient failed instance status check", _failed_instance,
        {"purpose": "application", "instance_type": "t3.small"}, {"purpose": "worker", "instance_type": "t3.medium"}),
    "vpc-ingress-v1": _scenario("VPC", "Missing required security group rule", _network_ingress,
        {"port": 443}, {"port": 8080}),
    "cloudwatch-threshold-v1": _scenario("CloudWatch", "Misconfigured CPU alarm threshold", _alarm_threshold,
        {"cpu": 55, "incorrect_threshold": 40, "required_threshold": 80},
        {"cpu": 65, "incorrect_threshold": 60, "required_threshold": 85}),
    "multiservice-ec2-s3-v1": _scenario("Multi-service", "EC2 application role cannot write S3 logs", _application_write,
        {"prefix": "logs"}, {"prefix": "metrics"}),
})
