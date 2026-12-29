package main

import (
	"context"
	"io"
	"net/http"
	"strings"
	"testing"
)

type transport func(*http.Request) (*http.Response, error)

func (f transport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestReceipts(t *testing.T) {
	if err := provider().InternalValidate(); err != nil {
		t.Fatal(err)
	}
	old := http.DefaultTransport
	defer func() { http.DefaultTransport = old }()
	calls := 0
	http.DefaultTransport = transport(func(r *http.Request) (*http.Response, error) {
		calls++
		if r.Method != "POST" || r.URL.Path != "/api/v1/stack-plans/12/apply" || r.Header.Get("Authorization") != "Bearer test" {
			t.Fatal("unexpected request")
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"id":12,"applied_at":"2026-12-01","deployments":[42]}`))}, nil
	})
	for _, endpoint := range []string{"http://test", "https://user@host", "https://example.org/path"} {
		if _, err := submit(context.Background(), endpoint, 12, "test"); err == nil {
			t.Fatal("expected invalid origin")
		}
	}
	result, err := submit(context.Background(), "https://test.example", 12, "test")
	if err != nil || len(result.Deployments) != 1 || calls != 1 {
		t.Fatal("expected one valid plan submission")
	}
}
