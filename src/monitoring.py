"""Stage E: deterministic local metrics, single-sample alarms and audit history."""
import re
from datetime import datetime, timedelta, timezone
from .incident_guard import protect_active_fixture
from .database import connect, events
from .s3 import now

READ_ACTIONS = ("cloudwatch:GetMetricData", "cloudwatch:DescribeAlarms", "logs:FilterLogEvents")
WRITE_ACTIONS = {
    "sample": "cloudwatch:PutMetricData",
    "alarm": "cloudwatch:PutMetricAlarm",
    "delete_alarm": "cloudwatch:DeleteAlarms",
}
AUDIT_ACTION = "cloudtrail:LookupEvents"

class MonitoringError(ValueError):
    pass

def setup_monitoring(path, corporate=False):
    with connect(path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS cpu_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                instance_id TEXT NOT NULL REFERENCES ec2_instances(id),
                cpu INTEGER NOT NULL CHECK(cpu BETWEEN 0 AND 100),
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS cpu_samples_instance ON cpu_samples(instance_id,id);
            CREATE TABLE IF NOT EXISTS cpu_current (
                instance_id TEXT PRIMARY KEY REFERENCES ec2_instances(id),
                sample_id INTEGER NOT NULL REFERENCES cpu_samples(id)
            );
            CREATE TABLE IF NOT EXISTS cpu_alarms (
                name TEXT PRIMARY KEY,
                instance_id TEXT NOT NULL REFERENCES ec2_instances(id),
                threshold INTEGER NOT NULL CHECK(threshold BETWEEN 1 AND 100)
            );
            CREATE TABLE IF NOT EXISTS application_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                instance_id TEXT NOT NULL REFERENCES ec2_instances(id),
                level TEXT NOT NULL CHECK(level IN ('INFO','ERROR')),
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
        """)
        if not corporate or not conn.execute("INSERT OR IGNORE INTO lab_metadata VALUES ('corporate_monitoring_seed_v1')").rowcount:
            return
        vm = conn.execute("SELECT id,state FROM ec2_instances WHERE id='i-00000000000000001'").fetchone()
        if vm and vm["state"] == "running":
            timestamp = datetime.now(timezone.utc)
            for i, cpu in enumerate((22, 29, 45, 68, 92)):
                stamp = (timestamp - timedelta(minutes=(4-i)*5)).isoformat(timespec="seconds")
                _sample(conn, vm["id"], cpu, stamp)
            conn.execute("INSERT INTO cpu_alarms VALUES (?,?,?)", ("northstar-web-cpu-high",vm["id"],80))

def _sample(conn, iid, cpu, timestamp):
    sample_id = conn.execute("INSERT INTO cpu_samples(instance_id,cpu,created_at) VALUES (?,?,?)",
                             (iid,cpu,timestamp)).lastrowid
    conn.execute("INSERT INTO cpu_current VALUES (?,?) ON CONFLICT(instance_id) DO UPDATE SET sample_id=excluded.sample_id",
                 (iid,sample_id))
    conn.execute("INSERT INTO application_logs(instance_id,level,message,created_at) VALUES (?,?,?,?)",
                 (iid, "ERROR" if cpu >= 80 else "INFO",
                  "Simulated application: high CPU, request processing delayed." if cpu >= 80 else
                  "Simulated application: request processed normally.", timestamp))

def _number(raw, low, high):
    if not re.fullmatch(r"[0-9]{1,3}", str(raw)) or not low <= int(raw) <= high:
        raise MonitoringError(f"Enter a whole number from {low} to {high}.")
    return int(raw)

class Monitoring:
    def __init__(self,path):
        self.path = path

    @staticmethod
    def _instance(conn,iid):
        row = conn.execute("SELECT r.name,e.state FROM ec2_instances e JOIN resources r ON r.id=e.id WHERE e.id=?",(iid,)).fetchone()
        if not row:
            raise MonitoringError("Choose an instance from this environment.")
        return row

    @staticmethod
    def _event(conn,iid,message):
        conn.execute("INSERT INTO events(resource_id,severity,message,created_at) VALUES (?,'info',?,?)",(iid,message,now()))

    def sample(self,iid,raw):
        cpu = _number(raw,0,100)
        with connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            vm = self._instance(conn,iid)
            if vm["state"] != "running":
                raise MonitoringError("Start the instance before recording a CPU sample.")
            _sample(conn,iid,cpu,now())
            self._event(conn,iid,f"CloudWatch: {vm['name']} CPU sample recorded: {cpu}%.")

    def save_alarm(self,name,iid,raw):
        threshold = _number(raw,1,100)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}",name or ""):
            raise MonitoringError("Use 1–80 letters, digits, dots, underscores or hyphens for the alarm name.")
        with connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            vm = self._instance(conn,iid)
            if vm["state"] == "terminated":
                raise MonitoringError("Cannot configure an alarm for a terminated instance.")
            conn.execute("INSERT INTO cpu_alarms VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET instance_id=excluded.instance_id,threshold=excluded.threshold",
                         (name,iid,threshold))
            self._event(conn,iid,f"CloudWatch: alarm {name} saved for {vm['name']} at {threshold}%.")

    def delete_alarm(self,name):
        with connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            alarm = conn.execute("SELECT * FROM cpu_alarms WHERE name=?",(name,)).fetchone()
            if not alarm:
                raise MonitoringError("Alarm not found in this environment.")
            protect_active_fixture(conn, "CloudWatchAlarm", name, MonitoringError)
            conn.execute("DELETE FROM cpu_alarms WHERE name=?",(name,))
            self._event(conn,alarm["instance_id"],f"CloudWatch: alarm {name} deleted.")

    def snapshot(self):
        with connect(self.path) as conn:
            instances = [dict(r) for r in conn.execute("""
                SELECT e.id,r.name,e.state,e.instance_fault,s.cpu AS current_cpu
                FROM ec2_instances e JOIN resources r ON r.id=e.id
                LEFT JOIN cpu_current c ON c.instance_id=e.id LEFT JOIN cpu_samples s ON s.id=c.sample_id
                ORDER BY r.name,e.id
            """)]
            by_id = {v["id"]:v for v in instances}
            for vm in instances:
                if vm["state"] != "running":
                    vm["current_cpu"] = None
                vm["system_check"] = "Passed" if vm["state"] == "running" else "Not applicable"
                vm["instance_check"] = ("Failed" if vm["instance_fault"] else "Passed") if vm["state"] == "running" else "Not applicable"
                vm["samples"] = [dict(r) for r in conn.execute(
                    "SELECT cpu,created_at FROM cpu_samples WHERE instance_id=? ORDER BY id DESC LIMIT 12",(vm["id"],))][::-1]
            alarms = [dict(r) for r in conn.execute("SELECT * FROM cpu_alarms ORDER BY name")]
            for alarm in alarms:
                vm = by_id[alarm["instance_id"]]
                alarm["instance_name"] = vm["name"]
                cpu = vm["current_cpu"]
                alarm["state"] = "INSUFFICIENT_DATA" if cpu is None else "ALARM" if cpu >= alarm["threshold"] else "OK"
            logs = [dict(r) for r in conn.execute("""
                SELECT l.*,r.name AS instance_name FROM application_logs l JOIN resources r ON r.id=l.instance_id
                ORDER BY l.id DESC LIMIT 100
            """)]
        return instances, alarms, logs

def audit_history(path, service="", actor="", result=""):
    """Read legacy IAM authorization events without changing them; do not invent successful execution."""
    if result not in ("","allow","implicit deny","explicit deny"):
        raise MonitoringError("Invalid authorization result filter.")
    if len(service)>64 or len(actor)>64:
        raise MonitoringError("Filter is too long.")
    with connect(path) as conn:
        rows = conn.execute("SELECT * FROM events WHERE message LIKE 'IAM % | %' ORDER BY id DESC")
        selected = []
        for row in rows:
            parts = row["message"].split(" | ",3)
            if len(parts)!=4 or parts[0] not in ("IAM ALLOW","IAM IMPLICIT DENY","IAM EXPLICIT DENY"):
                continue
            outcome, identity, action, resource = parts
            outcome = outcome[4:].lower()
            namespace = action.split(":",1)[0]
            if service and namespace.lower()!=service.lower() or actor and actor.lower()!=identity.lower() or result and result!=outcome:
                continue
            selected.append(dict(row, actor=identity, action=action, resource=resource, decision=outcome, service=namespace))
            if len(selected)>=100:
                break
    return selected
