import tempfile
import unittest
from pathlib import Path
from src.environments import setup_environments
from src.iam import IAM, setup_iam, statement
from src.ec2 import Compute, setup_ec2
from src.monitoring import Monitoring, MonitoringError, setup_monitoring, audit_history
from src.database import events

WEB = "i-00000000000000001"

class MonitoringTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = setup_environments(Path(temp.name)/"lab.db")
        for env,path in self.paths.items():
            setup_iam(path,env=="corporate")
            setup_ec2(path,env=="corporate")
            setup_monitoring(path,env=="corporate")
        self.path = self.paths["corporate"]
        self.monitor = Monitoring(self.path)

    def vm(self):
        return next(v for v in self.monitor.snapshot()[0] if v["id"]==WEB)

    def alarm(self):
        return self.monitor.snapshot()[1][0]

    def test_seed_and_isolation(self):
        self.assertEqual(self.vm()["current_cpu"],92)
        self.assertEqual([v["cpu"] for v in self.vm()["samples"]],[22,29,45,68,92])
        self.assertEqual(self.alarm()["state"],"ALARM")
        self.assertEqual(Monitoring(self.paths["sandbox"]).snapshot(),([],[],[]))
        with self.assertRaises(MonitoringError):
            Monitoring(self.paths["sandbox"]).sample(WEB,50)

    def test_alarm_threshold_and_application_logs(self):
        self.monitor.sample(WEB,79)
        self.assertEqual(self.alarm()["state"],"OK")
        self.monitor.sample(WEB,80)
        self.assertEqual(self.alarm()["state"],"ALARM")
        self.assertEqual(self.monitor.snapshot()[2][0]["level"],"ERROR")
        self.monitor.save_alarm("northstar-web-cpu-high",WEB,81)
        self.assertEqual(self.alarm()["state"],"OK")
        self.monitor.delete_alarm("northstar-web-cpu-high")
        self.assertEqual(self.monitor.snapshot()[1],[])

    def test_lifecycle_invalidates_current_preserves_history(self):
        compute = Compute(self.path)
        compute.transition(WEB,"stop")
        self.assertIsNone(self.vm()["current_cpu"])
        self.assertEqual(self.alarm()["state"],"INSUFFICIENT_DATA")
        self.assertEqual(len(self.vm()["samples"]),5)
        with self.assertRaises(MonitoringError):
            self.monitor.sample(WEB,10)
        compute.transition(WEB,"start")
        self.assertIsNone(self.vm()["current_cpu"])
        self.monitor.sample(WEB,30)
        self.assertEqual(self.alarm()["state"],"OK")
        compute.transition(WEB,"reboot")
        self.assertEqual(self.alarm()["state"],"INSUFFICIENT_DATA")
        compute.transition(WEB,"terminate")
        self.assertEqual(self.alarm()["state"],"INSUFFICIENT_DATA")
        with self.assertRaises(MonitoringError):
            self.monitor.save_alarm("new",WEB,50)

    def test_validation_and_persistence(self):
        for raw in ("-1","101","NaN","1.5",None):
            with self.assertRaises(MonitoringError):
                self.monitor.sample(WEB,raw)
        with self.assertRaises(MonitoringError):
            self.monitor.save_alarm("bad name",WEB,80)
        with self.assertRaises(MonitoringError):
            self.monitor.save_alarm("valid",WEB,0)
        self.monitor.sample(WEB,42)
        self.monitor.save_alarm("persist",WEB,55)
        before = self.monitor.snapshot()
        setup_monitoring(self.path,True)
        self.assertEqual(Monitoring(self.path).snapshot(),before)

    def test_new_sandbox_instance_and_history_limit(self):
        iid=Compute(self.paths["sandbox"]).launch("monitor-test","us-west-2","t3.micro","Amazon Linux 2023")
        monitor=Monitoring(self.paths["sandbox"])
        monitor.save_alarm("test",iid,80)
        self.assertEqual(monitor.snapshot()[1][0]["state"],"INSUFFICIENT_DATA")
        for value in range(15):
            monitor.sample(iid,value)
        instances, alarms, logs=monitor.snapshot()
        self.assertEqual([s["cpu"] for s in instances[0]["samples"]],list(range(3,15)))
        self.assertEqual(alarms[0]["state"],"OK")
        self.assertEqual(len(logs),15)

    def test_audit_filters_preserve_old_events(self):
        iam=IAM(self.path)
        iam.audit("app-developer","s3:DeleteObject","arn:aws:s3:::logs/a | b","implicit deny")
        iam.audit("cloud-admin","ec2:StartInstances","*","allow")
        iam.audit("app-developer","s3:PutObject","*","allow")
        original=events(self.path)
        rows=audit_history(self.path,"s3","app-developer","implicit deny")
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["resource"],"arn:aws:s3:::logs/a | b")
        self.assertEqual(rows[0]["action"],"s3:DeleteObject")
        self.assertEqual(events(self.path),original)
        self.assertEqual(audit_history(self.paths["sandbox"]),[])
        with self.assertRaises(MonitoringError):
            audit_history(self.path,result="invalid")

    def test_iam_actions(self):
        iam=IAM(self.path)
        self.assertEqual(iam.decision("app-developer","cloudwatch:GetMetricData","*"),"implicit deny")
        iam.save_policy("MonitorRead",statement("Allow",["cloudwatch:GetMetricData","cloudwatch:DescribeAlarms","logs:FilterLogEvents"],"*"))
        iam.attach("app-developer","MonitorRead")
        self.assertEqual(iam.decision("app-developer","cloudwatch:GetMetricData","*"),"allow")
        self.assertEqual(iam.decision("app-developer","cloudwatch:PutMetricAlarm","*"),"implicit deny")
