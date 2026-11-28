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

func exists(t *testing.T, root, rel string) bool {
	t.Helper()
	_, err := os.Stat(filepath.Join(root, filepath.FromSlash(rel)))
	return err == nil
}

// Fresh installs land in each tool's native skills directory, in project and
// global mode.
func TestRunFreshInstallTargets(t *testing.T) {
	cases := []struct {
		tool    Tool
		project string
		global  string
	}{
		{ToolCodex, ".agents/skills/go", ".agents/skills/go"},
		{ToolOpenCode, ".agents/skills/go", ".agents/skills/go"},
		{ToolCopilot, ".agents/skills/go", ".agents/skills/go"},
	}
	for _, c := range cases {
		for _, global := range []bool{false, true} {
			root := t.TempDir()
			opts := Options{Tools: []Tool{c.tool}, Packs: []string{"go"}}
			want := c.project
			if global {
				opts.Global, opts.Home, want = true, root, c.global
			} else {
				opts.Target = root
			}
			n, err := Run(fixture(), opts)
			if err != nil || n != 1 {
				t.Fatalf("%s global=%v: n=%d err=%v", c.tool, global, n, err)
			}
			for _, f := range []string{"SKILL.md", "dev.md", "policy.md"} {
				if !exists(t, root, want+"/"+f) {
					t.Errorf("%s global=%v: missing %s/%s", c.tool, global, want, f)
				}
			}
			man, _ := LoadManifest(root)
			i := man.find(string(c.tool), "go")
			if i < 0 || !isUnder(man.Entries[i].Files[0], want) {
				t.Errorf("%s global=%v: manifest does not record %s: %+v", c.tool, global, want, man.Entries)
			}
		}
	}
}

// --tool all writes each pack once per distinct directory and records every
// tool that shares it.
func TestRunAllToolsWritesSharedDirOnce(t *testing.T) {
	dir := t.TempDir()
	var logs []string
	n, err := Run(fixture(), Options{
		Target: dir, Tools: AllTools(), Packs: []string{"go", "security"},
		Logger: func(f string, a ...any) { logs = append(logs, fmtLine(f, a...)) },
	})
	if err != nil {
		t.Fatalf("Run: %v", err)
	}
	// 2 packs x 2 distinct dirs (.claude, .agents); grok skipped.
	if n != 4 {
		t.Errorf("want 4 pack directories written, got %d", n)
	}
	var writes, shares int
	for _, l := range logs {
		if strings.Contains(l, "[+]") && strings.Contains(l, filepath.FromSlash(".agents/skills/go/")) {
			writes++
		}
		if strings.Contains(l, "shares") {
			shares++
		}
	}
	// opencode and copilot share codex's directory for both packs.
	if writes != 1 || shares != 4 {
		t.Errorf("want .agents/skills/go written once and 4 shared notes, got writes=%d shares=%d: %v", writes, shares, logs)
	}
	man, _ := LoadManifest(dir)
	codex := man.find("codex", "go")
	if codex < 0 {
		t.Fatalf("want a manifest entry for codex, got %+v", man.Entries)
	}
	for _, tool := range []string{"opencode", "copilot"} {
		i := man.find(tool, "go")
		if i < 0 {
			t.Fatalf("want a manifest entry for %s, got %+v", tool, man.Entries)
		}
		if strings.Join(man.Entries[i].Files, ",") != strings.Join(man.Entries[codex].Files, ",") {
			t.Errorf("%s should record codex's files: %v vs %v", tool, man.Entries[i].Files, man.Entries[codex].Files)
		}
	}
}

// Installing Copilot after Codex already wrote the shared directory records it
// without rewriting anything.
func TestRunSharedDirAcrossRunsIsRecorded(t *testing.T) {
	dir := t.TempDir()
	if _, err := Run(fixture(), Options{Target: dir, Tools: []Tool{ToolCodex}, Packs: []string{"go"}, Version: "3.0.0"}); err != nil {
		t.Fatal(err)
	}
	n, err := Run(fixture(), Options{Target: dir, Tools: []Tool{ToolCopilot}, Packs: []string{"go"}, Version: "3.0.0"})
	if err != nil {
		t.Fatal(err)
	}
	if n != 0 {
		t.Errorf("want 0 writes for an already-current shared dir, got %d", n)
	}
	man, _ := LoadManifest(dir)
	if man.Recorded("copilot", "go") != "3.0.0" {
		t.Errorf("copilot not recorded: %+v", man.Entries)
	}
}

// legacyInstall lays down what rillan-skills v1.2.x wrote for Codex and
// OpenCode, with the manifest recording it.
func legacyInstall(t *testing.T, root string, global bool) {
	t.Helper()
	codexBase, ocFile := ".codex/skills/go", ".opencode/agents/go.md"
	if global {
		ocFile = ".config/opencode/agent/go.md"
	}
	writeTestFile(t, filepath.Join(root, filepath.FromSlash(codexBase+"/SKILL.md")), "---\nname: go\n---\n\n<!-- version: 3.0.0 -->\n# go\n")
	writeTestFile(t, filepath.Join(root, filepath.FromSlash(codexBase+"/dev.md")), "<!-- version: 3.0.0 -->\n# dev\n")
	writeTestFile(t, filepath.Join(root, filepath.FromSlash(ocFile)), "---\nname: go\n---\n\n<!-- version: 3.0.0 -->\n# go\n\n## dev\n")
	m := &Manifest{Global: global, Entries: []Entry{
		{Tool: "codex", Pack: "go", Version: "3.0.0", Files: []string{codexBase + "/SKILL.md", codexBase + "/dev.md"}},
		{Tool: "opencode", Pack: "go", Version: "3.0.0", Files: []string{ocFile}},
	}}
	if err := m.Save(root); err != nil {
		t.Fatal(err)
	}
}

// update (a Run over the manifest-recorded tools and packs) moves a v1.2.x
// install to the new locations even when the version is unchanged, and
// removes the old files.
func TestRunMovesLegacyInstalls(t *testing.T) {
	for _, global := range []bool{false, true} {
		root := t.TempDir()
		legacyInstall(t, root, global)
		// A user's own file next to the old skills dir must survive the move.
		writeTestFile(t, filepath.Join(root, ".codex", "config.toml"), "model = \"x\"\n")
		opts := Options{
			Tools:     []Tool{ToolCodex, ToolOpenCode},
			Packs:     []string{"go"},
			ToolPacks: map[Tool][]string{ToolCodex: {"go"}, ToolOpenCode: {"go"}},
		}
		if global {
			opts.Global, opts.Home = true, root
		} else {
			opts.Target = root
		}
		n, err := Run(fixture(), opts)
		if err != nil {
			t.Fatalf("global=%v: Run: %v", global, err)
		}
		// Codex and OpenCode both move into the one shared .agents directory.
		if n != 1 {
			t.Errorf("global=%v: want 1 pack directory written, got %d", global, n)
		}
		oldOC := ".opencode/agents"
		if global {
			oldOC = ".config/opencode/agent"
		}
		for _, rel := range []string{".agents/skills/go/SKILL.md", ".agents/skills/go/policy.md"} {
			if !exists(t, root, rel) {
				t.Errorf("global=%v: missing new %s", global, rel)
			}
		}
		for _, rel := range []string{".codex/skills/go", oldOC + "/go.md"} {
			if exists(t, root, rel) {
				t.Errorf("global=%v: old %s not removed", global, rel)
			}
		}
		// Emptied old tool directories are pruned; non-empty parents stay.
		if exists(t, root, ".codex/skills") || exists(t, root, oldOC) {
			t.Errorf("global=%v: empty old skills directories should be removed", global)
		}
		if !exists(t, root, ".codex/config.toml") {
			t.Errorf("global=%v: unrelated file in .codex was removed", global)
		}
		man, _ := LoadManifest(root)
		for _, e := range man.Entries {
			for _, f := range e.Files {
				if strings.HasPrefix(f, ".codex/") || strings.Contains(f, "/agent") {
					t.Errorf("global=%v: manifest still records old path %s", global, f)
				}
			}
		}
		// A second run is a no-op.
		if n, err := Run(fixture(), opts); err != nil || n != 0 {
			t.Errorf("global=%v: second run n=%d err=%v, want 0", global, n, err)
		}
	}
}

// A move never overwrites user content at the new path: the old install stays
// and the manifest keeps pointing at it.
func TestRunMoveBlockedByUnmanagedDest(t *testing.T) {
	dir := t.TempDir()
	legacyInstall(t, dir, false)
	mine := filepath.Join(dir, ".agents", "skills", "go", "SKILL.md")
	writeTestFile(t, mine, "---\nname: go\n---\n# my own\n")

	n, err := Run(fixture(), Options{Target: dir, Tools: []Tool{ToolCodex}, Packs: []string{"go"}, Force: true})
	if err != nil {
		t.Fatal(err)
	}
	if n != 0 {
		t.Errorf("want 0 written, got %d", n)
	}
	if got := readTestFile(t, mine); !strings.Contains(got, "my own") {
		t.Errorf("user skill overwritten: %s", got)
	}
	if !exists(t, dir, ".codex/skills/go/SKILL.md") {
		t.Error("old install removed although the move was skipped")
	}
	man, _ := LoadManifest(dir)
	if f := man.Entries[man.find("codex", "go")].Files[0]; !strings.HasPrefix(f, ".codex/") {
		t.Errorf("manifest entry changed although the move was skipped: %s", f)
	}
}

// Dry-run reports a move without touching disk or the manifest.
func TestRunMoveDryRun(t *testing.T) {
	dir := t.TempDir()
	legacyInstall(t, dir, false)
	var logs []string
	n, err := Run(fixture(), Options{
		Target: dir, Tools: []Tool{ToolCodex}, Packs: []string{"go"}, DryRun: true,
		Logger: func(f string, a ...any) { logs = append(logs, fmtLine(f, a...)) },
	})
	if err != nil || n != 1 {
		t.Fatalf("n=%d err=%v", n, err)
	}
	if exists(t, dir, ".agents") || !exists(t, dir, ".codex/skills/go/SKILL.md") {
		t.Error("dry-run changed files")
	}
	if !strings.Contains(strings.Join(logs, "\n"), "move .codex/skills/go/SKILL.md") {
		t.Errorf("want a move line, got %v", logs)
	}
}

// uninstall removes manifest-recorded packs at the old paths.
func TestUninstallLegacyManifestPaths(t *testing.T) {
	dir := t.TempDir()
	legacyInstall(t, dir, false)
	n, err := Uninstall(UninstallOptions{Target: dir, Tools: []Tool{ToolCodex, ToolOpenCode}})
	if err != nil {
		t.Fatal(err)
	}
	if n != 2 {
		t.Errorf("want 2 removed, got %d", n)
	}
	if exists(t, dir, ".codex/skills/go") || exists(t, dir, ".opencode/agents/go.md") {
		t.Error("old-path packs not removed")
	}
}

// With no manifest, uninstall still finds version-marked packs at the old
// paths.
func TestUninstallFallbackRemovesLegacyPaths(t *testing.T) {
	dir := t.TempDir()
	legacyInstall(t, dir, false)
	if err := os.Remove(ManifestPath(dir)); err != nil {
		t.Fatal(err)
	}
	n, err := Uninstall(UninstallOptions{Target: dir, Tools: []Tool{ToolCodex, ToolOpenCode}, KnownPacks: []string{"go"}})
	if err != nil {
		t.Fatal(err)
	}
	if n != 2 {
		t.Errorf("want 2 removed, got %d", n)
	}
	if exists(t, dir, ".codex/skills/go") || exists(t, dir, ".opencode/agents/go.md") {
		t.Error("legacy packs not removed by fallback")
	}
}

// Uninstalling one tool keeps files another installed tool shares; removing
// the last one deletes them.
func TestUninstallKeepsSharedFiles(t *testing.T) {
	dir := t.TempDir()
	if _, err := Run(fixture(), Options{Target: dir, Tools: []Tool{ToolCodex, ToolCopilot}, Packs: []string{"go"}}); err != nil {
		t.Fatal(err)
	}
	if _, err := Uninstall(UninstallOptions{Target: dir, Tools: []Tool{ToolCodex}}); err != nil {
		t.Fatal(err)
	}
	if !exists(t, dir, ".agents/skills/go/SKILL.md") {
		t.Fatal("shared files removed while copilot is still installed")
	}
	man, _ := LoadManifest(dir)
	if man.find("codex", "go") >= 0 || man.find("copilot", "go") < 0 {
		t.Errorf("unexpected manifest after codex uninstall: %+v", man.Entries)
	}
	// Copilot's fallback path must not be used for codex either: with codex
	// no longer recorded, a codex uninstall leaves copilot's files alone.
	if _, err := Uninstall(UninstallOptions{Target: dir, Tools: []Tool{ToolCodex}, KnownPacks: []string{"go"}}); err != nil {
		t.Fatal(err)
	}
	if !exists(t, dir, ".agents/skills/go/SKILL.md") {
		t.Fatal("codex fallback removed files recorded for copilot")
	}
	n, err := Uninstall(UninstallOptions{Target: dir, Tools: []Tool{ToolCopilot}})
	if err != nil {
		t.Fatal(err)
	}
	if n != 1 || exists(t, dir, ".agents/skills/go") {
		t.Errorf("last sharing tool should remove the pack: n=%d", n)
	}
}

// Uninstalling every sharing tool at once removes the files.
func TestUninstallAllSharingToolsTogether(t *testing.T) {
	dir := t.TempDir()
	if _, err := Run(fixture(), Options{Target: dir, Tools: []Tool{ToolCodex, ToolCopilot}, Packs: []string{"go"}}); err != nil {
		t.Fatal(err)
	}
	if _, err := Uninstall(UninstallOptions{Target: dir, Tools: []Tool{ToolCodex, ToolCopilot}}); err != nil {
		t.Fatal(err)
	}
	if exists(t, dir, ".agents/skills/go") {
		t.Error("pack should be removed when all sharing tools are uninstalled")
	}
	man, _ := LoadManifest(dir)
	if len(man.Entries) != 0 {
		t.Errorf("want empty manifest, got %+v", man.Entries)
	}
}

func TestLoadPacksRequiresNameMatchingDir(t *testing.T) {
	cases := map[string]string{
		"mismatch": "---\nname: golang\ndescription: x\n---\n# go\n",
		"missing":  "---\ndescription: x\n---\n# go\n",
		"no-front": "# go\n",
	}
	for label, router := range cases {
		mfs := fstest.MapFS{"skills/go/SKILL.md": {Data: []byte(router)}}
		if _, err := loadPacks(mfs, []string{"go"}); err == nil {
			t.Errorf("%s: want a name-mismatch error", label)
		}
	}
	quoted := fstest.MapFS{"skills/go/SKILL.md": {Data: []byte("---\nname: \"go\"\n---\n")}}
	if _, err := loadPacks(quoted, []string{"go"}); err != nil {
		t.Errorf("quoted name should match: %v", err)
	}
}
