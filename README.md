# Project CloudOps

**A local cloud operations training simulator.**

Project CloudOps is an independent portfolio project for practicing cloud administration, infrastructure troubleshooting, incident management and least-privilege access. It combines familiar cloud service concepts with a ticket-driven workflow, without deploying or connecting to AWS.

Project direction, requirements and hands-on validation: **John Perez**. Implementation developed through an AI-assisted workflow.

**Stable release:** [V1.0.0](https://github.com/jperez08032002-maker/Project-CloudOps-Lab/tree/v1.0.0) · December 13, 2026 · 277 automated Python tests passed on Windows (project-owner confirmed).

This public source distribution starts with the verified V1.0 application. The full development history remains private; the stage records, architecture decisions, and release notes below explain its evolution. This public repository has its own independent Git history.

**License:** [MIT](LICENSE).

## Application preview

![Project CloudOps V1.0 operations overview](docs/screenshots/overview.png)

[**View the screenshot gallery and incident walkthrough**](docs/screenshots.md) — see the six service modules, simulated IAM identities, assignment workflow, a successful EC2 incident resolution and training records.

## What you can practice

| Module | Supported simulation |
| --- | --- |
| S3 — Object storage | Buckets, text objects, versioning, encryption settings, public-access blocking and recovery |
| IAM — Access management | Users, groups, roles, policies, attachments, permission evaluation and scoped ARN assistance |
| EC2 — Compute | Instances, lifecycle, status checks, role association and permission-only S3 access probes |
| VPC — Networking | IPv4 VPCs, subnets, security groups, routes, internet gateways and connectivity evaluation |
| CloudWatch — Monitoring | Synthetic CPU samples, single-sample alarms and application logs |
| CloudTrail — Authorization history | Filtered simulated IAM decisions and event history |

The lab also includes two environments, separate service-module and resource-inventory views with ten-resource pages, local ticket assignment, searchable ticket records, progress tracking, nine curated incident templates with two fixed variations each, optional progressive hints and objective resolution checks.

## Quick start (Windows)

Prerequisites: Python (a version compatible with Flask 3.1; Python 3.12 is a suitable starting point), PowerShell and the application source. Git is required for obtaining updates and optional inbox synchronization. No AWS account, AWS credentials, paid subscription or hosted infrastructure is required.

1. Clone the public source using the HTTPS URL from GitHub’s **Code** menu, or download and extract the source archive for `v1.0.0`. For the exact published V1.0 source, select the `v1.0.0` tag after fetching tags. Earlier development milestones are documented below; historical tags before V1.0 are maintained in the private development repository. Open the project folder (the one containing `app.py`) in VS Code. Run the commands below in a PowerShell terminal in that folder.
2. Create a virtual environment and install dependencies:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

3. Run the automated tests:

   ```powershell
   .\.venv\Scripts\python.exe -m unittest discover -s tests -v
   ```

4. Start the local application:

   ```powershell
   .\.venv\Scripts\python.exe app.py
   ```

5. Open [http://127.0.0.1:5001](http://127.0.0.1:5001). Stop the server with Ctrl+C in the terminal.

The virtual environment does not require activation. SQLite databases and fictional Corporate seed resources are initialized automatically. A fresh installation has no personal tickets or previous investigation history. No inbox is connected until you configure one. Keep the existing ignored `data/` directory when updating; back it up before migrations or any separately approved reset. See the [user guide](docs/user-guide.md) for a first training exercise, backup, upgrade and troubleshooting instructions.

## Training workflow

1. **Choose an environment.** Sandbox starts without the Corporate workloads for free experimentation; Corporate starts with fictional Northstar resources.
2. **Receive a ticket.** In Ticket queue, select **Assign a training ticket** while using `lab-admin`; choose an ordinary ticket or an available incident scenario. Optionally import new assignments from your own private inbox.
3. **Investigate.** Open the ticket and select **Start investigation**. For incident assignments, the application prepares dedicated fixtures only at this step, never at startup or synchronization. Follow the affected-resource links, inspect service state and optionally reveal hints.
4. **Repair and verify.** Make the intended changes through local service controls; use **Check resolution** to evaluate incident outcomes. Incident completion revalidates the actual resource state.
5. **Document.** Save investigation notes and a resolution summary; review previous work in **Training progress**.

Ordinary tickets follow Assigned → In progress → Completed without incident-specific objective checks. A new incident assignment provides further practice; no reset or replay feature is implemented.

## Architecture

```text
Browser (Jinja HTML / CSS / JavaScript)
                 |
         Flask request routing
                 |
    Python service and incident modules
                 |
     +-----------+-----------+
     |                       |
 Sandbox SQLite        Corporate SQLite
```

- `app.py`, `templates/`, `static/` — local web interface, request routing and presentation.
- `src/` — simulated resource providers, IAM evaluation, networking, monitoring, ticketing, incident recipes, validation and optional sync.
- `tests/` — automated service, incident, persistence and Flask integration tests using temporary databases; optional Node.js UI helper tests.
- `docs/` — architecture decisions, scenario catalog, implementation stages and release history.
- `data/` — generated local state; excluded from version control.

See [Architecture](docs/architecture.md) for the provider boundary, environment separation, transaction design and safety model.

## Optional private assignment inbox

The simulator works offline without GitHub after installation. An independently configured private repository may deliver new fictional assignments to the local ticket queue.

[Follow the private inbox setup guide](docs/private-ticket-inbox.md) to create your own repository, configure Git credentials, prepare versioned JSON assignments and synchronize manually. The guide includes fictional examples and the required manifest format.

Sync is opt-in and read-only against the inbox. It validates assignments before import, deduplicates by canonical ID and never uploads local notes, statuses, resources or completed training records. Code updates and assignment synchronization are separate workflows. Creating a copy of the app does not provide access to an existing user's private inbox or AI assistant.

## Validation and release history

- **V0.4.0:** approved stable release — 234 automated Python tests passed on Windows, with manual cross-service and ticket/persistence regression.
- **V0.9 through Stage C:** 252 automated Python tests and the manual interface, naming, ARN and resource-navigation validations passed on Windows, including the search-field Enter-key corrective patch.
- **V0.9 Stage D:** 255 automated Python tests and all five project-presentation and documentation validation checks passed on Windows; see the [Stage D notes](docs/v0.9-stage-d.md).
- **V0.9 Stage E:** separate Cloud resources views, full-inventory filtering and pagination, and clearer ARN preview wording; 261 automated Python tests and all six manual validation checks passed on Windows. See the [Stage E notes](docs/v0.9-stage-e.md).
- **V0.9 Stage F:** all twelve final cross-service and ticket/persistence regression checks passed; scoped repository safety and privacy review identified no release-blocking findings. The project owner confirmed all six final release verification checks, including the full 261-test Windows suite; `v0.9.0` points to the verified stable commit. See the [release notes](docs/v0.9-release-notes.md).
- **V1.0 Stage A:** configurable local learner name; all 273 Windows automated tests and six manual validation checks passed. See [Stage A](docs/v1.0-stage-a.md).
- **V1.0 Stage B:** independent-installation verification and documented inbox examples; all 277 Windows automated tests and six manual checks passed. See [Stage B](docs/v1.0-stage-b.md).
- **V1.0 Stage C:** final review completed with no release-blocking findings within the scoped review. The project owner approved V1.0.0 on December 13, 2026 and confirmed all six final release checks, including all 277 Windows tests. The `v1.0.0` tag was verified at commit `fdec94a`. See [Stage C](docs/v1.0-stage-c.md).

Run the Python test suite above with Flask installed (otherwise integration tests explicitly skip). If Node.js is available, run `node tests/test_ui.js` for optional UI helper assertions. Node is not a runtime dependency.

| Milestone | Status |
| --- | --- |
| V0.1 — Foundation | Complete |
| V0.2 — Cloud resources | [Released](docs/v0.2-release-notes.md) |
| V0.3 — Tickets and tracking | [Released](docs/v0.3-release-notes.md) |
| V0.4 — Incident troubleshooting | [Released](docs/v0.4-release-notes.md) |
| V0.9 — Interface refinement | [Approved release](docs/v0.9-release-notes.md) |
| V1.0 — Initial stable training release | [Approved release](docs/v1.0-release-notes.md) |
| V2.0 — Cloud console modernization and potential local emulator integration | Planned, subject to separate design and approval |

## Safety, privacy and limitations

- This is independent educational software, not affiliated with AWS or an exact reproduction of its console or services.
- All infrastructure and evidence are fictional: no real VMs, network packets, CPU measurements, AWS API calls or AWS charges.
- Simulated permissions cover documented actions and resource scopes only. The identity switcher is a training convenience, not production authentication or multi-tenant isolation.
- The Flask development server binds to loopback. Do not expose it to public networks or enter real employer data.
- Keep databases, personal training PDFs, private assignment manifests, inbox configuration, credentials and logs out of Git. The private inbox should remain separate and private. Do not add tokens to repository URLs.
- Optional GitHub sync requires network access; ordinary application startup and simulated operations do not.
- This is a single-learner application, not an account-management system. V1.0 includes a local learner display name in Settings. The neutral default is Engineer; existing ticket assignees remain unchanged.
- Future emulator integration is not implemented. It would require a separately approved local endpoint, dummy credentials, verified service coverage and no fallback to real AWS.

## Further documentation

- [User guide](docs/user-guide.md)
- [Documentation index](docs/README.md)
- [Architecture decision record](docs/architecture.md)
- [Private ticket inbox setup](docs/private-ticket-inbox.md)
- [Incident scenario catalog](docs/v0.4-stage-b.md)
- [Interface roadmap](docs/v0.9-roadmap.md)
- [V1.0 stabilization roadmap](docs/v1.0-roadmap.md)
- [Public release provenance and validation](docs/public-release.md)

The generic dashboard shell and database patterns were adapted from the author's Project Daily Agent. No personal database, email automation, private configuration or third-party integrations were copied.
