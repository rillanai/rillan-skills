// SPDX-FileCopyrightText: 2026 Rillan AI LLC
// SPDX-License-Identifier: Apache-2.0

package install

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"sort"
	"strings"

	"go.yaml.in/yaml/v3"
)

// LockFile is the file the installer writes into every installed pack
// directory. It records which release installed the pack and a digest of each
// file it wrote, so a later run can tell an unchanged pack, an upgrade, and a
// local edit apart without any version text inside the skill files.
const LockFile = "skill.lock.yaml"

// Lock file identity, Kubernetes-style.
const (
	LockAPIVersion = "skills.rillan.ai/v1alpha1"
	LockKind       = "SkillLock"
)

// SourceRepository is recorded in every lock as the pack's origin.
const SourceRepository = "github.com/rillanai/rillan-skills"

// DevVersion is the version a local, non-release build stamps.
const DevVersion = "dev"

// Lock is the on-disk skill.lock.yaml.
type Lock struct {
	APIVersion string       `yaml:"apiVersion"`
	Kind       string       `yaml:"kind"`
	Metadata   LockMetadata `yaml:"metadata"`
	Spec       LockSpec     `yaml:"spec"`
}

// LockMetadata names the pack the lock describes.
type LockMetadata struct {
	Name string `yaml:"name"`
}

// LockSpec carries the release that installed the pack and its file digests.
type LockSpec struct {
	// Version is the rillan-skills release that wrote the pack ("dev" for a
	// local build).
	Version string     `yaml:"version"`
	Source  LockSource `yaml:"source"`
	// Digests maps each file's slash path relative to the pack directory to
	// "sha256:<hex>". The lock file itself is not listed.
	Digests map[string]string `yaml:"digests"`
}

// LockSource records where the pack came from.
type LockSource struct {
	Repository string `yaml:"repository"`
	Commit     string `yaml:"commit,omitempty"`
}

// digestOf returns the lock-format digest of contents.
func digestOf(contents []byte) string {
	sum := sha256.Sum256(contents)
	return "sha256:" + hex.EncodeToString(sum[:])
}

// files returns every file the pack installs, keyed by slash path relative to
// the pack directory (SKILL.md, <mode>.md, scripts/<name>.py).
func (p Pack) files() map[string][]byte {
	out := map[string][]byte{routerFile: p.Router}
	for _, m := range p.Modes {
		out[m.Name] = m.Contents
	}
	for _, s := range p.Scripts {
		out[path.Join(scriptsDir, s.Name)] = s.Contents
	}
	return out
}

// digests returns the lock digests of the bundled pack.
func (p Pack) digests() map[string]string {
	out := map[string]string{}
	for rel, contents := range p.files() {
		out[rel] = digestOf(contents)
	}
	return out
}

// newLock builds the lock for installing p as release version.
func newLock(p Pack, version, commit string) Lock {
	if version == "" {
		version = DevVersion
	}
	return Lock{
		APIVersion: LockAPIVersion,
		Kind:       LockKind,
		Metadata:   LockMetadata{Name: p.Name},
		Spec: LockSpec{
			Version: version,
			Source:  LockSource{Repository: SourceRepository, Commit: commit},
			Digests: p.digests(),
		},
	}
}

// marshalLock renders a lock deterministically (yaml.v3 sorts map keys).
func marshalLock(l Lock) ([]byte, error) {
	var b bytes.Buffer
	b.WriteString("# Written by rillan-skills on install; do not edit. It records the release\n")
	b.WriteString("# that installed this skill and a digest of each file, so `rillan-skills\n")
	b.WriteString("# update` can tell upgrades from local edits.\n")
	enc := yaml.NewEncoder(&b)
	enc.SetIndent(2)
	if err := enc.Encode(l); err != nil {
		return nil, err
	}
	if err := enc.Close(); err != nil {
		return nil, err
	}
	return b.Bytes(), nil
}

// lockPath is the lock file inside the pack directory dir.
func lockPath(dir string) string {
	return filepath.Join(dir, LockFile)
}

// readLock reads the lock in the pack directory dir. It returns (nil, nil)
// when there is none, and an error when the file exists but is not a lock for
// pack.
func readLock(dir, pack string) (*Lock, error) {
	b, err := os.ReadFile(lockPath(dir)) //nolint:gosec // path is the configured install directory
	if err != nil {
		if os.IsNotExist(err) {
			return nil, nil
		}
		return nil, err
	}
	var l Lock
	if err := yaml.Unmarshal(b, &l); err != nil {
		return nil, fmt.Errorf("%s: %w", lockPath(dir), err)
	}
	if l.APIVersion != LockAPIVersion || l.Kind != LockKind || l.Metadata.Name != pack {
		return nil, fmt.Errorf("%s: not a %s %s for %q", lockPath(dir), LockAPIVersion, LockKind, pack)
	}
	if len(l.Spec.Digests) == 0 {
		return nil, fmt.Errorf("%s: no digests", lockPath(dir))
	}
	return &l, nil
}

// modifiedFiles lists, sorted, the files the lock records whose content on
// disk no longer matches (edited, or deleted).
func modifiedFiles(dir string, l *Lock) []string {
	var out []string
	for rel, want := range l.Spec.Digests {
		b, err := os.ReadFile(filepath.Join(dir, filepath.FromSlash(rel))) //nolint:gosec // rel comes from our own lock, joined under the install directory
		if err != nil || digestOf(b) != want {
			out = append(out, rel)
		}
	}
	sort.Strings(out)
	return out
}

// sameDigests reports whether two digest maps describe identical content.
func sameDigests(a, b map[string]string) bool {
	if len(a) != len(b) {
		return false
	}
	for k, v := range a {
		if b[k] != v {
			return false
		}
	}
	return true
}

// isRelease reports whether v looks like a release version (X.Y.Z), as
// opposed to "dev" or a snapshot, so version ordering is meaningful.
func isRelease(v string) bool {
	return semverExpr.MatchString(v)
}

// semverExpr matches a release version, with or without a leading "v".
var semverExpr = regexp.MustCompile(`^v?[0-9]+\.[0-9]+\.[0-9]+$`)

// trimV drops a leading "v" so versions compare numerically.
func trimV(v string) string {
	return strings.TrimPrefix(v, "v")
}
