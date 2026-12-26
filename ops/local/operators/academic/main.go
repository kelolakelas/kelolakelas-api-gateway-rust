package main

import (
	"context"
	"encoding/json"
	client "github.com/kelolakelas/kelolakelas-academic-service/pkg/grpcclient"
	"os"
	"time"
)

func must[T any](v T, err error) T {
	if err != nil {
		panic(err)
	}
	return v
}

func main() {
	ctx := context.Background()
	const target = "127.0.0.1:50051"
	const tenant = "00000000-0000-4000-8000-000000000001"
	const role = "00000000-0000-4000-8000-000000000020"
	const member = "00000000-0000-4000-8000-000000000041"
	const user = "00000000-0000-4000-8000-000000000010"
	const timeout = 3 * time.Second
	result := map[string]any{}
	t := must(client.NewTenantClient(target, timeout))
	defer t.Close()
	active, msg, err := t.ValidateTenantStatus(ctx, tenant)
	if err != nil {
		panic(err)
	}
	result["active"] = active
	result["message"] = msg
	result["public"] = must(t.GetTenantPublicInfo(ctx, []string{tenant, "bad", "00000000-0000-4000-8000-000000000002", tenant}))
	c := must(client.NewCatalogPolicyClient(target, timeout))
	defer c.Close()
	result["catalog"] = must(c.GetPublicCatalogPolicy(ctx))
	p := must(client.NewPermissionClient(target, timeout))
	defer p.Close()
	result["permission"] = must(p.CheckPermission(ctx, tenant, role, member, "billing:read"))
	if err := json.NewEncoder(os.Stdout).Encode(result); err != nil {
		panic(err)
	}
}
