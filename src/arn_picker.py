"""Policy authoring hints only; the existing IAM evaluator remains authoritative."""
from .iam import bucket_arn
from .ec2 import instance_arn, role_arn


def arn_choices(resources, identities, *, label=lambda name: name):
    """One entry per visible resource; S3 scope is chosen independently in the UI."""
    choices = [{"label": "All resources (*) — broad scope", "arn": "*", "kind": "fixed", "service": "all"}]
    for resource in resources:
        name = resource["name"]
        if resource["service"] == "S3":
            choices.append({"label": label(name), "arn": bucket_arn(name), "kind": "bucket", "service": "S3"})
        elif resource["service"] == "EC2":
            choices.append({"label": f'{label(name)} · {resource["id"]}',
                            "arn": instance_arn(resource["region"], resource["id"]), "kind": "fixed", "service": "EC2"})
    for identity in identities:
        if identity["kind"] == "role":
            choices.append({"label": label(identity["name"]), "arn": role_arn(identity["name"]),
                            "kind": "fixed", "service": "IAM"})
    return choices
