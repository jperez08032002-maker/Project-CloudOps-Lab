# Public source distribution — V1.0.0

Project direction, requirements and hands-on validation: John Perez. Implementation developed through an AI-assisted workflow.

The owner approved V1.0.0 on December 13, 2026 and confirmed all six final release checks, including all 277 Python tests on Windows. This public repository starts with the approved V1.0 source snapshot under the [MIT license](../LICENSE). The private development tag `v1.0.0` resolves to commit `fdec94ad47cfc4df9978685a96405e23a416d8d4`. Public history is independent and starts at V1.0 to preserve private development metadata; the private release and its earlier tags remain unchanged.

The snapshot was checked against all 114 tracked files in the approved private release before publication preparation. Changes for public distribution are confined to documentation and licensing: application code, templates, browser scripts, test suite and requirements are identical to the verified release. The public README and user guide describe the public tag; historical stage notes describe earlier private development events, not public Git refs.

## Verification scope

- The owner confirmed the full 277-test final Windows suite and release checks on the approved code.
- For the public source snapshot, the development workspace reran the available core tests, UI helper assertions and compilation. Flask integration tests are skipped when Flask is unavailable; a full local run requires installed requirements.
- The original private development repository and private assignment inbox are not part of the public distribution. Personal tickets, databases, settings, inbox URLs, credentials, logs and private PDFs are excluded. A fresh install creates its own fictional local data.

## How the project evolved

See the [documentation index](README.md), [architecture record](architecture.md), [V0.9 interface roadmap](v0.9-roadmap.md) and [V1.0 stabilization roadmap](v1.0-roadmap.md). The versioned stage notes document requirements, implementation decisions, regression checks and owner acceptance. Future versions are developed and validated in private before approved source updates are published.

The application is a local educational simulator, not a cloud-hosted service or full AWS emulator. Users can create local tickets and configure their own separate private assignment repository via the [inbox guide](private-ticket-inbox.md). No personal inbox access or AI assistant session is bundled.
