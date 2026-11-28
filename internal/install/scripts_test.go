// SPDX-FileCopyrightText: 2026 Rillan AI LLC
// SPDX-License-Identifier: Apache-2.0

package install

import (
	"os"
	"path/filepath"
	"runtime"
	"testing"
	"testing/fstest"
)

// scriptFixture is a "go" pack at version with a mode file and the given
// helper scripts.
func scriptFixture(version string, scripts ...string) fstest.MapFS {
	m := fstest.MapFS{
		"skills/go/SKILL.md": {Data: []byte("---\nname: go\ndescription: test\n---\n\n<!-- version: " + version + " -->\n# go\n")},
		"skills/go/audit.md": {Data: []byte("<!-- version: " + version + " -->\n# audit\n")},
	}
	for _, s := range scripts {
		m["skills/go/scripts/"+s] = &fstest.MapFile{Data: []byte("#!/usr/bin/env python3\nprint('" + s + "')\n")}
	}
	return m
}

func TestLoadPacksReadsScripts(t *testing.T) {
	mfs := scriptFixture("1.0.0", "z_tool.py", "inventory.py")
	mfs["skills/go/scripts/__pycache__/inventory.cpython-312.pyc"] = &fstest.MapFile{Data: []byte{0}}
	mfs["skills/go/scripts/.inventory.py.swp"] = &fstest.MapFile{Data: []byte{0}}
	packs, err := loadPacks(mfs, []string{"go"})
	if err != nil {
		t.Fatal(err)
	}
	got := packs[0].Scripts
	if len(got) != 2 || got[0].Name != "inventory.py" || got[1].Name != "z_tool.py" {
		t.Errorf("want sorted [inventory.py z_tool.py], ignoring __pycache__ and dotfiles; got %+v", got)
	}
	if len(packs[0].Modes) != 1 {
		t.Errorf("scripts must not be loaded as modes: %+v", packs[0].Modes)
	}
}

func TestLoadPacksRejectsNonPortableScripts(t *testing.T) {
	for _, bad := range []string{"run.sh", "Inventory.py", "helpers/util.py", "data.json"} {
		mfs := scriptFixture("1.0.0")
		mfs["skills/go/scripts/"+bad] = &fstest.MapFile{Data: []byte("x")}
		if _, err := loadPacks(mfs, []string{"go"}); err == nil {
			t.Errorf("%s: want an error for a non-portable script", bad)
		}
	}
}

func TestRunInstallsScriptsExecutable(t *testing.T) {
	dir := t.TempDir()
	if _, err := Run(scriptFixture("1.0.0", "inventory.py"), Options{Target: dir, Tools: []Tool{ToolClaude, ToolCodex}, Packs: []string{"go"}}); err != nil {
		t.Fatal(err)
	}
	for _, rel := range []string{".claude/skills/go/scripts/inventory.py", ".agents/skills/go/scripts/inventory.py"} {
		st, err := os.Stat(filepath.Join(dir, filepath.FromSlash(rel)))
		if err != nil {
			t.Fatalf("missing %s: %v", rel, err)
		}
		if runtime.GOOS != "windows" && st.Mode().Perm()&0o111 == 0 {
			t.Errorf("%s is not executable: %v", rel, st.Mode())
		}
	}
	man, _ := LoadManifest(dir)
	if !contains(man.Entries[man.find("claude", "go")].Files, ".claude/skills/go/scripts/inventory.py") {
		t.Errorf("script not recorded in manifest: %+v", man.Entries)
	}
}

// An upgrade that drops a script removes it, and the emptied scripts/
// directory with it; the rest of the pack stays.
func TestRunRemovesDroppedFilesOnUpgrade(t *testing.T) {
	dir := t.TempDir()
	opts := Options{Target: dir, Tools: []Tool{ToolCodex, ToolCopilot}, Packs: []string{"go"}}
	if _, err := Run(scriptFixture("1.0.0", "inventory.py", "old.py"), opts); err != nil {
		t.Fatal(err)
	}
	if _, err := Run(scriptFixture("1.1.0", "inventory.py"), opts); err != nil {
		t.Fatal(err)
	}
	if exists(t, dir, ".agents/skills/go/scripts/old.py") {
		t.Error("dropped script left on disk after upgrade")
	}
	if !exists(t, dir, ".agents/skills/go/scripts/inventory.py") {
		t.Error("kept script removed")
	}
	man, _ := LoadManifest(dir)
	for _, e := range man.Entries {
		if contains(e.Files, ".agents/skills/go/scripts/old.py") {
			t.Errorf("%s still records the dropped script", e.Tool)
		}
	}

	if _, err := Run(scriptFixture("1.2.0"), opts); err != nil {
		t.Fatal(err)
	}
	if exists(t, dir, ".agents/skills/go/scripts") {
		t.Error("empty scripts/ directory left after the last script was dropped")
	}
	if !exists(t, dir, ".agents/skills/go/SKILL.md") {
		t.Error("pack removed along with scripts/")
	}
}

// Uninstall removes scripts/ and the pack directory.
func TestUninstallRemovesScriptsDir(t *testing.T) {
	dir := t.TempDir()
	if _, err := Run(scriptFixture("1.0.0", "inventory.py"), Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}}); err != nil {
		t.Fatal(err)
	}
	if _, err := Uninstall(UninstallOptions{Target: dir, Tools: []Tool{ToolClaude}}); err != nil {
		t.Fatal(err)
	}
	if exists(t, dir, ".claude/skills/go") {
		t.Error("pack directory (with scripts/) not removed on uninstall")
	}
	if !exists(t, dir, ".claude/skills") {
		t.Error("shared skills directory should be left in place")
	}
}

func TestPruneEmptyPackDirStopsAtPack(t *testing.T) {
	root := t.TempDir()
	// A file directly in a shared directory (the old OpenCode layout) never
	// prunes that directory.
	shared := filepath.Join(root, ".opencode", "agents")
	if err := os.MkdirAll(shared, 0o750); err != nil {
		t.Fatal(err)
	}
	pruneEmptyPackDir(filepath.Join(shared, "go.md"), "go")
	if _, err := os.Stat(shared); err != nil {
		t.Errorf("shared directory pruned: %v", err)
	}
}
