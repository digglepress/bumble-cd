// Terraform provider for reviewed BumbleCD Stack executions.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/hashicorp/terraform-plugin-sdk/v2/diag"
	"github.com/hashicorp/terraform-plugin-sdk/v2/helper/schema"
	"github.com/hashicorp/terraform-plugin-sdk/v2/helper/validation"
	"github.com/hashicorp/terraform-plugin-sdk/v2/plugin"
)

func main() {
	plugin.Serve(&plugin.ServeOpts{ProviderFunc: provider})
}

func provider() *schema.Provider {
	return &schema.Provider{ResourcesMap: map[string]*schema.Resource{
		"bumblecd_stack_plan": {
			Description:   "Receipt for applying an existing reviewed plan. Destroy only removes the receipt.",
			CreateContext: apply,
			ReadContext:   func(context.Context, *schema.ResourceData, interface{}) diag.Diagnostics { return nil },
			DeleteContext: func(_ context.Context, d *schema.ResourceData, _ interface{}) diag.Diagnostics {
				d.SetId("")
				return nil
			},
			Schema: map[string]*schema.Schema{
				"dashboard":   {Type: schema.TypeString, Required: true, ForceNew: true},
				"plan_id":     {Type: schema.TypeInt, Required: true, ForceNew: true, ValidateFunc: validation.IntAtLeast(1)},
				"applied_at":  {Type: schema.TypeString, Computed: true},
				"deployments": {Type: schema.TypeList, Computed: true, Elem: &schema.Schema{Type: schema.TypeInt}},
			},
		},
	}}
}

type receipt struct {
	ID          int    `json:"id"`
	AppliedAt   string `json:"applied_at"`
	Deployments []int  `json:"deployments"`
}

func submit(ctx context.Context, dashboard string, plan int, token string) (receipt, error) {
	var data receipt
	u, err := url.Parse(dashboard)
	if err != nil || u.Hostname() == "" || u.User != nil || u.Scheme != "https" || u.Path != "" || u.RawQuery != "" || u.ForceQuery || u.Fragment != "" || plan < 1 || token == "" {
		return data, fmt.Errorf("provide an HTTPS dashboard origin, positive plan ID and scoped BUMBLECD_TOKEN")
	}
	u.Path = "/api/v1/stack-plans/" + strconv.Itoa(plan) + "/apply"
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, u.String(), strings.NewReader("{}"))
	if err != nil {
		return data, fmt.Errorf("invalid request")
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Content-Type", "application/json")
	client := http.Client{Timeout: 2 * time.Minute, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		return data, fmt.Errorf("cannot confirm application of plan %d, check the dashboard before retrying", plan)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return data, fmt.Errorf("plan %d returned HTTP %d", plan, resp.StatusCode)
	}
	err = json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&data)
	if err != nil || data.ID != plan || data.AppliedAt == "" || data.Deployments == nil {
		return data, fmt.Errorf("invalid plan receipt")
	}
	return data, nil
}

func apply(ctx context.Context, d *schema.ResourceData, _ interface{}) diag.Diagnostics {
	dashboard := strings.TrimSuffix(d.Get("dashboard").(string), "/")
	if dashboard != strings.TrimSuffix(os.Getenv("BUMBLECD_URL"), "/") {
		return diag.Errorf("BUMBLECD_URL must match the reviewed dashboard")
	}
	plan := d.Get("plan_id").(int)
	result, err := submit(ctx, dashboard, plan, os.Getenv("BUMBLECD_TOKEN"))
	if err != nil {
		return diag.FromErr(err)
	}
	d.SetId(dashboard + "/api/v1/stack-plans/" + strconv.Itoa(plan))
	if err := d.Set("applied_at", result.AppliedAt); err != nil {
		return diag.FromErr(err)
	}
	if err := d.Set("deployments", result.Deployments); err != nil {
		return diag.FromErr(err)
	}
	return nil
}
