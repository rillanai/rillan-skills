// Package v1alpha1 contains API Schema definitions for the cache v1alpha1 API group.
// +kubebuilder:object:generate=true
// +groupName=cache.example.com
package v1alpha1

import (
	"k8s.io/apimachinery/pkg/runtime/schema"
)

// Group is the API group of this package.
const Group = "cache.example.com"

// GroupVersion is group version used to register these objects.
var GroupVersion = schema.GroupVersion{Group: Group, Version: "v1alpha1"}
