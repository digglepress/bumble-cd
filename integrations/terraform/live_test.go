package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"os"
	"strconv"
	"testing"

	"github.com/hashicorp/terraform-plugin-sdk/v2/helper/schema"
)

// Test only a loopback Django LiveServer. The forwarding server gives the
// provider a trusted HTTPS origin without installing a test CA on the host.
func TestDjangoPlan(t *testing.T) {
	origin := os.Getenv("BUMBLECD_TEST_API")
	if origin == "" {
		t.Skip("Run with tests.test_provider_live")
	}
	base, err := url.Parse(origin)
	if err != nil || base.Hostname() != "127.0.0.1" || base.Scheme != "http" || base.User != nil {
		t.Fatal("Expected local test API")
	}
	proxy := httputil.NewSingleHostReverseProxy(base)
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		r.Host = base.Host
		proxy.ServeHTTP(w, r)
	}))
	defer server.Close()
	old := http.DefaultTransport
	http.DefaultTransport = server.Client().Transport
	defer func() { http.DefaultTransport = old }()
	t.Setenv("BUMBLECD_URL", server.URL)
	plan, err := strconv.Atoi(os.Getenv("BUMBLECD_TEST_PLAN"))
	if err != nil {
		t.Fatal(err)
	}
	resource := provider().ResourcesMap["bumblecd_stack_plan"]
	data := schema.TestResourceDataRaw(t, resource.Schema, map[string]interface{}{"dashboard": server.URL, "plan_id": plan})
	if diag := resource.CreateContext(context.Background(), data, nil); diag.HasError() || data.Id() == "" {
		t.Fatalf("Plan application failed: %v", diag)
	}
	if len(data.Get("deployments").([]interface{})) != 1 {
		t.Fatal("Expected a deployment receipt")
	}
}
