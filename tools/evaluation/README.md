# Evaluation data validator

Implements EVAL-02 of the [90-day plan](../../docs/ROADMAP_90_DAYS.md) for the
[Evaluation Specification v0.1](../../docs/EVALUATION_V0_1.md). Requires Python 3.9+ and Git for optional source checks.

## Install and run

From the repository root, create an isolated environment and install the pinned dependencies:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r tools/evaluation/requirements.txt
.venv/bin/python tools/evaluation/validate.py docs/evaluation/v0.1/manifest.example.json \
  --attempts docs/evaluation/v0.1/attempts.example.json --json
.venv/bin/python -m unittest discover -s tools/evaluation/tests -v
```

The unchanged synthetic examples pass structural and cross-file checks. They do not resolve to real source or
evidence, and cannot pass the publication guard:

```bash
.venv/bin/python tools/evaluation/validate.py docs/evaluation/v0.1/manifest.example.json \
  --attempts docs/evaluation/v0.1/attempts.example.json --publication --json
```

The second invocation intentionally exits **1**. Exit codes are **0** for the requested checks passing, **1** for
data/verification failures, and **2** for unreadable, ambiguous or malformed input (or invalid CLI arguments).
JSON mode emits one report on stdout. Schema diagnostics give paths/constraints rather than echoing input values.

## Separate verification stages

| Stage | Checks | Boundary |
| --- | --- | --- |
| `inputs` | UTF-8 JSON; duplicate keys, NaN/Infinity and malformed documents rejected | JSON with overflowed numeric literals is also rejected by schema validation |
| `schema` | Bundled Draft 2020-12 schemas, exact version, required fields, strict unknown-field checks and types | Data references never select or download a schema |
| `consistency` | IDs/references, complete Cartesian slot schedule, comparison profiles, source identities, binary outcomes, single retry chains, timestamps and digest binding | Does not run cases or recompute statistics |
| `sources` | Optional local Git commit resolution and pinned `task.toml` name, timeout, network and GPU-tier checks | Does not execute task code, fetch commits, inspect arbitrary operation enforcement or authenticate model/container providers |
| `evidence` | Optional local hashes for declared condition snapshots and attempt artifacts; contained file paths | File integrity does not prove a run's authenticity, the verifier's verdict, calibration, retention or disclosure approval |
| `publication_prerequisites` | Non-example identities, complete scored coverage, active archive declaration, and explicit source/evidence checks passing | EVAL-02 input prerequisites only; final release gates remain separate |

Optional checks are `not_requested` unless selected. A selected check that cannot run after an earlier failure is
`not_checked`, never `passed`. Every report retains **`release_approval: not_evaluated`**, including a successful
`--publication` check. Statistical results, split/claim validity, calibration, independent reproduction,
retention/disclosure review and final release approval still require their implementation and review work items.

## Local source and evidence checks

```bash
.venv/bin/python tools/evaluation/validate.py /path/to/manifest.json \
  --attempts /path/to/attempts.json \
  --source-repo /path/to/pinned-git-clone \
  --evidence-root /path/to/staged-evidence \
  --evidence-map /path/to/evidence-map.json \
  --publication --json
```

Source commits must already exist in the clone, with cases at `tasks/<slug>/task.toml`. The checker reads Git objects
without replacement refs, disables lazy/network fetching and ignores ambient Git repository overrides. It parses
TOML as data; it does not run a reference solution, verifier, hook or simulator.
The manifest's agent timeout and network must match the pinned task exactly. Container digests are checked as
identities, not fetched or inspected.

Evidence references can use `artifact:relative/path.bin`, resolved beneath `--evidence-root`. To preserve a frozen
manifest containing public or private URIs, supply an **offline cache map** instead of rewriting its references:

```json
{
  "https://storage.example.org/release/snapshot.bin": "snapshots/snapshot.bin",
  "https://storage.example.org/release/attempt-1.txt": "attempts/attempt-1.txt"
}
```

Each referenced file must exist and match its declared SHA-256. Absolute paths, traversal (including encoded
traversal), and symlinks escaping the root are rejected. Unmapped network/file URIs are verification failures;
the checker never downloads them. The optional map needs an explicit root. Unhashed references such as review
documents and archive locations are not silently treated as byte-verified evidence.

## Versioned data formats

Schemas are in [schemas/v0.1](schemas/v0.1/). Their stable IDs are
`urn:robotics-bench:evaluation:0.1.0:{common,manifest,attempts}`. They resolve only through a bundled offline registry.

The [manifest example](../../docs/evaluation/v0.1/manifest.example.json) and
[attempt-ledger example](../../docs/evaluation/v0.1/attempts.example.json) are compatibility fixtures. The ledger binds
to the SHA-256 of the **exact manifest bytes**, including whitespace; reserializing a frozen manifest changes this
binding. Publish a new identity for changes rather than mutating a scored campaign.

- `kind` is `synthetic-example` or `benchmark-release`. The latter identifies an experiment definition, not a
  publication decision. Non-example revisions/digests cannot use zero pins or unresolved labels.
- A manifest contains one comparison group and budget profile. System/case/attempt overrides, when present, must
  match that group. Omitted optional override fields inherit the manifest; they are not proof of actual runner behavior.
- `sampling.planned_slots` must contain exactly one cell for every system × case × condition × repeat. Conditions
  are scoped by case; repeated condition names across different cases are allowed. `slot_count`, if supplied, must match.
- A rolling model alias needs `api_endpoint`, an ordered `execution_window` after freeze, and
  `comparison_group.provisional: true`; all of its recorded attempts must stay within that window.
- `budgeted-adaptation` additionally quantifies `target_data_bytes`, `training_compute_sec`,
  `adaptation_wall_time_sec` and `engineering_time_sec`. Zero-shot allows no target-task data/updates/training compute.
- Each slot has one original attempt. Only `invalid_infrastructure` may be replaced, with an independent review,
  the same cell/source/budget, serial timestamps, a bounded chain and the frozen scheduling window. Chains cannot
  fork or cycle, and a scored outcome cannot be retried. File order cannot select a better outcome.
- Every scheduled slot needs a ledger record. An unresolved infrastructure or `not_run` slot is valid pilot
  accounting but blocks publication prerequisites. `not_run` has null timestamps/reward; scored attempts need binary
  reward and a `verifier-output` artifact. Unknown usage/cost stays null with a reason; a measured cost needs dated pricing.
- `expected_accounting` is allowed only as a synthetic fixture annotation. It is not read as an authoritative score,
  confidence interval or approval. This tool reports coverage, not the EVAL-06 aggregate or statistical intervals.

New required fields, meanings or accepted versions need matching schema, specification, tests and implementation
changes. Keep these platform checks separate from task-admission checks.

## CI

The [Evaluation Validator workflow](../../.github/workflows/evaluation-validator.yml) runs unit/integration/CLI tests
and checks the synthetic examples on Python 3.9 and 3.13. It uses plain `pull_request`, a read-only token, no repository
secrets and no model/GPU calls. It is a platform test workflow, not a new static check on contributed tasks.
