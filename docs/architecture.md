# Architecture decision record 001
Use a modular Flask web app, SQLite for local persistence and a provider interface.

The previous project already uses Flask and SQLite. Keeping them reduces setup and relearning. A browser-only mock could be quick but would require migration of the persisted state and logic later. Our UI is intentionally independent of provider-specific resource APIs.

Flow: browser -> Flask -> provider/database -> Jinja response. The V0.1 provider only supports listing and retrieving resources from SQLite. Future providers will implement compatible service-specific operations and validation; the future emulator is not selected yet.

V0.1 was read-only. V0.2 adds local mutation providers for S3, IAM, EC2, VPC and monitoring. The app binds to loopback, checks permitted hosts and local form tokens, and scopes each request to a simulated environment and identity. Sandbox and Corporate persist in separate SQLite files. S3 deletion reviews are short-lived and single-use, and object deletion verifies the reviewed latest version and versioning mode in the write transaction. The simulated AWS service operations remain offline and have no external API dependencies. Future fault injection must be confined to disposable lab resources. Test data is created only in temporary databases. The simulated identity switcher intentionally permits lab-admin recovery; it is not real authentication or multi-tenant isolation.

For future emulator use, keep incident history in SQLite and let the emulator be the resource source of truth. Test each scenario against both providers where meaningful, rather than assuming real AWS behavior is perfectly replicated.


## V0.3 ticket management

The same local Flask/SQLite architecture now includes the ticket metadata table, additive migrations, a three-state lifecycle and a read-only training progress view. Ticket workflow is intentionally separate from simulated cloud authorization. Existing V0.2 resource databases are preserved; ordinary page navigation and server launch remain offline.

Optional one-way assignment delivery uses a separate private GitHub inbox. Git fetches a shallow snapshot to an isolated temporary bare repository, reads a versioned JSON manifest without checking out or running remote files, validates all entries, then imports only new IDs in a transaction spanning the two local ticket databases. Local statuses, notes, resolutions and simulated resources are never changed by a repeat import or uploaded to GitHub. A local ignored inbox configuration selects the source; the application reuses existing Git credentials, does not store tokens, and continues offline if synchronization fails. The portfolio repository contains only implementation and technical documentation. The identity switcher remains a simulation rather than real authentication.


## V0.4 incident foundation

The incident engine uses the existing two local databases and an additive schema, not an infrastructure reset. Each incident run links to a ticket and a built-in versioned recipe, with a record of its dedicated fixtures. SQLite serializes activation, enforces one unfinished run per environment and one run per ticket, and commits the new fixtures, events and ticket start together. Collisions or partial preparation failures roll back the entire operation. A fixed local registry selects the recipe; no ticket text is executed. Stage A is internal and startup only ensures the schema exists. Later stages integrate validated scenario metadata and read-only outcome checks. Existing standard ticket behavior remains unchanged. No scenario reset or replay is in the approved V0.4 scope.


Stage B separates trusted scenario definitions from the activation transaction. Each of nine versioned recipes has two immutable settings records. The engine validates the recipe and variation, stores the variation additively, creates only new owned fixtures, and retains the original pilot defaults. Test cases exercise faults and repairs via existing service providers against temporary databases. No remote manifest extension, scenario activation route, objective validator, replay or reset is introduced in Stage B.


Stage C adds nullable scenario references to the existing ticket metadata. An explicit ticket start dispatches the stored scenario to the incident builder inside the same SQLite transaction; neither assignment nor inbox sync activates a fault. The optional incident-assignments.json file is fetched alongside the unchanged standard assignments.json from one shallow snapshot, validated and imported atomically across both databases. The ticket detail links to owned fixtures; service-level guards prevent permanent deletion of required active fixtures while retaining repair controls. Standard tickets remain unchanged. Incident completion is blocked until Stage D.

 
Stage D evaluates all nine supported recipes using a consistent read-only SQLite snapshot, with run-owned reference IDs and trusted variant settings. The network simulator shares a pure evaluation function with its audited interactive probe. IAM validation uses the existing policy evaluator on effective attached and inherited documents, without emitting audit events. Incident completion reevaluates under the same BEGIN IMMEDIATE transaction that inserts a verification report, sets the run finished timestamp, stores the resolution and advances the ticket to Completed. No preview or client input can authorize completion. Failed checks do not persist approval or mutate resources. The historical verification record remains read-only even if resources subsequently change. Standard tickets retain their original workflow.

 
Stage E adds a trusted local hint catalog keyed by scenario and fixed variation, using run-owned display names and approved settings. The single additive incident_hint_progress table persists only the count revealed for an active run. Explicit CSRF-protected reveals advance one tier at a time and duplicate/stale requests cannot skip ahead. The returned view contains only revealed content; unrequested hints are not present in HTML. No provider writes, resource events, scoring or additional completion conditions result from hint use. Ordinary tickets and completed historical records have no active hint controls.

Stage F changes only ticket-detail presentation: failed checks remain displayed, passing check rows are grouped in a native collapsed disclosure, and incident-only section links use existing page anchors. The live and recorded validation reports, authorization and persistence semantics do not change.

## V0.9 interface refinement

The existing provider and environment boundaries remain unchanged. Ticket display numbers are allocated through an additive table while canonical ticket IDs and existing ARNs remain intact. Legacy incident labels are presentation aliases only. Native selectors filter locally without replacing the selected canonical value; the ARN helper previews an exact resource scope and inserts it into the policy draft only on explicit request. Local search and preview fields cannot implicitly submit their enclosing forms through Enter. Incident deep links reveal the relevant existing resource. The read-only About page describes the architecture and bounded simulation, using the shared navigation context without reading training records or synchronizing assignments. No new cloud services, external APIs or database migrations are introduced in Stage D.

Stage E serves two distinct read-only Cloud resources views from the same route. Service modules is the default; Inventory filters the complete authorized S3/EC2 resource list by service, canonical or display name, and resource ID before deterministic ten-row pagination. Existing permission checks and region redaction remain in place; each page and resource link preserves environment and identity. The ARN preview receives a clearer label and presentation, but uses the same canonical selection and insertion logic. No schema or provider changes are needed.


## V1.0 learner preference and independent installations

An installation has one local learner display preference shared by Sandbox and Corporate. The file `data/learner-settings.json` is bounded, validated and ignored by Git. Only the lab-admin training control may save it through the existing POST token and identity/environment checks, using an atomic replacement; missing or invalid settings fall back to Engineer. This is a presentation preference, not an authentication or authorization identity. New local assignments and each validated inbox batch snapshot the current name into existing ticket metadata. Earlier assignees remain unchanged. No ticket schema modification or data reset is needed. Separate checkouts with separate data directories provide independent local state; selecting a Git branch alone does not isolate ignored files.
