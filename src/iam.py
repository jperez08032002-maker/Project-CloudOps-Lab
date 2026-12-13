"""Local, deliberately limited identity-policy simulator; no real authentication."""
import json
import re
import sqlite3
from .incident_guard import protect_active_fixture
from .database import connect
from .s3 import now
from .network_actions import READ_ACTIONS, WRITE_ACTIONS
from .monitoring import READ_ACTIONS as MONITOR_READ, WRITE_ACTIONS as MONITOR_WRITE

ADMIN = "lab-admin"
KINDS = ("user", "group", "role")
ACTIONS = (
    "s3:ListAllMyBuckets", "s3:CreateBucket", "s3:DeleteBucket", "cloudtrail:LookupEvents",
    "s3:ListBucket", "s3:ListBucketVersions", "s3:GetBucketLocation",
    "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration", "s3:GetBucketPublicAccessBlock",
    "s3:PutBucketVersioning", "s3:PutEncryptionConfiguration", "s3:PutBucketPublicAccessBlock",
    "s3:GetObject", "s3:GetObjectVersion", "s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion",
    "iam:ListUsers", "iam:ListGroups", "iam:ListRoles", "iam:ListPolicies",
    "iam:CreateUser", "iam:CreateGroup", "iam:CreateRole", "iam:CreatePolicy",
    "iam:DeleteUser", "iam:DeleteGroup", "iam:DeleteRole", "iam:DeletePolicy",
    "iam:CreatePolicyVersion", "iam:AttachUserPolicy", "iam:AttachGroupPolicy", "iam:AttachRolePolicy",
    "iam:DetachUserPolicy", "iam:DetachGroupPolicy", "iam:DetachRolePolicy",
    "iam:AddUserToGroup", "iam:RemoveUserFromGroup", "iam:PassRole",
    "ec2:DescribeInstances", "ec2:RunInstances", "ec2:StartInstances", "ec2:StopInstances",
    "ec2:RebootInstances", "ec2:TerminateInstances", "ec2:AssociateIamInstanceProfile",
    "ec2:ReplaceIamInstanceProfileAssociation", "ec2:DisassociateIamInstanceProfile",
)
ACTIONS = tuple(dict.fromkeys(ACTIONS + READ_ACTIONS + tuple(WRITE_ACTIONS.values()) + MONITOR_READ + tuple(MONITOR_WRITE.values())))
class IAMError(ValueError):
    pass

def wildcard(pattern, value, insensitive=False):
    regex = re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")
    return re.fullmatch(regex, value, re.DOTALL | (re.IGNORECASE if insensitive else 0)) is not None

def policy_document(raw):
    if isinstance(raw, str):
        if len(raw) > 32768:
            raise IAMError("Policy too large (limit 32 KiB).")
        try:
            def pairs(items):
                result = {}
                for k, v in items:
                    if k in result:
                        raise IAMError("Duplicate JSON key: " + k)
                    result[k] = v
                return result
            raw = json.loads(raw, object_pairs_hook=pairs)
        except (ValueError, RecursionError) as exc:
            raise IAMError("Invalid policy JSON: " + str(exc)) from exc
    if not isinstance(raw, dict) or set(raw) != {"Version", "Statement"} or raw["Version"] != "2012-10-17":
        raise IAMError("Use Version 2012-10-17 and Statement only.")
    statements = raw["Statement"]
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list) or not 1 <= len(statements) <= 100:
        raise IAMError("Provide 1–100 statements.")
    result = []
    for item in statements:
        if not isinstance(item, dict) or not {"Effect", "Action", "Resource"} <= set(item) or set(item) - {"Effect", "Action", "Resource", "Sid"}:
            raise IAMError("Supported statement fields: Effect, Action, Resource, optional Sid. Conditions, NotAction and other fields are unsupported.")
        if item["Effect"] not in ("Allow", "Deny"):
            raise IAMError("Effect must be Allow or Deny.")
        normalized = {"Effect": item["Effect"]}
        for field in ("Action", "Resource"):
            values = item[field] if isinstance(item[field], list) else [item[field]]
            if not 1 <= len(values) <= 100 or any(not isinstance(v, str) or not v or len(v) > 1200 for v in values):
                raise IAMError(field + " must be a string or a nonempty list of strings.")
            if field == "Action" and any(not any(wildcard(v, a, True) for a in ACTIONS) for v in values):
                raise IAMError("Action must match a supported lab action (see action list).")
            if field == "Resource" and any(v != "*" and not v.startswith(("arn:aws:s3:::", "arn:aws:iam::", "arn:aws:ec2:")) for v in values):
                raise IAMError("Use * or an S3/IAM/EC2 ARN for Resource.")
            normalized[field] = values
        if "Sid" in item:
            if not isinstance(item["Sid"], str):
                raise IAMError("Sid must be a string.")
            normalized["Sid"] = item["Sid"]
        result.append(normalized)
    return {"Version": "2012-10-17", "Statement": result}

def statement(effect, actions, resources):
    return {"Version": "2012-10-17", "Statement": [{"Effect": effect, "Action": actions, "Resource": resources}]}

def evaluate(documents, action, resource):
    """Union of identity policies; explicit deny always wins."""
    allowed = False
    for document in documents:
        for rule in document["Statement"]:
            if any(wildcard(a, action, True) for a in rule["Action"]) and any(wildcard(r, resource) for r in rule["Resource"]):
                if rule["Effect"] == "Deny":
                    return "explicit deny"
                allowed = True
    return "allow" if allowed else "implicit deny"

def bucket_arn(name):
    return "arn:aws:s3:::" + name

def object_arn(name, key):
    return bucket_arn(name) + "/" + key

def setup_iam(path, corporate=False):
    with connect(path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS iam_identities (
                name TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('user','group','role'))
            );
            CREATE TABLE IF NOT EXISTS iam_policies (
                name TEXT PRIMARY KEY, document TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS iam_attachments (
                identity TEXT REFERENCES iam_identities(name), policy TEXT REFERENCES iam_policies(name),
                PRIMARY KEY(identity, policy)
            );
            CREATE TABLE IF NOT EXISTS iam_memberships (
                user_name TEXT REFERENCES iam_identities(name), group_name TEXT REFERENCES iam_identities(name),
                PRIMARY KEY(user_name, group_name)
            );
        """)
        if not corporate or not conn.execute("INSERT OR IGNORE INTO lab_metadata VALUES ('corporate_iam_seed_v1')").rowcount:
            return
        conn.executemany("INSERT INTO iam_identities VALUES (?,?)", [
            ("cloud-admin", "user"), ("app-developer", "user"), ("security-analyst", "user"),
            ("backup-operator", "user"), ("developers", "group"), ("app-service-role", "role")])
        logs = bucket_arn("northstar-application-logs")
        backups = bucket_arn("northstar-backups")
        read_meta = ["s3:ListBucket", "s3:GetBucketLocation", "s3:GetBucketVersioning", "s3:GetEncryptionConfiguration", "s3:GetBucketPublicAccessBlock"]
        def doc(*rules):
            return policy_document({"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":a,"Resource":r} for a,r in rules]})
        seed = {
            "AdministratorAccess": doc(("*","*")),
            "DeveloperLogRead": doc(("s3:ListAllMyBuckets","*"),(read_meta,logs),("s3:GetObject",logs+"/*")),
            "SecurityReadOnly": doc(("s3:ListAllMyBuckets","*"),(read_meta+["s3:ListBucketVersions"],"arn:aws:s3:::*"),(["s3:GetObject","s3:GetObjectVersion"],"arn:aws:s3:::*/*")),
            "BackupAccess": doc(("s3:ListAllMyBuckets","*"),(read_meta,backups),(["s3:GetObject","s3:PutObject"],backups+"/*")),
            "ServiceLogWrite": doc(("s3:ListAllMyBuckets","*"), ("s3:ListBucket",logs), ("s3:PutObject",logs+"/*")),
        }
        conn.executemany("INSERT INTO iam_policies VALUES (?,?)", [(k,json.dumps(v)) for k,v in seed.items()])
        conn.executemany("INSERT INTO iam_attachments VALUES (?,?)", [
            ("cloud-admin","AdministratorAccess"),("developers","DeveloperLogRead"),("security-analyst","SecurityReadOnly"),
            ("backup-operator","BackupAccess"),("app-service-role","ServiceLogWrite")])
        conn.execute("INSERT INTO iam_memberships VALUES ('app-developer','developers')")

class IAM:
    def __init__(self, path):
        self.path = path

    def identities(self):
        with connect(self.path) as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM iam_identities ORDER BY kind,name")]

    def policies(self):
        with connect(self.path) as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM iam_policies ORDER BY name")]

    def attachments(self):
        with connect(self.path) as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM iam_attachments ORDER BY identity,policy")]

    def memberships(self):
        with connect(self.path) as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM iam_memberships ORDER BY user_name,group_name")]

    def actor_exists(self, actor):
        return actor == ADMIN or any(i["name"] == actor and i["kind"] != "group" for i in self.identities())

    def decision(self, actor, action, resource):
        if action not in ACTIONS:
            return "implicit deny"
        if actor == ADMIN:
            return "allow"
        with connect(self.path) as conn:
            if not conn.execute("SELECT 1 FROM iam_identities WHERE name=? AND kind IN ('user','role')", (actor,)).fetchone():
                return "implicit deny"
            docs = conn.execute("""SELECT DISTINCT p.document FROM iam_policies p JOIN iam_attachments a ON a.policy=p.name
                WHERE a.identity=? OR a.identity IN (SELECT group_name FROM iam_memberships WHERE user_name=?)""", (actor,actor))
            return evaluate([json.loads(r["document"]) for r in docs], action, resource)

    def audit(self, actor, action, resource, decision):
        with connect(self.path) as conn:
            conn.execute("INSERT INTO events (severity,message,created_at) VALUES (?,?,?)",
                ("info" if decision == "allow" else "warning",
                f"IAM {decision.upper()} | {actor} | {action} | {resource}",now()))

    @staticmethod
    def _name(name):
        if name == ADMIN or not re.fullmatch(r"[A-Za-z0-9_+=,.@-]{1,64}", name or ""):
            raise IAMError("Use 1–64 IAM name characters (letters, digits, _+=,.@-); lab-admin is reserved.")

    def create_identity(self, name, kind):
        self._name(name)
        if kind not in KINDS:
            raise IAMError("Invalid identity type.")
        try:
            with connect(self.path) as conn:
                conn.execute("INSERT INTO iam_identities VALUES (?,?)",(name,kind))
        except sqlite3.IntegrityError as exc:
            raise IAMError("Identity name already exists.") from exc

    def save_policy(self, name, raw, update=False):
        self._name(name)
        document = json.dumps(policy_document(raw),indent=2)
        try:
            with connect(self.path) as conn:
                if update:
                    if not conn.execute("UPDATE iam_policies SET document=? WHERE name=?",(document,name)).rowcount:
                        raise IAMError("Policy not found.")
                else:
                    conn.execute("INSERT INTO iam_policies VALUES (?,?)",(name,document))
        except sqlite3.IntegrityError as exc:
            raise IAMError("Policy name already exists; use Update existing policy.") from exc

    def attach(self, identity, policy, remove=False):
        with connect(self.path) as conn:
            if not conn.execute("SELECT 1 FROM iam_identities WHERE name=?",(identity,)).fetchone() or not conn.execute("SELECT 1 FROM iam_policies WHERE name=?",(policy,)).fetchone():
                raise IAMError("Identity or policy not found.")
            if remove:
                conn.execute("DELETE FROM iam_attachments WHERE identity=? AND policy=?",(identity,policy))
            else:
                conn.execute("INSERT OR IGNORE INTO iam_attachments VALUES (?,?)",(identity,policy))

    def membership(self, user, group, remove=False):
        with connect(self.path) as conn:
            if not conn.execute("SELECT 1 FROM iam_identities WHERE name=? AND kind='user'",(user,)).fetchone() or not conn.execute("SELECT 1 FROM iam_identities WHERE name=? AND kind='group'",(group,)).fetchone():
                raise IAMError("Membership requires an existing user and group.")
            if remove:
                conn.execute("DELETE FROM iam_memberships WHERE user_name=? AND group_name=?",(user,group))
            else:
                conn.execute("INSERT OR IGNORE INTO iam_memberships VALUES (?,?)",(user,group))

    def delete_identity(self, name):
        with connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM iam_identities WHERE name=?",(name,)).fetchone():
                raise IAMError("Identity not found.")
            protect_active_fixture(conn, ("IAMUser", "IAMRole"), name, IAMError)
            if conn.execute("SELECT 1 FROM iam_attachments WHERE identity=?",(name,)).fetchone() or conn.execute("SELECT 1 FROM iam_memberships WHERE user_name=? OR group_name=?",(name,name)).fetchone():
                raise IAMError("Detach policies and remove group memberships before deleting this identity.")
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ec2_instances'").fetchone() and conn.execute("SELECT 1 FROM ec2_instances WHERE role=?",(name,)).fetchone():
                raise IAMError("Remove the role from EC2 instances before deleting it.")
            conn.execute("DELETE FROM iam_identities WHERE name=?",(name,))

    def delete_policy(self, name):
        with connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM iam_attachments WHERE policy=?",(name,)).fetchone():
                raise IAMError("Detach the policy from every identity before deleting it.")
            if not conn.execute("DELETE FROM iam_policies WHERE name=?",(name,)).rowcount:
                raise IAMError("Policy not found.")
