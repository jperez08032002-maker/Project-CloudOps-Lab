"""Project CloudOps — local-only training portal."""
import secrets
from src.incidents import setup_incidents, get_incident, incident_context, SCENARIOS
from src.incident_validation import preview, completed_report
from src.incident_hints import hint_view, reveal_next_hint
from src.ticket_sync import SyncError, sync_tickets, sync_summary
from flask import Flask, abort, flash, g, redirect, render_template, request, url_for
from src.database import events
from src.learner import load_learner_name, save_learner_name, NAME_LIMIT
from src.environments import ENVIRONMENTS, setup_environments
from src.s3 import StorageProvider, StorageError, REGIONS, ENCRYPTIONS
from src.iam import IAM, IAMError, ADMIN, ACTIONS, setup_iam, statement, bucket_arn, object_arn
from src.dashboard import summarize
from src.training_progress import summarize_training
from src.review import DeletionReviews
from src.ticketing import TicketStore, TicketError, TicketNotFound, setup_tickets, SERVICES, PRIORITIES, DIFFICULTIES, STATUS_LABELS
from src.arn_picker import arn_choices
from src.ticket_numbers import setup_ticket_numbers
from src.resource_names import LegacyResourceNames
from src.presentation import pacific_time, paginate_tickets, inventory_page, INVENTORY_SERVICES
from src.ec2 import Compute, ComputeError, setup_ec2, TYPES, IMAGES, OPERATIONS, role_arn

from src.networking import Network, NetworkError, setup_networking
from src.network_actions import READ_ACTIONS, WRITE_ACTIONS

from src.monitoring import Monitoring, MonitoringError, setup_monitoring, audit_history
from src.monitoring import READ_ACTIONS as MONITOR_READ, WRITE_ACTIONS as MONITOR_WRITE

VERSION = "1.0.0"

def create_app(database_path=None, *, sync_on_start=False):
    app = Flask(__name__)
    app.secret_key = secrets.token_bytes(32)
    app.jinja_env.filters["pacific_time"] = pacific_time
    app.config["TRUSTED_HOSTS"] = ["localhost", "127.0.0.1"]
    app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
    paths = setup_environments(database_path)
    for env, path in paths.items():
        setup_iam(path, corporate=env == "corporate")
        setup_ec2(path, corporate=env == "corporate")
        setup_networking(path, corporate=env == "corporate")
        setup_monitoring(path, corporate=env == "corporate")
        setup_tickets(path)
        setup_incidents(path)
    setup_ticket_numbers(paths)
    if sync_on_start:
        try:
            print(sync_summary(sync_tickets(paths)), flush=True)
        except SyncError as exc:
            print(f"Ticket sync unavailable: {exc} Continuing offline.", flush=True)
    token = secrets.token_urlsafe(32)
    reviews = DeletionReviews()
    app.config["SESSION_COOKIE_SAMESITE"] = "Strict"

    @app.before_request
    def environment():
        g.environment = request.args.get("env", "sandbox")
        if g.environment not in paths:
            abort(400, "Unknown environment")
        g.database_path = paths[g.environment]
        g.provider = StorageProvider(g.database_path)
        g.iam = IAM(g.database_path)
        g.compute = Compute(g.database_path)
        g.network = Network(g.database_path)
        g.monitor = Monitoring(g.database_path)
        g.ticket_store = TicketStore(g.database_path, paths=paths)
        g.resource_names = LegacyResourceNames(g.database_path)
        g.actor = request.args.get("actor", ADMIN)
        if not g.iam.actor_exists(g.actor):
            abort(400, "Unknown simulated identity in this environment")
        if request.method == "POST" and request.endpoint is not None:
            if request.args.get("env") is None or request.form.get("csrf_token") != token:
                abort(400, "Invalid or missing local form token/environment")
            if request.form.get("actor", ADMIN) != g.actor:
                abort(400, "Form identity does not match active simulated identity")

    @app.template_filter("resource_label")
    def resource_label(value):
        return g.resource_names.label(value)

    @app.template_filter("hint_names")
    def hint_names(value):
        return g.resource_names.hint_text(value)

    @app.after_request
    def local_browser_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    def lab_url(endpoint, **kwargs):
        kwargs.setdefault("env", g.environment)
        kwargs.setdefault("actor", g.actor)
        return url_for(endpoint, **kwargs)

    def permits(action, resource="*"):
        return g.iam.decision(g.actor, action, resource) == "allow"

    class Denied(Exception):
        pass

    def require(action, resource="*"):
        decision = g.iam.decision(g.actor, action, resource)
        g.iam.audit(g.actor, action, resource, decision)
        if decision != "allow":
            raise Denied(f"Access Denied — {g.actor}: {action} on {resource} ({decision}).")

    @app.errorhandler(Denied)
    def access_denied(exc):
        return render_template("denied.html", active="", error=str(exc)), 403

    @app.context_processor
    def common():
        return {"version": VERSION, "environment": g.environment, "actor": g.actor,
                "actors": [i for i in g.iam.identities() if i["kind"] != "group"],
                "environments": ENVIRONMENTS, "lab_url": lab_url, "csrf_token": token,
                "permits": permits, "ticket_status_labels": STATUS_LABELS,
                "learner_name": load_learner_name(paths["sandbox"])}

    def visible_resources():
        allowed = {"S3": permits("s3:ListAllMyBuckets"), "EC2": permits("ec2:DescribeInstances")}
        return [r for r in g.provider.list_resources() if allowed.get(r["service"], False)]

    @app.get("/")
    def dashboard():
        resources = visible_resources()
        queue = g.ticket_store.list()
        return render_template("dashboard.html", active="dashboard",
                               stats=summarize(resources, queue), resources=resources, tickets=queue)

    @app.get("/resources")
    def resources():
        view = request.args.get("view", "services")
        if view not in ("services", "inventory"):
            abort(400, "Unknown resource view.")
        if view == "services":
            return render_template("resources.html", active="resources", view=view)
        visible = visible_resources()
        filters = {key: request.args.get(key, "") for key in ("search", "service")}
        try:
            rows, pagination = inventory_page(visible, **filters, requested_page=request.args.get("page", "1"),
                                              label=g.resource_names.label)
        except ValueError as exc:
            abort(400, str(exc))
        return render_template("resources.html", active="resources", view=view, resources=rows,
                               filters=filters, pagination=pagination, total=len(visible),
                               inventory_services=INVENTORY_SERVICES)

    @app.route("/s3", methods=["GET", "POST"])
    def storage():
        error = None
        if request.method == "POST":
            try:
                name = request.form.get("name", "")
                require("s3:CreateBucket", bucket_arn(name))
                bid = g.provider.create_bucket(name, request.form.get("region", ""))
                flash("Bucket created successfully.", "success")
                return redirect(lab_url("bucket", bucket_id=bid), code=303)
            except StorageError as exc:
                error = str(exc)
        listed = permits("s3:ListAllMyBuckets")
        # A write-only identity can still submit creation; listing is a distinct permission.
        if request.method == "GET" and g.actor != ADMIN:
            g.iam.audit(g.actor, "s3:ListAllMyBuckets", "*", g.iam.decision(g.actor,"s3:ListAllMyBuckets","*"))
        return render_template("s3.html", active="resources", buckets=g.provider.list_buckets() if listed else [],
                               listed=listed, regions=REGIONS, error=error), 400 if error else 200

    @app.route("/s3/<bucket_id>", methods=["GET", "POST"])
    def bucket(bucket_id):
        resource = g.provider.get_resource(bucket_id)
        if resource is None or resource["service"] != "S3":
            abort(404)
        arn = bucket_arn(resource["name"])
        error = None

        def deletion_review(action, field, target, title, description, detail=None, snapshot=None):
            # A review is short-lived and single-use, scoped to the exact target.
            scope = (g.environment, g.actor, bucket_id, action, target)
            supplied = request.form.get("delete_confirmation")
            if supplied is not None:
                valid, original_snapshot = reviews.consume(supplied, scope)
                if not valid:
                    abort(400, "Invalid or expired deletion confirmation. Return to the bucket and review again.")
                return None, original_snapshot
            proof = reviews.issue(scope, snapshot)
            return render_template("delete_review.html", active="resources", bucket=resource,
                                   delete_action=action, target_field=field, target=target,
                                   review_title=title, description=description, detail=detail,
                                   delete_confirmation=proof), None
        if request.method == "POST":
            try:
                form = request.form
                action = form.get("action")
                if action == "configure":
                    requested = {"versioning": form.get("versioning"), "encryption": form.get("encryption"),
                                 "block_public_access": form.get("block_public_access") == "on"}
                    # The combined configuration form performs three simulated write actions.
                    mapping = {"versioning":"s3:PutBucketVersioning","encryption":"s3:PutEncryptionConfiguration",
                               "block_public_access":"s3:PutBucketPublicAccessBlock"}
                    for field in requested:
                        require(mapping[field], arn)
                    g.provider.configure(bucket_id, **requested)
                elif action == "put":
                    key = form.get("key", "")
                    require("s3:PutObject", object_arn(resource["name"], key))
                    g.provider.put_object(bucket_id, key, form.get("content", ""))
                elif action == "delete_object":
                    key = form.get("key", "")
                    require("s3:DeleteObject", object_arn(resource["name"], key))
                    review, snapshot = deletion_review(action, "key", key, "Delete object",
                        "This removes the current object. With versioning enabled it adds a delete marker; without versioning it may permanently remove the object.",
                        snapshot=g.provider.deletion_snapshot(bucket_id, key))
                    if review is not None:
                        return review
                    g.provider.delete_object(bucket_id, key, expected_snapshot=snapshot)
                elif action == "delete_version":
                    version_id = form.get("version_id", "")
                    version = next((v for v in g.provider.versions(bucket_id) if v["version_id"] == version_id), None)
                    if version is None:
                        abort(404)
                    require("s3:DeleteObjectVersion", object_arn(resource["name"], version["object_key"]))
                    review, _ = deletion_review(action, "version_id", version_id, "Permanently delete version",
                        "This permanently removes the selected version or delete marker. Verify the version ID and object key before confirming.",
                        detail=("Object key", version["object_key"]))
                    if review is not None:
                        return review
                    g.provider.delete_version(bucket_id, version_id)
                elif action == "delete_bucket":
                    require("s3:DeleteBucket", arn)
                    review, _ = deletion_review(action, None, bucket_id, "Delete empty bucket",
                        "This permanently removes the simulated bucket. The bucket must be empty, including all versions and delete markers.")
                    if review is not None:
                        return review
                    g.provider.delete_bucket(bucket_id)
                    flash("Bucket deleted successfully.", "success")
                    return redirect(lab_url("storage"), code=303)
                else:
                    abort(400)
                flash({
                    "configure": "Bucket configuration saved.",
                    "put": "Object written successfully.",
                    "delete_object": "Object deleted successfully.",
                    "delete_version": "Object version or delete marker removed.",
                }[action], "success")
                return redirect(lab_url("bucket", bucket_id=bucket_id), code=303)
            except StorageError as exc:
                error = str(exc)
        # Listing a bucket, viewing configuration, and reading object data are separate permissions.
        can_list = permits("s3:ListBucket", arn)
        can_versions = permits("s3:ListBucketVersions", arn)
        if request.method == "GET" and g.actor != ADMIN:
            for list_action in ("s3:ListBucket", "s3:ListBucketVersions"):
                g.iam.audit(g.actor,list_action,arn,g.iam.decision(g.actor,list_action,arn))
        config_read = {field: permits(action, arn) for field, action in {
            "versioning": "s3:GetBucketVersioning", "encryption": "s3:GetEncryptionConfiguration",
            "block_public_access": "s3:GetBucketPublicAccessBlock"}.items()}
        raw = g.provider.versions(bucket_id) if can_list or can_versions else []
        latest = {}
        for version in raw:
            latest.setdefault(version["object_key"], version)
        def redact(v, action):
            copy = dict(v)
            copy["read_allowed"] = permits(action, object_arn(resource["name"], v["object_key"]))
            if not copy["read_allowed"]:
                copy["content"] = ""
            return copy
        objects = [redact(v,"s3:GetObject") for v in latest.values() if not v["delete_marker"]] if can_list else []
        versions = [redact(v,"s3:GetObjectVersion") for v in raw] if can_versions else []
        resource["region"] = resource["region"] if permits("s3:GetBucketLocation",arn) else "Restricted"
        # Do not send config from denied fields to the browser.
        resource["configuration"] = {k:v for k,v in resource["configuration"].items() if config_read[k]}
        return render_template("bucket.html", active="resources", bucket=resource,
                               versions=versions, objects=objects, encryptions=ENCRYPTIONS, error=error,
                               can_list=can_list, can_versions=can_versions, config_read=config_read,
                               bucket_arn=arn), 400 if error else 200

    def available_roles():
        return [i["name"] for i in g.iam.identities() if i["kind"] == "role"
                and permits("iam:PassRole", role_arn(i["name"]))]

    @app.route("/ec2", methods=["GET","POST"])
    def ec2_page():
        require("ec2:DescribeInstances")
        error = None
        if request.method == "POST":
            try:
                f = request.form
                require("ec2:RunInstances")  # simplified launch authorization at *
                role = f.get("role") or None
                if role:
                    require("iam:PassRole", role_arn(role))
                iid = g.compute.launch(f.get("name",""),f.get("region",""),f.get("instance_type",""),
                                       f.get("image",""),role)
                flash("Instance launched successfully.", "success")
                return redirect(lab_url("instance_page", instance_id=iid),code=303)
            except ComputeError as exc:
                error = str(exc)
        return render_template("ec2.html",active="resources",instances=g.compute.list_instances(),
                               types=TYPES,images=IMAGES,regions=REGIONS,roles=available_roles(),error=error), 400 if error else 200

    @app.route("/ec2/<instance_id>", methods=["GET","POST"])
    def instance_page(instance_id):
        require("ec2:DescribeInstances")
        try:
            vm = g.compute.get(instance_id)
        except ComputeError:
            abort(404)
        error = None
        probe = None
        if request.method == "POST":
            f = request.form
            op = f.get("action")
            try:
                if op in OPERATIONS:
                    require(OPERATIONS[op],vm["arn"])
                    if op == "terminate" and f.get("confirm") != "yes":
                        raise ComputeError("Confirm termination first.")
                    g.compute.transition(instance_id,op)
                elif op == "role":
                    role = f.get("role") or None
                    if not role and not vm["role"]:
                        raise ComputeError("No IAM role is associated.")
                    action = ("ec2:ReplaceIamInstanceProfileAssociation" if vm["role"] else "ec2:AssociateIamInstanceProfile") if role else "ec2:DisassociateIamInstanceProfile"
                    require(action,vm["arn"])
                    if role:
                        require("iam:PassRole",role_arn(role))
                    g.compute.change_role(instance_id,role)
                elif op == "probe":
                    # Permission-only training feature, not an EC2 API operation.
                    require("s3:ListAllMyBuckets")
                    if vm["role"]:
                        require("iam:PassRole",role_arn(vm["role"]))
                    probe = g.compute.test_s3(instance_id,f.get("bucket",""),f.get("key",""),f.get("s3_action",""))
                else:
                    abort(400)
                if op != "probe":
                    flash({
                        "start": "Instance started successfully.",
                        "stop": "Instance stopped successfully.",
                        "reboot": "Instance rebooted successfully.",
                        "terminate": "Simulated instance terminated.",
                        "role": "IAM role association saved.",
                    }[op], "success")
                    return redirect(lab_url("instance_page",instance_id=instance_id),code=303)
            except ComputeError as exc:
                error = str(exc)
        return render_template("instance.html",active="resources",vm=vm,roles=available_roles(),
                               buckets=g.provider.list_buckets() if permits("s3:ListAllMyBuckets") else [],
                               probe=probe,error=error, network_visible=all(permits(a) for a in READ_ACTIONS),
                               assignment=g.network.assignment(instance_id) if all(permits(a) for a in READ_ACTIONS) else None),400 if error else 200

    @app.route("/vpc", methods=["GET", "POST"])
    def network_page():
        # Combined inventory intentionally requires the same wildcard Describe grants.
        for action in READ_ACTIONS:
            if not permits(action):
                require(action)
        error = None
        result = None
        if request.method == "POST":
            f = request.form
            op = f.get("action")
            try:
                if op == "probe":
                    result = g.network.probe(f.get("source"), f.get("destination"),
                                             f.get("protocol"), f.get("port"), f.get("internet_ip"), actor=g.actor)
                elif op in WRITE_ACTIONS:
                    require(WRITE_ACTIONS[op])
                    message = g.network.mutate(op, f)
                    flash(message, "success")
                    return redirect(lab_url("network_page"), code=303)
                else:
                    abort(400)
            except NetworkError as exc:
                error = str(exc)
        return render_template("networking.html", active="resources", network=g.network.inventory(),
                               regions=REGIONS, result=result, error=error), 400 if error else 200

    @app.route("/iam", methods=["GET","POST"])
    def iam_page():
        # This combined management page loads four inventories; require all four list actions.
        for action in ("iam:ListUsers","iam:ListGroups","iam:ListRoles","iam:ListPolicies"):
            if not permits(action):
                require(action)
        error = None
        if request.method == "POST":
            f = request.form
            op = f.get("action")
            try:
                if op == "create_identity":
                    kind = f.get("kind","")
                    if kind not in ("user","group","role"):
                        raise IAMError("Invalid identity type.")
                    require("iam:Create" + kind.title())
                    g.iam.create_identity(f.get("name",""),kind)
                elif op == "delete_identity":
                    name = f.get("name","")
                    kind = next((i["kind"] for i in g.iam.identities() if i["name"] == name),None)
                    if not kind:
                        raise IAMError("Identity not found.")
                    if name == g.actor:
                        raise IAMError("Switch to lab-admin before deleting the active identity.")
                    require("iam:Delete" + kind.title())
                    g.iam.delete_identity(name)
                elif op == "delete_policy":
                    require("iam:DeletePolicy")
                    g.iam.delete_policy(f.get("name",""))
                elif op in ("create_policy","update_policy","visual_policy"):
                    require("iam:CreatePolicyVersion" if op == "update_policy" else "iam:CreatePolicy")
                    raw = statement(f.get("effect"),f.getlist("actions"),f.get("resource","")) if op == "visual_policy" else f.get("document","")
                    g.iam.save_policy(f.get("name",""),raw,update=op=="update_policy")
                elif op in ("attach","detach"):
                    identity = f.get("identity","")
                    kind = next((i["kind"] for i in g.iam.identities() if i["name"] == identity),None)
                    if not kind:
                        raise IAMError("Identity not found.")
                    require("iam:" + op.title() + kind.title() + "Policy")
                    g.iam.attach(identity,f.get("policy",""),remove=op=="detach")
                elif op in ("join","leave"):
                    require("iam:AddUserToGroup" if op=="join" else "iam:RemoveUserFromGroup")
                    g.iam.membership(f.get("user",""),f.get("group",""),remove=op=="leave")
                else:
                    abort(400)
                message = {
                    "create_identity": "IAM identity created successfully.",
                    "delete_identity": "IAM identity deleted successfully.",
                    "delete_policy": "IAM policy deleted successfully.",
                    "create_policy": "IAM policy created successfully. It is not attached to any identity yet.",
                    "visual_policy": "IAM policy created successfully. It is not attached to any identity yet.",
                    "update_policy": "IAM policy updated successfully.",
                    "attach": "IAM policy attached successfully.",
                    "detach": "IAM policy detached successfully.",
                    "join": "User added to group.",
                    "leave": "User removed from group.",
                }[op]
                if op in ("create_policy", "visual_policy", "update_policy", "delete_policy"):
                    message += " Policy: " + g.resource_names.label(f.get("name", ""))
                elif op in ("attach", "detach"):
                    message += " " + g.resource_names.label(f.get("policy", "")) + (" → " if op == "attach" else " from ") + g.resource_names.label(identity) + "."
                flash(message, "success")
                return redirect(lab_url("iam_page"),code=303)
            except IAMError as exc:
                error = str(exc)
        identities = g.iam.identities()
        return render_template("iam.html",active="iam_page",identities=identities,
                               policies=g.iam.policies(),attachments=g.iam.attachments(),memberships=g.iam.memberships(),
                               actions=ACTIONS, arn_options=arn_choices(visible_resources(), identities, label=g.resource_names.label),error=error,
                               failed_action=request.form.get("action") if error else None,
                               failed_name=request.form.get("name") if error else None,
                               draft=request.form if error else {}), 400 if error else 200

    def render_ticket_queue(error=None, *, creation_error=False):
        filters = {key: request.args.get(key, "") for key in
                   ("search", "status", "service", "priority", "difficulty")}
        try:
            results, total = g.ticket_store.catalog(**filters)
        except TicketError as exc:
            results, total = [], len(g.ticket_store.list())
            error = str(exc)
        results, pagination = paginate_tickets(results, request.args.get("page", "1"))
        return render_template("tickets.html", active="ticket_queue", tickets=results, pagination=pagination,
                               services=SERVICES, priorities=PRIORITIES, difficulties=DIFFICULTIES,
                               filters=filters, total=total, error=error,
                               scenario_options=SCENARIOS, creation_error=creation_error), 400 if error else 200

    @app.get("/tickets")
    def ticket_queue():
        return render_ticket_queue()

    def render_ticket_detail(ticket_id, error=None, *, validation=None, resolution_draft=""):
        try:
            ticket = g.ticket_store.get(ticket_id)
        except TicketNotFound:
            abort(404)
        run = get_incident(g.database_path, ticket_id)
        if run and run["finished_at"] and validation is None:
            validation = completed_report(g.database_path, ticket_id)
        affected = []
        for fixture in run["resources"] if run else []:
            # Avoid revealing implementation-only root-cause details such as
            # the specific deny policy or original/delete-marker version IDs.
            kind, rid = fixture["kind"], fixture["resource_id"]
            link = {
                "S3": lambda: lab_url("bucket", bucket_id=rid),
                "EC2": lambda: lab_url("instance_page", instance_id=rid),
                "IAMUser": lambda: lab_url("iam_page", _anchor="resource-" + rid),
                "IAMRole": lambda: lab_url("iam_page", _anchor="resource-" + rid),
                "VPC": lambda: lab_url("network_page", _anchor="resource-" + rid),
                "Subnet": lambda: lab_url("network_page", _anchor="resource-" + rid),
                "SecurityGroup": lambda: lab_url("network_page", _anchor="resource-" + rid),
                "RouteTable": lambda: lab_url("network_page", _anchor="resource-" + rid),
                "CloudWatchAlarm": lambda: lab_url("monitoring", view="cloudwatch", _anchor="resource-" + rid),
            }.get(kind)
            if link:
                affected.append({**fixture, "url": link()})
        return render_template("ticket_detail.html", active="ticket_queue", ticket=ticket,
                               incident=bool(ticket["scenario_key"] or run), affected=affected,
                               requirements=incident_context(run), error=error, validation=validation,
                               guidance=hint_view(g.database_path, ticket_id) if run and not run["finished_at"] else None,
                               resolution_draft=resolution_draft), 400 if error else 200

    @app.get("/tickets/<ticket_id>")
    def ticket_detail(ticket_id):
        return render_ticket_detail(ticket_id)

    @app.post("/tickets/sync")
    def sync_ticket_queue():
        if g.actor != ADMIN:
            raise Denied("Access Denied — ticket synchronization is a lab-admin training control.")
        try:
            counts = sync_tickets(paths)
        except SyncError as exc:
            return render_ticket_queue(f"Ticket sync unavailable: {exc} Local tickets remain available.")
        flash(sync_summary(counts), "success")
        return redirect(lab_url("ticket_queue"), code=303)

    @app.post("/tickets/create")
    def create_ticket():
        # Ticket training controls are deliberately separate from simulated AWS IAM.
        if g.actor != ADMIN:
            raise Denied("Access Denied — ticket assignment is a lab-admin training control.")
        try:
            ticket_id = g.ticket_store.create(**{field: request.form.get(field, "") for field in
                                    ("title", "description", "priority", "service", "difficulty", "expected_outcome",
                                     "scenario_key", "scenario_variant")})
        except TicketError as exc:
            return render_ticket_queue(str(exc), creation_error=True)
        flash("Ticket assigned successfully.", "success")
        return redirect(lab_url("ticket_detail", ticket_id=ticket_id), code=303)

    @app.post("/tickets/<ticket_id>/update")
    def update_ticket(ticket_id):
        # The learner owns the training workflow across simulated IAM identities.
        action = request.form.get("action", "")
        try:
            if action == "reveal_hint":
                g.ticket_store.get(ticket_id)
                reveal_next_hint(g.database_path, ticket_id, request.form.get("expected_count", ""))
                return redirect(lab_url("ticket_detail", ticket_id=ticket_id, _anchor="troubleshooting-hints"), code=303)
            if action == "validate":
                g.ticket_store.get(ticket_id)  # preserve 404 for other environments
                validation = preview(g.database_path, ticket_id)
                return render_ticket_detail(ticket_id, validation=validation,
                                            resolution_draft=request.form.get("resolution", "")[:4000])
            g.ticket_store.update(ticket_id, action,
                                  notes=request.form.get("notes", ""),
                                  resolution=request.form.get("resolution", ""))
        except TicketNotFound:
            abort(404)
        except TicketError as exc:
            validation = None
            if action == "complete":
                try:
                    ticket = g.ticket_store.get(ticket_id)
                    if ticket["status"] == "in_progress" and get_incident(g.database_path, ticket_id):
                        validation = preview(g.database_path, ticket_id)
                except TicketError:
                    pass
            return render_ticket_detail(ticket_id, str(exc), validation=validation,
                                        resolution_draft=request.form.get("resolution", "")[:4000])
        flash({"start": "Ticket is now In progress.",
               "save_notes": "Investigation notes saved.",
               "complete": "Ticket completed successfully."}[action], "success")
        return redirect(lab_url("ticket_detail", ticket_id=ticket_id), code=303)

    @app.route("/monitoring", methods=["GET","POST"])
    def monitoring():
        trail_allowed = permits("cloudtrail:LookupEvents")
        watch_allowed = all(permits(a) for a in MONITOR_READ)
        view = request.args.get("view", "cloudtrail" if trail_allowed or not watch_allowed else "cloudwatch")
        if view not in ("cloudwatch","cloudtrail"):
            abort(400)
        error = None
        if view == "cloudtrail":
            if not trail_allowed:
                require("cloudtrail:LookupEvents")
            if request.method == "POST":
                abort(400)
            filters = {k:request.args.get(k,"") for k in ("service","identity","result")}
            try:
                audit = audit_history(g.database_path,filters["service"],filters["identity"],filters["result"])
            except MonitoringError as exc:
                audit, error = [], str(exc)
            return render_template("monitoring.html",active="monitoring",view=view,events=events(g.database_path),
                                   audit=audit,filters=filters,error=error,trail_allowed=trail_allowed,
                                   watch_allowed=watch_allowed),400 if error else 200
        for action in MONITOR_READ:
            if not permits(action):
                require(action)
        if request.method == "POST":
            form = request.form
            op = form.get("action")
            if op not in MONITOR_WRITE:
                abort(400)
            require(MONITOR_WRITE[op])
            try:
                if op == "sample":
                    # Training-only control: reserved to the recovery identity.
                    if g.actor != ADMIN:
                        raise MonitoringError("Only lab-admin can record synthetic samples.")
                    g.monitor.sample(form.get("instance_id"),form.get("cpu"))
                elif op == "alarm":
                    g.monitor.save_alarm(form.get("name"),form.get("instance_id"),form.get("threshold"))
                else:
                    g.monitor.delete_alarm(form.get("name"))
                flash({"sample":"Simulated CPU sample recorded.","alarm":"CPU alarm saved.","delete_alarm":"CPU alarm deleted."}[op],"success")
                return redirect(lab_url("monitoring",view="cloudwatch"),code=303)
            except MonitoringError as exc:
                error = str(exc)
        instances, alarms, logs = g.monitor.snapshot()
        return render_template("monitoring.html",active="monitoring",view=view,instances=instances,alarms=alarms,
                               logs=logs,error=error,trail_allowed=trail_allowed,watch_allowed=watch_allowed),400 if error else 200

    @app.get("/progress")
    def progress():
        progress_data = summarize_training(g.ticket_store.list())
        return render_template("progress.html", active="progress", progress=progress_data)

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        error = None
        status = 200
        if request.method == "POST":
            if g.actor != ADMIN:
                raise Denied("Access Denied — learner settings are a lab-admin training control.")
            try:
                save_learner_name(paths["sandbox"], request.form.get("display_name", ""))
            except ValueError as exc:
                error, status = str(exc), 400
            except OSError:
                error, status = "Learner settings could not be saved. Check local data directory access and try again.", 500
            else:
                flash("Learner display name saved.", "success")
                return redirect(lab_url("settings"), code=303)
        return render_template("settings.html", active="settings", error=error, name_limit=NAME_LIMIT), status

    @app.get("/about")
    def about():
        return render_template("about.html", active="about")

    @app.get("/health")
    def health():
        g.provider.list_resources()
        return {"status": "ok", "mode": "simulation", "version": VERSION, "environment": g.environment}

    return app

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Run the local Project CloudOps training lab.")
    parser.add_argument("--sync-tickets", action="store_true", help="Retrieve new private inbox assignments before serving.")
    args = parser.parse_args()
    create_app(sync_on_start=args.sync_tickets).run(host="127.0.0.1", port=5001, debug=False)
