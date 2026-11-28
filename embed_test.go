// SPDX-FileCopyrightText: 2026 Rillan AI LLC
// SPDX-License-Identifier: Apache-2.0

package rillanskills_test

import (
	"io/fs"
	"slices"
	"testing"

	rillanskills "github.com/rillanai/rillan-skills"
	"github.com/rillanai/rillan-skills/internal/install"
)

// Every embedded pack must load: a router with a version and a frontmatter
// name matching its directory (skill loaders drop mismatches silently).
func TestEmbeddedPacksLoad(t *testing.T) {
	n, err := install.Run(rillanskills.Skills, install.Options{
		Target: t.TempDir(),
		Tools:  install.AllTools(),
		Packs:  rillanskills.Packs(),
		DryRun: true,
	})
	if err != nil {
		t.Fatalf("embedded packs failed to load: %v", err)
	}
	// One write per pack per distinct directory (.claude, .agents, .opencode).
	if want := 3 * len(rillanskills.Packs()); n != want {
		t.Errorf("want %d planned writes, got %d", want, n)
	}
}

// Packs() and the embedded tree must list the same packs.
func TestPacksMatchesEmbeddedTree(t *testing.T) {
	entries, err := fs.ReadDir(rillanskills.Skills, rillanskills.SkillsRoot)
	if err != nil {
		t.Fatal(err)
	}
	var embedded []string
	for _, e := range entries {
		if e.IsDir() {
			embedded = append(embedded, e.Name())
		}
	}
	listed := slices.Clone(rillanskills.Packs())
	slices.Sort(listed)
	if !slices.Equal(embedded, listed) {
		t.Errorf("Packs() = %v, embedded = %v", listed, embedded)
	}
}
