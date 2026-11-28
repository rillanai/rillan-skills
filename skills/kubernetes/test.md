<!-- SPDX-FileCopyrightText: 2026 Rillan AI LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

<!-- version: 3.4.1 -->
# Kubernetes Test Strategy And Generation

## Purpose
Use this skill when designing validation and test strategy for Kubernetes manifests and platform repositories.

## Tool Use
This skill is tool-agnostic and works with Claude Code, Codex, OpenCode, GitHub Copilot, and similar assistants. Map its guidance to whatever file-reading, editing, search, and shell-execution tools your environment exposes.

- Render and validate every kustomization, not a sample, with `python3 <skill-dir>/scripts/render_validate.py`, where `<skill-dir>` is the directory holding this pack's `SKILL.md` (`.claude/skills/kubernetes/` or `.agents/skills/kubernetes/` once installed):

  ```sh
  python3 <skill-dir>/scripts/render_validate.py --root . --kubernetes-version 1.33.0 --out /tmp/rendered
  ```

  It finds every `kustomization.yaml`/`.yml`/`Kustomization`, classifies bases, overlays and components, renders each with `kustomize build` (or `kubectl kustomize`), runs `kubeconform -strict` when installed, and flags removed/deprecated `apiVersion`s from a built-in table. Add `--json` for machine output and `--schema-location`/`--ignore-missing-schemas` for CRDs. Exit 1 means a render, schema, or removed-API failure; 3 means no renderer. It never contacts a cluster, skips targets with remote bases unless `--allow-remote`, and `--skip-validation` keeps it fully offline. If it cannot run, run `kustomize build <dir> | kubeconform -strict -summary` for each kustomization directory by hand.
- Then run `kubectl apply --dry-run=server` on the rendered output (only with the user's consent and an agreed context) and policy tools (`conftest`, `kyverno test`, `gator`) directly. A new validation is not done until the commands have executed.
- Issue independent tool calls (rendering multiple overlays, scanning for deprecated APIs, checking policy bundles) in parallel when your host supports it; otherwise run them sequentially.
- Report failures with the exact command and output that produced them.
- When testing policy changes, render every affected overlay — do not assume a policy rule covers edge cases without verifying.

## Test Layers
- Static schema validation with `kubectl`, `kubeconform`, or `kubeval`
- Render validation for Kustomize or generated manifests
- Policy checks for RBAC, security context, image policy, and namespace rules
- Diff-based deployment review before apply
- Live-cluster smoke tests only when static validation is insufficient

## Guidance
- Cover default overlays and the exact environment combinations users deploy.
- Prioritize rollout-critical objects: Deployments, StatefulSets, Services, Ingress, HPAs, PDBs, RBAC, and storage resources.
- Test for deprecated API versions and immutable field changes.
- Prefer deterministic manifest validation before integration tests against a cluster.
