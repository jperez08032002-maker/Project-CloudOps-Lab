# Project CloudOps V1.0 — Application gallery

[Back to the project README](../README.md)

These screenshots were captured by the project owner during a local demonstration of the V1.0 release. The example uses fictional Northstar infrastructure and a demonstration incident assigned to the default learner, Engineer. No production systems or real AWS services are involved. Some views are shown in separate captures to preserve readability on a laptop display.

## Operations overview

The home page brings together the environment and simulated identity selector, service access, resource counts and ticket metrics. Sandbox starts without the Corporate workloads and provides a safe environment for experimentation. Corporate provides preconfigured fictional resources for more structured operational practice.

![Operations overview showing Sandbox, local simulation status, and dashboard metrics](screenshots/overview.png)

The development roadmap distinguishes completed releases from future plans. V2.0 remains a separate proposed development effort.

![Overview resource and ticket panels with the development roadmap](screenshots/roadmap.png)

## Cloud service modules

The resource workspace provides access to six simulated service modules. Service navigation and the searchable inventory are separate views.

![S3, IAM, EC2, VPC, CloudWatch and CloudTrail service modules](screenshots/service-modules.png)

## Identity and access management

The IAM workspace organizes policy creation, attachments, group membership and identity management into expandable sections. The figures below show an initially empty Sandbox IAM workspace and the preconfigured Corporate users, group and role, respectively.

![Sandbox IAM workspace showing policy and identity management sections](screenshots/iam-workspace.png)

![Corporate simulated identities grouped into users, groups and roles](screenshots/corporate-identities.png)

## Incident management

The ticket queue supports local ticket assignment and optional read-only synchronization from a separately configured private GitHub inbox. The ticket catalog supports filtering by status, service, priority and difficulty.

![Optional GitHub assignment inbox control](screenshots/assignment-inbox.png)

![Ticket catalog showing the fictional INC0001 assignment](screenshots/ticket-catalog.png)

## Example incident: unavailable EC2 worker

**1. Assignment.** The learner receives a fictional availability incident with a description and expected outcome. Starting the investigation prepares the incident-specific resources.

![Assigned incident INC0001 with the incident description and expected outcome](screenshots/assigned-incident.png)

**2. Investigation and validation.** The learner identifies a stopped EC2 instance, starts it through the simulated service controls, records investigation notes, and checks the required resource state. The example passed all three resolution checks before completion.

![Investigation notes, successful three-of-three resolution validation, and resolution summary](screenshots/resolution-validation.png)

**3. Completion.** The application rechecks the incident state when the ticket is completed. The completed status and success message confirm that the demonstration incident was accepted.

![Completed INC0001 incident with the ticket completion success message](screenshots/completed-incident.png)

## Training progress

The training progress page tracks assignments and recorded resolutions by service and difficulty. Expandable historical records provide access to timestamps and saved notes. These examples were captured before the demonstration incident was completed, so they show one assigned ticket and zero completed tickets. The figures describe local training activity, not an assessment or certification of AWS skills.

![Training progress showing assignment counts and service-level progress](screenshots/training-progress.png)

![Training records and difficulty breakdown](screenshots/training-records.png)

---

For installation and a first exercise, see the [user guide](user-guide.md). For simulation boundaries, local data storage and design rationale, see the [architecture documentation](architecture.md).
