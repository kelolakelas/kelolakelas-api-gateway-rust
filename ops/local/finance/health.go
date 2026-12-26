// Run with the pinned Go Identity module's grpc dependency.
package main

import (
	"context"
	"fmt"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	health "google.golang.org/grpc/health/grpc_health_v1"
	"google.golang.org/grpc/metadata"
	"os"
	"time"
)

func main() {
	conn, err := grpc.NewClient("127.0.0.1:50051", grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		panic(err)
	}
	defer conn.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	ctx = metadata.AppendToOutgoingContext(ctx, "x-request-id", "fixture-health")
	client := health.NewHealthClient(conn)
	if len(os.Args) == 2 && os.Args[1] == "watch" {
		stream, err := client.Watch(ctx, &health.HealthCheckRequest{})
		if err != nil {
			panic(err)
		}
		reply, err := stream.Recv()
		if err != nil {
			panic(err)
		}
		fmt.Println(reply.Status)
		_, err = stream.Recv()
		if err == nil || ctx.Err() != nil {
			panic("watch was not stopped by the server")
		}
		return
	}
	reply, err := client.Check(ctx, &health.HealthCheckRequest{})
	if err != nil {
		panic(err)
	}
	fmt.Println(reply.Status)
}
