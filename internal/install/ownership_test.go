// SPDX-FileCopyrightText: 2026 Rillan AI LLC
// SPDX-License-Identifier: Apache-2.0

package install

import (
	"os"
	"path/filepath"
	"testing"
)

// writeTestFile creates parent directories and writes contents to p.
func writeTestFile(t *testing.T, p, contents string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(p), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(contents), 0o600); err != nil {
		t.Fatal(err)
	}
}

func readTestFile(t *testing.T, p string) string {
	t.Helper()
	b, err := os.ReadFile(p) //nolint:gosec // test path under t.TempDir
	if err != nil {
		t.Fatalf("read %s: %v", p, err)
	}
	return string(b)
}

// F1: a fresh install must not overwrite a user-authored skill that shares a
// bundled pack's name, with or without --force.
func TestRunRefusesUnmanagedSkillDir(t *testing.T) {
	for _, force := range []bool{false, true} {
		dir := t.TempDir()
		userSkill := filepath.Join(dir, ".claude", "skills", "go", "SKILL.md")
		const mine = "---\nname: go\ndescription: my own go skill\n---\n# Mine\n"
		writeTestFile(t, userSkill, mine)

		n, err := Run(fixture(), Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go", "security"}, Force: force})
		if err != nil {
			t.Fatalf("force=%v: Run: %v", force, err)
		}
		if n != 1 {
			t.Errorf("force=%v: want 1 pack written (security only), got %d", force, n)
		}
		if got := readTestFile(t, userSkill); got != mine {
			t.Errorf("force=%v: user-authored SKILL.md was overwritten:\n%s", force, got)
		}
		if _, err := os.Stat(filepath.Join(dir, ".claude", "skills", "go", "policy.md")); !os.IsNotExist(err) {
			t.Errorf("force=%v: mode file written into user-authored skill dir", force)
		}
		man, err := LoadManifest(dir)
		if err != nil {
			t.Fatal(err)
		}
		if man.find(string(ToolClaude), "go") >= 0 {
			t.Errorf("force=%v: skipped pack recorded in manifest", force)
		}
	}
}

// F1: a user directory without a router (e.g. only notes) is also unmanaged.
func TestRunRefusesUnmanagedDirWithoutRouter(t *testing.T) {
	dir := t.TempDir()
	notes := filepath.Join(dir, ".claude", "skills", "go", "notes.md")
	writeTestFile(t, notes, "my notes\n")

	n, err := Run(fixture(), Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}})
	if err != nil {
		t.Fatalf("Run: %v", err)
	}
	if n != 0 {
		t.Errorf("want 0 packs written, got %d", n)
	}
	if _, err := os.Stat(filepath.Join(dir, ".claude", "skills", "go", "SKILL.md")); !os.IsNotExist(err) {
		t.Error("router written into user-owned directory")
	}
}

// F1 for OpenCode at its native skills path.
func TestRunRefusesUnmanagedOpenCodeAgent(t *testing.T) {
	dir := t.TempDir()
	agent := filepath.Join(dir, ".opencode", "skills", "go", "SKILL.md")
	const mine = "# my go agent\n"
	writeTestFile(t, agent, mine)

	n, err := Run(fixture(), Options{Target: dir, Tools: []Tool{ToolOpenCode}, Packs: []string{"go"}, Force: true})
	if err != nil {
		t.Fatalf("Run: %v", err)
	}
	if n != 0 {
		t.Errorf("want 0 packs written, got %d", n)
	}
	if got := readTestFile(t, agent); got != mine {
		t.Errorf("user-authored agent overwritten:\n%s", got)
	}
}

// Dry-run reports the conflict without counting the pack.
func TestRunDryRunReportsUnmanagedConflict(t *testing.T) {
	dir := t.TempDir()
	writeTestFile(t, filepath.Join(dir, ".claude", "skills", "go", "SKILL.md"), "# mine\n")

	var logs []string
	n, err := Run(fixture(), Options{
		Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, DryRun: true,
		Logger: func(f string, _ ...any) { logs = append(logs, f) },
	})
	if err != nil {
		t.Fatalf("Run: %v", err)
	}
	if n != 0 {
		t.Errorf("want 0 packs counted in dry-run, got %d", n)
	}
	if len(logs) == 0 {
		t.Error("want a conflict log line, got none")
	}
}

// Installs predating the manifest (router carries a version marker) and empty
// leftover directories are still treated as installable.
func TestRunUpgradesLegacyInstallAndFillsEmptyDir(t *testing.T) {
	dir := t.TempDir()
	legacy := filepath.Join(dir, ".claude", "skills", "go", "SKILL.md")
	writeTestFile(t, legacy, "---\nname: go\n---\n\n<!-- version: 2.0.0 -->\n# go\n")
	if err := os.MkdirAll(filepath.Join(dir, ".claude", "skills", "security"), 0o750); err != nil {
		t.Fatal(err)
	}

	n, err := Run(fixture(), Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go", "security"}})
	if err != nil {
		t.Fatalf("Run: %v", err)
	}
	if n != 2 {
		t.Errorf("want 2 packs written, got %d", n)
	}
	if v, _ := readVersion(legacy); v != "3.0.0" {
		t.Errorf("legacy install not upgraded, version %q", v)
	}
}

// F2: with no manifest, uninstall must not delete a user directory that merely
// shares a bundled pack's name.
func TestUninstallFallbackSparesUnmanagedDirs(t *testing.T) {
	dir := t.TempDir()
	userDir := filepath.Join(dir, ".claude", "skills", "go")
	writeTestFile(t, filepath.Join(userDir, "notes.md"), "my notes\n")
	userAgent := filepath.Join(dir, ".opencode", "agents", "go.md")
	writeTestFile(t, userAgent, "# my agent\n")

	n, err := Uninstall(UninstallOptions{
		Target: dir, Tools: []Tool{ToolClaude, ToolOpenCode}, KnownPacks: []string{"go"},
	})
	if err != nil {
		t.Fatalf("Uninstall: %v", err)
	}
	if n != 0 {
		t.Errorf("want 0 removed, got %d", n)
	}
	if _, err := os.Stat(filepath.Join(userDir, "notes.md")); err != nil {
		t.Errorf("user directory deleted: %v", err)
	}
	if _, err := os.Stat(userAgent); err != nil {
		t.Errorf("user agent deleted: %v", err)
	}
}

// F2: the fallback still removes legacy installs that carry a version marker.
func TestUninstallFallbackRemovesLegacyInstall(t *testing.T) {
	dir := t.TempDir()
	legacyDir := filepath.Join(dir, ".claude", "skills", "go")
	writeTestFile(t, filepath.Join(legacyDir, "SKILL.md"), "---\nname: go\n---\n\n<!-- version: 2.0.0 -->\n# go\n")
	writeTestFile(t, filepath.Join(legacyDir, "dev.md"), "<!-- version: 2.0.0 -->\n# dev\n")

	n, err := Uninstall(UninstallOptions{
		Target: dir, Tools: []Tool{ToolClaude}, KnownPacks: []string{"go"},
	})
	if err != nil {
		t.Fatalf("Uninstall: %v", err)
	}
	if n != 1 {
		t.Errorf("want 1 removed, got %d", n)
	}
	if _, err := os.Stat(legacyDir); !os.IsNotExist(err) {
		t.Errorf("legacy install not removed: %v", err)
	}
}
