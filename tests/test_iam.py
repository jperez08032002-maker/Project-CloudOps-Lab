import json
import tempfile
import unittest
from pathlib import Path
from src.database import events
from src.environments import setup_environments
from src.iam import IAM, IAMError, ADMIN, bucket_arn, object_arn, policy_document, setup_iam, statement
from src.s3 import StorageProvider

class IAMTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = setup_environments(Path(self.temp.name)/"lab.db")
        setup_iam(self.paths["sandbox"])
        setup_iam(self.paths["corporate"],True)
        self.iam = IAM(self.paths["sandbox"])
        self.corp = IAM(self.paths["corporate"])
        self.arn = "arn:aws:s3:::training-bucket/logs.txt"

    def attach(self, name, effect, action, resource, identity="alice"):
        self.iam.save_policy(name, statement(effect,action,resource))
        self.iam.attach(identity,name)

    def test_default_deny_admin_and_unknown_actor(self):
        self.iam.create_identity("alice","user")
        self.assertEqual(self.iam.decision("alice","s3:PutObject",self.arn),"implicit deny")
        self.assertEqual(self.iam.decision(ADMIN,"s3:PutObject",self.arn),"allow")
        self.assertFalse(self.iam.actor_exists("unknown"))
        self.assertEqual(self.iam.decision("unknown","s3:PutObject",self.arn),"implicit deny")

    def test_resource_scope_and_case(self):
        self.iam.create_identity("alice","user")
        self.attach("write","Allow","S3:putobject","arn:aws:s3:::training-bucket/logs*")
        self.assertEqual(self.iam.decision("alice","s3:PutObject",self.arn),"allow")
        self.assertEqual(self.iam.decision("alice","s3:GetObject",self.arn),"implicit deny")
        self.assertEqual(self.iam.decision("alice","s3:PutObject",self.arn.replace("logs","Logs")),"implicit deny")
        self.assertEqual(self.iam.decision("alice","s3:PutObject",self.arn.replace("training","other")),"implicit deny")

    def test_explicit_deny_overrides_group_allow(self):
        self.iam.create_identity("alice","user")
        self.iam.create_identity("team","group")
        self.attach("allowall","Allow","s3:*","*","team")
        self.iam.membership("alice","team")
        self.assertEqual(self.iam.decision("alice","s3:PutObject",self.arn),"allow")
        self.attach("deny","Deny","s3:PutObject",self.arn)
        self.assertEqual(self.iam.decision("alice","s3:PutObject",self.arn),"explicit deny")
        self.iam.attach("alice","deny",remove=True)
        self.assertEqual(self.iam.decision("alice","s3:PutObject",self.arn),"allow")
        self.iam.membership("alice","team",remove=True)
        self.assertEqual(self.iam.decision("alice","s3:PutObject",self.arn),"implicit deny")

    def test_role_and_group_not_actor(self):
        self.iam.create_identity("role","role")
        self.iam.create_identity("team","group")
        self.attach("role-write","Allow","s3:PutObject",self.arn,"role")
        self.assertTrue(self.iam.actor_exists("role"))
        self.assertFalse(self.iam.actor_exists("team"))
        self.assertEqual(self.iam.decision("role","s3:PutObject",self.arn),"allow")
        with self.assertRaises(IAMError):
            self.iam.membership("role","team")

    def test_policy_update_and_validation(self):
        self.iam.create_identity("alice","user")
        self.attach("write","Allow","s3:PutObject",self.arn)
        self.iam.save_policy("write",json.dumps(statement("Deny","s3:PutObject",self.arn)),update=True)
        self.assertEqual(self.iam.decision("alice","s3:PutObject",self.arn),"explicit deny")
        for raw in ("not json", "{}", '{"Version":"2012-10-17","Version":"2012-10-17","Statement":[]}', statement("Allow","nope:Nope","*"),statement("Allow","s3:*","wrong")):
            with self.assertRaises(IAMError):
                policy_document(raw)
        bad = statement("Allow","s3:*","*")
        bad["Statement"][0]["Condition"] = {}
        with self.assertRaises(IAMError):
            policy_document(bad)

    def test_seed_and_isolation(self):
        self.assertFalse(self.iam.actor_exists("app-developer"))
        self.assertTrue(self.corp.actor_exists("app-developer"))
        logs = object_arn("northstar-application-logs","app/startup.log")
        self.assertEqual(self.corp.decision("app-developer","s3:GetObject",logs),"allow")
        self.assertEqual(self.corp.decision("app-developer","s3:PutObject",logs),"implicit deny")
        self.assertEqual(self.corp.decision("app-service-role","s3:PutObject",logs),"allow")
        self.assertEqual(self.corp.decision("app-service-role","s3:GetObject",logs),"implicit deny")
        self.corp.attach("developers","DeveloperLogRead",remove=True)
        setup_iam(self.paths["corporate"],True)
        self.assertEqual(self.corp.decision("app-developer","s3:GetObject",logs),"implicit deny")

    def test_stage_a_state_unchanged(self):
        store = StorageProvider(self.paths["sandbox"])
        bid = store.create_bucket("previous-bucket","us-west-2")
        store.put_object(bid,"key","original")
        setup_iam(self.paths["sandbox"])
        self.assertEqual(store.versions(bid)[0]["content"],"original")

    def test_audit(self):
        self.iam.audit("alice","s3:GetObject",self.arn,"implicit deny")
        self.assertIn("IMPLICIT DENY",events(self.paths["sandbox"])[0]["message"])
        self.assertEqual(events(self.paths["sandbox"])[0]["severity"],"warning")
        self.assertEqual(events(self.paths["corporate"]),[])

    def test_dependency_safe_deletion(self):
        self.iam.create_identity("alice","user")
        self.attach("write","Allow","s3:PutObject",self.arn)
        with self.assertRaises(IAMError):
            self.iam.delete_policy("write")
        with self.assertRaises(IAMError):
            self.iam.delete_identity("alice")
        self.iam.attach("alice","write",remove=True)
        self.iam.delete_policy("write")
        self.iam.delete_identity("alice")
        self.assertFalse(self.iam.actor_exists("alice"))
        self.assertEqual(self.iam.policies(),[])
