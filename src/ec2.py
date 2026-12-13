"""EC2 Essentials: persistent simulated instances, no VMs or network calls."""
import json
import re
import uuid
from .incident_guard import protect_active_fixture
from .database import connect
from .s3 import now, REGIONS, StorageProvider
from .iam import IAM, object_arn

ACCOUNT = "123456789012"  # fictional account, never an actual AWS account
TYPES = {"t3.micro": (2, 1), "t3.small": (2, 2), "t3.medium": (2, 4), "t3.large": (2, 8)}
IMAGES = ("Amazon Linux 2023", "Ubuntu 24.04", "Windows Server 2022")
OPERATIONS = {"start": "ec2:StartInstances", "stop": "ec2:StopInstances",
              "reboot": "ec2:RebootInstances", "terminate": "ec2:TerminateInstances"}

class ComputeError(ValueError):
    pass

def instance_arn(region, instance_id):
    return f"arn:aws:ec2:{region}:{ACCOUNT}:instance/{instance_id}"

def role_arn(name):
    return f"arn:aws:iam::{ACCOUNT}:role/{name}"

def setup_ec2(path, corporate=False):
    with connect(path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS ec2_instances (
                id TEXT PRIMARY KEY REFERENCES resources(id),
                instance_type TEXT NOT NULL,
                image TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('running','stopped','terminated')),
                instance_fault INTEGER NOT NULL DEFAULT 0,
                role TEXT REFERENCES iam_identities(name),
                launched_at TEXT NOT NULL
            );
        """)
        if not corporate or not conn.execute("INSERT OR IGNORE INTO lab_metadata VALUES ('corporate_ec2_seed_v1')").rowcount:
            return
        fixtures = [
            ("i-00000000000000001","northstar-web-01","t3.micro",IMAGES[0],"running",0,None),
            ("i-00000000000000002","northstar-app-01","t3.small",IMAGES[0],"running",1,"app-service-role"),
            ("i-00000000000000003","northstar-worker-01","t3.micro",IMAGES[2],"stopped",0,None),
        ]
        for iid,name,kind,image,state,fault,role in fixtures:
            # Existing Corporate IAM identities may have been deleted before upgrading.
            if role and not conn.execute("SELECT 1 FROM iam_identities WHERE name=? AND kind='role'",(role,)).fetchone():
                role = None
            _insert(conn,iid,name,"us-west-2",kind,image,state,fault,role)

def _status(state, fault):
    return "offline" if state != "running" else "degraded" if fault else "healthy"

def _insert(conn, iid, name, region, kind, image, state, fault, role):
    conn.execute("INSERT INTO resources VALUES (?,?,'EC2',?,?, '{}')",(iid,name,region,_status(state,fault)))
    conn.execute("INSERT INTO ec2_instances VALUES (?,?,?,?,?,?,?)",(iid,kind,image,state,fault,role,now()))

def _row(row):
    d = dict(row)
    d["vcpu"],d["memory_gib"] = TYPES[d["instance_type"]]
    d["arn"] = instance_arn(d["region"],d["id"])
    d["system_check"] = "Passed" if d["state"] == "running" else "Not applicable"
    d["instance_check"] = ("Failed" if d["instance_fault"] else "Passed") if d["state"] == "running" else "Not applicable"
    return d

QUERY = "SELECT r.id,r.name,r.region,r.status,e.instance_type,e.image,e.state,e.instance_fault,e.role,e.launched_at FROM ec2_instances e JOIN resources r ON r.id=e.id"

class Compute:
    def __init__(self,path):
        self.path = path

    def list_instances(self):
        with connect(self.path) as conn:
            return [_row(r) for r in conn.execute(QUERY+" ORDER BY r.name,r.id")]

    def _get(self,conn,iid):
        r=conn.execute(QUERY+" WHERE r.id=?",(iid,)).fetchone()
        if not r:
            raise ComputeError("Instance not found in this environment.")
        return _row(r)

    def get(self,iid):
        with connect(self.path) as conn:
            return self._get(conn,iid)

    @staticmethod
    def _role(conn,role):
        if role and not conn.execute("SELECT 1 FROM iam_identities WHERE name=? AND kind='role'",(role,)).fetchone():
            raise ComputeError("Choose an existing IAM role in this environment.")
        return role or None

    @staticmethod
    def _event(conn,instance,message):
        conn.execute("INSERT INTO events(resource_id,severity,message,created_at) VALUES (?,'info',?,?)",
                     (instance["id"],f'{instance["name"]}: {message}',now()))

    def launch(self,name,region,kind,image,role=None):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,79}",name or "") or name != name.strip():
            raise ComputeError("Enter an instance name of 1–80 letters, digits, spaces, dots, underscores or hyphens.")
        if region not in REGIONS or kind not in TYPES or image not in IMAGES:
            raise ComputeError("Select a supported region, instance type and AMI.")
        iid = "i-"+uuid.uuid4().hex[:17]
        with connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            role=self._role(conn,role)
            _insert(conn,iid,name,region,kind,image,"running",0,role)
            self._event(conn,self._get(conn,iid),"Instance launched")
        return iid

    def transition(self,iid,operation):
        with connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            vm=self._get(conn,iid)
            state=vm["state"]
            if operation not in OPERATIONS or state=="terminated":
                raise ComputeError("Terminated instances cannot be changed; select a valid operation.")
            if (operation=="start" and state!="stopped") or (operation in ("stop","reboot") and state!="running"):
                raise ComputeError("Operation is not available in the current instance state.")
            if operation == "terminate":
                protect_active_fixture(conn, "EC2", iid, ComputeError)
            dest={"start":"running","stop":"stopped","reboot":"running","terminate":"terminated"}[operation]
            # A seeded transient guest fault clears on simulated reboot/start only.
            fault=0 if operation in ("start","reboot","terminate") else vm["instance_fault"]
            role=None if dest=="terminated" else vm["role"]
            conn.execute("UPDATE ec2_instances SET state=?,instance_fault=?,role=? WHERE id=?",(dest,fault,role,iid))
            conn.execute("UPDATE resources SET status=? WHERE id=?",(_status(dest,fault),iid))
            # A lifecycle change invalidates the current metric, preserving graph history.
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cpu_current'").fetchone():
                conn.execute("DELETE FROM cpu_current WHERE instance_id=?",(iid,))
            self._event(conn,vm,{"start":"Instance started","stop":"Instance stopped","reboot":"Instance rebooted","terminate":"Instance terminated"}[operation])

    def change_role(self,iid,role):
        with connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            vm=self._get(conn,iid)
            if vm["state"]=="terminated":
                raise ComputeError("Terminated instances cannot be changed.")
            role=self._role(conn,role)
            conn.execute("UPDATE ec2_instances SET role=? WHERE id=?",(role,iid))
            self._event(conn,vm,"IAM role set to "+(role or "None"))

    def test_s3(self,iid,bucket_id,key,action):
        """Permission-only probe, never reads data or creates objects."""
        vm=self.get(iid)
        if vm["state"]!="running":
            raise ComputeError("Start the instance before testing S3 access.")
        if not vm["role"]:
            raise ComputeError("Associate an IAM role before testing S3 access.")
        if action not in ("s3:GetObject","s3:PutObject") or not key or len(key.encode("utf-8"))>1024:
            raise ComputeError("Choose GetObject or PutObject and enter an object key up to 1024 bytes.")
        bucket=StorageProvider(self.path).get_resource(bucket_id)
        if not bucket or bucket["service"]!="S3":
            raise ComputeError("Bucket not found in this environment.")
        arn=object_arn(bucket["name"],key)
        iam=IAM(self.path)
        decision=iam.decision(vm["role"],action,arn)
        iam.audit(vm["role"],action,arn,decision)
        with connect(self.path) as conn:
            self._event(conn,vm,f"Simulated S3 policy probe via {vm['role']}: {action} {arn} ({decision})")
        return {"role":vm["role"],"action":action,"arn":arn,"decision":decision}
