package main

import (
	"context"
	"encoding/json"
	client "github.com/kelolakelas/kelolakelas-chat-service/pkg/grpcclient"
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
	c := must(client.New(target, timeout))
	defer c.Close()
	result["member"] = must(c.CheckActiveMembership(ctx, tenant, member))
	result["permission"] = must(c.CheckPermission(ctx, tenant, role, member, "billing:read"))
	if err := json.NewEncoder(os.Stdout).Encode(result); err != nil {
		panic(err)
	}
}
