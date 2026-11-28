// SPDX-FileCopyrightText: 2026 Rillan AI LLC
// SPDX-License-Identifier: Apache-2.0

package install

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// safeJoin resolves a manifest-recorded (slash-relative) path against root and
// returns it only if it stays inside root. Absolute paths and ".." escapes are
// rejected so a tampered manifest cannot delete files outside the scope root.
func safeJoin(root, rel string) (string, bool) {
	relOS := filepath.FromSlash(rel)
	if relOS == "" || filepath.IsAbs(relOS) {
		return "", false
	}
	rootClean := filepath.Clean(root)
	p := filepath.Clean(filepath.Join(rootClean, relOS))
	inside, err := filepath.Rel(rootClean, p)
	if err != nil || inside == ".." || strings.HasPrefix(inside, ".."+string(os.PathSeparator)) {
		return "", false
	}
	return p, true
}

// UninstallOptions control an uninstall run.
type UninstallOptions struct {
	Target string // repo dir (project mode); ignored when Global is set
	Home   string // home dir for --global; empty resolves via os.UserHomeDir
	Tools  []Tool
	Global bool
	DryRun bool
	// KnownPacks is the fallback pack set used for tools with no manifest
	// entries (e.g. installs predating the manifest).
	KnownPacks []string
	Logger     func(format string, args ...any)
}

// Uninstall removes the packs this installer recorded, per tool. It uses the
// manifest as the source of truth for which files to delete so it never
// removes unrelated files sharing a skills directory; for tools with no
// manifest entry it falls back to removing known pack paths whose router
// carries a version marker.
func Uninstall(opts UninstallOptions) (int, error) {
	if opts.Logger == nil {
		opts.Logger = func(string, ...any) {}
	}
	if opts.Global {
		if opts.Home == "" {
			h, err := os.UserHomeDir()
			if err != nil {
				return 0, fmt.Errorf("uninstall: resolve home directory: %w", err)
			}
			opts.Home = h
		}
	} else {
		if opts.Target == "" {
			return 0, fmt.Errorf("uninstall: target directory is required")
		}
		abs, err := filepath.Abs(opts.Target)
		if err != nil {
			return 0, err
		}
		opts.Target = abs
	}

	root := opts.Target
	if opts.Global {
		root = opts.Home
	}
	man, err := LoadManifest(root)
	if err != nil {
		return 0, fmt.Errorf("uninstall: read manifest: %w", err)
	}

	// Tools being uninstalled in this run: their entries do not keep a shared
	// file alive, since they are going away too.
	uninstalling := map[string]bool{}
	for _, t := range opts.Tools {
		uninstalling[string(t)] = true
	}

	removed := 0
	changed := false
	for _, t := range opts.Tools {
		base, ok := SkillsDir(t, opts.Target, opts.Home, opts.Global)
		if !ok {
			if hint := ManualHint(t); hint != "" {
				opts.Logger("[!] %s: skipped — %s", t, hint)
			}
			continue
		}

		// Packs recorded for this tool, from the manifest.
		var recorded []string
		for _, e := range man.Entries {
			if e.Tool == string(t) {
				recorded = append(recorded, e.Pack)
			}
		}

		if len(recorded) > 0 {
			for _, pack := range recorded {
				idx := man.find(string(t), pack)
				if idx < 0 {
					continue
				}
				files := man.Entries[idx].Files
				didRemove, kept := false, false
				for _, rel := range files {
					// A tool sharing this directory (e.g. Copilot alongside
					// Codex in .agents/skills) that stays installed still
					// needs the file.
					if man.sharedBy(rel, string(t), pack, uninstalling) {
						kept = true
						continue
					}
					// The manifest is repo/user-writable, so never trust a
					// recorded path: only remove paths that resolve inside the
					// scope root (no absolute paths, no ".." escapes).
					p, ok := safeJoin(root, rel)
					if !ok {
						opts.Logger("[!] %s/%s: refusing to remove out-of-scope path %q", t, pack, rel)
						continue
					}
					if removePath(p, opts) {
						didRemove = true
						if !opts.DryRun {
							pruneEmptyPackDir(p, pack)
						}
					}
				}
				if kept {
					opts.Logger("[=] %s/%s: files kept — still installed for another tool sharing the directory", t, pack)
				}
				if didRemove {
					removed++
				}
				if !opts.DryRun {
					man.remove(string(t), pack)
					changed = true
				}
			}
			continue
		}

		// Fallback: no manifest record for this tool — remove known pack paths
		// (current and pre-v1.3 locations) that are present on disk, but only
		// when their router carries this installer's version marker. A
		// same-named path without one belongs to the user and is left alone,
		// and a path another tool's manifest entry records stays with it.
		layouts := []legacyLayout{{base: base}}
		if old, ok := legacySkillsDir(t, opts.Target, opts.Home, opts.Global); ok {
			layouts = append(layouts, old)
		}
		for _, pack := range opts.KnownPacks {
			for _, l := range layouts {
				p := l.path(pack)
				if _, err := os.Stat(p); err != nil {
					continue
				}
				if man.recordsAt(relPath(root, p)) {
					opts.Logger("[=] %s/%s: %s is recorded for another tool — leaving it", t, pack, p)
					continue
				}
				if _, ok := readVersion(l.router(pack)); !ok {
					opts.Logger("[!] %s/%s: %s was not installed by rillan-skills (no manifest entry or version marker) — leaving it", t, pack, p)
					continue
				}
				if removePath(p, opts) {
					removed++
				}
			}
		}
	}

	if changed && !opts.DryRun {
		if err := man.Save(root); err != nil {
			return removed, fmt.Errorf("uninstall: write manifest: %w", err)
		}
	}
	return removed, nil
}

// removePath removes a file or directory, honoring dry-run, and reports whether
// it acted (or would act). Missing paths are a no-op.
func removePath(p string, opts UninstallOptions) bool {
	if _, err := os.Stat(p); err != nil {
		if os.IsNotExist(err) {
			return false
		}
	}
	if opts.DryRun {
		opts.Logger("[dry-run] would remove %s", p)
		return true
	}
	if err := os.RemoveAll(p); err != nil {
		opts.Logger("[!] could not remove %s: %v", p, err)
		return false
	}
	opts.Logger("[-] removed %s", p)
	return true
}
