<!-- SPDX-FileCopyrightText: 2026 Rillan AI LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

<!-- version: 3.4.0 -->
# Helm Test Strategy And Generation

## Purpose
Use this skill when designing validation and test strategy for Helm charts. Focus on linting, rendering, schema validation, manifest assertions, and release regression coverage.

## Tool Use
This skill is tool-agnostic and works with Claude Code, Codex, OpenCode, GitHub Copilot, and similar assistants. Map its guidance to whatever file-reading, editing, search, and shell-execution tools your environment exposes.

- Run `helm lint` and `helm template` directly. A new test or values file is not done until the commands have executed and the output is known.
- When working with chart-testing, snapshot, or policy tooling (kubeconform, conftest), invoke the tools and report their output rather than describing expected behavior.
- Issue independent tool calls (multiple render targets, different values profiles) in parallel when your host supports it; otherwise run them sequentially.
- Report rendering or lint failures with the exact command and output that produced them.

## Lint And Render Every Profile
Run the bundled script from the repository root; `<skill-dir>` is the directory holding this pack's `SKILL.md` (`.claude/skills/helm/` or `.agents/skills/helm/` once installed):

```sh
python3 <skill-dir>/scripts/render_validate.py --root . --strict [--out rendered/] [--json]
```

It finds every chart (`Chart.yaml`; subcharts with `--include-subcharts`; hidden, vendored/build and `--exclude GLOB` trees are skipped and listed) and runs `helm lint` and `helm template` against every profile: chart defaults, each `values*.yaml` beside `Chart.yaml`, each file in `ci/`, and any `--values FILE`. Rendered streams are validated with kubeconform when it is on `PATH` (`--kubernetes-version`, `--schema-location`, `--ignore-missing-schemas`; kubeconform's default schema location is remote, so pass a local `--schema-location` or `--no-validate` offline). Missing dependencies are reported, not fetched, unless `--dependency-build` (networked; builds on a temporary copy). It never contacts a cluster or edits the chart. Exit 0 clean, 1 failures (details follow the table), 3 `helm` missing. Report the table, not a sample.

`helm lint` treats `fail`/`required` as informational in lint mode (Helm 3 and 4), so a profile can lint clean and still fail to render; the RENDER column is the one that catches it.

Manual fallback: for each chart and each values file, `helm lint <chart> -f <file>` and `helm template rel <chart> -f <file> | kubeconform -strict -summary`.

## Test Layers
- `helm lint` for static chart validation
- `helm template` with representative values for render-time regression checks
- Schema validation for values when `values.schema.json` is present or needed
- Manifest assertions with chart-testing, snapshot tests, or policy checks
- Optional install tests for hooks and live-cluster behavior when static checks are insufficient

## Guidance
- Test the values surface that users actually exercise: defaults, minimum valid config, and one or two realistic environment overrides.
- Prioritize selectors, names, labels, ports, probes, resources, affinity, tolerations, RBAC, and secret wiring.
- Treat CRDs, hooks, and stateful resources as upgrade-risk areas requiring explicit coverage.
- Prefer deterministic rendered-manifest checks before live-cluster tests.

## Completion Criteria
- The changed chart has at least one concrete verification path.
- Breaking values or rendered-manifest changes are called out explicitly.
