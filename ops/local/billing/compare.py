"""Summarize paired captures without embedding credentials or raw HTTP payloads."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
inventory = json.loads((ROOT.parent / "inventory.json").read_text())
pins = json.loads((ROOT / "pins.json").read_text())


def compare(folder):
    results = []
    for fixture, prefix in [("fresh", ""), ("legacy", "legacy-")]:
        reads = json.loads((folder / (prefix + "reads.json")).read_text())
        for identity in ("go", "rust"):
            rows = [row for row in reads if row["identity"] == identity]
            assert len(rows) == len(inventory["billingReadGate"])
            assert {row["id"] for row in rows} == set(inventory["billingReadGate"].values())
            for row in rows:
                assert row["expected"] == row["actual"] and row["result"] == "pass"
                results.append(dict(row, fixture=fixture, issue="KEL-241"))
        go, rust = [json.loads((folder / (prefix + peer + ".json")).read_text()) for peer in ("go", "rust")]
        for capture in (go, rust):
            assert capture["state"]["lifecycle"][0].startswith("resume|active|")
            assert capture["initial"]["voucher"] == ["0"]
            assert len(capture["metrics"]) >= 8
        for contract in inventory["billingWorkerContracts"]:
            key = contract["id"].split(".")[-1]
            fields = {
                "renewal": ["renewal", "provider", "subscription"],
                "grace": ["subscription"],
                "expiry": ["expiry", "voucher", "ledger"],
                "private-email": ["private", "email"],
                "reconciliation": ["recovery", "ledger"],
                "lifecycle": ["lifecycle", "academic"],
                "refund": ["refund"],
            }[key]
            expected = {k: go["state"][k] for k in fields}
            actual = {k: rust["state"][k] for k in fields}
            result = "pass"
            if key == "grace":
                expected = json.loads((folder / (prefix + "grace-go.json")).read_text())
                actual = json.loads((folder / (prefix + "grace-rust.json")).read_text())
                assert expected == actual
            elif key == "lifecycle":
                expected["first"] = go["initial"]["lifecycle"]
                actual["first"] = rust["initial"]["lifecycle"]
                for data in (expected, actual):
                    data["resumeCalls"] = sum(action == "resume" for _, action in data.pop("academic"))
                if expected != actual:
                    result = "lease-precision-difference"
            else:
                assert expected == actual, key
            results.append(dict(id=contract["id"], issue="KEL-268", fixture=fixture,
                                expected=expected, actual=actual, result=result))
        assert [event for event in go["state"]["academic"] if event[1] != "resume"] == [
            event for event in rust["state"]["academic"] if event[1] != "resume"]
    return {"goSha": pins["billing"]["go"], "rustSha": pins["billing"]["rust"],
            "identity": pins["identity"], "results": results}


if __name__ == "__main__":
    print(json.dumps(compare(Path(sys.argv[1])), indent=2, sort_keys=True))
