# Repository Guidelines

## Project Structure & Module Organization

This repository is a skills bundle plus a Go-based installer (`rillan-skills`). All skill content lives under `skills/`, organized by pack: `skills/go/`, `skills/rust/`, `skills/python/`, `skills/terraform/`, `skills/helm/`, `skills/kubernetes/`, `skills/operator/`, plus the cross-cutting packs `skills/adr/`, `skills/cicd/`, `skills/docker/`, `skills/planning/`, `skills/rfc/`, `skills/security/`. Each pack is a **router** (`SKILL.md`, the only file with frontmatter) plus zero or more frontmatter-free `<mode>.md` files that the router points to for on-demand reading. Multi-mode packs carry `dev.md`, `audit.md`, `docs.md`, `test.md`, `migrate.md` (Go/Rust/Python add `policy.md`, `workflow.md`, `ci.md`; cicd uses `core.md`, `github-actions.md`, `azure-devops.md`, `gitops.md`, `supply-chain.md`). Single-mode packs (`adr`, `rfc`, `planning`, `docker`, `security`) are just `SKILL.md`.

The installer source is in `cmd/rillan-skills/` with shared logic in `internal/detect/` and `internal/install/`. The bundled skill tree is exposed to the binary through `embed.go`. User documentation is `README.md`, licensing metadata is in `LICENSE` and `NOTICE`.

## Build, Test, and Development Commands

The build runner is [Task](https://taskfile.dev). Dev/build tools (Task itself,
golangci-lint, goimports, staticcheck, govulncheck, goreleaser) are tracked as
`go tool` directives in `go.mod` — no separate installs are needed, and `go 1.27.4+`
(the `go` directive in `go.mod`; older toolchains auto-download it) bootstraps
everything. The Taskfile and CI invoke them with `go tool <name>`; if `task` is not on your PATH, run `go tool task <name>`. Run from
the repository root:

- `task build` — build the `rillan-skills` binary into `bin/`.
- `task list` — list every skill bundled in the binary.
- `task detect` — run pack detection against the repo itself.
- `task vet` — `go vet ./...`.
- `task test` — `go test ./...`.
- `task install` — install the built binary into `~/.local/bin`.
- `task clean` — remove `bin/`.

For a one-off dry-run install against a sample target:

```bash
./bin/rillan-skills install --target /path/to/repo --tool claude --dry-run
```

The installer also supports a user-level **global** mode (`--global`) that writes into
each tool's home config directory instead of a repo (`~/.claude/skills/`,
`~/.agents/skills/` for Codex, OpenCode and Copilot; Grok is
recognized but skipped with a manual-copy hint). `--global` installs all bundled packs and composes with `--tool` /
`--tool all`. Every install (per-repo or global) records what it wrote to an install
manifest (`<target>/.rillan-skills/manifest.json`, or `~/.rillan-skills/manifest.json`
for `--global`); the manifest drives upgrade-vs-skip decisions and lets `uninstall`
remove exactly the recorded files. Exercise both:

```bash
./bin/rillan-skills install --global --tool all --dry-run
./bin/rillan-skills uninstall --global --tool all --dry-run
```

## Coding Style & Naming Conventions

Keep Markdown direct and tool-oriented. Use short sections, imperative guidance, and fenced examples only where they add value. Each pack's router is `skills/<pack>/SKILL.md` (with YAML frontmatter); mode files are `skills/<pack>/<mode>.md` (no frontmatter — only `SKILL.md` is registered as a skill), and optional helper scripts are `skills/<pack>/scripts/<name>.py` (see "Pack helper scripts"). Preserve the top-of-file metadata format. `SKILL.md` carries frontmatter then the comment headers; mode files carry just the comment headers:

- `name:` + `description:` YAML frontmatter (router `SKILL.md` only)
- `<!-- SPDX-FileCopyrightText: 2026 Rillan AI LLC -->`
- `<!-- SPDX-License-Identifier: Apache-2.0 -->`

Skill files carry no version: a pack's version is the rillan-skills release it ships in,
stamped at install time into the pack's `skill.lock.yaml` with a digest per file (see the
README "Versioning" section). Never add version text to skill files.

For Go code, follow standard `gofmt` + `go vet` conventions. Keep `cmd/rillan-skills/main.go` thin; put real logic in `internal/`.

### Pack helper scripts

A pack may ship helper scripts in `skills/<pack>/scripts/`. They install executable under the pack directory, are recorded in the manifest like mode files, are covered by the pack's `skill.lock.yaml` digests, and are removed on uninstall or when a later release drops them. Add one only for a step with one right answer and a fixed output shape — an inventory, a count, a render-and-validate loop — where doing it by hand is slow or error-prone. Judgment stays in the Markdown.

- **Form.** Top-level `scripts/<name>.py` only (lowercase, `[a-z0-9_-]`); the installer rejects anything else. First line `#!/usr/bin/env python3`, then the SPDX comment headers and a module docstring. Python 3.10+ standard library only, so it runs unchanged on Linux, macOS and Windows: `pathlib` for paths, `subprocess` with an argument list (never `shell=True`). Pass repository paths to tools as absolute resolved paths, and skip discovered paths with a component starting with `-`, so a hostile directory name can never be read as a flag.
- **Safety.** Read the target checkout; write only to stdout, to an `--out DIR` (created if missing), or to a temporary directory it removes before exiting (e.g. a generated helper program for `go run`). In an existing `--out`, replace only the files the script itself writes (its named outputs and their `.partNN` chunks); never delete anything else there. A toolchain's own caches (the Go build cache, the cargo registry) are fine, but build output never lands in the checkout: point it at the temp directory (`CARGO_TARGET_DIR`, `go build -o`). Run toolchains offline, read-only and pinned to what is installed; a missing module or crate is reported, not fetched. For Go that means `GOPROXY=off GOSUMDB=off GONOPROXY= GONOSUMDB= GOPRIVATE= GOTOOLCHAIN=local GOWORK=off GOFLAGS=-mod=readonly` (overriding the user's own `GOFLAGS`), and a `go run` helper built for the host (`GOOS`/`GOARCH` from `GOHOSTOS`/`GOHOSTARCH`); for cargo, `--offline` (and `--locked` when anything would write `Cargo.lock`). No network access, no edits to the repository, no installs. A tool the script drives may fetch on its own (kubeconform schemas, `helm dependency build`) only when `--help` says so and an offline route exists (a flag that skips the step or points at local data). A flag that compiles the target (e.g. running clippy, which executes `build.rs` and proc macros) runs repository code: keep it off by default and say so in `--help`, the summary and the skill text. External tools (`go`, `cargo`, `helm`, `kustomize`, `kubeconform`, …) are optional: find them with `shutil.which`, and if one is missing, say which and exit 3.
- **Interface.** `argparse` with a `--help` that documents every option and the output. `--root PATH` (default `.`) selects the checkout. Discovery skips hidden directories (any name starting with `.`, which covers `.git`, `.terraform`, `.venv` and agent worktrees under `.claude/`), vendored or build trees (`node_modules`, `vendor`, `target`, `dist`, `build`, `__pycache__`), and Go's ignored trees (`testdata`, directory names starting with `_`; files such as `__init__.py` are not affected) by default, and takes a repeatable `--exclude GLOB` (matched against paths relative to `--root`); list what was skipped in the summary. Without `--out`, print the summary only. Exit 0 on success, 1 when the script ran and found failures (e.g. validation errors), 2 on usage errors, 3 when a required tool is missing. Output is deterministic: sort rows, use the `csv` module for CSV, split any CSV over 500 rows into `<name>.partNN.csv` files (the row limit the audit modes set for artifacts), and label anything heuristic as `INFERENCE` rather than presenting it as exact.
- **Robustness.** Never fail silently or overwrite silently. Give every `os.walk` an `onerror` that reports the unreadable directory as UNREVIEWED and makes the run exit 1, and report unreadable or undecodable files instead of raising; record skipped directory symlinks as skipped. When reusing `--out`, remove only `<name>.csv` and `<name>.partNN.csv` with a digits-only `NN` (an anchored regex, not a `part*` glob). If two targets would map to the same output file, disambiguate or fail. Input a script can't parse exactly (flow-style YAML or HCL, unusual syntax) is reported as UNREVIEWED or labelled `INFERENCE`, never turned into empty or wrong rows. Anything that decides whether a network fetch happens fails closed: if a script can't prove a target is local, it skips the target.
- **Skill text.** The mode file that uses a script invokes it as `python3 <skill-dir>/scripts/<name>.py …`, where `<skill-dir>` is the directory holding this pack's `SKILL.md` (`.claude/skills/<pack>/` or `.agents/skills/<pack>/` once installed); say that once, show the invocation, and keep a manual fallback for when the script can't run. Never use host path variables such as `${CLAUDE_SKILL_DIR}`.
- **Tests.** `tests/skills/<pack>/test_<name>.py` with fixtures beside it, run by `task scripts:test` and the CI `skill-scripts` job (Ubuntu and Windows). Use the helpers in `tests/skills/_util.py`: `run_script` to run a script, `load_script` to import one for unit tests (it keeps `__pycache__` out of `skills/`), `require_tools` to skip when a tool is not on `PATH`, and `require_working_tool` to skip when it is there but cannot run (a stale or mismatched binary). `tests/skills/test_contract.py` checks every script against the rules above.

## Testing Guidelines

Run `task ci` (or at minimum `task vet` and `task test`) before sending changes. The installer and detector are covered by unit tests in `internal/install/` and `internal/detect/`; keep them green and add cases for new behavior. When editing skill files, confirm that mode files stay frontmatter-free, and that cross-references use the path form (same-pack `policy.md`, cross-pack `cicd/core.md`). For installer changes, exercise both `task detect` (against this repo) and a `--dry-run install --target <repo>` against a representative sample.

## Commit & Pull Request Guidelines

Use [Conventional Commit](https://www.conventionalcommits.org) subjects — `feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `ci:`, etc., with `feat!:` or a `BREAKING CHANGE:` footer for breaking changes. release-please derives the next version and CHANGELOG from these, so a non-conventional subject simply won't appear in a release. When squash-merging, make the PR title conventional. Keep each commit scoped to one logical change. Sign commits (DCO sign-off plus SSH/GPG signature) when the project requires it; the bot-authored release-please PR is exempt from the DCO check.

Pull requests should include a concise summary, the affected directories, the verification commands you ran, and any README updates needed for user-facing behavior changes. See the README "Releasing" section for how merges become releases.
