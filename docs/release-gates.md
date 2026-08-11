# Release gates

`python -m invst.release.verify_gates --all` records automated tests, lint, type, schema, and no-close checks. A zero exit means the automated checks ran successfully; it does not imply production approval.

`python -m invst.release.verify_gates --all --require-human-approvals` remains non-zero until an authorized release process supplies and validates the human sign-offs. This repository intentionally does not manufacture those approvals.

`python -m invst.release.build_evidence_bundle` writes a secret-free bundle under `artifacts/release-evidence/latest`, including dependency, schema, migration, prompt, gate, and pending-human evidence.
