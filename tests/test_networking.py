import tempfile
import unittest
from pathlib import Path
from src.environments import setup_environments
from src.iam import setup_iam, IAM, policy_document, statement
from src.ec2 import setup_ec2, Compute, IMAGES
from src.networking import Network, NetworkError, setup_networking
from src.database import events
from src.s3 import StorageProvider

WEB = "i-00000000000000001"
APP = "i-00000000000000002"
WORKER = "i-00000000000000003"

class NetworkingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = setup_environments(Path(temp.name)/"lab.db")
        for env,path in self.paths.items():
            setup_iam(path,env=="corporate")
            setup_ec2(path,env=="corporate")
            setup_networking(path,env=="corporate")
        self.net = Network(self.paths["sandbox"])
        self.corp = Network(self.paths["corporate"])

    def op(self,operation,**kwargs):
        return self.net.mutate(operation,kwargs)

    def create_vpc(self,name="sandbox-vpc",cidr="10.10.0.0/16",region="us-west-2"):
        self.op("create_vpc",name=name,cidr=cidr,region=region)
        return next(v["id"] for v in self.net.inventory()["vpcs"] if v["name"]==name)

    def create_subnet(self,vpc,cidr="10.10.1.0/24",name="sandbox-subnet"):
        self.op("create_subnet",vpc=vpc,cidr=cidr,name=name)
        return next(s["id"] for s in self.net.inventory()["subnets"] if s["name"]==name)

    def create_group(self,vpc,name="sandbox-sg"):
        self.op("create_group",vpc=vpc,name=name)
        return next(g["id"] for g in self.net.inventory()["groups"] if g["name"]==name)

    def test_seed_and_isolation(self):
        self.assertEqual(self.net.inventory()["vpcs"],[])
        self.assertEqual(len(self.corp.inventory()["instances"]),3)
        self.assertEqual(self.corp.assignment(WEB)["private_ip"],"10.0.1.4")
        self.assertEqual(self.corp.assignment(APP)["public_ip"],None)
        self.assertEqual(self.net.assignment(WEB),None)
        self.assertEqual({s["kind"] for s in self.corp.inventory()["subnets"]},{"Public","Private"})
        with self.assertRaises(NetworkError):
            self.net.probe("internet",WEB,"tcp",443)

    def test_seed_preserves_existing_stages_and_changes(self):
        before = Compute(self.paths["corporate"]).get(APP)
        self.corp.mutate("add_ingress",dict(group="sg-northstar-web",protocol="tcp",first_port="443",last_port="443",cidr="0.0.0.0/0"))
        setup_networking(self.paths["corporate"],True)
        self.assertEqual(Compute(self.paths["corporate"]).get(APP),before)
        self.assertTrue(self.corp.probe("internet",WEB,"tcp",443)["allowed"])
        self.assertEqual(len(StorageProvider(self.paths["corporate"]).list_buckets()),3)
        self.assertEqual(IAM(self.paths["corporate"]).decision("app-service-role","s3:PutObject","arn:aws:s3:::northstar-application-logs/x"),"allow")

    def test_upgrade_keeps_existing_lifecycle_and_sandbox(self):
        # Build a genuine pre-networking Stage C database, then migrate.
        paths=setup_environments(Path(self.paths["sandbox"]).with_name("pre-stage-d.db"))
        for env,p in paths.items():
            setup_iam(p,env=="corporate")
            setup_ec2(p,env=="corporate")
        p=paths["corporate"]
        Compute(p).transition(WORKER,"start")
        Compute(p).transition(APP,"reboot")
        old=Compute(p).list_instances()
        sandbox_vm=Compute(paths["sandbox"]).launch("existing-sandbox","us-west-2","t3.micro",IMAGES[0])
        old_s3=StorageProvider(p).list_buckets()
        setup_networking(p,True)
        setup_networking(paths["sandbox"])
        self.assertEqual(Compute(p).list_instances(),old)
        self.assertEqual(Network(p).assignment(WORKER)["private_ip"],"10.0.2.5")
        self.assertIsNone(Network(paths["sandbox"]).assignment(sandbox_vm))
        self.assertEqual(StorageProvider(p).list_buckets(),old_s3)

    def test_cidr_and_overlaps(self):
        for bad in ("10.10.1.2/24","10.0.0.0/8","2001:db8::/32","8.8.0.0/16"):
            with self.assertRaises(NetworkError): self.create_vpc(cidr=bad)
        vid=self.create_vpc()
        self.create_subnet(vid)
        for bad in ("10.10.1.128/25","10.11.1.0/24","10.10.1.1/24","10.10.2.0/29"):
            with self.assertRaises(NetworkError): self.create_subnet(vid,bad,"bad")
        self.create_subnet(vid,"10.10.2.0/24","second")
        other=self.create_vpc("other")
        self.create_subnet(other,"10.10.1.0/24","overlap-separate-vpc")
        self.assertEqual(len(self.net.inventory()["subnets"]),3)

    def test_https_ticket_and_rules(self):
        self.assertTrue(self.corp.probe("internet",WEB,"tcp",80)["allowed"])
        result=self.corp.probe("internet",WEB,"tcp",443)
        self.assertFalse(result["allowed"])
        self.assertEqual([x["label"] for x in result["checks"] if not x["passed"]],["Inbound security group"])
        self.corp.mutate("add_ingress",dict(group="sg-northstar-web",protocol="tcp",first_port=443,last_port=443,cidr="198.51.100.10/32"))
        self.assertTrue(self.corp.probe("internet",WEB,"tcp",443)["allowed"])
        self.assertFalse(self.corp.probe("internet",WEB,"tcp",443,"198.51.100.11")["allowed"])
        self.assertFalse(self.corp.probe("internet",WEB,"udp",443)["allowed"])
        rule=next(r for r in self.corp.inventory()["rules"] if r["first_port"]==443)
        with self.assertRaises(NetworkError): self.corp.mutate("remove_egress",{"rule":rule["id"]})
        self.corp.mutate("remove_ingress",{"rule":rule["id"]})
        self.assertFalse(self.corp.probe("internet",WEB,"tcp",443)["allowed"])
        self.assertTrue(any("BLOCKED" in e["message"] for e in events(self.paths["corporate"])))

    def test_internal_outbound_and_state(self):
        self.assertTrue(self.corp.probe(WEB,APP,"tcp",8080)["allowed"])
        self.assertFalse(self.corp.probe(WEB,APP,"tcp",22)["allowed"])
        self.assertFalse(self.corp.probe(WEB,WORKER,"tcp",8080)["allowed"])
        Compute(self.paths["corporate"]).transition(WORKER,"start")
        self.assertTrue(self.corp.probe(WEB,WORKER,"tcp",8080)["allowed"])
        self.corp.mutate("remove_egress",{"rule":"sgr-web-out"})
        result=self.corp.probe(WEB,APP,"tcp",8080)
        self.assertFalse(result["allowed"])
        self.assertIn("Source outbound security group",[x["label"] for x in result["checks"] if not x["passed"]])
        self.corp.mutate("add_egress",dict(group="sg-northstar-web",protocol="tcp",first_port=8080,last_port=8080,cidr="10.0.2.0/24"))
        self.assertTrue(self.corp.probe(WEB,APP,"tcp",8080)["allowed"])

    def test_internet_route_and_public_ip(self):
        self.assertTrue(self.corp.probe(WEB,"internet","tcp",443)["allowed"])
        self.assertFalse(self.corp.probe(APP,"internet","tcp",443)["allowed"])
        self.corp.mutate("remove_route",{"table":"rtb-northstar-public"})
        result=self.corp.probe("internet",WEB,"tcp",80)
        self.assertFalse(result["allowed"])
        self.assertIn("Default internet route",[x["label"] for x in result["checks"] if not x["passed"]])
        self.corp.mutate("add_route",{"table":"rtb-northstar-public","gateway":"igw-northstar"})
        self.assertTrue(self.corp.probe("internet",WEB,"tcp",80)["allowed"])
        self.corp.mutate("assign_instance",dict(instance=WEB,subnet="subnet-northstar-public",group="sg-northstar-web"))
        self.assertFalse(self.corp.probe("internet",WEB,"tcp",80)["allowed"])
        self.assertEqual(self.corp.assignment(WEB)["private_ip"],"10.0.1.4")

    def test_create_and_dependency_guards(self):
        v=self.create_vpc()
        s=self.create_subnet(v)
        self.create_group(v)
        self.op("create_gateway",name="sandbox-igw",region="us-west-2")
        gw=self.net.inventory()["gateways"][0]["id"]
        self.op("attach_gateway",gateway=gw,vpc=v)
        self.op("create_table",name="sandbox-public-rt",vpc=v)
        t=next(x["id"] for x in self.net.inventory()["tables"] if not x["is_main"])
        self.op("add_route",table=t,gateway=gw)
        self.op("associate_table",subnet=s,table=t)
        self.assertEqual(self.net.inventory()["subnets"][0]["kind"],"Public")
        with self.assertRaises(NetworkError): self.op("detach_gateway",gateway=gw)
        with self.assertRaises(NetworkError): self.op("delete_table",id=t,confirm="yes")
        with self.assertRaises(NetworkError): self.op("delete_vpc",id=v,confirm="yes")
        self.op("remove_route",table=t)
        self.op("detach_gateway",gateway=gw)
        self.op("delete_gateway",id=gw,confirm="yes")
        self.assertEqual(self.net.inventory()["subnets"][0]["kind"],"Private")

    def test_cross_vpc_and_region_rejected(self):
        v=self.create_vpc()
        other=self.create_vpc("other","10.20.0.0/16")
        s=self.create_subnet(v)
        g=self.create_group(other)
        other_t=next(t["id"] for t in self.net.inventory()["tables"] if t["vpc_id"]==other)
        vm=Compute(self.paths["sandbox"]).launch("sandbox-vm","us-west-2","t3.micro",IMAGES[0])
        with self.assertRaises(NetworkError): self.op("assign_instance",instance=vm,subnet=s,group=g)
        with self.assertRaises(NetworkError): self.op("associate_table",subnet=s,table=other_t)
        self.op("create_gateway",name="wrong-region",region="us-east-1")
        with self.assertRaises(NetworkError): self.op("attach_gateway",gateway=self.net.inventory()["gateways"][0]["id"],vpc=v)

    def test_ip_allocation_termination_and_persistence(self):
        v=self.create_vpc()
        s=self.create_subnet(v,"10.10.1.0/28")
        g=self.create_group(v)
        compute=Compute(self.paths["sandbox"])
        a=compute.launch("first","us-west-2","t3.micro",IMAGES[0])
        b=compute.launch("second","us-west-2","t3.micro",IMAGES[0])
        for vm in (a,b): self.op("assign_instance",instance=vm,subnet=s,group=g,public_ip="on")
        self.assertEqual(self.net.assignment(a)["private_ip"],"10.10.1.4")
        self.assertEqual(self.net.assignment(b)["private_ip"],"10.10.1.5")
        self.assertNotEqual(self.net.assignment(a)["public_ip"],self.net.assignment(b)["public_ip"])
        setup_networking(self.paths["sandbox"])
        self.assertEqual(Network(self.paths["sandbox"]).assignment(b)["private_ip"],"10.10.1.5")
        compute.transition(a,"terminate")
        self.assertIsNone(self.net.assignment(a))
        with self.assertRaises(NetworkError): self.op("assign_instance",instance=a,subnet=s,group=g)
        with self.assertRaises(NetworkError): self.op("delete_subnet",id=s,confirm="yes")
        self.op("unassign_instance",instance=b)
        self.op("delete_subnet",id=s,confirm="yes")
        self.op("delete_group",id=g,confirm="yes")
        self.op("delete_vpc",id=v,confirm="yes")
        self.assertEqual(self.net.inventory()["vpcs"],[])

    def test_invalid_rule_and_probe(self):
        v=self.create_vpc()
        g=self.create_group(v)
        for lo,hi,cidr in [(0,443,"0.0.0.0/0"),(444,443,"0.0.0.0/0"),(22,22,"bad")]:
            with self.assertRaises(NetworkError): self.op("add_ingress",group=g,protocol="tcp",first_port=lo,last_port=hi,cidr=cidr)
        for source,dest,proto,port in [("internet","internet","tcp",443),("internet",WEB,"icmp",443),("internet",WEB,"tcp",65536)]:
            with self.assertRaises(NetworkError): self.corp.probe(source,dest,proto,port)

    def test_iam_new_actions_and_existing_permissions(self):
        iam=IAM(self.paths["corporate"])
        self.assertEqual(iam.decision("cloud-admin","ec2:CreateVpc","*"),"allow")
        self.assertEqual(iam.decision("app-developer","ec2:CreateVpc","*"),"implicit deny")
        self.assertTrue(policy_document(statement("Allow","ec2:DescribeVpcs","*")))
