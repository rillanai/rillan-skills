// Package greet builds greetings.
package greet

import "example.com/fixture/internal/util"

// DefaultName is used when no name is given.
const DefaultName = "world"

var Version = "1.0"

// Greeter greets with a prefix.
type Greeter struct {
	Prefix string
}

// Greet returns the prefixed greeting.
func (g *Greeter) Greet(name string) string {
	return g.Prefix + Hello(name)
}

// Hello greets name.
func Hello(name string) string {
	return "hello, " + normalize(name)
}

func normalize(s string) string {
	if s == "" {
		return DefaultName
	}
	return util.Trim(s)
}
