"""Run only with disposable migrated databases and the finance + checkout SQL fixtures."""
import base64
import concurrent.futures
import hashlib
import hmac
import http.client
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "finance"))
from parity import DB_PORT, ENV, PORTS, service, uid, token, get, snapshot

ENV.update(RESEND_API_KEY="fixture", RESEND_FROM_EMAIL="sender@example.test",
           RESEND_BASE_URL="http://127.0.0.1:19091", DUITKU_API_BASE_URL="http://127.0.0.1:19091/sandbox",
           DUITKU_API_KEY="fixture", DUITKU_MERCHANT_CODE="fixture", DUITKU_HTTP_TIMEOUT_SECONDS="1",
           LOGIN_FAILURE_THRESHOLD="2", BILLING_INVOICE_ENABLED="true")
EMAIL = "fixture@example.test"
PASSWORD = "Synthetic-fixture-123"
PAYLOAD = dict(email=" Fixture@Example.Test ", password=PASSWORD)
CALLS = []
EMAILS = []


class Sink(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.headers.get("Transfer-Encoding")=="chunked":
            chunks=[]
            while size:=int(self.rfile.readline(),16):
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            self.rfile.readline()
            data=json.loads(b"".join(chunks))
        else:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/emails":
            EMAILS.append((data, self.headers.get("Idempotency-Key")))
            body = {"id": "fixture-mail"}
        elif self.path == "/sandbox/v2/inquiry":
            key = data["merchantOrderId"]
            expected = hmac.new(b"fixture", f"fixture{key}{data['paymentAmount']}".encode(), hashlib.sha256).hexdigest()
            assert data["signature"] == expected
            CALLS.append(data)
            if data["productDetails"] == "slow":
                time.sleep(1.5)
            if data["productDetails"] == "parallel":
                time.sleep(.2)
            body = {"statusCode":"00", "paymentUrl":"https://pay.example.test/"+key, "reference":"ref-"+key,
                    "vaNumber":"fixture-va" if data["paymentMethod"]=="VA" else "",
                    "qrString":"fixture-qr" if data["paymentMethod"] in ("NQ","SP") else ""}
        else:
            self.send_error(404)
            return
        payload = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except BrokenPipeError:
            pass


def sql(name, statement):
    return subprocess.check_output(["psql","-X","-qAt","-v","ON_ERROR_STOP=1","-h","127.0.0.1",
        "-p",DB_PORT,"-U","postgres","-d",name,"-c",statement],text=True).strip()


def request(name, path, body=None, auth=None, expected=200, credential=None, observe=None, key=None):
    conn = http.client.HTTPConnection("127.0.0.1",PORTS[name],timeout=8)
    headers = {"Content-Type":"application/json","X-Request-ID":"fixture-http"}
    if key:
        headers["Idempotency-Key"]=key
    if auth:
        headers["Authorization"]="Bearer "+auth
    if credential:
        headers["X-Internal-Service-Credential"]=credential
    conn.request("GET" if body is None else "POST",path,None if body is None else json.dumps(body),headers)
    response=conn.getresponse()
    data=response.read()
    conn.close()
    result=json.loads(data) if data else {}
    if observe:
        observe("GET" if body is None else "POST", path, response.status, result)
    assert response.status==expected, (path,expected,response.status,result.get("message"))
    if path.endswith("private-request-invoice") and expected!=401:
        assert response.getheader("Cache-Control")=="no-store"
    return result.get("data")


def auth(path, body=None, jwt=None, status=200):
    target = "gateway" if "gateway" in PORTS and not path.startswith("internal/") else "identity"
    return request(target,"/api/v1/"+path,body,jwt,status,observe=auth_observer)


auth_observer = None


def totp(secret):
    key=base64.b32decode(secret)
    digest=hmac.new(key,struct.pack(">Q",int(time.time())//30),hashlib.sha1).digest()
    offset=digest[-1]&15
    return f"{(int.from_bytes(digest[offset:offset+4],'big')&0x7fffffff)%1000000:06}"


def identity(go, rust):
    with service("identity",go):
        get("identity","/health")
        auth("auth/register",dict(email="parent@example.test",password=PASSWORD,first_name="Test",last_name="Parent",is_parent=True),status=201)
        sql("identity","UPDATE users SET password_hash=(SELECT password_hash FROM users WHERE email='parent@example.test') WHERE id='%s'"%uid(10))
        go_token=auth("auth/login",PAYLOAD)["token"]
        pending=auth("platform/auth/login",PAYLOAD)["token"]
        challenge=auth("platform/auth/challenge",{"purpose":"enroll"},pending)
    with service("identity",rust):
        get("identity","/health")
        auth("internal/session/check",jwt=go_token,status=204)
        auth("internal/session/check",jwt=token(user_id=uid(10),iat=int(time.time()),jti="legacy"),status=204)
        auth("internal/session/check",jwt=token(user_id=uid(10),iat=int(time.time()),exp=1),status=401)
        auth("auth/memberships",jwt=token(user_id=uid(10),iat=int(time.time())),status=401)
        auth("internal/session/check",jwt=pending,status=401)
        auth("auth/memberships",jwt=go_token)
        auth("auth/tenant",{"tenant_id":uid(99)},go_token,403)
        rust_token=auth("auth/login",PAYLOAD)["token"]
        switched=auth("auth/tenant",{"tenant_id":uid(2)},rust_token)["token"]
        parent=auth("auth/login",dict(email="parent@example.test",password=PASSWORD))["token"]
        auth("auth/memberships",jwt=parent,status=403)
        code=totp(challenge["secret"])
        data=dict(purpose="enroll",challenge=challenge["challenge"],code=code)
        platform=auth("platform/auth/verify",data,pending)["token"]
        auth("platform/auth/verify",data,pending,401)
        auth("platform/me",jwt=platform)
        pending=auth("platform/auth/login",PAYLOAD)["token"]
        verify=auth("platform/auth/challenge",{"purpose":"verify"},pending)
        assert verify["secret"]==""
        auth("platform/auth/verify",dict(purpose="verify",challenge=verify["challenge"],code="bad"),pending,401)
        assert sql("identity","SELECT sum(attempts) FROM platform_factor_challenges")=="1"
        auth("auth/password-reset/request",{"email":EMAIL})
        assert len(EMAILS)==1
        reset=re.search(r"token=([0-9a-f]{64})",EMAILS[-1][0]["html"])[1]
    with service("identity",go):
        get("identity","/health")
        auth("internal/session/check",jwt=switched,status=204)
        auth("platform/me",jwt=platform)
        auth("platform/auth/verify",dict(purpose="verify",challenge=verify["challenge"],code=totp(challenge["secret"])),pending)
        auth("invitations/accept",{"token":"invitation-fixture"},rust_token)
        auth("auth/password-reset/confirm",{"token":reset,"password":"New-fixture-pass"})
        auth("auth/password-reset/confirm",{"token":reset,"password":"New-fixture-pass"},status=400)
        auth("auth/password-reset/request",{"email":EMAIL})
        assert len(EMAILS)==2
        reset=re.search(r"token=([0-9a-f]{64})",EMAILS[-1][0]["html"])[1]
    with service("identity",rust):
        get("identity","/health")
        auth("internal/session/check",jwt=rust_token,status=401)
        auth("auth/password-reset/confirm",{"token":reset,"password":PASSWORD})
        auth("auth/password-reset/confirm",{"token":reset,"password":PASSWORD},status=400)
        fresh=auth("auth/login",PAYLOAD)["token"]
        assert len(auth("auth/memberships",jwt=fresh))==3
        auth("internal/session/check",jwt=fresh,status=204)
        boundary=int(sql("identity","SELECT extract(epoch FROM session_valid_after)::bigint FROM users WHERE id='%s'"%uid(10)))
        auth("internal/session/check",jwt=token(user_id=uid(10),iat=boundary),status=204)
        auth("internal/session/check",jwt=token(user_id=uid(10),iat=boundary-1),status=401)
        auth("internal/session/check",jwt=token(user_id=uid(10)),status=401)
        auth("auth/password-reset/request",{"email":"missing@example.test"})
        assert len(EMAILS)==2
        for _ in range(2):
            auth("auth/login",dict(email=EMAIL,password="bad"),status=401)
        auth("auth/login",PAYLOAD,status=401)
        sql("identity","UPDATE users SET login_locked_until=NULL WHERE id='%s'"%uid(10))
        sql("identity","UPDATE platform_admin_assignments SET is_active=false")
        auth("platform/me",jwt=platform,status=401 if "gateway" in PORTS else 403)
        sql("identity","UPDATE platform_admin_assignments SET is_active=true")
    with service("identity",go):
        get("identity","/health")
        auth("internal/session/check",jwt=fresh,status=204)
        auth("auth/login",PAYLOAD)
    with service("identity",rust,REDIS_PORT="16378"):
        get("identity","/health")
        auth("auth/login",PAYLOAD)
    print("KEL-252 cross-runtime login, switch, reset, invitation, throttle, TOTP, revocation and Redis unavailable passed")


def billing(path, body, status=200, credential=ENV["INTERNAL_SERVICE_CREDENTIAL"]):
    return request("billing","/internal/billing/"+path,body,expected=status,credential=credential)


def payment(n,method="NQ",**options):
    return dict(tenant_id=uid(1),student_id=uid(21),class_id=uid(25),parent_id=uid(12),
        enrollment_id=uid(n),billing_cycle="monthly",subtotal_amount=10000,payment_method=method,
        sender_email="fixture@example.test",sender_name="Parent",**options)


def invoices(go, rust):
    preview=dict(tenant_id=uid(1),voucher_code="SAVE",subtotal_amount=10000)
    private=payment(801,"SP",private_schedule_request=True)
    proof={k:private[k] for k in ("tenant_id","student_id","enrollment_id","parent_id")}
    proof["transaction_id"]=private["enrollment_id"]
    with service("billing",rust):
        before=snapshot()
        assert billing("vouchers/preview",preview)["discount_amount"]==1250
        billing("vouchers/preview",preview,401,"bad")
        billing("private-request-invoice",proof,404)
        assert snapshot()==before
        first=billing("transactions",private,201)
        assert billing("transactions",private,201)==first
        assert len(EMAILS)==3
        assert EMAILS[-1][1].startswith("private-payment/"+uid(801)+"/")
        assert billing("private-request-invoice",proof)["id"]==uid(801)
        billing("private-request-invoice",dict(proof,tenant_id=uid(2)),404)
        voucher=payment(802,"VA",voucher_code="SAVE")
        result=billing("transactions",voucher,201)
        assert result["gross_amount"]==8750
        assert billing("transactions",voucher,201)==result
        billing("transactions",payment(803,voucher_code="SAVE"),422)
        assert sql("billing","SELECT current_uses FROM vouchers WHERE code='SAVE'")=="1"
        billing("transactions",payment(804,"VC",title="slow"),500)
        assert sql("billing","SELECT status FROM transactions WHERE id='%s'"%uid(804))=="failed"
        billing("transactions",payment(804,"SP"),201)
        assert CALLS[-1]["paymentMethod"]=="VC"
        assert CALLS[-1]["merchantOrderId"]==CALLS[-2]["merchantOrderId"]
        def parallel(_):
            try:
                billing("transactions",payment(805,title="parallel"),201)
            except AssertionError as error:
                assert error.args[0][2]==500
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(parallel,range(6)))
        assert len([c for c in CALLS if c["merchantOrderId"]==uid(805)])==1
        billing("transactions",payment(805),201)
        billing("transactions/cancel",{"enrollment_id":uid(802)})
        billing("transactions/cancel",{"enrollment_id":uid(802)})
        assert sql("billing","SELECT current_uses FROM vouchers WHERE code='SAVE'")=="0"
        assert sql("billing","SELECT count(*) FROM payment_reconciliations WHERE transaction_id='%s'"%uid(802))=="1"
        billing("transactions/cancel",{"enrollment_id":uid(999)},404)
        billing("transactions/cancel",{"enrollment_id":uid(22)},409)
        billing("transactions",payment(806,"NQ"),201)
        sql("billing","UPDATE transactions SET invoice_expires_at='2025-01-01' WHERE id='%s'"%uid(806))
        renewed=billing("transactions",payment(806,"VC"),201)
        assert renewed["transaction_id"]==uid(806) and CALLS[-1]["paymentMethod"]=="NQ"
        billing("transactions",payment(810,"BC"),201)
        billing("transactions",payment(811,"SP",private_schedule_request=True,voucher_code="SAVE"),422)
        billing("transactions",dict(payment(806),tenant_id=uid(2)),500)
        billing("transactions",payment(812,"VA",discount_amount=8000,platform_fee=9000),201)
        assert sql("billing","SELECT gross_amount,platform_fee FROM transactions WHERE id='%s'"%uid(812))=="10000|0"
    with service("billing",go):
        assert billing("private-request-invoice",proof)["id"]==uid(801)
        assert billing("transactions",private,201)==first
        assert billing("vouchers/preview",preview)["discount_amount"]==1250
        other=billing("transactions",payment(807,"BC"),201)
    with service("billing",rust):
        assert billing("transactions",payment(807,"VC"),201)==other
        assert len([c for c in CALLS if c["merchantOrderId"]==uid(807)])==1
        billing("transactions",payment(808),401,"bad")
        billing("transactions",payment(809,payment_gateway_fee=10001),422)
        assert sql("billing","SELECT count(*) FROM transactions WHERE id='%s'"%uid(809))=="0"
        assert sql("billing","SELECT count(*) FROM transactions WHERE id>='%s'"%uid(801))=="8"
        assert sql("billing","SELECT count(*) FROM subscriptions WHERE enrollment_id>='%s'"%uid(801))=="8"
    print("KEL-260 cross-runtime invoices, preview, private proof, timeout, replay, cancellation and quota passed",len(CALLS),"provider requests")


if __name__=="__main__":
    go_id,rust_id,go_bill,rust_bill=[str(Path(path).resolve()) for path in sys.argv[1:]]
    with ThreadingHTTPServer(("127.0.0.1",19091),Sink) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            identity(go_id,rust_id)
            with service("identity",rust_id):
                get("identity","/health")
                invoices(go_bill,rust_bill)
        finally:
            server.shutdown()
