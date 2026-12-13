import importlib.util
import tempfile
import unittest
from pathlib import Path

@unittest.skipUnless(importlib.util.find_spec("flask"), "Flask must be installed to run web integration tests")
class WebTests(unittest.TestCase):
    def setUp(self):
        from app import create_app
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name) / "test.db"
        self.app = create_app(self.db_path)
        self.app.testing = True
        self.client = self.app.test_client()

    def test_navigation(self):
        for path, title in [("/", b"Welcome, Engineer"), ("/resources", b"Cloud resources"),
                            ("/tickets", b"Ticket queue"), ("/monitoring", b"Event log"),
                            ("/progress", b"Training progress")]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(title, response.data)
                if path == "/":
                    self.assertIn('<span class="phase">COMPLETE</span><strong>V0.2 · Cloud resources</strong>'.encode("utf-8"), response.data)
                    self.assertIn('<span class="phase">COMPLETE</span><strong>V0.3 · Tickets</strong>'.encode("utf-8"), response.data)
                    self.assertIn('<span class="phase">COMPLETE</span><strong>V0.4 · Troubleshooting</strong>'.encode("utf-8"), response.data)
                    self.assertIn('<span class="phase">COMPLETE</span><strong>V0.9 · Interface refinement</strong>'.encode("utf-8"), response.data)
                    self.assertIn('<span class="phase">COMPLETE</span><strong>V1.0 · Stable training release</strong>'.encode("utf-8"), response.data)
                    self.assertIn('<span class="phase">PLANNED</span><strong>V2.0 · Console modernization</strong>'.encode("utf-8"), response.data)
                    self.assertNotIn(b"Your incident workflow arrives in V0.3.", response.data)

    def test_health(self):
        self.assertEqual(self.client.get("/health").json,
                         {"status": "ok", "mode": "simulation", "version": "1.0.0", "environment": "sandbox"})

    def test_v09_about_content_and_current_version(self):
        page = self.client.get("/about")
        self.assertEqual(page.status_code, 200)
        for value in ("About Project CloudOps", "Supported service modules", "Training workflow",
                      "S3", "IAM", "EC2", "VPC", "CloudWatch", "CloudTrail", "SQLite",
                      "John Perez", "AI-assisted", "V1.0.0", "Scope and limitations",
                      "not production authentication", "no AWS API calls or AWS charges"):
            self.assertIn(value.encode(), page.data)
        self.assertIn(b'href="/about?env=sandbox&amp;actor=lab-admin"', page.data)
        self.assertIn(b'aria-current="page" href="/about?', page.data)

    def test_v1_settings_save_context_and_persistence(self):
        import re
        from app import create_app
        from src.learner import settings_path
        page = self.client.get("/settings?env=corporate")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'Learner display name', page.data)
        self.assertIn(b'value="Engineer"', page.data)
        self.assertFalse(settings_path(self.db_path).exists())
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        response = self.client.post("/settings?env=corporate", data={
            "csrf_token": token, "actor": "lab-admin", "display_name": "Engineer Alex"
        })
        self.assertEqual(response.status_code, 303)
        self.assertIn("/settings?env=corporate&actor=lab-admin", response.location)
        page = self.client.get(response.location)
        self.assertIn(b"Learner display name saved", page.data)
        self.assertIn(b'value="Engineer Alex"', page.data)
        for env in ("sandbox", "corporate"):
            self.assertIn(b"Welcome, Engineer Alex.", self.client.get("/?env="+env).data)
            self.assertIn(b"Assigned to Engineer Alex", self.client.get("/tickets?env="+env).data)
        restarted = create_app(self.db_path).test_client()
        self.assertIn(b"Welcome, Engineer Alex.", restarted.get("/").data)

    def test_v1_settings_protection_validation_and_escaping(self):
        import re
        from src.learner import load_learner_name
        page = self.client.get("/settings?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        data = {"csrf_token": token, "actor": "lab-admin", "display_name": "Engineer Alex"}
        self.assertEqual(self.client.post("/settings?env=corporate", data={**data,"csrf_token":"wrong"}).status_code,400)
        self.assertEqual(self.client.post("/settings", data=data).status_code,400)
        self.assertEqual(self.client.post("/settings?env=corporate&actor=backup-operator",data=data).status_code,400)
        self.assertEqual(self.client.post("/settings?env=corporate&actor=backup-operator",
                                          data={**data,"actor":"backup-operator"}).status_code,403)
        self.assertNotIn(b"Save learner name",self.client.get("/settings?env=corporate&actor=backup-operator").data)
        for name in ("", "x"*61, "John\nDoe"):
            self.assertEqual(self.client.post("/settings?env=corporate", data={**data,"display_name":name}).status_code,400)
        self.assertEqual(load_learner_name(self.db_path),"Engineer")
        response = self.client.post("/settings?env=corporate",data={**data,
                                    "display_name":"<script>alert(1)</script>"},follow_redirects=True)
        self.assertEqual(response.status_code,200)
        self.assertIn(b"&lt;script&gt;alert(1)&lt;/script&gt;", response.data)
        self.assertNotIn(b"<script>alert(1)</script>", response.data)
        self.assertIn(b"Welcome, &lt;script&gt;alert(1)&lt;/script&gt;.",self.client.get("/").data)

    def test_v1_new_ticket_uses_setting_ignores_submitted_assignee(self):
        import re
        from src.learner import save_learner_name
        from src.ticketing import TicketStore
        save_learner_name(self.db_path,"Engineer Alex")
        token = re.search(rb'name="csrf_token" value="([^"]+)"',
                          self.client.get("/tickets?env=corporate").data).group(1).decode()
        data={"csrf_token":token,"actor":"lab-admin","title":"Inspect settings","description":"Fictional",
              "priority":"medium","service":"S3","difficulty":"Beginner","expected_outcome":"Record configuration",
              "assignee":"Untrusted form field"}
        response=self.client.post("/tickets/create?env=corporate",data=data,follow_redirects=True)
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Engineer Alex",response.data)
        store=TicketStore(self.db_path.with_name("test-corporate.db"))
        self.assertEqual(store.list()[0]["assignee"],"Engineer Alex")

    def test_v1_settings_save_failure_is_safe(self):
        import re
        from unittest.mock import patch
        from src.learner import save_learner_name, load_learner_name
        save_learner_name(self.db_path,"Original learner")
        token=re.search(rb'name="csrf_token" value="([^"]+)"',
                        self.client.get("/settings?env=sandbox").data).group(1).decode()
        with patch("src.learner.os.replace",side_effect=OSError("Private local path")):
            result=self.client.post("/settings?env=sandbox",data={
                "actor":"lab-admin","csrf_token":token,"display_name":"New learner"})
        self.assertEqual(result.status_code,500)
        self.assertIn(b"Learner settings could not be saved",result.data)
        self.assertNotIn(b"Private local path",result.data)
        self.assertEqual(load_learner_name(self.db_path),"Original learner")

    def test_v09_about_context_and_read_only_route(self):
        url = "/about?env=corporate&actor=backup-operator"
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        for path in ("about", "resources", "tickets"):
            self.assertIn(f'href="/{path}?env=corporate&amp;actor=backup-operator"'.encode(), page.data)
        self.assertIn(b'Active: <strong>backup-operator</strong>', page.data)
        self.assertEqual(self.client.post(url).status_code, 405)
        self.assertEqual(self.client.get("/about?env=wrong").status_code, 400)
        self.assertEqual(self.client.get("/about?env=sandbox&actor=backup-operator").status_code, 400)

    def test_v09_about_does_not_expose_ticket_data_or_update_databases(self):
        from unittest.mock import patch
        from src.database import connect
        from src.ticketing import TicketStore
        corporate = self.db_path.with_name("test-corporate.db")
        store = TicketStore(corporate)
        tid = store.create(title="Unique private training title", description="Unique private symptoms",
                           priority="medium", service="S3", difficulty="Beginner",
                           expected_outcome="Unique private expected outcome")
        store.update(tid, "start")
        store.update(tid, "save_notes", notes="Unique private notes")
        store.update(tid, "complete", resolution="Unique private resolution")
        def snapshot(path):
            with connect(path) as conn:
                return tuple(conn.iterdump())
        before = [snapshot(path) for path in (self.db_path, corporate)]
        with patch("app.sync_tickets") as sync:
            for env in ("sandbox", "corporate"):
                page = self.client.get("/about?env=" + env)
                self.assertEqual(page.status_code, 200)
                self.assertNotIn(b"Unique private", page.data)
                self.assertNotIn(tid.encode(), page.data)
                self.assertNotIn(b"northstar-backups", page.data)
            sync.assert_not_called()
        self.assertEqual(before, [snapshot(path) for path in (self.db_path, corporate)])

    def test_stage_a_ticket_assignment_and_isolation(self):
        import re
        url="/tickets?env=corporate&actor=lab-admin"
        page=self.client.get(url)
        self.assertIn(b"Assign a training ticket", page.data)
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        data={"csrf_token":token,"actor":"lab-admin","title":"Review <script>","description":"Inspect sample",
              "priority":"medium","service":"S3","difficulty":"Beginner","expected_outcome":"Document setting"}
        response=self.client.post("/tickets/create?env=corporate&actor=lab-admin",data=data,follow_redirects=True)
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Ticket assigned successfully",response.data)
        self.assertIn(b"Review &lt;script&gt;",response.data)
        self.assertIn(b"Medium",response.data)
        self.assertIn(b"Assigned",response.data)
        self.assertIn(b"Document setting",response.data)
        self.assertNotIn(b"Review &lt;script&gt;",self.client.get("/tickets?env=sandbox").data)
        self.assertIn(b"Review &lt;script&gt;",self.client.get("/?env=corporate").data)

    def test_stage_a_ticket_create_protection(self):
        import re
        url="/tickets?env=corporate&actor=lab-admin"
        page=self.client.get(url)
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        data={"csrf_token":token,"actor":"lab-admin","title":"Protected test","description":"Inspect",
              "priority":"medium","service":"IAM","difficulty":"Beginner","expected_outcome":"Document"}
        endpoint="/tickets/create?env=corporate&actor=lab-admin"
        self.assertEqual(self.client.post(endpoint,data={**data,"csrf_token":"wrong"}).status_code,400)
        self.assertEqual(self.client.post("/tickets/create?env=corporate&actor=app-developer",data=data).status_code,400)
        self.assertEqual(self.client.post("/tickets/create?env=corporate&actor=app-developer",
                                          data={**data,"actor":"app-developer"}).status_code,403)
        self.assertNotIn(b"Assign a training ticket",self.client.get("/tickets?env=corporate&actor=app-developer").data)
        self.assertEqual(self.client.post(endpoint,data={**data,"service":"invalid"}).status_code,400)
        self.assertNotIn(b"Protected test",self.client.get(url).data)

    def test_stage_b_ticket_workflow(self):
        import re
        page = self.client.get("/tickets?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        data = {"csrf_token":token,"actor":"lab-admin","title":"Lifecycle test","description":"Inspect log",
                "priority":"medium","service":"S3","difficulty":"Beginner","expected_outcome":"Document"}
        page = self.client.post("/tickets/create?env=corporate",data=data,follow_redirects=True)
        tid = re.search(rb"CLD-[0-9A-F]{12}", page.data).group().decode()
        # Engineer work is independent of the selected simulated IAM identity.
        endpoint = f"/tickets/{tid}/update?env=corporate&actor=app-developer"
        def post(action, **values):
            return self.client.post(endpoint,data={"csrf_token":token,"actor":"app-developer",
                                                    "action":action,**values},follow_redirects=True)
        self.assertEqual(post("complete",resolution="Too soon").status_code,400)
        start = post("start")
        self.assertEqual(start.status_code,200)
        self.assertIn(b"In progress",start.data)
        self.assertIn(b"Investigation notes",start.data)
        self.assertIn(b"Started:",start.data)
        self.assertEqual(post("save_notes",notes="Checked <script>").status_code,200)
        self.assertEqual(post("complete",resolution=" ").status_code,400)
        completed = post("complete",resolution="Documented setting")
        self.assertEqual(completed.status_code,200)
        self.assertIn(b"Completed training record",completed.data)
        self.assertIn(b"Checked &lt;script&gt;",completed.data)
        self.assertIn(b"Documented setting",completed.data)
        self.assertIn(b"Completed:",completed.data)
        self.assertNotIn(b"Save investigation notes",completed.data)
        self.assertEqual(post("start").status_code,400)
        self.assertEqual(post("save_notes",notes="Changed").status_code,400)
        self.assertIn(b"Completed",self.client.get("/?env=corporate").data)

    def test_stage_b_ticket_update_protection(self):
        import re
        page = self.client.get("/tickets?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        data = {"csrf_token":token,"actor":"lab-admin","title":"Protected lifecycle","description":"Inspect",
                "priority":"low","service":"IAM","difficulty":"Beginner","expected_outcome":"Document"}
        page = self.client.post("/tickets/create?env=corporate",data=data,follow_redirects=True)
        tid = re.search(rb"CLD-[0-9A-F]{12}", page.data).group().decode()
        endpoint = f"/tickets/{tid}/update"
        values = {"csrf_token":token,"actor":"lab-admin","action":"start"}
        self.assertEqual(self.client.post(endpoint+"?env=corporate",data={**values,"csrf_token":"wrong"}).status_code,400)
        self.assertEqual(self.client.post(endpoint+"?env=corporate&actor=app-developer",data=values).status_code,400)
        self.assertEqual(self.client.post(endpoint+"?env=sandbox",data=values).status_code,404)
        self.assertEqual(self.client.post(endpoint,data=values).status_code,400)
        self.assertIn(b"Start investigation",self.client.get(f"/tickets/{tid}?env=corporate").data)

    def test_stage_c_catalog_search_and_filters(self):
        import re
        page = self.client.get("/tickets?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        base = {"csrf_token":token,"actor":"lab-admin","description":"Inspect",
                "priority":"medium","service":"S3","difficulty":"Beginner","expected_outcome":"Document"}
        first = self.client.post("/tickets/create?env=corporate",data={**base,"title":"Inspect log bucket"},follow_redirects=True)
        tid = re.search(rb"CLD-[0-9A-F]{12}", first.data).group().decode()
        second = self.client.post("/tickets/create?env=corporate",data={**base,"title":"Inspect IAM group",
                                     "service":"IAM","priority":"low","difficulty":"Intermediate"},follow_redirects=True)
        self.assertEqual(second.status_code,200)
        url = "/tickets?env=corporate"
        page = self.client.get(url)
        self.assertIn(b"2 of 2 tickets",page.data)
        self.assertNotIn(b">View ticket</a>",page.data)
        self.assertIn(b"View timestamps",page.data)
        self.assertIn(f"/tickets/{tid}?env=corporate".encode(), page.data)
        self.assertNotIn(b"Start investigation",page.data)
        found = self.client.get(url+"&search="+tid.lower())
        self.assertIn(b"1 of 2 tickets",found.data)
        self.assertIn(b"Inspect log bucket",found.data)
        self.assertNotIn(b"Inspect IAM group",found.data)
        filtered = self.client.get(url+"&service=IAM&priority=low&difficulty=Intermediate&status=open")
        self.assertIn(b"1 of 2 tickets",filtered.data)
        self.assertIn(b"Inspect IAM group",filtered.data)
        self.assertNotIn(b"Inspect log bucket",filtered.data)
        self.assertIn(b"No matching tickets",self.client.get(url+"&status=resolved").data)
        self.assertEqual(self.client.get(url+"&status=bad").status_code,400)
        self.assertIn(b"2 of 2 tickets",self.client.get(url).data)

    def test_stage_c_detail_route_environment_and_actor(self):
        import re
        page = self.client.get("/tickets?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        fields = {"csrf_token":token,"actor":"lab-admin","title":"Detail record","description":"Inspect sample",
                  "priority":"medium","service":"S3","difficulty":"Beginner","expected_outcome":"Record setting"}
        response = self.client.post("/tickets/create?env=corporate",data=fields)
        self.assertEqual(response.status_code,303)
        detail = response.headers["Location"]
        self.assertIn("/tickets/CLD-",detail)
        tid = detail.split("/tickets/")[1].split("?")[0]
        page = self.client.get(detail)
        self.assertIn(b"Ticket details",page.data)
        self.assertIn(b"Inspect sample",page.data)
        self.assertIn(b"Record setting",page.data)
        self.assertIn(b"All tickets",page.data)
        self.assertEqual(self.client.get(f"/tickets/{tid}?env=sandbox").status_code,404)
        self.assertEqual(self.client.get("/tickets/missing?env=corporate").status_code,404)
        non_admin = self.client.get(f"/tickets/{tid}?env=corporate&actor=app-developer")
        self.assertIn(b"Start investigation",non_admin.data)
        self.assertIn(b"actor=app-developer",non_admin.data)
        self.assertIn(f"/tickets/{tid}".encode(),self.client.get("/?env=corporate").data)

    def test_unknown_route_and_read_only(self):
        self.assertEqual(self.client.get("/unknown").status_code, 404)
        self.assertEqual(self.client.post("/tickets").status_code, 405)

    def test_stylesheet(self):
        with self.client.get("/static/style.css") as response:
            self.assertEqual(response.status_code, 200)

    def test_environment_navigation_and_isolation(self):
        self.assertIn(b"northstar-backups", self.client.get("/resources?env=corporate&view=inventory").data)
        self.assertNotIn(b"northstar-backups", self.client.get("/resources?env=sandbox&view=inventory").data)
        self.assertIn(b"env=corporate", self.client.get("/?env=corporate").data)
        self.assertEqual(self.client.get("/s3/s3-corp-backups?env=sandbox").status_code, 404)
        self.assertEqual(self.client.get("/resources?env=wrong").status_code, 400)

    def test_bucket_web_workflow(self):
        import re
        page = self.client.get("/s3?env=sandbox")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        form = {"csrf_token": token, "name": "web-test-bucket", "region": "us-west-2"}
        self.assertEqual(self.client.post("/s3?env=sandbox", data={"name": "missing-token"}).status_code, 400)
        self.assertEqual(self.client.post("/s3", data=form).status_code, 400)
        response = self.client.post("/s3?env=sandbox", data=form)
        self.assertEqual(response.status_code, 303)
        path = response.headers["Location"]
        self.assertIn("env=sandbox", path)
        response = self.client.post(path, data={"csrf_token": token, "action": "put", "key": "test.txt", "content": "<script>bad</script>"}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"&lt;script&gt;bad&lt;/script&gt;", response.data)
        review = self.client.post(path, data={"csrf_token": token, "action": "delete_bucket"})
        self.assertEqual(review.status_code, 200)
        confirmation = re.search(rb'name="delete_confirmation" value="([^"]+)"', review.data).group(1).decode()
        self.assertEqual(self.client.post(path, data={"csrf_token": token, "action": "delete_bucket",
                                                     "delete_confirmation": confirmation}).status_code, 400)
        self.assertIn(b"Object written", self.client.get("/monitoring?env=sandbox").data)
        self.assertNotIn(b"Object written", self.client.get("/monitoring?env=corporate").data)

    def test_iam_switcher_and_access_denied(self):
        import re
        page = self.client.get("/iam?env=corporate")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"app-developer",page.data)
        token = re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        path = "/s3/s3-corp-logs?env=corporate&actor=app-developer"
        page = self.client.get(path)
        self.assertEqual(page.status_code,200)
        self.assertIn(b"INFO: application started",page.data)
        self.assertIn(b"Access Denied: s3:ListBucketVersions",page.data)
        self.assertIn(b"actor=app-developer",page.data)
        post = {"csrf_token":token,"actor":"app-developer","action":"put","key":"app/new.log","content":"new"}
        self.assertEqual(self.client.post(path,data=post).status_code,403)
        self.assertNotIn(b"app/new.log",self.client.get(path).data)
        self.assertIn(b"IMPLICIT DENY",self.client.get("/monitoring?env=corporate").data)
        self.assertEqual(self.client.post("/s3/s3-corp-logs?env=corporate",data=post).status_code,400)
        self.assertEqual(self.client.get("/iam?env=corporate&actor=app-developer").status_code,403)
        self.assertEqual(self.client.get("/?env=sandbox&actor=app-developer").status_code,400)

    def test_iam_visual_policy_fixes_access_and_explicit_deny(self):
        import re
        url = "/iam?env=corporate"
        token = re.search(rb'name="csrf_token" value="([^"]+)"',self.client.get(url).data).group(1).decode()
        def post(**values):
            return self.client.post(url,data={"csrf_token":token,**values})
        resource = "arn:aws:s3:::northstar-application-logs/*"
        self.assertEqual(post(action="visual_policy",name="LogWrite",effect="Allow",actions="s3:PutObject",resource=resource).status_code,303)
        self.assertEqual(post(action="attach",identity="developers",policy="LogWrite").status_code,303)
        path = "/s3/s3-corp-logs?env=corporate&actor=app-developer"
        payload={"csrf_token":token,"actor":"app-developer","action":"put","key":"app/new.log","content":"new"}
        self.assertEqual(self.client.post(path,data=payload).status_code,303)
        self.assertIn(b"app/new.log",self.client.get(path).data)
        self.assertEqual(post(action="visual_policy",name="NoWrites",effect="Deny",actions="s3:PutObject",resource=resource).status_code,303)
        self.assertEqual(post(action="attach",identity="app-developer",policy="NoWrites").status_code,303)
        self.assertIn(b"explicit deny",self.client.post(path,data=payload).data)
        self.assertEqual(post(action="detach",identity="app-developer",policy="NoWrites").status_code,303)
        self.assertEqual(self.client.post(path,data=payload).status_code,303)

    def test_role_does_not_leak_object_content_or_versions(self):
        path="/s3/s3-corp-logs?env=corporate&actor=app-service-role"
        page=self.client.get(path)
        self.assertIn(b"app/startup.log",page.data)
        self.assertNotIn(b"INFO: application started",page.data)
        self.assertIn(b"Access Denied: s3:GetObject",page.data)
        self.assertNotIn(b"seed-log-1",page.data)
        self.assertEqual(self.client.get("/monitoring?env=corporate&actor=app-service-role").status_code,403)

    def test_iam_json_creation_and_membership(self):
        import re, json
        url="/iam?env=sandbox"
        token=re.search(rb'name="csrf_token" value="([^"]+)"',self.client.get(url).data).group(1).decode()
        def post(**values):
            return self.client.post(url,data={"csrf_token":token,**values})
        self.assertEqual(post(action="create_identity",kind="user",name="john-test").status_code,303)
        self.assertEqual(post(action="create_identity",kind="group",name="team").status_code,303)
        doc={"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"s3:ListAllMyBuckets","Resource":"*"}]}
        self.assertEqual(post(action="create_policy",name="list",document=json.dumps(doc)).status_code,303)
        self.assertEqual(post(action="attach",identity="team",policy="list").status_code,303)
        self.assertEqual(post(action="join",user="john-test",group="team").status_code,303)
        path="/s3?env=sandbox&actor=john-test"
        self.assertNotIn(b"Access Denied: s3:ListAllMyBuckets",self.client.get(path).data)
        self.assertEqual(post(action="leave",user="john-test",group="team").status_code,303)
        self.assertIn(b"Access Denied: s3:ListAllMyBuckets",self.client.get(path).data)
        self.assertEqual(post(action="create_policy",name="invalid",document="bad").status_code,400)

    def test_denied_destructive_and_config_actions(self):
        import re
        token=re.search(rb'name="csrf_token" value="([^"]+)"',self.client.get("/iam?env=corporate").data).group(1).decode()
        path="/s3/s3-corp-logs?env=corporate&actor=app-developer"
        for data in ({"action":"delete_object","key":"app/startup.log"},
                     {"action":"delete_version","version_id":"seed-log-1"},
                     {"action":"delete_bucket"},
                     {"action":"configure","versioning":"Suspended","encryption":"SSE-S3","block_public_access":"on"}):
            self.assertEqual(self.client.post(path,data={"csrf_token":token,"actor":"app-developer",**data}).status_code,403)
        admin=self.client.get("/s3/s3-corp-logs?env=corporate")
        self.assertIn(b"seed-log-1",admin.data)
        self.assertIn(b"INFO: application started",admin.data)
        self.assertIn(b'Enabled',admin.data)

    def test_ec2_launch_lifecycle_and_csrf(self):
        import re
        url="/ec2?env=sandbox"
        page=self.client.get(url)
        self.assertIn(b"Launch an instance",page.data)
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        payload={"csrf_token":token,"name":"sandbox-test-01","region":"us-west-2","instance_type":"t3.small","image":"Windows Server 2022"}
        self.assertEqual(self.client.post(url,data={**payload,"csrf_token":"bad"}).status_code,400)
        response=self.client.post(url,data=payload)
        self.assertEqual(response.status_code,303)
        detail=response.headers["Location"]
        self.assertIn(b"Windows Server 2022",self.client.get(detail).data)
        def action(op,**extra):
            return self.client.post(detail,data={"csrf_token":token,"action":op,**extra})
        self.assertEqual(action("stop").status_code,303)
        self.assertIn(b"Start instance",self.client.get(detail).data)
        self.assertEqual(action("start").status_code,303)
        self.assertEqual(action("reboot").status_code,303)
        self.assertEqual(action("terminate").status_code,400)
        self.assertEqual(action("terminate",confirm="yes").status_code,303)
        self.assertEqual(action("start").status_code,400)
        self.assertIn(b"cannot be restarted",self.client.get(detail).data)
        # The launch form has a sandbox-test-01 placeholder in both environments.
        # Check the actual linked inventory entry and cross-environment instance URL.
        inventory_entry = b">sandbox-test-01</a>"
        self.assertIn(inventory_entry,self.client.get(url).data)
        corporate_page = self.client.get("/ec2?env=corporate")
        self.assertEqual(corporate_page.status_code,200)
        self.assertNotIn(inventory_entry,corporate_page.data)
        self.assertEqual(self.client.get(detail.replace("env=sandbox","env=corporate")).status_code,404)

    def test_ec2_permission_enforcement(self):
        import re,json
        path="/ec2/i-00000000000000003?env=corporate"
        self.assertEqual(self.client.get(path+"&actor=app-developer").status_code,403)
        admin=self.client.get("/iam?env=corporate")
        token=re.search(rb'name="csrf_token" value="([^"]+)"',admin.data).group(1).decode()
        doc={"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"ec2:DescribeInstances","Resource":"*"}]}
        def post(**kwargs): return self.client.post("/iam?env=corporate",data={"csrf_token":token,**kwargs})
        self.assertEqual(post(action="create_policy",name="EC2View",document=json.dumps(doc)).status_code,303)
        self.assertEqual(post(action="attach",identity="app-developer",policy="EC2View").status_code,303)
        actor_path=path+"&actor=app-developer"
        self.assertIn(b"Start instance",self.client.get(actor_path).data)
        body={"csrf_token":token,"actor":"app-developer","action":"start"}
        self.assertEqual(self.client.post(actor_path,data=body).status_code,403)
        self.assertIn(b"Start instance",self.client.get(path).data)
        self.assertEqual(self.client.post(actor_path,data={**body,"actor":"lab-admin"}).status_code,400)
        self.assertEqual(self.client.post(path,data={"csrf_token":token,"action":"start"}).status_code,303)

    def test_ec2_role_probe_and_association(self):
        import re
        path="/ec2/i-00000000000000002?env=corporate"
        page=self.client.get(path)
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        def probe(bucket,action):
            return self.client.post(path,data={"csrf_token":token,"action":"probe","bucket":bucket,"key":"probe.log","s3_action":action})
        self.assertIn(b"ALLOW",probe("s3-corp-logs","s3:PutObject").data)
        self.assertIn(b"IMPLICIT DENY",probe("s3-corp-backups","s3:PutObject").data)
        self.assertNotIn(b"probe.log",self.client.get("/s3/s3-corp-logs?env=corporate").data)
        self.assertEqual(self.client.post(path,data={"csrf_token":token,"action":"role","role":"app-developer"}).status_code,400)
        self.assertEqual(self.client.post(path,data={"csrf_token":token,"action":"role","role":""}).status_code,303)
        self.assertEqual(probe("s3-corp-logs","s3:PutObject").status_code,400)
        self.assertEqual(self.client.post(path,data={"csrf_token":token,"action":"role","role":"app-service-role"}).status_code,303)

    def test_success_banner_once_and_no_success_on_failure(self):
        import re
        url = "/ec2?env=sandbox"
        token = re.search(rb'name="csrf_token" value="([^"]+)"', self.client.get(url).data).group(1).decode()
        payload = {"csrf_token": token, "name": "notice-test", "region": "us-west-2",
                   "instance_type": "t3.micro", "image": "Amazon Linux 2023"}
        response = self.client.post(url, data=payload)
        self.assertEqual(response.status_code, 303)
        detail = response.headers["Location"]
        page = self.client.get(detail)
        self.assertIn(b"Instance launched successfully.", page.data)
        self.assertIn(b"Danger zone", page.data)
        self.assertIn(b"instance-action-row", page.data)
        self.assertNotIn(b"Instance launched successfully.", self.client.get(detail).data)
        error = self.client.post(detail, data={"csrf_token": token, "action": "terminate"})
        self.assertEqual(error.status_code, 400)
        self.assertNotIn(b'class="lab-success"', error.data)
        denied = self.client.get("/ec2?env=corporate&actor=app-developer")
        self.assertEqual(denied.status_code, 403)
        self.assertNotIn(b'class="lab-success"', denied.data)

    def test_storage_and_iam_success_banners(self):
        import re
        url = "/s3?env=sandbox"
        token = re.search(rb'name="csrf_token" value="([^"]+)"', self.client.get(url).data).group(1).decode()
        response = self.client.post(url, data={"csrf_token": token, "name": "notice-bucket", "region": "us-west-2"})
        self.assertEqual(response.status_code, 303)
        path = response.headers["Location"]
        self.assertIn(b"Bucket created successfully.", self.client.get(path).data)
        response = self.client.post(path, data={"csrf_token": token, "action": "put", "key": "notice.txt", "content": "test"}, follow_redirects=True)
        self.assertIn(b"Object written successfully.", response.data)
        response = self.client.post("/iam?env=sandbox", data={"csrf_token": token, "action": "create_identity", "name": "notice-user", "kind": "user"}, follow_redirects=True)
        self.assertIn(b"IAM identity created successfully.", response.data)
        self.assertNotIn(b"IAM identity created successfully.", self.client.get("/iam?env=sandbox").data)

    def test_network_inventory_and_seeded_https_incident(self):
        import re
        page=self.client.get("/resources?env=corporate")
        self.assertIn(b"Open VPC",page.data)
        path="/vpc?env=corporate"
        page=self.client.get(path)
        self.assertEqual(page.status_code,200)
        self.assertIn(b"northstar-web-sg",page.data)
        self.assertIn(b"northstar-public-route-table",page.data)
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        probe={"csrf_token":token,"action":"probe","source":"internet","destination":"i-00000000000000001","protocol":"tcp","port":"443","internet_ip":"198.51.100.10"}
        self.assertIn(b"BLOCKED",self.client.post(path,data=probe).data)
        change={"csrf_token":token,"action":"add_ingress","group":"sg-northstar-web","protocol":"tcp","first_port":"443","last_port":"443","cidr":"0.0.0.0/0"}
        response=self.client.post(path,data=change,follow_redirects=True)
        self.assertIn(b"inbound rule added",response.data)
        self.assertIn(b"ALLOWED",self.client.post(path,data=probe).data)
        self.assertNotIn(b"northstar-vpc",self.client.get("/vpc?env=sandbox").data)
        self.assertIn(b"10.0.1.4",self.client.get("/ec2/i-00000000000000001?env=corporate").data)

    def test_network_authorization_and_csrf(self):
        import re,json
        from src.network_actions import READ_ACTIONS
        path="/vpc?env=corporate"
        iam="/iam?env=corporate"
        token=re.search(rb'name="csrf_token" value="([^"]+)"',self.client.get(iam).data).group(1).decode()
        self.assertEqual(self.client.get(path+"&actor=app-developer").status_code,403)
        change={"action":"create_vpc","name":"restricted-vpc","region":"us-west-2","cidr":"10.30.0.0/16"}
        self.assertEqual(self.client.post(path,data=change).status_code,400)
        policy={"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":list(READ_ACTIONS),"Resource":"*"}]}
        self.assertEqual(self.client.post(iam,data={"csrf_token":token,"action":"create_policy","name":"NetworkRead","document":json.dumps(policy)}).status_code,303)
        self.assertEqual(self.client.post(iam,data={"csrf_token":token,"action":"attach","identity":"app-developer","policy":"NetworkRead"}).status_code,303)
        self.assertEqual(self.client.get(path+"&actor=app-developer").status_code,200)
        self.assertEqual(self.client.post(path+"&actor=app-developer",data={"csrf_token":token,"actor":"app-developer",**change}).status_code,403)
        self.assertNotIn(b"restricted-vpc",self.client.get(path).data)
        self.assertEqual(self.client.post(path,data={"csrf_token":token,"actor":"app-developer",**change}).status_code,400)

    def test_monitoring_cloudwatch_alarm_and_sample(self):
        import re
        path="/monitoring?env=corporate&view=cloudwatch"
        page=self.client.get(path)
        self.assertEqual(page.status_code,200)
        self.assertIn(b"northstar-web-cpu-high",page.data)
        self.assertIn(b"92%",page.data)
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        payload={"csrf_token":token,"action":"sample","instance_id":"i-00000000000000001","cpu":"40"}
        self.assertEqual(self.client.post(path,data={**payload,"csrf_token":"bad"}).status_code,400)
        response=self.client.post(path,data=payload,follow_redirects=True)
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Simulated CPU sample recorded.",response.data)
        self.assertIn(b"40%",response.data)
        self.assertIn(b">OK</span>",response.data)
        self.assertEqual(self.client.post(path,data={**payload,"cpu":"101"}).status_code,400)
        self.assertEqual(self.client.post(path,data={**payload,"actor":"app-developer"}).status_code,400)
        self.assertEqual(self.client.post(path,data={"csrf_token":token,"action":"alarm","name":"test-alarm","instance_id":payload["instance_id"],"threshold":"40"}).status_code,303)
        self.assertIn(b"test-alarm",self.client.get(path).data)
        self.assertEqual(self.client.post(path,data={"csrf_token":token,"action":"delete_alarm","name":"test-alarm"}).status_code,303)
        self.assertNotIn(b"test-alarm",self.client.get(path).data)
        self.assertNotIn(b"northstar-web-cpu-high",self.client.get("/monitoring?env=sandbox&view=cloudwatch").data)

    def test_monitoring_permissions_and_audit_filters(self):
        import re
        import json
        path="/monitoring?env=corporate&view=cloudwatch"
        self.assertEqual(self.client.get(path+"&actor=app-developer").status_code,403)
        iam="/iam?env=corporate"
        token=re.search(rb'name="csrf_token" value="([^"]+)"',self.client.get(iam).data).group(1).decode()
        policy={"Version":"2012-10-17","Statement":{"Effect":"Allow","Action":["cloudwatch:GetMetricData","cloudwatch:DescribeAlarms","logs:FilterLogEvents"],"Resource":"*"}}
        self.assertEqual(self.client.post(iam,data={"csrf_token":token,"action":"create_policy","name":"MonitorRead","document":json.dumps(policy)}).status_code,303)
        self.assertEqual(self.client.post(iam,data={"csrf_token":token,"action":"attach","identity":"app-developer","policy":"MonitorRead"}).status_code,303)
        read=self.client.get(path+"&actor=app-developer")
        self.assertEqual(read.status_code,200)
        self.assertNotIn(b"Record CPU sample",read.data)
        self.assertNotIn(b"Create CPU alarm",read.data)
        self.assertEqual(self.client.post(path+"&actor=app-developer",data={"csrf_token":token,"actor":"app-developer","action":"alarm","name":"denied","instance_id":"i-00000000000000001","threshold":"80"}).status_code,403)
        trail="/monitoring?env=corporate&view=cloudtrail"
        self.assertEqual(self.client.get(trail+"&actor=app-developer").status_code,403)
        response=self.client.get(trail+"&service=cloudwatch&identity=app-developer&result=implicit+deny")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"cloudwatch:PutMetricAlarm",response.data)
        self.assertIn(b"IMPLICIT DENY",response.data)
        self.assertEqual(self.client.get(trail+"&result=bad").status_code,400)

    def test_arn_picker_scoped_and_manual_policy_unchanged(self):
        import re
        import json
        corporate="/iam?env=corporate"
        sandbox="/iam?env=sandbox"
        page=self.client.get(corporate)
        self.assertEqual(page.status_code,200)
        self.assertIn(b"Resource ARN helper",page.data)
        self.assertIn(b'value="arn:aws:s3:::northstar-application-logs" data-kind="bucket" data-service="S3"',page.data)
        self.assertIn(b'value="arn:aws:ec2:us-west-2:123456789012:instance/i-00000000000000001"',page.data)
        self.assertIn(b'value="arn:aws:iam::123456789012:role/app-service-role"',page.data)
        self.assertNotIn(b"northstar-application-logs",self.client.get(sandbox).data)
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        def post(**data):
            return self.client.post(corporate,data={"csrf_token":token,**data})
        self.assertEqual(post(action="visual_policy",name="PickerManual",effect="Allow",actions="s3:GetObject",
                              resource="arn:aws:s3:::future-bucket/*").status_code,303)
        policy={"Version":"2012-10-17","Statement":{"Effect":"Allow","Action":["iam:ListUsers","iam:ListGroups","iam:ListRoles","iam:ListPolicies"],"Resource":"*"}}
        self.assertEqual(post(action="create_policy",name="PickerLimited",document=json.dumps(policy)).status_code,303)
        self.assertEqual(post(action="attach",identity="security-analyst",policy="PickerLimited").status_code,303)
        limited=self.client.get(corporate+"&actor=security-analyst")
        self.assertEqual(limited.status_code,200)
        self.assertNotIn(b'value="arn:aws:ec2:',limited.data)
        self.assertIn(b'value="arn:aws:s3:::northstar-backups" data-kind="bucket" data-service="S3"',limited.data)

    def test_ui_navigation_and_confirmation_markup(self):
        response=self.client.get("/resources?env=corporate")
        for text in [b"Open CloudWatch",b"Open CloudTrail",b'Service modules']:
            self.assertIn(text,response.data)
        inventory=self.client.get("/resources?env=corporate&view=inventory")
        for text in [b"Search inventory",b'data-inventory-row',b"Apply filters"]:
            self.assertIn(text,inventory.data)
        self.assertNotIn(b"Search inventory",response.data)
        self.assertNotIn(b"Open CloudWatch",inventory.data)
        self.assertNotIn(b"PLANNED",response.data)
        bucket=self.client.get("/s3/s3-corp-logs?env=corporate")
        for text in [b"Write a text object",b"Text content",b"Put object",b"data-delete-review",b"Bucket ARN"]:
            self.assertIn(text,bucket.data)
        self.assertIn(b"data-confirm",self.client.get("/monitoring?env=corporate&view=cloudwatch").data)
        self.assertIn(b"matching events",self.client.get("/monitoring?env=corporate&view=cloudtrail").data)
        script=self.client.get("/static/ui.js")
        self.assertEqual(script.status_code,200)
        script.close()

    def test_v09_resource_views_and_dashboard_inventory_link(self):
        query = "env=corporate&actor=backup-operator"
        root = "/resources?" + query
        modules = self.client.get(root)
        self.assertEqual(modules.status_code, 200)
        for service in ("S3", "IAM", "EC2", "VPC", "CloudWatch", "CloudTrail"):
            self.assertIn(("Open "+service).encode(), modules.data)
        self.assertNotIn(b'data-inventory-row', modules.data)
        self.assertNotIn(b'northstar-backups', modules.data)
        inv = self.client.get(root+"&view=inventory")
        self.assertEqual(inv.status_code, 200)
        self.assertIn(b'Search inventory', inv.data)
        self.assertNotIn(b'Open CloudWatch', inv.data)
        self.assertIn(b'Active: <strong>backup-operator</strong>', inv.data)
        self.assertIn(b'view=services&amp;env=corporate&amp;actor=backup-operator', inv.data)
        self.assertIn(b'view=inventory&amp;env=corporate&amp;actor=backup-operator', modules.data)
        self.assertIn(b'view=inventory&amp;env=corporate&amp;actor=backup-operator',
                      self.client.get("/?"+query).data)
        self.assertEqual(self.client.get(root+"&view=unknown").status_code, 400)
        self.assertEqual(self.client.post(root+"&view=inventory").status_code, 405)

    def test_v09_inventory_paginated_across_all_visible_resources(self):
        import re
        from urllib.parse import urlsplit, parse_qs
        from html import unescape
        from src.s3 import StorageProvider
        corporate = self.db_path.with_name("test-corporate.db")
        provider = StorageProvider(corporate)
        ids = [provider.create_bucket(f"stage-e-bucket-{n:02d}", "us-west-2") for n in range(1, 24)]
        root = "/resources?env=corporate&actor=backup-operator&view=inventory"
        filtered = root + "&service=S3&search=stage-e-bucket"
        seen = []
        for number, length in ((1, 10), (2, 10), (3, 3)):
            page = self.client.get(filtered + f"&page={number}")
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.data.count(b'data-inventory-row'), length)
            self.assertIn(b"23 of 26 resources", page.data)
            self.assertIn(f"Page {number} of 3".encode(), page.data)
            current = re.findall(rb'href="/s3/(s3-[a-f0-9]+)\?', page.data)
            self.assertEqual(len(current), length)
            seen.extend(x.decode() for x in current)
            self.assertIn(b"Region restricted", page.data)
            for link in re.findall(rb'<a href="([^"]+)"(?: aria-label="Page [0-9]+")?>[^<]*(?:Previous|Next|[0-9]+)[^<]*</a>', page.data):
                parsed = urlsplit(unescape(link.decode()))
                if parsed.path != "/resources":
                    continue
                q = parse_qs(parsed.query)
                for key, value in (("env","corporate"),("actor","backup-operator"),("view","inventory"),("service","S3"),("search","stage-e-bucket")):
                    self.assertEqual(q[key], [value])
        self.assertEqual(seen, ids)
        found = self.client.get(root+"&search="+ids[-1])
        self.assertIn(b"1 of 26 resources", found.data)
        self.assertIn(b"stage-e-bucket-23", found.data)
        self.assertEqual(found.data.count(b'data-inventory-row'), 1)
        self.assertIn(b"Page 3 of 3", self.client.get(filtered+"&page=999999").data)
        self.assertIn(b"Page 1 of 3", self.client.get(filtered+"&page=bad").data)
        self.assertIn(b"No matching resources", self.client.get(root+"&service=EC2").data)
        self.assertNotIn(b"northstar-web-01", self.client.get(root).data)
        self.assertNotIn(b"stage-e-bucket", self.client.get("/resources?env=sandbox&view=inventory").data)
        self.assertEqual(self.client.get(root+"&service=unknown").status_code, 400)
        self.assertEqual(self.client.get(root+"&search="+"x"*121).status_code, 400)

    def test_v09_inventory_ec2_filter_and_arn_preview_markers(self):
        page = self.client.get("/resources?env=corporate&view=inventory&service=EC2")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"3 of 6 resources", page.data)
        self.assertEqual(page.data.count(b'data-inventory-row'), 3)
        self.assertIn(b"northstar-web-01", page.data)
        self.assertNotIn(b"northstar-backups", page.data)
        page = self.client.get("/iam?env=corporate")
        for marker in (b'arn-preview-panel', b'ARN preview', b'data-arn-preview', b'data-arn-use disabled>Insert ARN', b'data-arn-copy'):
            self.assertIn(marker, page.data)
        self.assertNotIn(b'Use generated ARN', page.data)

    def test_action_picker_submits_multiple_actions(self):
        import re
        from werkzeug.datastructures import MultiDict
        url="/iam?env=sandbox"
        page=self.client.get(url)
        self.assertEqual(page.status_code,200)
        self.assertIn(b'<details class="action-picker" data-action-picker>',page.data)
        self.assertIn(b'type="checkbox" name="actions" value="s3:GetObject"',page.data)
        self.assertIn(b'type="checkbox" name="actions" value="s3:PutObject"',page.data)
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        form=[("csrf_token",token),("action","visual_policy"),("name","PickerMultiTest"),
              ("effect","Allow"),("resource","arn:aws:s3:::test-bucket/*")]
        self.assertEqual(self.client.post(url,data=MultiDict(form)).status_code,400)
        response=self.client.post(url,data=MultiDict(form+[("actions","s3:GetObject"),("actions","s3:PutObject")]))
        self.assertEqual(response.status_code,303)
        page=self.client.get(url)
        self.assertIn(b"PickerMultiTest",page.data)
        # Verify the persisted policy, not just the presence of checkbox labels.
        import json
        from html import unescape
        match=re.search(rb'PickerMultiTest</summary><pre class="object-content">(.*?)</pre>',page.data,re.S)
        self.assertIsNotNone(match)
        policy=json.loads(unescape(match.group(1).decode()))
        self.assertEqual(policy["Statement"][0]["Action"],["s3:GetObject","s3:PutObject"])

    def test_s3_deletion_review_gate_and_cancel(self):
        import re
        url="/s3/s3-corp-logs?env=corporate"
        page=self.client.get(url)
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        def post(**values):
            return self.client.post(url,data={"csrf_token":token,**values})
        def confirmation(review):
            self.assertEqual(review.status_code,200)
            self.assertIn(b"Nothing has been deleted yet",review.data)
            self.assertIn(b">Cancel</a>",review.data)
            return re.search(rb'name="delete_confirmation" value="([^"]+)"',review.data).group(1).decode()
        def current():
            return self.client.get(url).data.split(b'<section id="objects"',1)[1].split(b'</section>',1)[0]
        self.assertIn(b"app/startup.log",current())
        first=confirmation(post(action="delete_object",key="app/startup.log"))
        self.assertIn(b"app/startup.log",current()) # Cancel/read makes no mutation.
        self.assertEqual(post(action="delete_object",key="other.txt",delete_confirmation=first).status_code,400)
        self.assertEqual(post(action="delete_object",key="app/startup.log",delete_confirmation="invalid").status_code,400)
        self.assertIn(b"app/startup.log",current())
        self.assertEqual(post(action="delete_object",key="app/startup.log",delete_confirmation=first).status_code,303)
        self.assertNotIn(b"app/startup.log",current())
        # The prior version is still present; reviewing permanent deletion does not remove it.
        version=confirmation(post(action="delete_version",version_id="seed-log-1"))
        self.assertIn(b"seed-log-1",self.client.get(url).data)
        self.assertNotEqual(first,version)
        self.assertEqual(post(action="delete_version",version_id="seed-log-1",delete_confirmation=first).status_code,400)
        self.assertEqual(post(action="delete_version",version_id="seed-log-1",delete_confirmation=version).status_code,303)
        self.assertNotIn(b"seed-log-1",self.client.get(url).data)
        # Empty bucket also requires a second explicit request.
        create=self.client.post("/s3?env=sandbox",data={"csrf_token":token,"name":"review-empty-bucket","region":"us-west-2"})
        path=create.headers["Location"]
        review=self.client.post(path,data={"csrf_token":token,"action":"delete_bucket"})
        proof=confirmation(review)
        self.assertEqual(self.client.get(path).status_code,200)
        self.assertEqual(self.client.post(path,data={"csrf_token":token,"action":"delete_bucket","delete_confirmation":proof}).status_code,303)
        self.assertEqual(self.client.get(path).status_code,404)

    def test_deletion_confirmation_replay_and_stale_review(self):
        import re
        url = "/s3/s3-corp-logs?env=corporate"
        csrf = re.search(rb'name="csrf_token" value="([^"]+)"', self.client.get(url).data).group(1).decode()
        def post(**values):
            return self.client.post(url, data={"csrf_token": csrf, **values})
        key = "review-test.txt"
        self.assertEqual(post(action="put", key=key, content="first").status_code, 303)
        def review():
            return re.search(rb'name="delete_confirmation" value="([^"]+)"',
                             post(action="delete_object", key=key).data).group(1).decode()
        stale = review()
        self.assertEqual(post(action="put", key=key, content="replacement").status_code, 303)
        self.assertEqual(post(action="delete_object", key=key, delete_confirmation=stale).status_code, 400)
        self.assertIn(b"replacement", self.client.get(url).data)
        fresh = review()
        self.assertEqual(post(action="delete_object", key=key, delete_confirmation=fresh).status_code, 303)
        self.assertEqual(post(action="delete_object", key=key, delete_confirmation=fresh).status_code, 400)

    def test_local_browser_headers_and_host_boundary(self):
        response = self.client.get("/")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(self.client.get("/", headers={"Host": "untrusted.example"}).status_code, 400)
        self.assertEqual(self.client.get("/", headers={"Host": "127.0.0.1:5001"}).status_code, 200)

    def test_monitoring_history_disclosures(self):
        corporate="/monitoring?env=corporate"
        trail=self.client.get(corporate+"&view=cloudtrail")
        self.assertIn(b"Show / hide authorization events",trail.data)
        self.assertIn(b"Show / hide event log",trail.data)
        self.assertNotIn(b'<details class="log-disclosure" open>',trail.data)
        filtered=self.client.get(corporate+"&view=cloudtrail&service=s3")
        self.assertIn(b'<details class="log-disclosure" open>',filtered.data)
        watch=self.client.get(corporate+"&view=cloudwatch")
        self.assertIn(b"Show / hide application logs",watch.data)
        self.assertIn(b"request processing delayed",watch.data)

    def test_stage_d_sync_route_and_repeat(self):
        import re
        from unittest.mock import patch
        from test_ticket_sync import assignment, manifest
        from src.ticket_sync import AssignmentSnapshot
        url = "/tickets?env=corporate"
        page = self.client.get(url)
        self.assertIn(b"GitHub assignment inbox", page.data)
        self.assertIn(b"Sync tickets", page.data)
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        # Stub config/transport only; keep real import, routes and rendering.
        with patch("src.ticket_sync.inbox_url", return_value="https://github.com/example/inbox.git"), \
             patch("src.ticket_sync.fetch_assignments", return_value=AssignmentSnapshot(manifest(
                 assignment(), assignment(id="PT-000000000002", environment="sandbox",
                                          title="Sandbox sync ticket")))):
            endpoint = "/tickets/sync?env=corporate"
            data = {"csrf_token": token, "actor": "lab-admin"}
            result = self.client.post(endpoint, data=data, follow_redirects=True)
            self.assertEqual(result.status_code, 200)
            self.assertIn(b"1 new Corporate, 1 new Sandbox; 0 already imported", result.data)
            self.assertIn(b"Review Northstar logs", result.data)
            self.assertNotIn(b"Sandbox sync ticket", result.data)
            self.assertIn(b"Sandbox sync ticket", self.client.get("/tickets?env=sandbox").data)
            repeat = self.client.post(endpoint, data=data, follow_redirects=True)
            self.assertIn(b"0 new Corporate, 0 new Sandbox; 2 already imported", repeat.data)
            detail = self.client.get("/tickets/PT-000000000001?env=corporate")
            self.assertIn(b"Start investigation", detail.data)
            self.assertEqual(self.client.get("/tickets/PT-000000000001?env=sandbox").status_code, 404)

    def test_stage_d_sync_protection_and_failure(self):
        import re
        from unittest.mock import patch
        from src.ticket_sync import SyncError
        page = self.client.get("/tickets?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        self.assertNotIn(b"Sync tickets", self.client.get("/tickets?env=corporate&actor=app-developer").data)
        with patch("app.sync_tickets", side_effect=SyncError("Offline test")) as sync:
            self.assertEqual(self.client.post("/tickets/sync?env=corporate", data={}).status_code, 400)
            self.assertEqual(self.client.post("/tickets/sync?env=corporate&actor=app-developer",
                data={"csrf_token": token, "actor": "app-developer"}).status_code, 403)
            self.assertEqual(self.client.post("/tickets/sync", data={"csrf_token": token}).status_code, 400)
            sync.assert_not_called()
            failed = self.client.post("/tickets/sync?env=corporate", data={"csrf_token": token})
            self.assertEqual(failed.status_code, 400)
            self.assertIn(b"Local tickets remain available", failed.data)
            self.assertIn(b"Offline test", failed.data)
            self.assertIn(b"Assign a training ticket", failed.data)
            self.assertEqual(self.client.get("/health?env=corporate").status_code, 200)

    def test_stage_d_startup_is_opt_in_and_offline_safe(self):
        from unittest.mock import patch
        from app import create_app
        from src.ticket_sync import SyncError
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "test.db"
            with patch("app.sync_tickets", side_effect=SyncError("Offline test")) as sync, patch("builtins.print") as log:
                create_app(path)
                sync.assert_not_called()
                online = create_app(path, sync_on_start=True)
                sync.assert_called_once()
                self.assertIn("Continuing offline", str(log.call_args))
                self.assertEqual(online.test_client().get("/health").status_code, 200)

    def test_stage_e_empty_progress(self):
        from unittest.mock import patch
        with patch("app.sync_tickets") as sync:
            page = self.client.get("/progress?env=sandbox")
            self.assertEqual(page.status_code, 200)
            for expected in (b"Training progress", b"Total tickets", b"Assigned", b"In progress",
                             b"Completed", b"0 of 0 tickets completed", b"No tickets assigned yet",
                             b"Progress by service", b"Progress by difficulty", b"Training records"):
                self.assertIn(expected, page.data)
            sync.assert_not_called()

    def test_stage_e_progress_updates_and_links(self):
        import re
        from unittest.mock import patch
        base = "/tickets?env=corporate"
        token = re.search(rb'name="csrf_token" value="([^"]+)"', self.client.get(base).data).group(1).decode()
        form = {"csrf_token": token, "title": "Progress test", "description": "Inspect",
                "priority": "medium", "service": "S3", "difficulty": "Intermediate",
                "expected_outcome": "Document"}
        create = self.client.post("/tickets/create?env=corporate", data=form, follow_redirects=True)
        tid = re.search(rb"CLD-[0-9A-F]{12}", create.data).group().decode()
        page = self.client.get("/progress?env=corporate")
        self.assertIn(b"0 of 1 tickets completed", page.data)
        self.assertIn(b"Progress test", page.data)
        self.assertIn(b"0%", page.data)
        endpoint = f"/tickets/{tid}/update?env=corporate"
        self.client.post(endpoint, data={"csrf_token": token, "action": "start"})
        page = self.client.get("/progress?env=corporate")
        self.assertIn(b"<span>In progress</span><strong>1</strong>", page.data)
        self.client.post(endpoint, data={"csrf_token": token, "action": "save_notes", "notes": "Finding <script>"})
        self.client.post(endpoint, data={"csrf_token": token, "action": "complete", "resolution": "Review done"})
        with patch("app.sync_tickets") as sync:
            page = self.client.get("/progress?env=corporate&actor=app-developer")
            self.assertEqual(page.status_code, 200)
            for expected in (b"1 of 1 tickets completed", b"100%", b"1 ticket with saved investigation notes",
                             b"Intermediate", b"View saved notes and resolution", b"Finding &lt;script&gt;",
                             b"Review done", b"Assigned:", b"Started:", b"Completed:",
                             tid.encode(), f"/tickets/{tid}?env=corporate".encode()):
                self.assertIn(expected, page.data)
            self.assertNotIn(b"Finding <script>", page.data)
            self.assertEqual(self.client.get("/progress?env=sandbox").status_code, 200)
            self.assertNotIn(b"Progress test", self.client.get("/progress?env=sandbox").data)
            sync.assert_not_called()

    def test_stage_e_progress_includes_synced_assignments(self):
        import re
        from unittest.mock import patch
        from test_ticket_sync import assignment, manifest
        from src.ticket_sync import AssignmentSnapshot
        token = re.search(rb'name="csrf_token" value="([^"]+)"', self.client.get("/tickets?env=corporate").data).group(1).decode()
        with patch("src.ticket_sync.inbox_url", return_value="https://github.com/example/inbox.git"), \
             patch("src.ticket_sync.fetch_assignments", return_value=AssignmentSnapshot(manifest(
                 assignment(title="Synced progress example")))):
            self.assertEqual(self.client.post("/tickets/sync?env=corporate",
                data={"csrf_token": token, "actor": "lab-admin"}).status_code, 303)
            page = self.client.get("/progress?env=corporate")
            self.assertIn(b"Synced progress example", page.data)
            self.assertIn(b"0 of 1 tickets completed", page.data)
            self.assertIn(b"<span>Assigned</span><strong>1</strong>", page.data)
            self.assertNotIn(b"Synced progress example", self.client.get("/progress?env=sandbox").data)

    def test_stage_f_training_records_compact_timestamps(self):
        import re
        from unittest.mock import patch
        from test_ticket_sync import assignment, manifest
        from src.ticket_sync import AssignmentSnapshot
        from src.presentation import pacific_time
        page = self.client.get("/tickets?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        records = [assignment(id=f"PT-{n:012X}", title=f"Training example {n}") for n in range(1, 21)]
        with patch("src.ticket_sync.inbox_url", return_value="https://github.com/example/inbox.git"), \
             patch("src.ticket_sync.fetch_assignments", return_value=AssignmentSnapshot(manifest(*records))):
            response = self.client.post("/tickets/sync?env=corporate", data={"csrf_token": token})
            self.assertEqual(response.status_code, 303)
        endpoint = "/tickets/PT-000000000001/update?env=corporate"
        for values in ({"action": "start"}, {"action": "save_notes", "notes": "Saved finding"},
                       {"action": "complete", "resolution": "Reviewed"}):
            self.assertEqual(self.client.post(endpoint, data={"csrf_token": token, **values}).status_code, 303)
        page = self.client.get("/progress?env=corporate")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"1 of 20 tickets completed", page.data)
        blocks = re.findall(rb'<details class="training-timestamps">(.*?)</details>', page.data, re.S)
        self.assertEqual(len(blocks), 20)
        for block in blocks:
            self.assertIn(b"<summary>View timestamps</summary>", block)
            self.assertIn(b"Assigned: " + pacific_time(records[0]["assigned_at"]).encode(), block)
            self.assertIn(b"Started:", block)
            self.assertIn(b"Completed:", block)
        self.assertNotIn(b'<details class="training-timestamps" open', page.data)
        self.assertIn(b'<details class="training-notes">', page.data)
        self.assertIn(b"View saved notes and resolution", page.data)
        self.assertIn(b"Saved finding", page.data)
        self.assertIn(b"Reviewed", page.data)
        self.assertNotIn(b">View ticket</a>", page.data)
        for record in records:
            link = f'/tickets/{record["id"]}?env=corporate&amp;actor=lab-admin'.encode()
            self.assertEqual(page.data.count(b'href="' + link + b'"'), 1)
            self.assertIn(record["title"].encode() + b"</a>", page.data)
        first_page = self.client.get("/tickets?env=corporate")
        second_page = self.client.get("/tickets?env=corporate&page=2")
        self.assertIn(b"20 of 20 tickets", first_page.data)
        self.assertIn(b"20 of 20 tickets", second_page.data)
        self.assertEqual(first_page.data.count(b'<details class="training-timestamps">'), 10)
        self.assertEqual(second_page.data.count(b'<details class="training-timestamps">'), 10)
        catalog = first_page.data + second_page.data
        self.assertNotIn(b">View ticket</a>", catalog)
        self.assertNotIn(b'<details class="training-timestamps" open', catalog)
        catalog_blocks = re.findall(rb'<details class="training-timestamps">(.*?)</details>', catalog, re.S)
        self.assertEqual(len(catalog_blocks), 20)
        for block in catalog_blocks:
            self.assertIn(b"<summary>View timestamps</summary>", block)
            self.assertIn(b"Assigned: " + pacific_time(records[0]["assigned_at"]).encode(), block)
            self.assertIn(b"Started:", block)
            self.assertIn(b"Completed:", block)
        for record in records:
            link = f'/tickets/{record["id"]}?env=corporate&amp;actor=lab-admin'.encode()
            self.assertEqual(catalog.count(b'href="' + link + b'"'), 1)
        filtered = self.client.get("/tickets?env=corporate&status=resolved")
        self.assertIn(b"1 of 20 tickets", filtered.data)
        self.assertEqual(filtered.data.count(b"<summary>View timestamps</summary>"), 1)
        self.assertNotIn(b"Training example", self.client.get("/tickets?env=sandbox").data)
        self.assertNotIn(b"Training example", self.client.get("/progress?env=sandbox").data)

    def test_v09_ticket_pagination_preserves_filters_and_identity(self):
        import re
        from html import unescape
        from urllib.parse import urlsplit, parse_qs
        from unittest.mock import patch
        from test_ticket_sync import assignment, manifest
        from src.ticket_sync import AssignmentSnapshot
        token = re.search(rb'name="csrf_token" value="([^"]+)"',
                          self.client.get("/tickets?env=corporate").data).group(1).decode()
        records = [assignment(id=f"PT-{n:012X}", title=f"Page fixture {n:02d}",
                              service="S3" if n <= 23 else "IAM") for n in range(1, 26)]
        with patch("src.ticket_sync.inbox_url", return_value="https://github.com/example/inbox.git"), \
             patch("src.ticket_sync.fetch_assignments", return_value=AssignmentSnapshot(manifest(*records))):
            self.assertEqual(self.client.post("/tickets/sync?env=corporate",
                            data={"csrf_token": token}).status_code, 303)
        url = "/tickets?env=corporate&actor=app-developer&service=S3&search=Page+fixture&priority=medium&difficulty=Beginner&status=open"
        seen = []
        for number, length in [(1, 10), (2, 10), (3, 3)]:
            page = self.client.get(url + f"&page={number}")
            self.assertEqual(page.status_code, 200)
            self.assertIn(b"23 of 25 tickets", page.data)
            self.assertIn(f"Page {number} of 3".encode(), page.data)
            ids = re.findall(rb'href="/tickets/(PT-[0-9A-F]{12})\?', page.data)
            self.assertEqual(len(ids), length)
            seen.extend(ids)
            for link in re.findall(rb'<a href="([^"]+)"(?: aria-label="Page [0-9]+")?>[^<]*(?:Previous|Next|[0-9]+)[^<]*</a>', page.data):
                parsed = urlsplit(unescape(link.decode()))
                if parsed.path != "/tickets":
                    continue
                self.assertEqual(parse_qs(parsed.query)["actor"], ["app-developer"])
                for key, value in [("env","corporate"),("service","S3"),("status","open"),
                                   ("priority","medium"),("difficulty","Beginner"),("search","Page fixture")]:
                    self.assertEqual(parse_qs(parsed.query)[key], [value])
        self.assertEqual(seen, [f"PT-{n:012X}".encode() for n in range(23, 0, -1)])
        self.assertIn(b"Page 3 of 3", self.client.get(url+"&page=99999").data)
        self.assertIn(b"Page 1 of 3", self.client.get(url+"&page=bad").data)
        self.assertIn(b"No matching tickets", self.client.get("/tickets?env=corporate&search=absent&page=2").data)
        self.assertNotIn(b"Page fixture", self.client.get("/tickets?env=sandbox&page=2").data)

    def test_v09_grouped_arn_and_search_controls(self):
        page = self.client.get("/iam?env=corporate").data
        self.assertIn(b'data-arn-service', page)
        self.assertIn(b'data-arn-scope', page)
        self.assertNotIn(b'data-arn-search', page)
        self.assertIn(b'data-arn-copy', page)
        self.assertEqual(page.count(b'value="arn:aws:s3:::northstar-application-logs" data-kind="bucket"'), 1)
        self.assertNotIn(b'value="arn:aws:s3:::northstar-application-logs/*"', page)
        self.assertIn(b'data-search-select="identities"', page)
        self.assertIn(b'data-search-select="policies"', page)
        self.assertIn(b'data-copy="arn:aws:s3:::northstar-application-logs"', self.client.get("/s3/s3-corp-logs?env=corporate").data)
        self.assertIn(b'data-search-select="source options"', self.client.get("/vpc?env=corporate").data)

    def test_v09_failed_policy_drafts_and_named_feedback(self):
        import re
        url = "/iam?env=corporate"
        token = re.search(rb'name="csrf_token" value="([^"]+)"', self.client.get(url).data).group(1).decode()
        def post(**values):
            return self.client.post(url, data={"csrf_token":token, **values}, follow_redirects=True)
        failed = post(action="visual_policy", name="DraftPolicy", effect="Deny", actions="s3:PutObject", resource="bad-arn")
        self.assertEqual(failed.status_code, 400)
        self.assertIn(b'value="DraftPolicy"', failed.data)
        self.assertIn(b'value="bad-arn"', failed.data)
        self.assertIn(b'value="s3:PutObject" checked', failed.data)
        self.assertIn(b'<option selected>Deny</option>', failed.data)
        self.assertNotIn(b'IAM policy created successfully.', failed.data)
        failed = post(action="create_policy", name="JSONDraft", document='{"invalid":')
        self.assertEqual(failed.status_code, 400)
        self.assertIn(b'value="JSONDraft"', failed.data)
        self.assertIn(b'&#34;invalid&#34;:', failed.data)
        ok = post(action="visual_policy", name="DraftPolicy", effect="Allow", actions="s3:GetObject", resource="arn:aws:s3:::northstar-application-logs/logs/*")
        self.assertEqual(ok.status_code, 200)
        self.assertIn(b'It is not attached to any identity yet. Policy: DraftPolicy', ok.data)
        attached = post(action="attach", identity="app-developer", policy="DraftPolicy")
        self.assertEqual(attached.status_code, 200)
        self.assertIn("IAM policy attached successfully. DraftPolicy → app-developer.".encode(), attached.data)

    def test_v09_affected_network_and_alarm_links_target_exact_resources(self):
        import re
        from html import unescape
        # Each environment permits one active incident. Use separate environments
        # for these two independent link checks, retaining the real start guard.
        for service, key, expected_min, env, other_env in [
            ("VPC","vpc-ingress-v1",3,"sandbox","corporate"),
            ("CloudWatch","cloudwatch-threshold-v1",1,"corporate","sandbox"),
        ]:
            with self.subTest(service=service):
                page = self.client.get(f"/tickets?env={env}")
                token = re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
                form = {"csrf_token":token,"actor":"lab-admin","title":service+" navigation", "service":service,
                        "priority":"medium","difficulty":"Beginner","description":"Investigate.","expected_outcome":"Restore service.",
                        "scenario_key":key,"scenario_variant":"default"}
                assigned = self.client.post(f"/tickets/create?env={env}", data=form, follow_redirects=True)
                self.assertEqual(assigned.status_code,200)
                tid = re.search(rb"CLD-[0-9A-F]{12}",assigned.data).group().decode()
                started = self.client.post(f"/tickets/{tid}/update?env={env}",data={"csrf_token":token,"action":"start"},follow_redirects=True)
                error = re.search(rb'<p role="alert" class="lab-error">(.*?)</p>', started.data, re.S)
                self.assertEqual(started.status_code,200,error.group(1).decode() if error else None)
                links = re.findall(rb'href="([^"]+#resource-[^"]+)"',started.data)
                self.assertGreaterEqual(len(links),expected_min)
                for link in links:
                    url, anchor = unescape(link.decode()).split("#",1)
                    self.assertIn(f"env={env}",url)
                    target = self.client.get(url)
                    self.assertEqual(target.status_code,200)
                    self.assertIn(('id="'+anchor+'"').encode(),target.data)
                    self.assertNotIn(('id="'+anchor+'"').encode(),self.client.get(url.replace(f"env={env}",f"env={other_env}")).data)

    def test_v09_iam_disclosures_order_and_failed_forms(self):
        import re
        url = "/iam?env=corporate"
        page = self.client.get(url)
        ids = ("identities", "visual-policy", "json-policy", "attachments", "memberships", "policies")
        positions = [page.data.index(f'<details id="{id}"'.encode()) for id in ids]
        self.assertEqual(positions, sorted(positions))
        for id in ids:
            self.assertIn(f'<details id="{id}" class="panel page-panel iam-section">'.encode(), page.data)
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        for action, section, fields in [
            ("create_identity", "identities", {"name":"app-developer", "kind":"user"}),
            ("delete_identity", "identities", {"name":"app-developer"}),
            ("join", "memberships", {"user":"not-found", "group":"developers"}),
            ("create_policy", "json-policy", {"name":"bad-json", "document":"invalid"}),
            ("visual_policy", "visual-policy", {"name":"bad-visual", "effect":"Allow", "resource":"*"}),
            ("attach", "attachments", {"identity":"app-developer", "policy":"not-found"}),
            ("update_policy", "policies", {"name":"DeveloperLogRead", "document":"invalid"}),
        ]:
            with self.subTest(action=action):
                failed = self.client.post(url, data={"csrf_token":token,"action":action,**fields})
                self.assertEqual(failed.status_code, 400)
                self.assertIn(f'<details id="{section}" class="panel page-panel iam-section" open>'.encode(), failed.data)
                self.assertIn(b'role="alert" class="lab-error"', failed.data)
                if action == "create_identity":
                    self.assertIn(b'<details class="iam-create-identity" open>', failed.data)
                if action == "delete_identity":
                    self.assertIn(b'<details class="iam-identity-group" open>\n<summary><strong>Users</strong>', failed.data)
                if action == "update_policy":
                    self.assertIn(b'<details class="iam-policy" open><summary>DeveloperLogRead</summary>', failed.data)

    def test_v09_iam_identity_groups_preserve_exact_names_and_controls(self):
        import re
        url = "/iam?env=sandbox"
        initial = self.client.get(url)
        self.assertEqual(initial.status_code, 200)
        self.assertIn(b"No users yet.", initial.data)
        self.assertIn(b"No groups yet.", initial.data)
        self.assertIn(b"No roles yet.", initial.data)
        token = re.search(rb'name="csrf_token" value="([^"]+)"', initial.data).group(1).decode()
        names = {"user": "long-" + "x" * 59, "group": "qa-group", "role": "qa-role"}
        for kind, name in names.items():
            response = self.client.post(url, data={"csrf_token":token, "action":"create_identity", "name":name, "kind":kind})
            self.assertEqual(response.status_code, 303)
        page = self.client.get(url).data.decode()
        groups = re.findall(r'<details class="iam-identity-group">\s*<summary><strong>(Users|Groups|Roles)</strong> <span class="count">1</span></summary>(.*?)</details>', page, re.S)
        self.assertEqual([label for label, _ in groups], ["Users", "Groups", "Roles"])
        for (label, markup), kind in zip(groups, ("user","group","role")):
            self.assertIn('<th scope="row">'+names[kind]+'</th>', markup)
            self.assertIn('name="name" value="'+names[kind]+'"', markup)
            self.assertIn('name="action" value="delete_identity"', markup)
            self.assertIn('data-confirm="Delete this simulated IAM identity?"', markup)
            self.assertIn('iam-type-'+kind, markup)
        self.assertIn('<details class="iam-create-identity">', page)
        self.assertNotIn(names["user"], self.client.get("/iam?env=corporate").data.decode())
        for name in names.values():
            self.assertEqual(self.client.post(url, data={"csrf_token":token, "action":"delete_identity", "name":name}).status_code, 303)
        self.assertIn(b"No users yet.", self.client.get(url).data)

    def test_v09_short_numbers_on_every_ticket_view_and_search(self):
        import re
        token = re.search(rb'name="csrf_token" value="([^"]+)"',
                          self.client.get("/tickets?env=corporate").data).group(1).decode()
        form = dict(csrf_token=token, actor="lab-admin", title="Number verification",
                    description="Inspect sample.", expected_outcome="Record result.",
                    priority="medium", service="EC2",difficulty="Beginner")
        for environment, number in (("corporate","INC0001"),("sandbox","INC0002")):
            assigned = self.client.post("/tickets/create?env="+environment, data=form, follow_redirects=True)
            self.assertEqual(assigned.status_code,200)
            self.assertIn(number.encode()+b" ",assigned.data)
            tid = re.search(rb"CLD-[0-9A-F]{12}",assigned.data).group().decode()
            self.assertIn(b"Technical ticket ID",assigned.data)
            for path in ("/","/tickets","/progress"):
                page = self.client.get(path+"?env="+environment)
                self.assertIn(number.encode(),page.data)
                self.assertIn(tid.encode(),page.data) # canonical URL
            found = self.client.get("/tickets?env="+environment+"&search="+number.lower())
            self.assertIn(b"1 of 1 tickets",found.data)
            self.assertIn(b"Number verification",found.data)
            self.assertIn(b"1 of 1 tickets",self.client.get("/tickets?env="+environment+"&search="+tid).data)
        self.assertNotIn(b"Number verification",self.client.get("/tickets?env=sandbox&search=INC0001").data)

    def test_v09_legacy_names_and_real_form_values_on_service_pages(self):
        import re
        from unittest.mock import patch
        from src.scenarios import FixtureBuilder
        token = re.search(rb'name="csrf_token" value="([^"]+)"',
                          self.client.get("/tickets?env=corporate").data).group(1).decode()
        form = dict(csrf_token=token, actor="lab-admin", title="Legacy IAM exercise",
                    description="Inspect logs.", expected_outcome="Restore scoped writes.",
                    priority="medium", service="IAM",difficulty="Beginner",
                    scenario_key="iam-missing-write-v1",scenario_variant="default")
        assigned = self.client.post("/tickets/create?env=corporate",data=form,follow_redirects=True)
        tid = re.search(rb"CLD-[0-9A-F]{12}",assigned.data).group().decode()
        with patch.object(FixtureBuilder,"_name",lambda self,purpose:f"northstar-lab-{self.run_id}-{purpose}"):
            start = self.client.post(f"/tickets/{tid}/update?env=corporate",
                     data={"csrf_token":token,"action":"start"},follow_redirects=True)
        self.assertEqual(start.status_code,200)
        self.assertIn(b"northstar-inc0001-developer (legacy)",start.data)
        self.assertIn(b"northstar-inc0001-application-logs (legacy)",start.data)
        actual = re.search(rb"northstar-lab-[0-9a-f]{32}-developer",start.data).group()
        bucket = re.search(rb"northstar-lab-[0-9a-f]{32}-application-logs",start.data).group()
        iam = self.client.get("/iam?env=corporate").data
        self.assertIn(b'<option value="'+actual+b'">northstar-inc0001-developer (legacy)</option>',iam)
        self.assertIn(b'value="arn:aws:s3:::'+bucket+b'" data-kind="bucket" data-service="S3"',iam)
        self.assertIn(b"Technical name",iam)
        self.assertIn(b'#resource-'+actual+b'"',start.data)
        self.assertIn(b'id="resource-'+actual+b'"',iam)
        self.assertIn(b'data-copy="'+actual+b'"',iam)
        resources = self.client.get("/resources?env=corporate&view=inventory").data
        self.assertIn(b"northstar-inc0001-application-logs (legacy)",resources)
        self.assertIn(b'<code class="wrap-text">'+bucket+b"</code>",resources)
        for query in ("northstar-inc0001-application-logs", bucket.decode()):
            filtered = self.client.get("/resources?env=corporate&view=inventory&search="+query).data
            self.assertIn(b"1 of 8 resources", filtered)
            self.assertIn(b"northstar-inc0001-application-logs (legacy)", filtered)
            self.assertIn(b'<code class="wrap-text">'+bucket+b"</code>", filtered)
        self.assertNotIn(b"northstar-inc0001",self.client.get("/resources?env=sandbox&view=inventory").data)
        self.assertIn(b"northstar-inc0001-application-logs (legacy)",self.client.get("/s3?env=corporate").data)

    def test_v04_stage_a_startup_and_ordinary_tickets_do_not_inject_faults(self):
        import re
        from app import create_app
        from src.database import connect
        from src.ticketing import TicketStore

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "sandbox.db"
        corporate = path.with_name("sandbox-corporate.db")
        app = create_app(path)
        app.testing = True
        client = app.test_client()
        page = client.get("/tickets?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        form = {"actor": "lab-admin", "csrf_token": token,
                "title": "Ordinary EC2 review", "description": "Inspect instance state.",
                "priority": "medium", "service": "EC2", "difficulty": "Beginner",
                "expected_outcome": "Record findings."}
        result = client.post("/tickets/create?env=corporate", data=form, follow_redirects=True)
        self.assertEqual(result.status_code, 200)
        tid = re.search(rb"CLD-[0-9A-F]{12}", result.data).group().decode()
        result = client.post(f"/tickets/{tid}/update?env=corporate", data={
            "actor": "lab-admin", "csrf_token": token, "action": "start",
            "scenario_key": "ec2-stopped-v1",
        }, follow_redirects=True)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(TicketStore(corporate).get(tid)["status"], "in_progress")
        # Startup and ordinary ticket start cannot activate the engine, even
        # with a forged scenario field submitted to the update route.
        create_app(path)
        for db in (path, corporate):
            with connect(db) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM incident_runs").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM incident_resources").fetchone()[0], 0)
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*) FROM resources WHERE name LIKE 'northstar-inc%'"
                ).fetchone()[0], 0)
        self.assertEqual(TicketStore(corporate).get(tid)["status"], "in_progress")

    def test_v04_stage_c_local_incident_workflow_and_protected_instance(self):
        import re
        queue = "/tickets?env=corporate"
        page = self.client.get(queue)
        self.assertIn(b"Incident scenario (optional)", page.data)
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        form = dict(csrf_token=token, actor="lab-admin", title="Worker unavailable",
                    service="EC2", priority="medium", difficulty="Beginner",
                    description="Investigate the affected worker.", expected_outcome="Restore healthy state.",
                    scenario_key="ec2-stopped-v1", scenario_variant="default")
        self.assertEqual(self.client.post("/tickets/create?env=corporate", data={**form,"service":"S3"}).status_code, 400)
        created = self.client.post("/tickets/create?env=corporate", data=form, follow_redirects=True)
        self.assertEqual(created.status_code, 200)
        tid = re.search(rb"CLD-[0-9A-F]{12}", created.data).group().decode()
        self.assertIn(b"Incident ticket", created.data)
        self.assertIn(b"Training resources will be prepared", created.data)
        self.assertNotIn(b"northstar-inc", self.client.get("/resources?env=corporate&view=inventory").data)
        update = f"/tickets/{tid}/update?env=corporate"
        started = self.client.post(update, data={"csrf_token":token,"action":"start","scenario_key":"s3-recovery-v1"},follow_redirects=True)
        self.assertEqual(started.status_code,200)
        self.assertIn(b"Affected resources",started.data)
        self.assertIn(b"northstar-inc",started.data)
        self.assertIn(b"Check resolution</button>",started.data)
        self.assertNotIn(b"Unexpectedly stopped instance",started.data)
        iid = re.search(rb'i-[a-f0-9]{17}',started.data).group().decode()
        instance = f"/ec2/{iid}?env=corporate"
        self.assertEqual(self.client.get(instance).status_code,200)
        self.assertEqual(self.client.post(instance,data={"csrf_token":token,"action":"terminate","confirm":"yes"}).status_code,400)
        self.assertEqual(self.client.post(update,data={"csrf_token":"bad","action":"validate"}).status_code,400)
        self.assertEqual(self.client.post(f"/tickets/{tid}/update?env=sandbox",
                                         data={"csrf_token":token,"action":"validate"}).status_code,404)
        checked = self.client.post(update,data={"csrf_token":token,"action":"validate"})
        self.assertEqual(checked.status_code,200)
        self.assertIn(b"Resolution checks not yet passed",checked.data)
        premature = self.client.post(update,data={"csrf_token":token,"action":"complete","resolution":"Fixed","passed":"true"})
        self.assertEqual(premature.status_code,400)
        self.assertIn(b"Resolution checks have not passed",premature.data)
        self.assertIn(b"Fixed",premature.data)
        self.assertEqual(self.client.post(instance,data={"csrf_token":token,"action":"start"}).status_code,303)
        self.assertEqual(self.client.post(update,data={"csrf_token":token,"action":"save_notes","notes":"Worker restored"}).status_code,303)
        checked = self.client.post(update,data={"csrf_token":token,"action":"validate","resolution":"Verified repair"})
        self.assertEqual(checked.status_code,200)
        self.assertIn(b"All resolution checks passed",checked.data)
        self.assertIn(b"Verified repair",checked.data)
        # Previously passing checks cannot authorize a later failed completion.
        self.assertEqual(self.client.post(instance,data={"csrf_token":token,"action":"stop"}).status_code,303)
        stale = self.client.post(update,data={"csrf_token":token,"action":"complete","resolution":"Fixed"})
        self.assertEqual(stale.status_code,400)
        self.assertIn(b"Resolution checks not yet passed",stale.data)
        self.assertEqual(self.client.post(instance,data={"csrf_token":token,"action":"start"}).status_code,303)
        finished = self.client.post(update,data={"csrf_token":token,"action":"complete","resolution":"Verified repair"},follow_redirects=True)
        self.assertEqual(finished.status_code,200)
        self.assertIn(b"Verified resolution",finished.data)
        self.assertIn(b"All resolution checks passed",finished.data)
        self.assertIn(b"Worker restored",finished.data)
        self.assertIn(b"Verified repair",finished.data)
        self.assertNotIn(b"Check resolution</button>",finished.data)
        self.assertEqual(self.client.post(update,data={"csrf_token":token,"action":"validate"}).status_code,400)
        self.assertNotIn(b"northstar-inc",self.client.get("/resources?env=sandbox&view=inventory").data)

    def test_v04_stage_c_sync_imports_both_manifests_without_activation(self):
        import re
        from unittest.mock import patch
        from test_ticket_sync import assignment, manifest
        from src.ticket_sync import AssignmentSnapshot
        standard = manifest(assignment(title="Standard synced ticket"))
        incident = manifest(assignment(id="PT-000000000102",environment="sandbox",title="Recover missing file",
                    scenario_key="s3-recovery-v1",scenario_variant="alternate"))
        page = self.client.get("/tickets?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        with patch("src.ticket_sync.inbox_url",return_value="https://github.com/example/inbox.git"), \
             patch("src.ticket_sync.fetch_assignments",return_value=AssignmentSnapshot(standard,incident)):
            result = self.client.post("/tickets/sync?env=corporate",data={"csrf_token":token},follow_redirects=True)
            self.assertEqual(result.status_code,200)
            self.assertIn(b"1 new Corporate, 1 new Sandbox",result.data)
            self.assertIn(b"Standard synced ticket",result.data)
            detail = self.client.get("/tickets/PT-000000000102?env=sandbox")
            self.assertIn(b"Training resources will be prepared",detail.data)
            self.assertNotIn(b"northstar-inc",self.client.get("/resources?env=sandbox&view=inventory").data)
            start = self.client.post("/tickets/PT-000000000102/update?env=sandbox",
                data={"csrf_token":token,"action":"start"},follow_redirects=True)
            self.assertEqual(start.status_code,200)
            self.assertIn(b"logs/previous-run.log",start.data)
            self.assertIn(b"northstar-inc",start.data)
            self.assertEqual(self.client.get("/tickets/PT-000000000102?env=corporate").status_code,404)
            again = self.client.post("/tickets/sync?env=corporate",data={"csrf_token":token},follow_redirects=True)
            self.assertIn(b"2 already imported",again.data)
            self.assertIn(b"In progress", self.client.get("/tickets/PT-000000000102?env=sandbox").data)

    def test_v04_stage_e_progressive_hints_and_replay_protection(self):
        import re
        from app import create_app
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "sandbox.db"
        app = create_app(path)
        app.testing = True
        client = app.test_client()
        page = client.get("/tickets?env=corporate")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        form = dict(csrf_token=token, title="Worker hint practice", service="EC2", priority="medium",
                    difficulty="Beginner", description="Inspect affected worker.", expected_outcome="Restore healthy state.",
                    scenario_key="ec2-stopped-v1", scenario_variant="default")
        assigned = client.post("/tickets/create?env=corporate",data=form,follow_redirects=True)
        self.assertEqual(assigned.status_code,200)
        tid = re.search(rb"CLD-[0-9A-F]{12}",assigned.data).group().decode()
        self.assertNotIn(b"Optional troubleshooting hints",assigned.data)
        url = f"/tickets/{tid}?env=corporate"
        update = f"/tickets/{tid}/update?env=corporate"
        reveal = {"csrf_token":token,"action":"reveal_hint","expected_count":"0"}
        self.assertEqual(client.post(update,data=reveal).status_code,400)
        started = client.post(update,data={"csrf_token":token,"action":"start"},follow_redirects=True)
        self.assertEqual(started.status_code,200)
        self.assertIn(b"Optional troubleshooting hints",started.data)
        self.assertIn(b"0 of 3 revealed",started.data)
        self.assertNotIn(b"Hint 1",started.data)
        self.assertNotIn(b"Guided repair",started.data)
        self.assertEqual(client.post(update,data={**reveal,"csrf_token":"bad"}).status_code,400)
        self.assertEqual(client.post(f"/tickets/{tid}/update?env=sandbox",data=reveal).status_code,404)
        self.assertEqual(client.post(update,data={**reveal,"expected_count":"2"}).status_code,400)
        first = client.post(update,data=reveal,follow_redirects=True)
        self.assertEqual(first.status_code,200)
        self.assertIn(b"1 of 3 revealed",first.data)
        self.assertIn(b"Where to look",first.data)
        self.assertNotIn(b"What to investigate",first.data)
        self.assertNotIn(b"Start instance",first.data)
        duplicate = client.post(update,data=reveal,follow_redirects=True)
        self.assertIn(b"1 of 3 revealed",duplicate.data)
        second = client.post(update,data={**reveal,"expected_count":"1"},follow_redirects=True)
        self.assertIn(b"2 of 3 revealed",second.data)
        self.assertIn(b"What to investigate",second.data)
        self.assertNotIn(b"Guided repair",second.data)
        third = client.post(update,data={**reveal,"expected_count":"2"},follow_redirects=True)
        self.assertIn(b"3 of 3 revealed",third.data)
        self.assertIn(b"Guided repair",third.data)
        self.assertIn(b"Start instance",third.data)
        self.assertNotIn(b"Reveal next hint</button>",third.data)
        checked = client.post(update,data={"csrf_token":token,"action":"validate"})
        self.assertIn(b"Resolution checks not yet passed",checked.data)
        restarted = create_app(path).test_client().get(url)
        self.assertEqual(restarted.status_code,200)
        self.assertIn(b"3 of 3 revealed",restarted.data)
        self.assertIn(b"Guided repair",restarted.data)

    def test_v04_stage_e_unhinted_incident_completion_and_ordinary_ticket(self):
        import re
        page=self.client.get("/tickets?env=sandbox")
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data).group(1).decode()
        base=dict(csrf_token=token,title="Unhinted practice",service="EC2",priority="medium",
                  difficulty="Beginner",description="Restore health.",expected_outcome="Pass checks.")
        assigned=self.client.post("/tickets/create?env=sandbox",data={**base,"scenario_key":"ec2-stopped-v1",
                                      "scenario_variant":"alternate"},follow_redirects=True)
        tid=re.search(rb"CLD-[0-9A-F]{12}",assigned.data).group().decode()
        update=f"/tickets/{tid}/update?env=sandbox"
        started=self.client.post(update,data={"csrf_token":token,"action":"start"},follow_redirects=True)
        self.assertIn(b"0 of 3 revealed",started.data)
        iid=re.search(rb'i-[a-f0-9]{17}',started.data).group().decode()
        self.assertEqual(self.client.post(f"/ec2/{iid}?env=sandbox",data={"csrf_token":token,"action":"start"}).status_code,303)
        finished=self.client.post(update,data={"csrf_token":token,"action":"complete","resolution":"Repaired independently"},follow_redirects=True)
        self.assertEqual(finished.status_code,200)
        self.assertIn(b"Verified resolution",finished.data)
        self.assertNotIn(b"Optional troubleshooting hints",finished.data)
        self.assertEqual(self.client.post(update,data={"csrf_token":token,"action":"reveal_hint","expected_count":"0"}).status_code,400)
        ordinary=self.client.post("/tickets/create?env=sandbox",data=base,follow_redirects=True)
        ordinary_id=re.search(rb"CLD-[0-9A-F]{12}",ordinary.data).group().decode()
        regular=self.client.post(f"/tickets/{ordinary_id}/update?env=sandbox",data={"csrf_token":token,"action":"start"},follow_redirects=True)
        self.assertNotIn(b"Optional troubleshooting hints",regular.data)
        self.assertEqual(self.client.post(f"/tickets/{ordinary_id}/update?env=sandbox",
            data={"csrf_token":token,"action":"reveal_hint","expected_count":"0"}).status_code,400)

    def test_v04_stage_f_compact_resolution_feedback(self):
        import re
        page = self.client.get("/tickets?env=sandbox")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
        form = dict(csrf_token=token, title="Versioning feedback test", service="S3",
                    priority="medium", difficulty="Beginner", description="Review protections.",
                    expected_outcome="Enable versioning.", scenario_key="s3-versioning-v1",
                    scenario_variant="default")
        assigned = self.client.post("/tickets/create?env=sandbox", data=form, follow_redirects=True)
        self.assertEqual(assigned.status_code, 200)
        tid = re.search(rb"CLD-[0-9A-F]{12}", assigned.data).group().decode()
        url = f"/tickets/{tid}?env=sandbox"
        update = f"/tickets/{tid}/update?env=sandbox"
        def post(action, **values):
            return self.client.post(update, data=dict(csrf_token=token, action=action, **values),
                                    follow_redirects=True)
        started = post("start")
        self.assertEqual(started.status_code, 200)
        for anchor in (b"ticket-details", b"affected-resources", b"troubleshooting-hints", b"investigation-resolution"):
            self.assertIn(b'href="#' + anchor + b'"', started.data)
            self.assertIn(b'id="' + anchor + b'"', started.data)
        bid = re.search(rb's3-[a-f0-9]{32}', started.data).group().decode()
        mixed = post("validate", resolution="Draft repair")
        self.assertEqual(mixed.status_code, 200)
        self.assertIn(b"Failed checks (1)", mixed.data)
        self.assertIn(b"View passed checks (2)", mixed.data)
        failure, rest = mixed.data.split(b'<details class="validation-passed-checks">', 1)
        self.assertIn(b"Versioning is enabled", failure)
        self.assertIn(b">FAIL</span>", failure)
        self.assertIn(b"Default encryption remains enabled", rest)
        self.assertIn(b"Block public access is enabled", rest)
        self.assertIn(b"Draft repair", mixed.data)
        self.assertNotIn(b"Versioning is enabled", rest)
        self.assertEqual(post("complete", resolution="Premature").status_code, 400)
        configured = self.client.post(f"/s3/{bid}?env=sandbox", data=dict(
            csrf_token=token, action="configure", versioning="Enabled", encryption="SSE-S3",
            block_public_access="on"))
        self.assertEqual(configured.status_code, 303)
        checked = post("validate", resolution="Versioning restored")
        self.assertIn(b"All resolution checks passed", checked.data)
        self.assertNotIn(b"Failed checks (", checked.data)
        self.assertIn(b'<details class="validation-passed-checks">', checked.data)
        self.assertIn(b"View passed checks (3)", checked.data)
        finished = post("complete", resolution="Versioning restored")
        self.assertEqual(finished.status_code, 200)
        historical = self.client.get(url)
        self.assertIn(b"Verified resolution", historical.data)
        self.assertIn(b"Verified at completion", historical.data)
        self.assertIn(b"View passed checks (3)", historical.data)
        self.assertIn(b'<details class="validation-passed-checks">', historical.data)
        self.assertNotIn(b'href="#troubleshooting-hints"', historical.data)
        self.assertNotIn(b"Check resolution</button>", historical.data)
        self.assertEqual(self.client.get(f"/tickets/{tid}?env=corporate").status_code, 404)
