package util

import "strings"

// ID identifies a thing.
type ID = string

// Set is a generic set.
type Set[T comparable] map[T]struct{}

// Add inserts v.
func (s Set[T]) Add(v T) { s[v] = struct{}{} }

// Trim trims surrounding space.
func Trim(s string) string { return strings.TrimSpace(s) }

// Unused is never called.
func Unused(
	a int,
	b int,
) int {
	return a + b
}
