"""Exercise tenant authorization with fresh Go migrations and the default RBAC seeder."""
import http.client
import json
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from checkout import parity as fixture

fixture.ENV.update(DB_PASSWORD=os.getenv("PGPASSWORD", ""))
sql, service = fixture.sql, fixture.service
PASSWORD = "Synthetic-fixture-123"


observer = None


def call(path, token="", body=None, status=200, method=None):
    headers = {"Content-Type": "application/json", "X-Request-ID": "fixture-http"}
    if token:
        headers["Authorization"] = "Bearer " + token
    conn = http.client.HTTPConnection("127.0.0.1", fixture.PORTS.get("gateway", 18080), timeout=10)
    conn.request(method or ("GET" if body is None else "POST"), "/api/v1/" + path,
                 json.dumps(body) if body is not None else None, headers)
    result = conn.getresponse()
    if path == "invitations/accept":
        assert result.getheader("Cache-Control") == "no-store"
    raw = result.read()
    conn.close()
    data = json.loads(raw) if raw else {}
    if path == "invitations/accept" and result.status >= 400:
        assert "data" not in data
    if observer:
        observer(method or ("GET" if body is None else "POST"), "/api/v1/" + path, result.status, data)
    assert result.status == status, (path, status, result.status, data.get("message"))
    return data.get("data")


def login(email):
    return call("auth/login", body=dict(email=email, password=PASSWORD))["token"]


def redis(*args):
    return subprocess.check_output(["redis-cli", "-p", "16379", "--raw", *args], text=True).strip()


def invite(admin, email, role):
    invitation = call("invitations", admin, dict(email=email, role_id=role), 201)
    assert "token" not in invitation and invitation["email_sent"]
    token = sql("identity", f"SELECT token FROM tenant_invitations WHERE id='{invitation['id']}'")
    return invitation, token


def exercise(primary, peer, suffix):
    name = "Fixture " + suffix
    owner = suffix+"@example.test"
    teacher = "teacher-"+owner
    profile = dict(first_name="New", last_name="User", password=PASSWORD)
    with service("identity", primary):
        created = call("tenants/register", body=dict(profile, email=owner, tenant_name=name), status=201)
        admin, tenant = created["token"], created["tenant_id"]
        assert "password_hash" not in created["user"]
        assert created["tenant"]["created_at"].endswith("Z")
        call("tenants/register", body=dict(profile, email=owner, tenant_name=name), status=409)
        assert call("tenants/"+tenant+"/public")["name"] == name
        assert call("tenant/settings", admin)["id"] == tenant
        requests = "creator-requests"
        assert call(requests, admin) == []
        payload = dict(target_email="  NEW@example.test ", reason="  fixture  ")
        created_request = call(requests, admin, payload, 201)
        assert created_request["target_email"] == "new@example.test"
        assert created_request["reason"] == "fixture"
        assert created_request["tenant_id"] == tenant
        assert "target_user_id" not in created_request
        call(requests, admin, payload, 409)
        call(requests, admin, dict(target_email=owner, reason="self"), 409)
        call(requests, admin, dict(target_email="bad", reason="invalid"), 400)
        call(requests, admin, dict(target_email=teacher, reason="  "), 400)
        call(requests, admin, dict(target_user_id=created["user"]["id"], target_email=teacher, reason="mismatch"), 400)
        call(requests, admin, dict(target_email=teacher), 400)
        call("tenants/settings", admin, dict(name=name, address="Address", about={"kind":"school"}), method="PATCH")
        call("tenant/settings", admin, dict(name=name, address="Address"), method="PATCH")
        assert call("tenants/settings", admin)["address"] == "Address"
        location = dict(address="Address B", latitude=-6.25, longitude=106.75)
        call("tenant/settings/location", admin, location, method="PUT")
        assert call("tenant/settings/location", admin)["latitude"] == -6.25
        call("tenant/settings/location", admin, dict(address="Invalid", latitude=91), 400, method="PUT")
        roles = {r["name"]: r["id"] for r in call("roles", admin)}
        permissions = {p["name"]: p["id"] for p in call("permissions", admin)}
        assert call("members/me/membership", admin)["role_name"] == "Creator"
        custom = call("roles", admin, dict(name="Assistant", permission_ids=[permissions["member:read"]]), 201)["id"]
        call("roles/"+roles["Creator"], admin, dict(name="Edit", permission_ids=[]), 403, method="PUT")
        call("invitations", admin, dict(email=teacher, role_id=roles["Creator"]), 403)
        old, stale = invite(admin, teacher, roles["Teacher"])
        new, token = invite(admin, teacher, roles["Teacher"])
        assert old["id"] != new["id"] and len(call("invitations", admin)) == 1
        call("invitations/verify?token="+stale, status=400)
        assert not call("invitations/verify?token="+token)["existing_account"]
        call("invitations/register", body=dict(profile, token=token), status=201)
        call("invitations/register", body=dict(profile, token=token), status=400)
        member = call("members?search=teacher&sort=email&order=desc", admin)["items"][0]
        assert call("members/"+member["id"], admin)["email"] == teacher
        assert call("tutors", admin)["items"][0]["id"] == member["user_id"]
        teacher_token = login(teacher)
        call(requests, teacher_token, status=403)
        call(requests, teacher_token, payload, 403)
        existing = call(requests, admin, dict(target_user_id=member["user_id"], reason="existing"), 201)
        assert existing["target_email"] == teacher
        own = call("members/me/membership", admin)["member_id"]
        call("members/"+own+"/role", admin, dict(role_id=custom), 409, method="PUT")
        call("members/"+own, admin, status=409, method="DELETE")
        call("members/"+member["id"]+"/role", admin, dict(role_id=custom), method="PUT")
        call("members/me/membership", teacher_token, status=403)
        call("roles/"+custom, admin, status=409, method="DELETE")
    with service("identity", peer):
        actual = call(requests, admin)
        for saved, live in zip([existing, created_request], actual, strict=True):
            for key in ("created_at", "updated_at"):
                assert datetime.fromisoformat(saved[key]) == datetime.fromisoformat(live[key])
                saved[key] = live[key]
            assert live == saved
        changed = login(teacher)
        assert call("members", changed)["pagination"]["total_items"] == 2
        key = f"tenant:{tenant}:role:{custom}:permissions"
        assert "member:read" in json.loads(redis("GET",key))
        assert 0 < int(redis("TTL",key)) <= 86400
    with service("identity", primary):
        call("roles/"+custom, admin, dict(name="Assistant", permission_ids=[]), method="PUT")
        call("members", changed, status=403)
        if primary != peer and primary.endswith("identity-server"):
            assert not redis("GET", key)
        call("members/"+member["id"]+"/role", admin, dict(role_id=roles["Teacher"]), method="PUT")
        call("roles/"+custom, admin, method="DELETE")
        teacher_token = login(teacher)
        second = call("tenants/register", body=dict(profile, email="other-"+owner, tenant_name=name+" B"), status=201)
        other = second["token"]
        assert call(requests, other) == []
        call(requests, other, payload, 201)
        assert call(requests, admin) == [existing, created_request]
        call("members/"+member["id"], other, status=404)
        revoked, stale = invite(other, teacher, roles["Teacher"])
        call("invitations/"+revoked["id"], other, status=204, method="DELETE")
        call("invitations/accept", teacher_token, dict(token=stale), 409)
        _, expired = invite(other, teacher, roles["Teacher"])
        sql("identity", f"UPDATE tenant_invitations SET expires_at=now()-interval '1 day' WHERE token='{expired}'")
        call("invitations/verify?token="+expired, status=400)
        call("invitations/accept", teacher_token, dict(token=expired), 400)
        _, token = invite(other, teacher, roles["Teacher"])
        assert call("invitations/verify?token="+token)["existing_account"]
        call("invitations/accept", admin, dict(token=token), 403)
        accepted = call("invitations/accept", teacher_token, dict(token=token))
        assert accepted["tenant_id"] == second["tenant_id"]
        assert call("invitations/accept", teacher_token, dict(token=token)) == accepted
        assert len(call("auth/memberships", teacher_token)) == 2
        call("members/"+accepted["member_id"], other, method="DELETE")
        call("invitations/accept", teacher_token, dict(token=token), 409)
        assert sql("identity", f"SELECT count(*) FROM tenant_members WHERE user_id='{member['user_id']}'") == "2"
        assert sql("identity", f"SELECT count(*) FROM user_wallets WHERE user_id='{member['user_id']}'") == "1"
    print("Tenant", suffix, "OK: registration, settings, role, member, invitation, replay, cache", flush=True)


def main(go, rust):
    with ThreadingHTTPServer(("127.0.0.1", 19091), fixture.Sink) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            exercise(go, rust, "go")
            exercise(rust, go, "rust")
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main(*sys.argv[1:])
