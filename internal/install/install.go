// SPDX-FileCopyrightText: 2026 Rillan AI LLC
// SPDX-License-Identifier: Apache-2.0

// Package install writes embedded skill packs into a target repository (or the
// user's home, for --global) using each tool's native skills directory.
//
// Each pack is a directory holding a router SKILL.md plus zero or more
// `<mode>.md` files, and every supported tool loads that directory verbatim.
// Every tool other than Claude reads the cross-tool `.agents/skills` directory,
// so it is written once per run, with one manifest entry per tool.
package install

import (
	"bufio"
	"bytes"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// skillsRoot is the directory inside the embedded FS where skill packs live.
const skillsRoot = "skills"

// routerFile is the per-pack entry point that carries the pack's frontmatter
// and version.
const routerFile = "SKILL.md"

// Tool identifies which assistant to install for.
type Tool string

// Supported tool identifiers.
const (
	ToolClaude   Tool = "claude"
	ToolCodex    Tool = "codex"
	ToolOpenCode Tool = "opencode"
	ToolCopilot  Tool = "copilot"
	// ToolGrok is recognized so users can request it explicitly, but it has no
	// well-defined skills directory. The installer skips it with a clear
	// warning and a manual-copy hint rather than failing the whole run.
	ToolGrok Tool = "grok"
)

// AllTools returns every tool the installer knows about, in stable order.
// Tools without a resolvable skills directory (e.g. Grok) are included so
// "--tool all" can report them as skipped rather than silently omitting them.
func AllTools() []Tool {
	return []Tool{ToolClaude, ToolCodex, ToolOpenCode, ToolCopilot, ToolGrok}
}

// Options control an install run.
type Options struct {
	Target string // target repo dir (project install); ignored when Global is set
	Tools  []Tool
	Packs  []string
	// ToolPacks, when set, narrows the packs installed for each tool to the
	// listed names (Packs must still contain all of them). update uses it to
	// refresh exactly what the manifest records in a single run, so shared
	// directories are still written once.
	ToolPacks map[Tool][]string
	DryRun    bool
	Force     bool
	// Global installs into each tool's user-level config directory under Home
	// instead of into a per-repository target.
	Global bool
	// Home is the user's home directory used to resolve global paths. Empty
	// means resolve via os.UserHomeDir() (overridable mainly for tests).
	Home string
	// Version and Commit are the rillan-skills release being installed; they
	// are stamped into each pack's skill.lock.yaml. Empty Version means a
	// local build ("dev").
	Version string
	Commit  string
	Logger  func(format string, args ...any)
}

// SkillsDir returns the directory under which a tool's per-pack skill
// directories are written, and whether the tool is supported in the requested
// mode.
//
// When global is true, target is ignored and paths are resolved under home;
// otherwise they are resolved under target. Tools with no resolvable directory
// (e.g. Grok) return ("", false).
func SkillsDir(t Tool, target, home string, global bool) (string, bool) {
	if global {
		switch t {
		case ToolClaude:
			return filepath.Join(home, ".claude", "skills"), true
		case ToolCodex, ToolOpenCode, ToolCopilot:
			// All read the cross-tool user skills directory.
			return filepath.Join(home, ".agents", "skills"), true
		default:
			return "", false
		}
	}
	switch t {
	case ToolClaude:
		return filepath.Join(target, ".claude", "skills"), true
	case ToolCodex, ToolOpenCode, ToolCopilot:
		return filepath.Join(target, ".agents", "skills"), true
	default:
		return "", false
	}
}

// legacyLayout is where rillan-skills v1.2.x and earlier wrote a tool's packs.
// It is only read: uninstall's no-manifest fallback looks there, and installs
// move manifest-recorded packs out of it.
type legacyLayout struct {
	base string
	// singleFile marks the old OpenCode layout: one `<pack>.md` agent file
	// instead of a pack directory.
	singleFile bool
}

// legacySkillsDir returns the pre-v1.3 layout for tools whose location changed.
func legacySkillsDir(t Tool, target, home string, global bool) (legacyLayout, bool) {
	root := target
	if global {
		root = home
	}
	switch t {
	case ToolCodex:
		return legacyLayout{base: filepath.Join(root, ".codex", "skills")}, true
	case ToolOpenCode:
		if global {
			return legacyLayout{base: filepath.Join(home, ".config", "opencode", "agent"), singleFile: true}, true
		}
		return legacyLayout{base: filepath.Join(target, ".opencode", "agents"), singleFile: true}, true
	default:
		return legacyLayout{}, false
	}
}

// path is the unit a legacy install of pack occupies.
func (l legacyLayout) path(pack string) string {
	if l.singleFile {
		return filepath.Join(l.base, pack+".md")
	}
	return filepath.Join(l.base, pack)
}

// router is the legacy file carrying the version marker.
func (l legacyLayout) router(pack string) string {
	if l.singleFile {
		return l.path(pack)
	}
	return filepath.Join(l.path(pack), routerFile)
}

// managed reports whether the pack installed in this layout was written by
// rillan-skills: a pack directory with a valid skill.lock.yaml, or (installs
// predating the lock, including the old single-file OpenCode agents) a router
// carrying a version marker.
func (l legacyLayout) managed(pack string) bool {
	if !l.singleFile {
		if lk, err := readLock(l.path(pack), pack); err == nil && lk != nil {
			return true
		}
	}
	_, ok := readVersion(l.router(pack))
	return ok
}

// ManualHint returns guidance for tools the installer cannot target directly,
// or "" when the tool is supported.
func ManualHint(t Tool) string {
	if t == ToolGrok {
		return "Grok has no standard skills directory — copy the desired packs from the rillan-skills 'skills/<pack>/' tree into your Grok prompt/config manually."
	}
	return ""
}

// ModeFile is one bundled `<mode>.md` reference file within a pack.
type ModeFile struct {
	Name     string // e.g. "policy.md"
	Contents []byte
}

// Pack is one resolved skill pack ready to be installed: a router plus its
// bundled mode files and helper scripts.
type Pack struct {
	Name   string // directory name, e.g. "go"
	Router []byte // contents of SKILL.md
	Modes  []ModeFile
	// Scripts are the pack's `scripts/<name>.py` helpers, installed
	// executable under the pack directory's scripts/ subdirectory.
	Scripts []ModeFile
}

// scriptsDir is the per-pack subdirectory holding helper scripts.
const scriptsDir = "scripts"

// scriptNameExpr is the allowed form of a helper script's file name. Scripts
// are stdlib Python so they run unchanged on Linux, macOS and Windows.
var scriptNameExpr = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]*\.py$`)

// Run installs the requested packs into the target for each requested tool. It
// returns the number of pack directories that were written (or would be
// written, in dry-run mode); a directory shared by several tools counts once.
func Run(efs fs.FS, opts Options) (int, error) {
	if opts.Logger == nil {
		opts.Logger = func(string, ...any) {}
	}
	if len(opts.Tools) == 0 {
		opts.Tools = []Tool{ToolClaude}
	}
	if opts.Version == "" {
		opts.Version = DevVersion
	}
	if opts.Global {
		if opts.Home == "" {
			h, err := os.UserHomeDir()
			if err != nil {
				return 0, fmt.Errorf("install: resolve home directory: %w", err)
			}
			opts.Home = h
		}
	} else {
		if opts.Target == "" {
			return 0, fmt.Errorf("install: target directory is required")
		}
		abs, err := filepath.Abs(opts.Target)
		if err != nil {
			return 0, err
		}
		if st, err := os.Stat(abs); err != nil || !st.IsDir() {
			return 0, fmt.Errorf("install: target %q is not a directory", abs)
		}
		opts.Target = abs
	}

	packs, err := loadPacks(efs, opts.Packs)
	if err != nil {
		return 0, err
	}

	root := opts.Target
	if opts.Global {
		root = opts.Home
	}
	man, err := LoadManifest(root)
	if err != nil {
		return 0, fmt.Errorf("install: read manifest: %w", err)
	}
	man.Global = opts.Global

	r := &runner{opts: opts, root: root, man: man, current: map[string]Tool{}}
	for _, t := range opts.Tools {
		base, ok := SkillsDir(t, opts.Target, opts.Home, opts.Global)
		if !ok {
			if hint := ManualHint(t); hint != "" {
				opts.Logger("[!] %s: skipped — %s", t, hint)
			} else {
				opts.Logger("[!] %s: no skills directory for this tool — skipped", t)
			}
			continue
		}
		for _, p := range packs {
			if opts.ToolPacks != nil && !contains(opts.ToolPacks[t], p.Name) {
				continue
			}
			if err := r.installPack(t, base, p); err != nil {
				return r.count, err
			}
		}
	}
	if r.dirty && !opts.DryRun {
		if err := man.Save(root); err != nil {
			return r.count, fmt.Errorf("install: write manifest: %w", err)
		}
	}
	return r.count, nil
}

// runner carries the per-run state shared across tools.
type runner struct {
	opts  Options
	root  string
	man   *Manifest
	count int
	dirty bool
	// current maps each pack directory known to hold the bundled version in
	// this run (just written, or already up to date) to the tool that
	// handled it, so tools sharing the directory do not write it again.
	current map[string]Tool
}

func (r *runner) installPack(t Tool, base string, p Pack) error {
	log := r.opts.Logger
	dest := InstalledPath(base, p.Name)
	marker := routerDest(base, p.Name)
	files := relFiles(r.root, packFiles(base, p))
	relDest := relPath(r.root, dest)

	var prev *Entry
	if i := r.man.find(string(t), p.Name); i >= 0 {
		e := r.man.Entries[i]
		prev = &e
	}
	// A recorded install outside the new pack directory was made by an older
	// release at a since-changed path: write the new location, then remove
	// the recorded old files.
	moving := prev != nil && hasFileOutside(prev.Files, relDest)
	version := r.opts.Version
	entry := Entry{Tool: string(t), Pack: p.Name, Version: version, Files: files}

	if by, ok := r.current[dest]; ok {
		log("[=] %s/%s: shares %s with %s — already current", t, p.Name, dest, by)
		if r.opts.DryRun && moving {
			log("[dry-run] %s/%s would remove old install %s", t, p.Name, strings.Join(prev.Files, ", "))
		}
		if !r.opts.DryRun {
			if moving {
				r.removeMoved(t, p.Name, prev.Files, relDest)
			} else if prev != nil {
				r.removeStale(t, p.Name, prev.Files, files, relDest)
			}
			r.man.upsert(entry)
			r.dirty = true
		}
		return nil
	}

	// Never write over something this installer did not put there: not even
	// --force overrides this, since it would destroy user-authored content
	// that shares a bundled pack's name. A move does not own the new path yet.
	ownsDest := prev != nil && !moving
	if !ownsDest && unmanagedOnDisk(base, p.Name) {
		if moving {
			log("[!] %s/%s: %s exists and was not installed by rillan-skills — leaving the old install in place (move it aside to migrate)", t, p.Name, dest)
		} else {
			log("[!] %s/%s: %s exists and was not installed by rillan-skills — skipping (move it aside to install the bundled pack)", t, p.Name, dest)
		}
		return nil
	}

	lock, lockErr := readLock(dest, p.Name)
	if lockErr != nil {
		log("[!] %s/%s: %v — treating the install as unrecorded", t, p.Name, lockErr)
		lock = nil
	}
	installed := ""
	if lock != nil {
		installed = lock.Spec.Version
	} else if v, ok := readVersion(marker); ok {
		installed = "pack " + v // pre-lock install: its own pack version, not a release
	}

	// A valid lock at the destination protects it whether this tool is
	// updating in place or moving an old install into a directory another
	// tool already owns: local edits and a newer release both win unless
	// --force.
	if lock != nil && !r.opts.Force {
		if edited := modifiedFiles(dest, lock); len(edited) > 0 {
			log("[!] %s/%s: %d installed file(s) changed since install (%s) — skipping to keep your edits (use --force to overwrite)", t, p.Name, len(edited), strings.Join(edited, ", "))
			return nil
		}
		if isRelease(lock.Spec.Version) && isRelease(version) && compareSemver(trimV(version), trimV(lock.Spec.Version)) < 0 {
			log("[!] %s/%s: installed by newer rillan-skills %s than this %s — skipping (use --force to downgrade)", t, p.Name, lock.Spec.Version, version)
			return nil
		}
	}

	// Unchanged content: leave the files, but bring the lock and this tool's
	// manifest entry up to date (release, and the recorded file list, so a
	// file a sharing tool already dropped is deleted rather than forgotten).
	if lock != nil && !moving && !r.opts.Force && sameDigests(lock.Spec.Digests, p.digests()) {
		r.current[dest] = t
		if lock.Spec.Version == version && prev != nil && prev.Version == version && sameFileList(prev.Files, files) {
			log("[=] %s/%s: up-to-date (%s)", t, p.Name, version)
			return nil
		}
		if lock.Spec.Version != version {
			log("[=] %s/%s: content unchanged — recorded as %s (was %s)", t, p.Name, version, lock.Spec.Version)
		} else {
			log("[=] %s/%s: content unchanged (%s) — refreshing the manifest record", t, p.Name, version)
		}
		if r.opts.DryRun {
			return nil
		}
		if lock.Spec.Version != version {
			if err := r.writeLock(dest, p); err != nil {
				return fmt.Errorf("install %s: %w", p.Name, err)
			}
		}
		if prev != nil {
			r.removeStale(t, p.Name, prev.Files, files, relDest)
		}
		r.man.upsert(entry)
		r.dirty = true
		return nil
	}

	verb := fmt.Sprintf("installed %s", version)
	switch {
	case moving:
		verb = fmt.Sprintf("moved, now %s", version)
	case installed != "" && installed == version:
		verb = fmt.Sprintf("reinstalled %s", version)
	case installed != "":
		verb = fmt.Sprintf("updated %s -> %s", installed, version)
	}
	if r.opts.DryRun {
		if moving {
			log("[dry-run] %s/%s move %s -> %s", t, p.Name, strings.Join(prev.Files, ", "), marker)
		}
		log("[dry-run] %s/%s %s -> %s", t, p.Name, verb, marker)
		r.current[dest] = t
		r.count++
		return nil
	}
	if err := writePack(base, p); err != nil {
		return fmt.Errorf("install %s: %w", p.Name, err)
	}
	if err := r.writeLock(dest, p); err != nil {
		return fmt.Errorf("install %s: %w", p.Name, err)
	}
	r.current[dest] = t
	log("[+] %s/%s %s -> %s", t, p.Name, verb, marker)
	if moving {
		r.removeMoved(t, p.Name, prev.Files, relDest)
	} else if prev != nil {
		r.removeStale(t, p.Name, prev.Files, files, relDest)
	}
	r.man.upsert(entry)
	r.dirty = true
	r.count++
	return nil
}

// writeLock writes the pack's skill.lock.yaml for the release being installed.
func (r *runner) writeLock(dest string, p Pack) error {
	b, err := marshalLock(newLock(p, r.opts.Version, r.opts.Commit))
	if err != nil {
		return err
	}
	return writeFile(lockPath(dest), b)
}

// removeStale deletes files a previous install of (t, pack) recorded inside
// relDest that the bundled version no longer ships (a dropped mode file or
// script), so an upgrade leaves exactly the current pack on disk. Files
// another manifest entry still records are kept.
func (r *runner) removeStale(t Tool, pack string, recorded, current []string, relDest string) {
	for _, rel := range recorded {
		if !isUnder(rel, relDest) || contains(current, rel) || r.man.sharedBy(rel, string(t), pack, nil) {
			continue
		}
		p, ok := safeJoin(r.root, rel)
		if !ok {
			r.opts.Logger("[!] %s/%s: refusing to remove out-of-scope path %q", t, pack, rel)
			continue
		}
		if err := os.Remove(p); err != nil {
			if !os.IsNotExist(err) {
				r.opts.Logger("[!] %s/%s: could not remove dropped file %s: %v", t, pack, p, err)
			}
			continue
		}
		pruneEmptyPackDir(p, pack)
		r.opts.Logger("[-] %s/%s: removed %s (no longer in the pack)", t, pack, rel)
	}
}

// removeMoved deletes the files an older install of (t, pack) recorded outside
// relDest, now that the pack lives at relDest. Files another manifest entry
// still records are kept.
func (r *runner) removeMoved(t Tool, pack string, recorded []string, relDest string) {
	var removed []string // display units: the old pack dir, or a single file
	for _, rel := range recorded {
		if isUnder(rel, relDest) || r.man.sharedBy(rel, string(t), pack, nil) {
			continue
		}
		p, ok := safeJoin(r.root, rel)
		if !ok {
			r.opts.Logger("[!] %s/%s: refusing to remove out-of-scope path %q", t, pack, rel)
			continue
		}
		if err := os.Remove(p); err != nil && !os.IsNotExist(err) {
			r.opts.Logger("[!] %s/%s: could not remove old file %s: %v", t, pack, p, err)
			continue
		}
		pruneEmptyPackDir(p, pack)
		unit := rel
		if d := path.Dir(rel); path.Base(d) == pack {
			unit = d + "/"
		}
		if !contains(removed, unit) {
			removed = append(removed, unit)
		}
	}
	if len(removed) == 0 {
		return
	}
	// Drop the old tool directories too once nothing is left in them, so a
	// moved install leaves no empty .codex/skills or .opencode/agents behind.
	if old, ok := legacySkillsDir(t, r.opts.Target, r.opts.Home, r.opts.Global); ok {
		if os.Remove(old.base) == nil {
			_ = os.Remove(filepath.Dir(old.base))
		}
	}
	r.opts.Logger("[~] %s/%s: removed old install at %s", t, pack, strings.Join(removed, ", "))
}

// writePack writes a pack's directory (SKILL.md, mode files and scripts/)
// under base.
func writePack(base string, p Pack) error {
	dir := InstalledPath(base, p.Name)
	if err := writeFile(filepath.Join(dir, routerFile), p.Router); err != nil {
		return err
	}
	for _, m := range p.Modes {
		if err := writeFile(filepath.Join(dir, m.Name), m.Contents); err != nil {
			return err
		}
	}
	for _, s := range p.Scripts {
		dest := filepath.Join(dir, scriptsDir, s.Name)
		if err := writeFile(dest, s.Contents); err != nil {
			return err
		}
		// Helper scripts are run by the agent; make them executable where
		// the platform has the notion (a no-op on Windows).
		if err := os.Chmod(dest, 0o755); err != nil { //nolint:gosec // scripts are meant to be executable
			return err
		}
	}
	return nil
}

// packFiles lists the absolute files a pack writes under base, for the manifest.
func packFiles(base string, p Pack) []string {
	dir := InstalledPath(base, p.Name)
	files := []string{filepath.Join(dir, routerFile)}
	for _, m := range p.Modes {
		files = append(files, filepath.Join(dir, m.Name))
	}
	for _, s := range p.Scripts {
		files = append(files, filepath.Join(dir, scriptsDir, s.Name))
	}
	return append(files, lockPath(dir))
}

// relFiles converts absolute paths to slash-relative paths under root for
// stable, portable manifest storage.
func relFiles(root string, abs []string) []string {
	out := make([]string, 0, len(abs))
	for _, f := range abs {
		out = append(out, relPath(root, f))
	}
	return out
}

func relPath(root, abs string) string {
	if rel, err := filepath.Rel(root, abs); err == nil {
		return filepath.ToSlash(rel)
	}
	return filepath.ToSlash(abs)
}

// isUnder reports whether the slash-relative path rel lies inside dir.
func isUnder(rel, dir string) bool {
	return strings.HasPrefix(rel, strings.TrimSuffix(dir, "/")+"/")
}

func hasFileOutside(files []string, dir string) bool {
	for _, f := range files {
		if !isUnder(f, dir) {
			return true
		}
	}
	return false
}

// sameFileList reports whether two recorded file lists hold the same paths.
func sameFileList(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for _, f := range a {
		if !contains(b, f) {
			return false
		}
	}
	return true
}

func contains(list []string, s string) bool {
	for _, v := range list {
		if v == s {
			return true
		}
	}
	return false
}

// pruneEmptyPackDir removes the now-empty directories between a just-removed
// file and its pack directory (e.g. scripts/, then the pack directory itself).
// It does nothing for a file that is not inside a directory named after the
// pack, so shared parents (a tool's skills or agents directory) are never
// removed.
func pruneEmptyPackDir(file, pack string) {
	var chain []string
	for d := filepath.Dir(file); ; d = filepath.Dir(d) {
		chain = append(chain, d)
		if filepath.Base(d) == pack {
			break
		}
		// Packs nest at most one level (scripts/); stop before reaching a
		// shared parent.
		if len(chain) > 2 || filepath.Dir(d) == d {
			return
		}
	}
	for _, d := range chain {
		if os.Remove(d) != nil { // fails harmlessly when not empty
			return
		}
	}
}

// InstalledPath returns the pack directory under base. It is the unit removed
// on uninstall.
func InstalledPath(base, pack string) string {
	return filepath.Join(base, pack)
}

// routerDest returns the router SKILL.md whose version is checked for
// idempotent installs.
func routerDest(base, pack string) string {
	return filepath.Join(InstalledPath(base, pack), routerFile)
}

func writeFile(dest string, contents []byte) error {
	if err := os.MkdirAll(filepath.Dir(dest), 0o755); err != nil { //nolint:gosec // skills are intentionally world-readable in the user's home
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(dest), ".rillan-skills-*.tmp")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer func() { _ = os.Remove(tmpName) }()
	if _, err := io.Copy(tmp, bytes.NewReader(contents)); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmpName, dest)
}

var versionCommentExpr = regexp.MustCompile(`(?m)^<!--\s*version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*-->`)

// loadPacks reads each requested pack directory from the embedded FS, taking
// SKILL.md as the router (and version source) and every other `*.md` as a mode.
func loadPacks(efs fs.FS, names []string) ([]Pack, error) {
	var out []Pack
	for _, name := range names {
		dir := path.Join(skillsRoot, name)
		entries, err := fs.ReadDir(efs, dir)
		if err != nil {
			// Pack not embedded — skip silently rather than fail; lets the
			// detector add forward-looking packs without breaking.
			continue
		}
		p := Pack{Name: name}
		var modes []ModeFile
		for _, e := range entries {
			if e.IsDir() || !strings.HasSuffix(e.Name(), ".md") {
				continue
			}
			body, err := fs.ReadFile(efs, path.Join(dir, e.Name()))
			if err != nil {
				return nil, fmt.Errorf("read %s/%s: %w", dir, e.Name(), err)
			}
			if e.Name() == routerFile {
				p.Router = body
				continue
			}
			modes = append(modes, ModeFile{Name: e.Name(), Contents: body})
		}
		if p.Router == nil {
			return nil, fmt.Errorf("pack %q has no %s", name, routerFile)
		}
		scripts, err := loadScripts(efs, path.Join(dir, scriptsDir))
		if err != nil {
			return nil, fmt.Errorf("pack %q: %w", name, err)
		}
		p.Scripts = scripts
		// Skill loaders (VS Code / Copilot in particular) silently drop a
		// skill whose frontmatter name differs from its directory name.
		if got := frontmatterName(p.Router); got != name {
			return nil, fmt.Errorf("pack %q: %s frontmatter name is %q, must match the directory name", name, routerFile, got)
		}
		sort.Slice(modes, func(i, j int) bool { return modes[i].Name < modes[j].Name })
		p.Modes = modes
		out = append(out, p)
	}
	return out, nil
}

// loadScripts reads a pack's scripts/ directory, if any. Only top-level
// `<name>.py` files are scripts; names starting with "." or "_" (editor files,
// __pycache__) are ignored, and any other file is an error so a non-portable
// helper cannot ship by accident.
func loadScripts(efs fs.FS, dir string) ([]ModeFile, error) {
	entries, err := fs.ReadDir(efs, dir)
	if err != nil {
		return nil, nil // no scripts/ directory
	}
	var out []ModeFile
	for _, e := range entries {
		n := e.Name()
		if strings.HasPrefix(n, ".") || strings.HasPrefix(n, "_") {
			continue
		}
		if e.IsDir() || !scriptNameExpr.MatchString(n) {
			return nil, fmt.Errorf("%s/%s: scripts must be top-level lowercase .py files", dir, n)
		}
		body, err := fs.ReadFile(efs, path.Join(dir, n))
		if err != nil {
			return nil, fmt.Errorf("read %s/%s: %w", dir, n, err)
		}
		out = append(out, ModeFile{Name: n, Contents: body})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out, nil
}

// frontmatterName returns the `name:` value from a SKILL.md YAML frontmatter
// block, or "" when there is no frontmatter or no name.
func frontmatterName(body []byte) string {
	sc := bufio.NewScanner(bytes.NewReader(body))
	if !sc.Scan() || strings.TrimSpace(sc.Text()) != "---" {
		return ""
	}
	for sc.Scan() {
		line := sc.Text()
		if strings.TrimSpace(line) == "---" {
			return ""
		}
		if v, ok := strings.CutPrefix(line, "name:"); ok {
			return strings.Trim(strings.TrimSpace(v), `"'`)
		}
	}
	return ""
}

func parseVersion(body []byte) string {
	if m := versionCommentExpr.FindSubmatch(body); len(m) == 2 {
		return string(m[1])
	}
	return ""
}

// managedOnDisk reports whether the pack directory at base was installed by
// this tool: it holds a valid skill.lock.yaml, or (installs predating the
// lock) its router carries a version marker.
func managedOnDisk(base, pack string) bool {
	if l, err := readLock(InstalledPath(base, pack), pack); err == nil && l != nil {
		return true
	}
	_, ok := readVersion(routerDest(base, pack))
	return ok
}

// unmanagedOnDisk reports whether the pack's install path holds content this
// installer did not write: it exists, is not an empty directory, and has no
// version-marked router.
func unmanagedOnDisk(base, pack string) bool {
	p := InstalledPath(base, pack)
	st, err := os.Stat(p)
	if err != nil {
		return false
	}
	if st.IsDir() {
		entries, err := os.ReadDir(p)
		if err == nil && len(entries) == 0 {
			return false
		}
	}
	return !managedOnDisk(base, pack)
}

// readVersion returns the version comment of an installed skill file if it
// exists, used for idempotent installs.
func readVersion(dest string) (string, bool) {
	b, err := os.ReadFile(dest) //nolint:gosec // path is constructed from the configured target dir, not user-controlled at read time
	if err != nil {
		return "", false
	}
	v := parseVersion(b)
	return v, v != ""
}
