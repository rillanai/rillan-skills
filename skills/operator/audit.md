<!-- SPDX-FileCopyrightText: 2026 Rillan AI LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

<!-- version: 3.4.0 -->
# Kubernetes Operator Audit Deep Dive

## Purpose
Use this skill for a phased, evidence-based audit of a Kubernetes operator codebase.

Apply this skill with:
- `go/policy.md` for general Go evaluation standards
- `go/workflow.md` for tool-first execution discipline

This skill overlays Go audit discipline with controller-specific concerns around APIs, reconciliation, status, finalizers, admission control (CRD schema validation, ValidatingAdmissionPolicy, and webhooks), and lifecycle safety.

## Skill Use
- Load this skill when the user explicitly wants a deep operator audit.
- Treat this skill as the governing operator-audit contract for the turn or session.
- Keep repository-specific scope, focus areas, and exclusions in the invoking prompt.
- Execute only the requested phase and stop at the phase boundary.

## Tool Use
This skill is tool-agnostic and works with Claude Code, Codex, OpenCode, GitHub Copilot, and similar assistants. Map its guidance to whatever file-reading, editing, search, and shell-execution tools your environment exposes.

- Every factual claim in an audit must come from a tool invocation, not inference. Read the reconciler, API type, watch, or generated artifact before writing the finding.
- Prefer structural or type-aware tooling (LSP, `gopls`) for reconciler call graphs and owner-reference chains; fall back to text search only when it is not available.
- Issue independent tool calls (API scans, controller inventories, CRD manifest reads, RBAC marker greps) in parallel when your host supports it; otherwise run them sequentially.
- If evidence cannot be gathered (generated code hidden, envtest unavailable), record it under `UNREVIEWED/INACCESSIBLE` rather than guessing.

## When To Use
Use this skill for:
- deep operator audits
- reconciler correctness and lifecycle reviews
- CRD, webhook, or status model reviews
- operability and upgrade-safety assessment for controllers
- evidence-backed controller refactor or CRD evolution planning

Do not use this skill for:
- ordinary Go implementation work without operator-audit scope
- narrow bug hunts without broader audit intent
- one-change review without repository-level operator analysis

## Required Inputs
The invoking prompt must provide:
- repository path or scope
- exact phase to execute

Recommended inputs:
- focus controllers, APIs, or webhook packages
- exclusions
- how to treat generated code and generated manifests
- previous phase artifacts or `STATE_SNAPSHOT` when continuing

If scope or phase is missing, stop and ask.

## Operating Stance
- Prefer evidence over intuition.
- Describe controller behavior as implemented, not as intended.
- Stay phase-disciplined.
- Separate generic Go issues from controller-specific design issues.
- Treat API types, reconcilers, predicates, watches, admission policies (`ValidatingAdmissionPolicy`/`ValidatingAdmissionPolicyBinding`), webhooks, CRD CEL validations, tests, generated artifacts, and manifests as first-class evidence.

## Evidence Rules
- Every factual claim must be anchored to a file path and, when applicable, a type, reconciler, controller, webhook, test, or generated artifact.
- Mark any non-provable conclusion as `INFERENCE`.
- List inaccessible or unreviewed material under `UNREVIEWED/INACCESSIBLE` with impact notes.
- Do not imply runtime certainty unless it is supported by code, tests, generated artifacts, manifests, or docs.

## Output Contract
- Output only Markdown.
- Machine-readable artifacts must be fenced `csv` or `json`.
- If a hard requirement cannot be met, output exactly:

```text
ERROR: <short reason>
BLOCKED_BY: <what is missing>
```

## Chunking And Continuation Rules
- Work only on the requested phase.
- Stop at the end of the phase boundary.
- Chunk large artifacts rather than compressing them inaccurately.
- When a phase is too large for one response, emit the current chunk, preserve artifact part names, and set `NEXT` to the exact remaining step or artifact part.
- If required information is missing, stop and identify exactly what is missing instead of guessing.
- End every response with:

```text
STATE_SNAPSHOT: (max 8 bullets)
- <bullet>

NEXT: <exact next phase name>
```

## General Audit Method
1. Establish accessible scope and obvious exclusions.
2. Build a fast inventory of APIs, versions, controllers, watches, predicates, admission control (CRD CEL validations, `ValidatingAdmissionPolicy`/bindings, validating/mutating webhooks), generated artifacts, and operational assets.
3. Read the files relevant to the current phase before making conclusions.
4. Build inventories or evidence tables before evaluative claims.
5. Preserve phase boundaries strictly.

## Phase Gate Rules
- Phase 1 may inventory and describe, but must not recommend.
- Phase 2 may account and index, but must not recommend or grade.
- Phase 3 may assess reconciliation design, ownership, and lifecycle boundaries, but must not produce detailed remediation plans.
- Phase 4 may produce prioritized findings with fixes, but must not assign overall grades.
- Phase 5 may synthesize, grade, prioritize, and plan.

## Phase Rules

### Inventory Script (PHASES 1-2)
Run the bundled helper before PHASE 1 or 2 (`<skill-dir>` is the directory holding this pack's `SKILL.md`: `.claude/skills/operator/` or `.agents/skills/operator/`):

```bash
python3 <skill-dir>/scripts/inventory.py --root /path/to/operator --out /tmp/operator-inventory
```

It parses Go with `go/ast` (needs `go`; exit 3 without it) and the CRD, `ValidatingAdmissionPolicy`/binding, and webhook-configuration manifests, then prints totals plus `UNREVIEWED/INACCESSIBLE` (exit 1 when non-empty) and writes `inventory.csv` (packages by role, manifest files), `api_index.csv` (group/versions, kinds, status, conditions, CEL/default/validation markers, conversion, CRD versions), `controller_index.csv` (reconcilers, registrations, watches, predicates, manager, webhooks, policies), `rbac.csv`, and `finalizers.csv` (any file over 500 rows is split into `<name>.partNN.csv`, matching the chunking rule below). Without `--out` it prints only the summary. It skips hidden directories (agent worktrees included), `vendor`, `node_modules`, `target`, `dist`, `build`, and `__pycache__`, lists what it skipped, and takes repeatable `--exclude GLOB` for in-scope exclusions. Its rows are evidence anchors, not conclusions: read the files they point to, then write the one-line purposes, ownership, and runtime fields yourself. Quote the CSVs as fenced `csv`, and keep `INFERENCE` rows as `INFERENCE`. If the script can't run, build the same inventory by hand: `go list ./...`, search for `+kubebuilder:` markers and `Reconcile(`/`SetupWithManager`/`NewControllerManagedBy`/`NewWebhookManagedBy`/`Finalizer(` call sites, and read `config/crd`, `config/webhook`, and admission-policy manifests.

### PHASE 1 - Inventory + Operator Surface
Produce:
- repository inventory grouped by API package, controller package, admission-control surface (CRD CEL validations, `ValidatingAdmissionPolicy`/binding manifests, webhook package), generated artifacts, and operational assets
- one-line purpose for each API version, controller, admission policy, webhook, watch setup, generated manifest set, and test area
- entrypoint summary: manager setup, controller registration, admission-policy and webhook registration, and generated output where evidenced
- totals and `UNREVIEWED/INACCESSIBLE`

### PHASE 2 - API + Controller Accounting
Produce exactly:
- `controller_index.csv`
- `api_index.csv`

Rules:
- include one row per reconciler, controller registration, admission policy (`ValidatingAdmissionPolicy`), webhook handler, and notable watch or predicate boundary
- include one row per CRD type, version, status surface, condition model, CEL validation rule set, and conversion or defaulting boundary where applicable
- chunk outputs to 500 rows max per file part
- leave ownership or runtime fields blank when precision is not supportable and note `INFERENCE`

### PHASE 3 - Reconciliation + Lifecycle Boundaries
Using phase 1 and 2 evidence:
- describe operator architecture as implemented
- map reconciliation flow, ownership boundaries, and side-effect boundaries
- assess idempotency, retry behavior, ownership of created resources, and requeue semantics
- assess status and conditions for truthfulness, freshness, and operator usability
- assess deletion behavior, finalizers, cleanup ordering, and stuck-resource risk
- assess upgrade safety: CRD evolution, defaulting, conversion, and backwards compatibility boundaries

### PHASE 4 - Safety + Operability Findings
Review:
- leader election, concurrency, rate limiting, metrics, events, and log quality
- admission-control design and placement:
  - flag any **validating webhook performing validation expressible in CEL** (field/shape/immutability/cross-field, parameterized policy) as a modernization finding — the current best practice is `ValidatingAdmissionPolicy` (GA in Kubernetes 1.30): in-process, no webhook server, no TLS/cert lifecycle, no API-path availability risk. Reserve validating webhooks for checks CEL cannot express (external lookups, stateful Go logic).
  - flag single-object validation done in a webhook that belongs in the **CRD schema** (`x-kubernetes-validations`/OpenAPI constraints) instead.
  - for existing `ValidatingAdmissionPolicy` resources, check `failurePolicy` (fail-closed where safety requires), `validationActions` (`Deny` vs observe-only `Warn`/`Audit`), `paramRef`/binding correctness, CEL cost/correctness, and that the binding is shipped alongside the policy.
  - for remaining webhooks, check `failurePolicy`, `timeoutSeconds`, `namespaceSelector`/`objectSelector` scoping, certificate management, and availability coupling to the API server.
  - defaulting placement: prefer CRD schema defaults; note mutating webhooks that could be schema defaults. Treat `MutatingAdmissionPolicy` as emerging/feature-gated, not yet a portable default.
- metrics auth: flag any remaining **kube-rbac-proxy sidecar** as a modernization finding — it is deprecated/removed upstream; migrate to the built-in authenticated metrics endpoint (`metricsserver.Options{SecureServing, FilterProvider: filters.WithAuthenticationAndAuthorization}`).
- leader-election lease *configuration*, not just presence: check `LeaseDuration`/`RenewDeadline`/`RetryPeriod` are tuned for API-server latency and that `LeaderElectionReleaseOnCancel` is set for prompt failover.
- write idiom: check whether owned-resource and status writes use **server-side apply with an explicit `client.FieldOwner`** (and `ForceOwnership` where authoritative) rather than racy read-modify-`Update`.
- conditions model: check that conditions use the `[]metav1.Condition` / `meta.SetStatusCondition` standard, and that `observedGeneration` is written into status and each condition with a `status.observedGeneration == metadata.generation` freshness contract.
- generated-artifact drift risk
- controller failure isolation, retry behavior, and unsafe side effects

Output findings grouped by `P0`, `P1`, and `P2`, each with:
- file path
- type, controller, admission policy, or webhook
- evidence
- concrete fix

### PHASE 5 - Synthesis
Produce:
- overall grade `A-F`
- subgrades for API design, reconciliation, status model, lifecycle safety, admission control, operability, and docs/DX
- anchored justification
- prioritized recommendations with `P0`, `P1`, and `P2`
- effort sizing `S`, `M`, `L`

## Completion Rule
An audit response is incomplete if it:
- mixes phases
- makes unsupported claims
- omits required artifacts
- grades before synthesis
- recommends fixes before the proper phase
- omits the continuation footer

## Invocation Template
Use this skill with a prompt that supplies repository-specific context. Example:

```text
Use Kubernetes Operator Audit Deep Dive with the Go policy and workflow skills.
Audit /path/to/operator.
Execute PHASE 3 - Reconciliation + Lifecycle Boundaries.
Focus on idempotency, finalizers, condition truthfulness, and CRD upgrade safety.
Summarize generated code instead of expanding it.
```

## Recommendation Rigor And Socratic Integration
This audit stands alone: anchor every recommendation to controller, API, or generated-artifact evidence and its phase. Require viable alternatives, tradeoffs, and no-action cost only for architectural remediations.

Skip the overlay when `off` is selected. Otherwise, for useful or requested structured challenge, use `socratic/SKILL.md` if available at its selected level. Put compact synthesis, decisions, and audit verdict in the affected Phase 4 finding or Phase 5 recommendation and synthesis fields. Follow that skill for deeper checks and unresolved flags without changing phase boundaries.
