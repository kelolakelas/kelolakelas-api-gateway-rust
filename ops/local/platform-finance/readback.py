"""Read the other runtime's persisted state after parity.py, with workers disabled."""
from pathlib import Path
import sys

from exercise import admin, member, uid, fixture


def main():
    identity, billing = [str(Path(path).resolve()) for path in sys.argv[1:]]
    fixture.ENV.update(DB_PASSWORD="fixture")
    with fixture.service("identity", identity):
        for path, key, value in (("registration-policy", "open", False),
                                 ("catalog-policy", "open", False),
                                 ("fee-policy", "fixed_fee", 300)):
            assert fixture.auth("platform/"+path, jwt=admin)[key] == value
        pending = fixture.auth("platform/creator-requests", jwt=admin)
        assert [entry["id"] for entry in pending] == [uid(72)]
        with fixture.service("billing", billing):
            base = "/api/v1/billing/"
            for path, key, count in (("withdrawals", "items", 5), ("bank-accounts", "items", 1),
                                      ("vouchers", "items", 1)):
                data = fixture.request("billing", base+path, auth=member)
                assert len(data[key]) == count, path
            refund = fixture.request("billing", base+"transactions/"+uid(1)+"/refund",
                                     dict(reason="replay", transfer_reference="other"), auth=member)
            assert refund["transfer_reference"] == "refund"
            assert fixture.sql("billing", "SELECT count(*) FROM transaction_refunds") == "2"
    print("PASS cross-runtime readback and refund retry")


if __name__ == "__main__":
    main()
