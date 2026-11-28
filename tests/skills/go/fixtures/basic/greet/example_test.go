package greet_test

import (
	"fmt"

	"example.com/fixture/greet"
)

func ExampleHello() {
	fmt.Println(greet.Hello("gopher"))
	// Output: hello, gopher
}
