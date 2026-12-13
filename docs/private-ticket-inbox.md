# Create your own private ticket inbox

Project CloudOps can receive fictional training assignments from a separate GitHub repository. This is optional: you can also use **Ticket queue → Assign a training ticket** locally without GitHub. No AWS account or hosted service is needed. The application's code repository and your private ticket inbox should be separate. This guide uses placeholders, not any existing personal training inbox or credentials.

## 1. Create the inbox repository

In your own GitHub account, create a new repository named `Project-CloudOps-Inbox` (or another name you prefer). Set its visibility to **Private**, initialize it with a README, and ensure the branch is named `main`. Do not fork or copy someone else's private inbox. Limit access to authorized assignment authors and learners. Keep the repository private even if you later share the application code.

In the root of the inbox's main branch, create a UTF-8 file named exactly `assignments.json`. Commit this initial content:

```json
{
  "schema_version": 1,
  "tickets": []
}
```

This empty file is required even if you only use incident assignments. You can edit the files in GitHub or using your own local Git checkout.

## 2. Add an example assignment

Replace the empty tickets array with this fictional example (use your own new ID and UTC assignment timestamp):

```json
{
  "schema_version": 1,
  "tickets": [
    {
      "id": "PT-000000000001",
      "environment": "corporate",
      "title": "Inspect backup bucket protection",
      "description": "Review the fictional backup bucket's protection settings.",
      "priority": "medium",
      "service": "S3",
      "difficulty": "Beginner",
      "expected_outcome": "Record versioning and encryption settings.",
      "assigned_at": "2026-01-01T00:00:00+00:00"
    }
  ]
}
```

Commit to the inbox's `main` branch. Each new assignment needs a unique canonical ID: `PT-` followed by exactly 12 uppercase hexadecimal characters (0–9, A–F). Do not reuse IDs across files or environments. Stored transport IDs are independent of the short INC display numbers assigned by the local simulator. Keep PT IDs in both manifests; use a new canonical ID for every new assignment. Use these field values:

- Environment: `corporate` or `sandbox`.
- Priority: `low`, `medium`, `high`, or `critical`.
- Service: `S3`, `IAM`, `EC2`, `VPC`, `CloudWatch`, `CloudTrail`, or `Multi-service`.
- Difficulty: `Beginner`, `Intermediate`, or `Advanced`.
- Timestamp: UTC in the form `YYYY-MM-DDTHH:MM:SS+00:00`.

The title, description and expected outcome must be nonempty and within 120, 4000 and 2000 characters respectively. Do not add a status, notes or arbitrary fields. Both manifests combined may contain at most 200 assignments and 512 KiB. Replace illustrative timestamps and choose new IDs for real assignments in your own simulator.

### Optional incident assignments

For a ticket that prepares a local fault when the learner selects **Start investigation**, add a separate `incident-assignments.json` file on `main`. Use the same schema with two extra fields per ticket, `scenario_key` and `scenario_variant`. Match the service to the scenario and use an allowed variation from the [scenario catalog](v0.4-stage-b.md) (contains repair details). Keep `assignments.json` present. Importing the ticket does not activate its fault. For example, a fictional stopped-worker incident can use the following complete optional manifest:

```json
{
  "schema_version": 1,
  "tickets": [
    {
      "id": "PT-000000000002",
      "environment": "corporate",
      "title": "Investigate an unavailable worker",
      "description": "The operations team reports that a simulated worker is unavailable.",
      "priority": "medium",
      "service": "EC2",
      "difficulty": "Beginner",
      "expected_outcome": "Restore running state and healthy status checks.",
      "assigned_at": "2026-01-01T00:00:00+00:00",
      "scenario_key": "ec2-stopped-v1",
      "scenario_variant": "default"
    }
  ]
}
```

## 3. Confirm Git access on your computer (Windows)

After installing the application according to the main README and launching it once, stop the server with Ctrl+C. Open its folder in VS Code and select a PowerShell terminal. Run:

```powershell
git --version
```

Replace the two placeholders with your **own** GitHub account and inbox repository name in this command:

```powershell
git ls-remote https://github.com/YOUR-ACCOUNT/YOUR-PRIVATE-INBOX.git refs/heads/main
```

Allow Git Credential Manager to authenticate through its normal sign-in process if prompted. A successful result contains a commit hash and `refs/heads/main`. If access fails, check your account, repository permissions and branch name before proceeding. The application will not open an interactive Git sign-in prompt during synchronization.

## 4. Connect your local simulator

In the application folder (not the inbox checkout), write the inbox URL into the local configuration after replacing both placeholders:

```powershell
Set-Content -Path .\data\ticket-inbox-url.txt -Value "https://github.com/YOUR-ACCOUNT/YOUR-PRIVATE-INBOX.git" -Encoding ascii
```

The URL must use HTTPS, end in `.git` and contain no credentials. The `data/` directory is ignored by Git; never commit this configuration or a token, password, database or employer information. Keep authentication in your Git credential manager.

Start the normal local app:

```powershell
.\.venv\Scripts\python.exe app.py
```

Open http://127.0.0.1:5001. Select **Corporate**, confirm the active simulated identity is **lab-admin**, open **Ticket queue**, find **GitHub assignment inbox**, and select **Sync tickets**. A new Corporate assignment should appear in the **Ticket catalog**. Select **Sandbox** for Sandbox assignments. Sync again: the same ID must not be duplicated. Alternatively, on an intentional startup sync, run:

```powershell
.\.venv\Scripts\python.exe app.py --sync-tickets
```

## 5. Assign more tickets and keep the inbox private

A human instructor can add assignments, or an AI assistant with authorized access to *your* inbox can write new fictional assignments on request. Access must be configured separately; copying CloudOps does not provide access to any existing ticket-maker session or private repository. A new assignment is a new record with a new ID; commit it to main, then synchronize from the learner's app.

V1.0 uses the installation’s learner display name from Settings for newly imported records, without adding an assignee field to the manifest or altering any existing ticket. V0.9 uses its original fixed demonstration label.

Sync is read-only: it shallow-fetches the inbox into a temporary Git repository, validates the two manifests, and imports only new IDs into the correct local databases. No application code is fetched into the working tree, no remote ticket content is executed, no local progress or notes are uploaded, and removing or editing a previously imported assignment does not modify its local record. Keep enough space in your manifests; only prune old entries after confirming intended learners have imported them. The application cannot independently verify the GitHub repository's visibility: keeping it private is the owner's responsibility.

If a sync fails, check the local URL file, Git authentication, internet connection, the `main` branch, and both JSON files. Invalid manifests reject the batch before adding any tickets. Ordinary startup and navigation work offline without a configured inbox, and a failed optional startup sync does not prevent local use.

## Optional AI-assisted assignment workflow

No AI integration or paid AI service is required by the application. If using an assistant to draft assignments, provide the schema and supported scenario keys from this guide, together with the desired difficulty, service and environment. For example:

> Draft one fictional Project CloudOps EC2 incident assignment for Corporate, beginner difficulty and medium priority. Use the schema-version-1 incident manifest format shown in this guide and the supported ec2-stopped-v1 scenario with the alternate variant. Provide a new unused PT ID (exactly 12 uppercase hexadecimal digits after PT-) and a UTC timestamp in the documented format. Describe the symptom and expected outcome without revealing the repair steps. Return only JSON. Do not include real infrastructure, credentials, personal data or unsupported fields.

Review the proposed JSON before adding the record to the appropriate existing manifest. Confirm the ID is unused across both files and environments, the fields and scenario match the application, and the existing records have been preserved. Commit to your private inbox, then select **Sync tickets** in your simulator. An assistant with individually authorized repository access may prepare the change directly; review it before publication. Without repository access, you can paste the approved JSON into GitHub yourself. Never supply a private access token in a prompt or manifest.
