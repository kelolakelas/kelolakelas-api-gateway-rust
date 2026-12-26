package main

import (
	"context"
	"encoding/json"
	client "github.com/kelolakelas/kelolakelas-billing-service/pkg/identity"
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
	p := must(client.NewPermissionClient(target, timeout))
	defer p.Close()
	result["permission"] = must(p.CheckPermission(ctx, tenant, role, member, "billing:read"))
	a := must(client.NewPlatformAdminClient(target, timeout))
	defer a.Close()
	result["admin"] = must(a.CheckActive(ctx, user, 2))
	f := must(client.NewFeePolicyClient(target, timeout))
	defer f.Close()
	result["fee"] = must(f.AppliedPlatformFeePolicy(ctx))
	if err := json.NewEncoder(os.Stdout).Encode(result); err != nil {
		panic(err)
	}
}
