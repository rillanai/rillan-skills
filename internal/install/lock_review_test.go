// SPDX-FileCopyrightText: 2026 Rillan AI LLC
// SPDX-License-Identifier: Apache-2.0

package install

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"testing/fstest"
)

// Moving a legacy Codex install into an .agents/skills directory Copilot
// already owns must respect the destination lock: Copilot's local edits are
// kept (and the old install left in place) without --force.
func TestMoveRespectsDestinationLock(t *testing.T) {
	dir := t.TempDir()
	if _, err := Run(versionedFixture("a"), Options{Target: dir, Tools: []Tool{ToolCopilot}, Packs: []string{"go"}, Version: "1.0.0"}); err != nil {
		t.Fatal(err)
	}
	edited := filepath.Join(dir, ".agents", "skills", "go", "dev.md")
	writeTestFile(t, edited, "# copilot user's edit\n")

	// A v1.2.x Codex install recorded at the old path.
	legacy := filepath.Join(dir, ".codex", "skills", "go", "SKILL.md")
	writeTestFile(t, legacy, "---\nname: go\n---\n\n<!-- version: 3.0.0 -->\n# go\n")
	man, err := LoadManifest(dir)
	if err != nil {
		t.Fatal(err)
	}
	man.upsert(Entry{Tool: "codex", Pack: "go", Version: "3.0.0", Files: []string{".codex/skills/go/SKILL.md"}})
	if err := man.Save(dir); err != nil {
		t.Fatal(err)
	}

	n, err := Run(versionedFixture("b"), Options{Target: dir, Tools: []Tool{ToolCodex}, Packs: []string{"go"}, Version: "1.1.0"})
	if err != nil {
		t.Fatal(err)
	}
	if n != 0 {
		t.Errorf("want the move skipped, got %d written", n)
	}
	if readTestFile(t, edited) != "# copilot user's edit\n" {
		t.Error("Copilot's edited file overwritten by Codex's move without --force")
	}
	if _, err := os.Stat(legacy); err != nil {
		t.Errorf("old Codex install removed although the move was skipped: %v", err)
	}
}

// With no manifest, uninstall still removes a lock-installed pack whose
// router carries no version marker.
func TestUninstallFallbackRemovesLockedPack(t *testing.T) {
	dir := t.TempDir()
	versionFree := fstest.MapFS{
		"skills/go/SKILL.md": {Data: []byte("---\nname: go\ndescription: test\n---\n# go\n")},
		"skills/go/dev.md":   {Data: []byte("# dev\n")},
	}
	if _, err := Run(versionFree, Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, Version: "1.0.0"}); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(ManifestPath(dir)); err != nil {
		t.Fatal(err)
	}
	n, err := Uninstall(UninstallOptions{Target: dir, Tools: []Tool{ToolClaude}, KnownPacks: []string{"go"}})
	if err != nil {
		t.Fatal(err)
	}
	if n != 1 || exists(t, dir, ".claude/skills/go") {
		t.Errorf("locked pack without a manifest not removed by the fallback (n=%d)", n)
	}
}

// When Codex and Copilot share a pack and Codex alone updates to a release
// that drops a script, the script stays for Copilot; Copilot's later
// unchanged-content update must delete it rather than forget it.
func TestUnchangedContentUpdateRemovesDroppedSharedFile(t *testing.T) {
	dir := t.TempDir()
	if _, err := Run(scriptFixture("1", "inventory.py", "old.py"), Options{Target: dir, Tools: []Tool{ToolCodex, ToolCopilot}, Packs: []string{"go"}, Version: "1.0.0"}); err != nil {
		t.Fatal(err)
	}
	if _, err := Run(scriptFixture("2", "inventory.py"), Options{Target: dir, Tools: []Tool{ToolCodex}, Packs: []string{"go"}, Version: "1.1.0"}); err != nil {
		t.Fatal(err)
	}
	if !exists(t, dir, ".agents/skills/go/scripts/old.py") {
		t.Fatal("old.py removed while Copilot still recorded it")
	}
	if _, err := Run(scriptFixture("2", "inventory.py"), Options{Target: dir, Tools: []Tool{ToolCopilot}, Packs: []string{"go"}, Version: "1.1.0"}); err != nil {
		t.Fatal(err)
	}
	if exists(t, dir, ".agents/skills/go/scripts/old.py") {
		t.Error("old.py left on disk, untracked, after Copilot's unchanged-content update")
	}
	man := mustManifest(t, dir)
	for _, e := range man.Entries {
		if contains(e.Files, ".agents/skills/go/scripts/old.py") {
			t.Errorf("%s still records the dropped script", e.Tool)
		}
	}
}

// An older binary with identical pack content must not rewrite a newer
// release's lock and manifest record without --force.
func TestOlderBinarySameContentKeepsNewerRecord(t *testing.T) {
	dir := t.TempDir()
	if _, err := Run(versionedFixture("a"), Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, Version: "1.5.0"}); err != nil {
		t.Fatal(err)
	}
	var logs []string
	n, err := Run(versionedFixture("a"), Options{
		Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, Version: "1.4.0",
		Logger: func(f string, a ...any) { logs = append(logs, fmtLine(f, a...)) },
	})
	if err != nil || n != 0 {
		t.Fatalf("n=%d err=%v", n, err)
	}
	if l, _ := readLock(goDir(dir), "go"); l == nil || l.Spec.Version != "1.5.0" {
		t.Errorf("newer release's lock rewritten by an older binary: %+v", l)
	}
	if v := mustManifest(t, dir).Recorded("claude", "go"); v != "1.5.0" {
		t.Errorf("manifest = %q, want 1.5.0 kept", v)
	}
	if !strings.Contains(strings.Join(logs, "\n"), "installed by newer rillan-skills 1.5.0") {
		t.Errorf("want a downgrade warning, got %v", logs)
	}
}
