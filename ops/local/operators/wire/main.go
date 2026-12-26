package main

import (
	"context"
	"encoding/json"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/structpb"
	"os"
	"time"
)

func main() {
	conn, err := grpc.NewClient("127.0.0.1:50051", grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		panic(err)
	}
	defer conn.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	const tenant = "00000000-0000-4000-8000-000000000001"
	const role = "00000000-0000-4000-8000-000000000020"
	const member = "00000000-0000-4000-8000-000000000041"
	const user = "00000000-0000-4000-8000-000000000010"
	result := map[string]any{}
	call := func(name, path string, fields map[string]any) {
		in, err := structpb.NewStruct(fields)
		if err != nil {
			panic(err)
		}
		out := new(structpb.Struct)
		err = conn.Invoke(ctx, "/tenant."+path, in, out)
		if err != nil {
			result[name] = []string{status.Code(err).String(), status.Convert(err).Message()}
		} else {
			result[name] = out.AsMap()
		}
	}
	perm := func(name string, tenantID, memberID any) {
		call(name, "PermissionService/CheckPermission", map[string]any{"role_id": role, "permission": "billing:read", "tenant_id": tenantID, "member_id": memberID})
	}
	perm("scoped", tenant, member)
	perm("legacy", nil, nil)
	perm("empty", tenant, "")
	perm("wrong-member", tenant, false)
	perm("missing-tenant", nil, member)
	perm("wrong-tenant", "bad", member)
	perm("foreign", "00000000-0000-4000-8000-000000000002", member)
	call("invalid-role", "PermissionService/CheckPermission", map[string]any{"role_id": "bad", "permission": "read"})
	call("missing-member", "MembershipService/CheckActiveMembership", map[string]any{"tenant_id": tenant})
	call("active", "MembershipService/CheckActiveMembership", map[string]any{"tenant_id": tenant, "member_id": member})
	call("catalog", "CatalogPolicyService/GetPublicCatalogPolicy", nil)
	call("fee", "FeePolicyService/GetPlatformFeePolicy", nil)
	for _, v := range []float64{0, 1, 2, 2.5} {
		key := map[float64]string{0: "zero", 1: "stale", 2: "admin", 2.5: "fractional"}[v]
		call(key, "PlatformAdminService/CheckActive", map[string]any{"user_id": user, "platform_factor_version": v})
	}
	if err := json.NewEncoder(os.Stdout).Encode(result); err != nil {
		panic(err)
	}
}
