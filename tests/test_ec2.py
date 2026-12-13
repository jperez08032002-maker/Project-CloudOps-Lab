import tempfile
import unittest
from pathlib import Path
from src.environments import setup_environments
from src.iam import IAM, IAMError, setup_iam, statement
from src.ec2 import Compute, ComputeError, setup_ec2, instance_arn, role_arn, IMAGES
from src.s3 import StorageProvider
from src.database import events

class EC2Tests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.paths=setup_environments(Path(t.name)/"test.db")
        for env,path in self.paths.items():
            setup_iam(path,corporate=env=="corporate")
            setup_ec2(path,corporate=env=="corporate")
        self.path=self.paths["sandbox"]
        self.ec2=Compute(self.path)
        self.corp=Compute(self.paths["corporate"])

    def launch(self,role=None):
        return self.ec2.launch("sandbox-test-01","us-west-2","t3.small",IMAGES[0],role)

    def test_seed_and_isolation(self):
        self.assertEqual(self.ec2.list_instances(),[])
        self.assertEqual(len(self.corp.list_instances()),3)
        iid=self.launch()
        self.assertEqual(self.ec2.get(iid)["state"],"running")
        with self.assertRaises(ComputeError):
            self.corp.get(iid)
        setup_ec2(self.paths["corporate"],corporate=True)
        self.assertEqual(len(self.corp.list_instances()),3)
        self.assertEqual(len(StorageProvider(self.paths["corporate"]).list_buckets()),3)

    def test_lifecycle(self):
        iid=self.launch()
        self.ec2.transition(iid,"stop")
        self.assertEqual(self.ec2.get(iid)["instance_check"],"Not applicable")
        self.assertEqual(self.ec2.get(iid)["status"],"offline")
        with self.assertRaises(ComputeError):
            self.ec2.transition(iid,"reboot")
        self.ec2.transition(iid,"start")
        self.ec2.transition(iid,"reboot")
        self.assertEqual(self.ec2.get(iid)["state"],"running")
        self.ec2.transition(iid,"terminate")
        self.assertEqual(self.ec2.get(iid)["state"],"terminated")
        with self.assertRaises(ComputeError):
            self.ec2.transition(iid,"start")
        self.assertTrue(any("Instance terminated" in e["message"] for e in events(self.path)))

    def test_transient_fault(self):
        iid="i-00000000000000002"
        self.assertEqual(self.corp.get(iid)["instance_check"],"Failed")
        self.corp.transition(iid,"reboot")
        self.assertEqual(self.corp.get(iid)["instance_check"],"Passed")
        setup_ec2(self.paths["corporate"],corporate=True)
        self.assertEqual(self.corp.get(iid)["instance_check"],"Passed")

    def test_invalid_launch_and_role(self):
        iam=IAM(self.path)
        iam.create_identity("user-test","user")
        with self.assertRaises(ComputeError): self.launch("user-test")
        with self.assertRaises(ComputeError): self.ec2.launch("test","bad","t3.small",IMAGES[0])
        with self.assertRaises(ComputeError): self.ec2.launch("test","us-west-2","unknown",IMAGES[0])
        with self.assertRaises(ComputeError): self.ec2.launch("test","us-west-2","t3.small","unknown")
        self.assertEqual(self.ec2.list_instances(),[])

    def test_role_dependency_and_persistence(self):
        iam=IAM(self.path)
        iam.create_identity("test-role","role")
        iid=self.launch("test-role")
        with self.assertRaises(IAMError): iam.delete_identity("test-role")
        setup_ec2(self.path)
        self.assertEqual(Compute(self.path).get(iid)["role"],"test-role")
        self.ec2.change_role(iid,None)
        iam.delete_identity("test-role")
        self.assertIsNone(self.ec2.get(iid)["role"])

    def test_role_probe_does_not_mutate_s3(self):
        iid="i-00000000000000002"
        p=StorageProvider(self.paths["corporate"])
        before=p.versions("s3-corp-logs")
        self.assertEqual(self.corp.test_s3(iid,"s3-corp-logs","app/probe.log","s3:PutObject")["decision"],"allow")
        self.assertEqual(self.corp.test_s3(iid,"s3-corp-logs","app/probe.log","s3:GetObject")["decision"],"implicit deny")
        self.assertEqual(self.corp.test_s3(iid,"s3-corp-backups","probe.log","s3:PutObject")["decision"],"implicit deny")
        self.assertEqual(before,p.versions("s3-corp-logs"))
        self.corp.transition(iid,"stop")
        with self.assertRaises(ComputeError): self.corp.test_s3(iid,"s3-corp-logs","x","s3:PutObject")

    def test_ec2_iam_scope(self):
        iam=IAM(self.path)
        iam.create_identity("operator","user")
        iid=self.launch()
        other=self.launch()
        arn=instance_arn("us-west-2",iid)
        iam.save_policy("start",statement("Allow","ec2:StartInstances",arn))
        iam.attach("operator","start")
        self.assertEqual(iam.decision("operator","ec2:StartInstances",arn),"allow")
        self.assertEqual(iam.decision("operator","ec2:StartInstances",instance_arn("us-west-2",other)),"implicit deny")
        self.assertEqual(iam.decision("operator","s3:PutObject","arn:aws:s3:::bucket/key"),"implicit deny")
        self.assertEqual(iam.decision("operator","iam:PassRole",role_arn("test-role")),"implicit deny")

    def test_upgrade_preserves_stage_b_data(self):
        path=self.path.with_name("upgrade.db")
        paths=setup_environments(path)
        setup_iam(path)
        iam=IAM(path)
        iam.create_identity("existing-user","user")
        storage=StorageProvider(path)
        bid=storage.create_bucket("existing-bucket","us-west-2")
        storage.put_object(bid,"existing.txt","keep this")
        setup_ec2(path)
        self.assertEqual(storage.versions(bid)[0]["content"],"keep this")
        self.assertTrue(iam.actor_exists("existing-user"))
        self.assertEqual(Compute(path).list_instances(),[])
