"""Optional progressive guidance generated from trusted local incident metadata.

The catalog is not part of the remote assignment format. Only explicitly
revealed hints are returned to the ticket view. Reveals are local training
metadata, never a resource operation, score, requirement or authorization.
"""
from types import MappingProxyType

from .database import connect
from .scenarios import IncidentError, SCENARIOS


TITLES = ("Where to look", "What to investigate", "Guided repair")


def _versioning(n, s):
    retain = (" Keep the retained backup/check.txt version intact." if s["initial_versioning"] == "Suspended" else "")
    return (
        (f"Open {n['backups']} from Affected resources. Review Bucket configuration.",
         "Compare the storage protection settings with the expected outcome."),
        ("Versioning protects earlier object versions. Disabled and Suspended are not equivalent to Enabled.",
         "Inspect Versioning, Default encryption and Block public access." + retain),
        ("In Bucket configuration, select Enabled under Versioning. Keep Default encryption enabled and Block public access checked.",
         "Click Save configuration. Do not delete or replace any retained versions." + retain,
         "Return to the ticket and select Check resolution."),
    )


def _recovery(n, s):
    key = s["key"]
    return (
        (f"Open {n['archive']} from Affected resources. Compare Current objects with All versions and delete markers.",),
        (f"Look for {key} in All versions and delete markers. Inspect View version content on the retained version.",
         "A delete marker can hide a versioned object without erasing its content. Do not create a replacement."),
        (f"In All versions and delete markers, find {key} · Delete marker. Click Permanently delete version on the marker row only.",
         "On Confirm deletion, verify the target is the delete marker and click Confirm deletion. Do not remove the original version.",
         f"In Current objects, verify {key} and its original content. Keep bucket protection enabled, then return to the ticket and select Check resolution."),
    )


def _compute(n, s, *, stopped):
    name = n[s["purpose"]]
    remedy = "Start instance" if stopped else "Reboot instance"
    return (
        (f"Open {name} from Affected resources. Review Instance details and Status checks.",),
        (("A stopped instance cannot pass its running health checks. Compare the current state with the requested state."
          if stopped else "A running instance can still fail its Instance status check. Compare the System status check with the Instance status check; this recipe models a transient guest fault."),
         "Inspect Instance actions, but do not terminate the instance."),
        (f"Under Instance actions, select {remedy} on {name}.",
         "Confirm Instance details shows RUNNING and both System status check and Instance status check show PASSED.",
         "Return to the ticket and select Check resolution."),
    )


def _stopped(n, s):
    return _compute(n, s, stopped=True)


def _status(n, s):
    return _compute(n, s, stopped=False)


def _write(n, s, *, deny=False, role=False):
    identity = n["app-role" if role else "developer"]
    bucket = n["application-logs"]
    prefix = s["prefix"]
    arn = f"arn:aws:s3:::{bucket}/{prefix}/*"
    policy_name = identity + "-fix"
    where = (
        f"Open {n['application']} from Affected resources. Under IAM role association, inspect the current IAM role."
        if role else f"Open IAM and inspect Policy attachments for {identity}."
    )
    second = (
        f"In Monitoring → CloudTrail, under CloudTrail — Authorization history, filter Identity to {identity} and Service to s3. Select Apply filters.",
        ("Look for explicit deny on s3:PutObject. In IAM → Policies, inspect the attached policies; an explicit Deny overrides an Allow."
         if deny else f"Look for implicit deny on s3:PutObject. Inspect attached policies for {identity}; a matching Allow must cover the target bucket and {prefix}/*."),
        "Use the exact incident identity and target bucket, not an administrator or a different resource."
    )
    if deny:
        steps = (
            "Switch to lab-admin if necessary. Open IAM → Policy attachments.",
            f"Find the exact attachment {identity} → {n['write-restriction']}. Select Detach and confirm. Do not delete the policy or detach the existing Allow or read policy.",
            "Return to the ticket and select Check resolution. Approved writes must succeed while outside-scope writes and object deletion remain denied.",
        )
    else:
        steps = (
            "Switch to lab-admin if necessary. Open IAM → Create visual policy (the Create policy — visual builder section).",
            f"Enter Policy name: {policy_name} (choose a unique name if it already exists). Effect: Allow. Expand Actions — Select actions and select only s3:PutObject.",
            f"Enter Resource ARN exactly: {arn}. Alternatively use Resource ARN helper, choose {bucket} — specific object or prefix, enter {prefix}/* in Object key or prefix pattern, then select Use generated ARN.",
            "Click Create visual policy.",
            f"In Policy attachments, choose Identity: {identity}. Choose Policy: the policy you just created. Click Attach policy. Leave the existing read policy attached.",
        )
        if role:
            steps += (
                f"Open {n['application']}. Under IAM role association, verify Current IAM role is {identity}; if needed select it under IAM role and click Save IAM role.",
                f"In Test S3 access, choose Bucket: {bucket}, Object key: {prefix}/incident.log, S3 action: s3:PutObject. Click Test S3 access. This is a permission-only probe.",
            )
        steps += ("Return to the ticket and select Check resolution. Avoid broad grants and preserve denied access outside the approved prefix.",)
    return ((where, "Review the authorization evidence for the requested write without modifying unrelated resources."), second, steps)


def _missing(n, s):
    return _write(n, s)


def _deny(n, s):
    return _write(n, s, deny=True)


def _role(n, s):
    return _write(n, s, role=True)


def _vpc(n, s):
    port = s["port"]
    return (
        (f"Open the incident VPC from Affected resources. Use Connectivity simulator to compare {n['client']} and {n['server']}.",),
        (f"In Connectivity simulator choose Source: {n['client']}, Destination: {n['server']}, Protocol: TCP, Destination port: {port}. Select Test connectivity.",
         f"Inspect the failing check, then review Inbound rules on {n['server-sg']}. Compare with the existing TCP 80 rule."),
        (f"Open Security groups and locate {n['server-sg']}. Expand Add inbound rule.",
         f"Set Protocol: TCP; Start port: {port}; End port: {port}; Source CIDR: 10.42.1.0/24. Click Add inbound rule.",
         "Preserve the TCP 80 rule and private network assignments. Do not open All traffic, 0.0.0.0/0 or add an internet route.",
         "Repeat Test connectivity for the same endpoints and port; verify ALLOWED. Return to the ticket and select Check resolution."),
    )


def _alarm(n, s):
    threshold, cpu = s["required_threshold"], s["cpu"]
    return (
        (f"Open Monitoring → CloudWatch and inspect {n['monitor']} under CloudWatch — EC2 metrics, then find {n['cpu-alarm']} under CPU alarms.",),
        (f"Compare the current synthetic CPU reading with the alarm threshold and the approved value of {threshold}%.",
         "An alarm in this simulator is ALARM when CPU is at or above its threshold. A low threshold can cause an alarm even if the instance is healthy."),
        (f"Under CPU alarms locate {n['cpu-alarm']} and expand Edit alarm. Keep EC2 instance set to {n['monitor']}.",
         f"Set CPU threshold (%) to {threshold} and click Save alarm. Verify the alarm state is OK and preserve the synthetic CPU value of {cpu}%.",
         f"If you previously changed or cleared the sample, restore {cpu}% using Training controls — synthetic metrics → CPU utilization (%) → Record CPU sample for that same instance.",
         "Return to the ticket and select Check resolution."),
    )


HINTS = MappingProxyType({
    "s3-versioning-v1": _versioning,
    "s3-recovery-v1": _recovery,
    "iam-missing-write-v1": _missing,
    "iam-explicit-deny-v1": _deny,
    "ec2-stopped-v1": _stopped,
    "ec2-status-check-v1": _status,
    "vpc-ingress-v1": _vpc,
    "cloudwatch-threshold-v1": _alarm,
    "multiservice-ec2-s3-v1": _role,
})


def _active(conn, ticket_id):
    return conn.execute("""
        SELECT r.*, COALESCE(h.revealed_count,0) AS revealed_count
        FROM incident_runs r JOIN tickets t ON t.id=r.ticket_id
        LEFT JOIN incident_hint_progress h ON h.run_id=r.id
        WHERE r.ticket_id=? AND r.finished_at IS NULL AND t.status='in_progress'
    """, (ticket_id,)).fetchone()


def _available(conn, run):
    names = {row["purpose"]: row["display_name"] for row in conn.execute(
        "SELECT purpose,display_name FROM incident_resources WHERE run_id=?", (run["id"],))}
    try:
        settings = SCENARIOS[run["scenario_key"]].variants[run["scenario_variant"]]
        content = HINTS[run["scenario_key"]](names, settings)
    except KeyError:
        raise IncidentError("Guidance is unavailable for this incident.") from None
    return tuple({"title": title, "steps": steps} for title, steps in zip(TITLES, content, strict=True))


def hint_view(path, ticket_id):
    """Return only already-revealed content, so hidden tiers never enter HTML."""
    with connect(path) as conn:
        conn.execute("BEGIN")
        run = _active(conn, ticket_id)
        if not run:
            return None
        try:
            available = _available(conn, run)
        except IncidentError:
            return None
        count = run["revealed_count"]
        return {"count": count, "total": len(available), "hints": available[:count]}


def reveal_next_hint(path, ticket_id, expected_count):
    """Advance one tier, with stale form submissions unable to skip a tier."""
    if not isinstance(expected_count, str) or expected_count not in ("0", "1", "2"):
        raise IncidentError("Reveal one hint at a time using the current ticket page.")
    expected_count = int(expected_count)
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = _active(conn, ticket_id)
        if not run:
            raise IncidentError("Hints are available only for an active incident.")
        total = len(_available(conn, run))
        current = run["revealed_count"]
        if expected_count > current:
            raise IncidentError("Reveal hints in order from the current ticket page.")
        if expected_count < current or current == total:
            return current
        count = current + 1
        conn.execute("""INSERT INTO incident_hint_progress(run_id,revealed_count) VALUES (?,?)
            ON CONFLICT(run_id) DO UPDATE SET revealed_count=excluded.revealed_count""",
            (run["id"], count))
        return count
