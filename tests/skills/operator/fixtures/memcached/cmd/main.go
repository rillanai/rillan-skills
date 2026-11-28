package main

import (
	"os"

	ctrl "sigs.k8s.io/controller-runtime"

	"example.com/memcached/internal/controller"
)

func main() {
	mgr, err := ctrl.NewManager(ctrl.GetConfigOrDie(), ctrl.Options{
		LeaderElection:   true,
		LeaderElectionID: "memcached.example.com",
	})
	if err != nil {
		os.Exit(1)
	}
	if err := (&controller.MemcachedReconciler{Client: mgr.GetClient()}).SetupWithManager(mgr); err != nil {
		os.Exit(1)
	}
}
