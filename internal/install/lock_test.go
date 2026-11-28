// SPDX-FileCopyrightText: 2026 Rillan AI LLC
// SPDX-License-Identifier: Apache-2.0

package install

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func goDir(root string) string { return filepath.Join(root, ".claude", "skills", "go") }

// The lock names the pack, the release and the source commit, and its digests
// match exactly the files written; rendering is deterministic.
func TestRunWritesLock(t *testing.T) {
	dir := t.TempDir()
	opts := Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, Version: "1.4.0", Commit: "abc123"}
	if _, err := Run(scriptFixture("x", "inventory.py"), opts); err != nil {
		t.Fatal(err)
	}
	l, err := readLock(goDir(dir), "go")
	if err != nil || l == nil {
		t.Fatalf("readLock: %+v %v", l, err)
	}
	if l.APIVersion != LockAPIVersion || l.Kind != LockKind || l.Metadata.Name != "go" {
		t.Errorf("lock identity: %+v", l)
	}
	if l.Spec.Version != "1.4.0" || l.Spec.Source.Commit != "abc123" || l.Spec.Source.Repository != SourceRepository {
		t.Errorf("lock spec: %+v", l.Spec)
	}
	want := []string{"SKILL.md", "audit.md", "scripts/inventory.py"}
	if len(l.Spec.Digests) != len(want) {
		t.Fatalf("digests: %v", l.Spec.Digests)
	}
	for _, rel := range want {
		b, err := os.ReadFile(filepath.Join(goDir(dir), filepath.FromSlash(rel)))
		if err != nil {
			t.Fatal(err)
		}
		if l.Spec.Digests[rel] != digestOf(b) {
			t.Errorf("%s: digest %s does not match the written file", rel, l.Spec.Digests[rel])
		}
	}
	if len(modifiedFiles(goDir(dir), l)) != 0 {
		t.Error("fresh install reported as modified")
	}

	first := readTestFile(t, lockPath(goDir(dir)))
	forced := opts
	forced.Force = true
	if _, err := Run(scriptFixture("x", "inventory.py"), forced); err != nil {
		t.Fatal(err)
	}
	if got := readTestFile(t, lockPath(goDir(dir))); got != first {
		t.Errorf("lock not deterministic:\n%s\nvs\n%s", first, got)
	}
	if !strings.HasPrefix(first, "# Written by rillan-skills") || !strings.Contains(first, "apiVersion: "+LockAPIVersion) {
		t.Errorf("unexpected lock rendering:\n%s", first)
	}
}

// A local edit is kept and reported on update; --force overwrites it.
func TestRunKeepsLocalEdits(t *testing.T) {
	dir := t.TempDir()
	opts := Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, Version: "1.0.0"}
	if _, err := Run(versionedFixture("a"), opts); err != nil {
		t.Fatal(err)
	}
	edited := filepath.Join(goDir(dir), "dev.md")
	writeTestFile(t, edited, "# my tweaks\n")

	var logs []string
	up := opts
	up.Version = "1.1.0"
	up.Logger = func(f string, a ...any) { logs = append(logs, fmtLine(f, a...)) }
	n, err := Run(versionedFixture("b"), up)
	if err != nil {
		t.Fatal(err)
	}
	if n != 0 || readTestFile(t, edited) != "# my tweaks\n" {
		t.Errorf("local edit overwritten without --force (n=%d)", n)
	}
	if !strings.Contains(strings.Join(logs, "\n"), "changed since install (dev.md)") {
		t.Errorf("want a local-edit warning naming dev.md, got %v", logs)
	}

	up.Force = true
	if n, err := Run(versionedFixture("b"), up); err != nil || n != 1 {
		t.Fatalf("forced: n=%d err=%v", n, err)
	}
	if readTestFile(t, edited) == "# my tweaks\n" {
		t.Error("--force did not overwrite the edited file")
	}
}

// A deleted installed file also counts as a local change.
func TestRunTreatsDeletedFileAsEdit(t *testing.T) {
	dir := t.TempDir()
	opts := Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, Version: "1.0.0"}
	if _, err := Run(versionedFixture("a"), opts); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(goDir(dir), "dev.md")); err != nil {
		t.Fatal(err)
	}
	l, _ := readLock(goDir(dir), "go")
	if got := modifiedFiles(goDir(dir), l); len(got) != 1 || got[0] != "dev.md" {
		t.Errorf("modifiedFiles = %v, want [dev.md]", got)
	}
}

// A lock that isn't ours (wrong kind or pack) doesn't make the directory
// managed; with a manifest entry the install still proceeds.
func TestReadLockRejectsForeignFiles(t *testing.T) {
	dir := t.TempDir()
	for name, body := range map[string]string{
		"wrong kind": "apiVersion: " + LockAPIVersion + "\nkind: Other\nmetadata:\n  name: go\nspec:\n  digests:\n    SKILL.md: sha256:00\n",
		"wrong pack": "apiVersion: " + LockAPIVersion + "\nkind: " + LockKind + "\nmetadata:\n  name: rust\nspec:\n  digests:\n    SKILL.md: sha256:00\n",
		"no digests": "apiVersion: " + LockAPIVersion + "\nkind: " + LockKind + "\nmetadata:\n  name: go\nspec:\n  version: 1.0.0\n",
		"not yaml":   ":\n\t- [",
	} {
		writeTestFile(t, filepath.Join(dir, LockFile), body)
		if l, err := readLock(dir, "go"); err == nil || l != nil {
			t.Errorf("%s: want an error, got %+v", name, l)
		}
	}
	if l, err := readLock(t.TempDir(), "go"); err != nil || l != nil {
		t.Errorf("missing lock: want (nil, nil), got %+v %v", l, err)
	}
}

// A user-authored skill with a foreign lock-like file is still protected.
func TestRunRefusesDirWithForeignLock(t *testing.T) {
	dir := t.TempDir()
	writeTestFile(t, filepath.Join(goDir(dir), "SKILL.md"), "---\nname: go\n---\n# mine\n")
	writeTestFile(t, filepath.Join(goDir(dir), LockFile), "kind: Something\n")
	n, err := Run(versionedFixture("a"), Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, Force: true})
	if err != nil || n != 0 {
		t.Fatalf("n=%d err=%v, want the user skill left alone", n, err)
	}
	if !strings.Contains(readTestFile(t, filepath.Join(goDir(dir), "SKILL.md")), "# mine") {
		t.Error("user skill overwritten")
	}
}

// Installs predating the lock (router version marker, no lock) upgrade and
// gain a lock.
func TestRunUpgradesPreLockInstall(t *testing.T) {
	dir := t.TempDir()
	writeTestFile(t, filepath.Join(goDir(dir), "SKILL.md"), "---\nname: go\n---\n\n<!-- version: 3.3.0 -->\n# go\n")
	var logs []string
	n, err := Run(versionedFixture("a"), Options{
		Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, Version: "1.4.0",
		Logger: func(f string, a ...any) { logs = append(logs, fmtLine(f, a...)) },
	})
	if err != nil || n != 1 {
		t.Fatalf("n=%d err=%v", n, err)
	}
	if l, err := readLock(goDir(dir), "go"); err != nil || l == nil || l.Spec.Version != "1.4.0" {
		t.Errorf("no lock after upgrading a pre-lock install: %+v %v", l, err)
	}
	if !strings.Contains(strings.Join(logs, "\n"), "updated pack 3.3.0 -> 1.4.0") {
		t.Errorf("want the pre-lock version in the status, got %v", logs)
	}
}

// Uninstall removes the lock with the rest of the pack.
func TestUninstallRemovesLock(t *testing.T) {
	dir := t.TempDir()
	if _, err := Run(versionedFixture("a"), Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}}); err != nil {
		t.Fatal(err)
	}
	if _, err := Uninstall(UninstallOptions{Target: dir, Tools: []Tool{ToolClaude}}); err != nil {
		t.Fatal(err)
	}
	if exists(t, dir, ".claude/skills/go") {
		t.Error("pack directory (with lock) left after uninstall")
	}
}

// A local build stamps "dev", and dev never blocks as a downgrade.
func TestRunDevVersion(t *testing.T) {
	dir := t.TempDir()
	opts := Options{Target: dir, Tools: []Tool{ToolClaude}, Packs: []string{"go"}, Version: "2.0.0"}
	if _, err := Run(versionedFixture("a"), opts); err != nil {
		t.Fatal(err)
	}
	dev := opts
	dev.Version = ""
	if n, err := Run(versionedFixture("b"), dev); err != nil || n != 1 {
		t.Fatalf("dev over release: n=%d err=%v want 1", n, err)
	}
	if l, _ := readLock(goDir(dir), "go"); l == nil || l.Spec.Version != DevVersion {
		t.Errorf("dev build lock: %+v", l)
	}
}
