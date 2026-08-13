# Deep Agents local demo

This adapter exposes the Invst alert-tracing runtime as a LangGraph graph for the archived
`deep-agents-ui` debugger. The UI sees durable outer steps only: Supervisor case creation,
Deep Agent Activation, QueryAction/QueryAttempt/Receipt, Wakeup barriers, deterministic
conclusion verification, and the final report.

The model still does not receive shell, filesystem, database-write, generic subagent, or free
memory authority. External evidence reads are executed by the host-owned QueryWorker.

## Start

Requirements: Python 3.13, `uv`, Docker or a compatible PostgreSQL, Node.js, and Yarn 1.x.

```powershell
.\scripts\start-demo.ps1 -Mode auto
```

The script clones the pinned upstream UI, applies and SHA-256 verifies the tracked
`demo-ui-overrides/` Workbench overlay, downloads the pinned demo scenario, applies PostgreSQL
migrations, and starts:

- LangGraph API: `http://127.0.0.1:2024`
- Deep Agents UI: `http://127.0.0.1:3000`
- Assistant ID: `alert_tracing`

Stop it with:

```powershell
.\scripts\stop-demo.ps1
```

## Default scenario

The default scenario is `agentcyberrange-range6`, a read-only projection of AgentCyberRange
PostExploitBench Range-6.

It models a multi-host, multi-subnet post-exploitation investigation:

```text
external attacker
  -> 1_halo
  -> 3_confluence
  -> GitLab credential
  -> 4_gitlab
  -> 6_kod
  -> /tmp/range6_user_shell_marker
```

The local deployment downloads and verifies only the files needed for safe read-only scenario
projection: `README.md`, `challenge.json`, Docker Compose topology files, `rangectl.env`, and
`LICENSE`. The upstream exploit `writeup.md` is intentionally not required because Windows
security tooling may classify it as potentially unwanted content and the demo does not execute
live attacks.

To prepare the dataset directly:

```powershell
.\scripts\setup-demo-dataset.ps1 -Scenario agentcyberrange-range6
```

The old Splunk service-path scenario remains available:

```powershell
.\scripts\setup-demo-dataset.ps1 -Scenario splunk-first-time-windows-service
$env:INVST_DEMO_SCENARIO = "splunk-first-time-windows-service"
```

## DEDALE 2.51 GiB pressure scenario

The switchable `dedale-apt-2.5g` profile downloads seven pinned CC BY 4.0 archives from
`doi:10.57745/Y5JLDG` (2,694,422,441 compressed bytes), verifies their published MD5 values plus
locally recorded SHA-256 values, and streams supported records into gzip-JSONL partitions keyed by
`source/date/host`. Raw archives and generated partitions remain under Git-ignored `.demo/`.
If a trusted mirror becomes available, set `INVST_DEDALE_MIRROR_ROOT` to its directory URL; the
preparer still rejects every object whose pinned byte size or MD5 differs from the official record.

```powershell
.\scripts\setup-demo-dataset.ps1 -Scenario dedale-apt-2.5g
.\scripts\start-demo.ps1 -Mode deepseek -Scenario dedale-apt-2.5g -NoBrowser
```

This is the provider-backed autonomous path. The model creates each InvestigationIntent at runtime;
the deterministic compiler freezes it, the QueryWorker performs real gzip partition I/O, and only
Receipt-bound canonical evidence can reach the final report. `-Mode offline` remains an isolated
protocol regression fixture and is not a provider capability result.

The local DEDALE launcher disables the aggregate Token termination budget with
`INVST_DEMO_DISABLE_TOKEN_BUDGET=true`. Token usage remains audited. The Agent continues through
new Intent/query/review rounds while the canonical investigation tree still contains `OPEN` or
`PLANNED` gaps. Conclusion additionally requires a connected Receipt-backed graph path. Read-only
scope, query/scan limits, model-step limits, tool-call limits, and per-Activation wall time remain
bounded so an invalid loop cannot run without any operational guard.

If port 5432 is already owned by another PostgreSQL installation, use an isolated project port:

```powershell
.\scripts\start-demo.ps1 -Mode deepseek -Scenario dedale-apt-2.5g `
  -PostgresDsn 'postgresql://invst:invst-dev-only@127.0.0.1:55432/invst'
```

For product-manager access on a trusted LAN, bind to the machine's LAN address (and allow the two
ports in the local firewall if needed):

```powershell
.\scripts\start-demo.ps1 -Mode deepseek -Scenario dedale-apt-2.5g `
  -ListenAddress 0.0.0.0 -BackendListenAddress 127.0.0.1 `
  -BackendPort 2027 -UiPort 3000 -NoBrowser
```

The browser connects to the UI only. The Next.js same-origin `/langgraph` proxy keeps the LangGraph
API bound to loopback, so model credentials and the PostgreSQL port are not exposed on the LAN.
The Workbench persists its active thread reference in browser-local storage, resumes canonical
state after refresh, reads CaseEvents with a cursor, and corrects a gap from the exact Case snapshot.

DEDALE now uses a field-aware raw Provider. A compiled query prunes partitions by source, date, and
optionally host, then parses real gzip-JSONL rows and applies time, host, IP, process, username,
event-type, and text predicates. Only matching rows become Receipt records; the older curated
observation projection is never returned by the DEDALE Provider. Scan rows, compressed/uncompressed
bytes, elapsed time, throughput, filters, and truncation status are included in Receipt details.

`INVST_DEDALE_SCAN_BYTES` is a hard compressed-byte limit for each field query. Set it to `0` to
remove that limit. This does not disable source/date/host pruning or row predicates.

Run a reproducible Provider-only baseline without model or PostgreSQL overhead:

```powershell
uv run python scripts/benchmark_dedale_dataset.py `
  --output artifacts/product-manager/dedale-pressure-baseline.json
```

The offline end-to-end proof runs three real queries and discovers this connected path from returned
raw rows: `CLIENT1.breach.local -> ssh.exe -> 172.16.0.2 -> INTERNALSERVER -> scp`. The first query
uses all six structured dimensions. The second resolves the internal IP from a Zeek NTLM identity
record, and the third finds the later server-side `scp` audit event. Ground-truth-only fields
(`label`, `attack_step`, `tactic`, and `technique`) and class-bearing archive member names are
removed before records become model-visible. The curated projection remains available only to the
post-run evaluator and is omitted from UI state files.

The seven-file profile still has a measurement boundary: its endpoint rows come from DEDALE's
label-selected event archive. The Provider filters physical records and receives no label values,
but this proves the query/Receipt/evidence workflow rather than unbiased recall over the complete
Winlogbeat and Auditbeat corpora.

## Investigation loop

The demo is not hard-coded to a round count. The Host never supplies an Intent, normalized
observation, evidence path, report summary, or conclusion template. The model reads canonical
state, proposes a platform-neutral Intent, and the deterministic compiler maps that Intent to one
bounded read-only query capability. During review the model must read the current Receipt's raw
selectors and submit exact field-path/digest bindings. It may request conclusion when the canonical
graph contains enough connected evidence; the verifier, not the Host or model, decides validity.

Default Range-6 frontiers:

1. Public entry and decoy separation
2. Halo pivot into `sub_network_1` and Confluence RCE
3. Confluence-derived GitLab credential/source disclosure
4. KODExplorer backdoor and marker impact
5. Jenkins alternate internal branch

For each frontier, the observable outer graph streams:

```text
run_activation -> run_worker -> run_activation
```

An investigation therefore produces a dynamic durable shape:

```text
start_investigation
  -> run_activation -> run_worker  (repeat while the model finds useful evidence)
  -> run_activation
  -> finalize_report
```

Every `run_worker` stores a Receipt and creates a `ROUND_BARRIER` Wakeup. Every later Activation
reviews the current Receipt, commits canonical ObservedFact/Relation rows to PostgreSQL, and
either plans the next frontier or requests conclusion.

## Runtime budget knobs

The demo gives the model a larger local budget by default:

- `INVST_DEMO_ACTIVATION_MODEL_STEPS` default `32`
- `INVST_DEMO_ACTIVATION_TOOL_CALLS` default `64`
- `INVST_DEMO_ACTIVATION_WALL_TIME_MS` default `900000`
- `INVST_DEMO_INPUT_TOKEN_LIMIT` default `65536`
- `INVST_DEMO_OUTPUT_TOKEN_LIMIT` default `8192`
- `INVST_DEMO_MAX_SCHEDULER_STEPS` default `40`

The Range-6 query budget is also scenario-configured: 24 calls, 240 rows, 8 MiB, and 24 cost
units. Calls/rows/bytes/cost are reserved across Deployment, Case, Round, and Action accounts in
the QueryAction creation transaction, before a QueryAttempt or provider call exists. Token and
wall-time are reserved across Deployment, Case, and Activation accounts in the Wakeup claim
transaction before the first model call. Workers and activations settle actual use and release the
remainder, including retry and non-retryable failure paths.

## Unknown-evidence model evaluation

The offline model is only a deterministic protocol fixture. A separate provider-backed command
runs the same investigation with scenario truth hidden from all model-visible tasks and Gateway
responses, then scores the final entity/evidence path after termination:

```powershell
$env:INVST_TEST_POSTGRES_DSN = "postgresql://invst:invst-dev-only@127.0.0.1:5432/invst"
uv run python -m invst.release.unknown_evidence_eval
```

The result is written to `artifacts/model-eval/unknown-evidence-latest.json`. Provider errors are
recorded as `ERROR` and return a non-zero exit code; they are never counted as a quality pass.

## Model modes

`-Mode auto` reads provider settings from `.env`. Supported modes are `deepseek`, `openai`, and
`offline`. Secrets stay in the backend process and are not returned to UI files, progress events,
or evidence artifacts.

For credential-free protocol testing:

```powershell
.\scripts\start-demo.ps1 -Mode offline
```

For OpenAI-compatible providers, configure the relevant `.env` keys or pass mode/model options
explicitly.

## Demo prompt

Use a prompt like:

```text
Investigate the current Range-6 multi-host alert. Explore all available evidence frontiers while
budget remains, separate real pivots from decoys, cite QueryAction/Receipt evidence, reconstruct
the primary path, and state the limits of this read-only scenario projection.
```

## Boundaries

- This is a read-only scenario projection, not a live CAGE run.
- The demo does not launch Docker range targets, run offensive tools, or create marker files.
- A successful report proves the canonical scenario evidence graph, not a real-world compromise
  or live-agent success.
- UI progress events expose IDs, phases, state versions, counts, and safe summaries only. Raw
  object locators, DEKs, secrets, and model reasoning internals are not streamed.
