# Project CloudOps user guide

Project CloudOps is a local, single-learner training application. No AWS account, AWS credentials, private assignment inbox or paid infrastructure is needed to try the simulator.

## Install and start (Windows)

1. Install Python and, if you plan to clone the repository or use assignment synchronization, Git. Python 3.12 is a suitable starting point for the supplied requirements. Use PowerShell in a terminal such as VS Code.
2. Obtain the source for the version you intend to use. If cloning, copy the HTTPS URL from the repository's Code menu, replace the URL placeholder and run:

   ```powershell
   git clone "YOUR-APPLICATION-REPOSITORY-HTTPS-URL" Project-CloudOps
   Set-Location .\Project-CloudOps
   git fetch --tags origin
   ```

   For the public V1.0 release, use `git switch --detach v1.0.0` (after fetching tags), or stable main for current stable source and documentation. The public history begins at V1.0; older release tags are retained in the private development history only. A source archive downloaded from an approved public tag is also sufficient; extract it and open its project directory without the Git commands.
3. In the directory containing `app.py` and `requirements.txt`, create your environment, install dependencies and run the tests:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe -m unittest discover -s tests -v
   ```

   Package installation may use the internet. The full test suite must run with Flask installed; Flask integration skips are not full acceptance. Node.js is optional for the additional `node tests/test_ui.js` checks.
4. Start the application:

   ```powershell
   .\.venv\Scripts\python.exe app.py
   ```

   Open [http://127.0.0.1:5001](http://127.0.0.1:5001). Keep the terminal open while working. Stop the application with Ctrl+C. Do not expose the development server to a public network.

## Learner personalization (V1.0)

New installations default to Engineer. To personalize the application, select lab-admin, open **Settings** in the Workspace navigation, enter a printable learner display name of 1–60 characters and select **Save learner name**. Overview reflects the new name in both environments; subsequent local and inbox assignments use it. Previously assigned tickets retain their stored assignee even after the name changes. The preference is installation-local in `data/learner-settings.json`, ignored by Git; missing or malformed configuration falls back to Engineer. It is included in a full data directory backup. This display preference does not rename or authenticate simulated IAM identities. V0.9.0 does not include Settings.

## First local training exercise

This example uses the V0.9 and V1.0 interface and a built-in Corporate resource. It does not change infrastructure or require an inbox.

1. Select **Corporate** in the environment selector. Confirm the active simulated identity is **lab-admin** (choose it and select **Switch identity** if required).
2. Open **Ticket queue → Assign a training ticket**. Fill the form:

   | Field | Example input |
   | --- | --- |
   | Ticket title | Inspect backup bucket protection |
   | Service | S3 |
   | Priority | Medium |
   | Difficulty | Beginner |
   | Incident description | Review the fictional backup bucket configuration. |
   | Expected outcome | Record the current versioning, encryption and public-access-block settings. |

   Leave **Incident scenario (optional)** on **Standard ticket (no scenario)**. Select **Assign ticket**. V0.9 uses a fixed demonstration label, Engineer John. V1.0 uses the configured learner name or the neutral default.
3. Open the newly created ticket by clicking its linked title/INC number and select **Start investigation**. The status changes to **In progress**.
4. Go to **Cloud resources → Service modules → Open S3**. Open the **northstar-backups** bucket and inspect its protection settings. Do not change them for this exercise.
5. Return to **Ticket queue**, open the ticket, enter what you observed in **Investigation notes**, and select **Save investigation notes**. Enter a **Resolution summary** describing your completed review, then select **Complete ticket** and confirm. Standard tickets record your work but do not automatically verify resource state.
6. Open **Training progress** to inspect the completed record and saved notes. Switch to Sandbox to see a separate environment's records.

To practice a fault instead, select a matching service, a supported **Scenario template** and a **Scenario variation** under **Incident scenario (optional)** when assigning a new ticket. Start investigation to prepare the dedicated lab resources. Use the ticket's affected-resource links and optional hints; repair the simulated fault, select **Check resolution**, and complete only after all required checks pass. Do not change unrelated resources to pass a check. There can be one unfinished incident run per environment. Future practice uses a new assignment rather than resetting an existing run.

For optional AI-assisted or instructor-generated assignments, use the [private inbox guide](private-ticket-inbox.md). That repository is independent of the application source.

## Update an existing installation

These instructions apply to a Git checkout. Do not mix unpublished development code with important training data; use a separate checkout and disposable databases to evaluate a candidate.

1. Stop all application server processes using this installation (Ctrl+C in their terminals). In the project folder, inspect the working tree:

   ```powershell
   git status --short
   git branch --show-current
   ```

   If there are tracked changes, review and preserve them before switching branches or tags. Do not use a hard reset or clean command to discard unknown files.
2. Back up the **entire** ignored data directory to a new sibling folder, not the application or inbox repository. Run these commands with the server stopped, for an existing installation with a data directory:

   ```powershell
   $backup = Join-Path (Split-Path -Parent (Get-Location).Path) ("CloudOps-data-backup-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
   Copy-Item -LiteralPath .\data -Destination $backup -Recurse -ErrorAction Stop
   Get-ChildItem -LiteralPath $backup
   ```

   Confirm the backup contains both databases, `cloudops-v02-sandbox.db` and `cloudops-v02-corporate.db`, and any optional local configuration you expect. Keep it private. Back up the entire directory rather than selecting individual SQLite files.
3. Fetch the release metadata with `git fetch --tags origin`. Once an approved release exists, switch to the exact stable tag listed in its release notes (for example, `git switch --detach v1.0.0` for the public V1.0 release). A tag checkout is appropriate for running a stable version, not for developing new features. Do not select an unpublished tag.
4. Install the release's requirements in the existing virtual environment and run the full Python suite before starting the server. On startup the application initializes any additive schema updates. Preserve the data directory in place. Check the version on Overview or About, and confirm the expected resource inventory and ticket records in both environments.
5. Normal startup is local. Do not intentionally synchronize until you have checked your inbox configuration and are ready to import new assignments.

If a migration or startup fails, stop the server and preserve the affected data directory separately. Use the previous release source with its matching verified pre-upgrade backup in a separate checkout to recover; do not assume an older version supports a newer database. Never replace current data with a backup while the app is running. A backup recovery is not a ticket reset.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Python or the virtual environment is not found | Run `py --version` and confirm the terminal is in the project directory. Recreate the virtual environment if missing, then install requirements. |
| Flask import error | Run the requirements installation using `.\.venv\Scripts\python.exe`; use that same interpreter for tests and startup. |
| Port 5001 already in use | Stop the previous CloudOps server in its terminal; do not terminate an unrelated process blindly. |
| A record appears missing | Check Sandbox versus Corporate, active simulated identity and the current catalog/inventory filters. Use the technical ticket ID to search if needed. |
| IAM AccessDenied | Review the active simulated identity, attached/inherited policies, action, exact resource ARN and explicit Deny. Creating a policy does not attach it. |
| ARN preview changed but the policy field did not | Select **Insert ARN** to fill Resource ARN explicitly; **Copy ARN** copies the displayed value. Neither action creates a policy. |
| Ticket sync unavailable | Local assignments still work. Follow the [private inbox guide](private-ticket-inbox.md) for configuration, Git access and valid manifest examples. |

Use fictional training data only. Keep the application local, preserve existing records when updating, and never commit databases, credentials, private assignment manifests or personal PDFs.
