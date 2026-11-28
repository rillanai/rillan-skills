// Command app prints a greeting.
package main

import (
	"context"
	"fmt"
	"os"
	"os/signal"

	"example.com/fixture/greet"
)

func init() {}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	token, _ := os.LookupEnv("APP_TOKEN")
	fmt.Println(greet.Hello(os.Getenv("APP_NAME")), len(token), ctx.Err())
}
