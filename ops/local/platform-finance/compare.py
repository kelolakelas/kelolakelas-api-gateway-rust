"""Compare captured Go and Rust responses and record evidence per contract."""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
INPUTS = json.loads((ROOT / "inventory.json").read_text())["contracts"]


def normalize(value, ids):
    if isinstance(value, list):
        return [normalize(item, ids) for item in value]
    if isinstance(value, dict):
        return {key: normalize(item, ids) for key, item in value.items()}
    if isinstance(value, str):
        if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)", value):
            return "<utc>"
        if re.fullmatch(r"[0-9a-f-]{36}", value) and not value.startswith("00000000-"):
            return ids.setdefault(value, f"<id-{len(ids)}>")
    return value


def canonical(entry, rows):
    # The cancel/pay race has one winner. The runner verifies its ledger and status.
    # Compare the deterministic success and failure calls separately from that race.
    if entry["path"].endswith("/paid") or (entry["path"].endswith("/withdrawals/:id") and entry["method"] == "DELETE"):
        rows = rows[:1] + rows[2:] if entry["method"] == "DELETE" else rows[1:]
    if entry["path"].endswith("/approve"):
        rows = sorted(rows[:2], key=lambda row: row[0]) + rows[2:]
    if entry["path"].endswith("/set-primary"):
        rows = sorted(rows[:2], key=lambda row: row[1]["data"]["account_number"]) + rows[2:]
    # The last voucher use can be won by either checkout.
    if entry["path"].endswith("/refund"):
        winner = rows[-1][1]["data"]["transaction_id"]
        assert winner in ("00000000-0000-4000-8000-000000000810", "00000000-0000-4000-8000-000000000811")
        rows[-1][1]["data"]["transaction_id"] = "<winner>"
    return normalize(rows, {})


def main():
    pins = json.loads((Path(__file__).parent / "pins.json").read_text())
    result = []
    for fixture in ("fresh", "legacy"):
        go, rust = [json.loads((Path(sys.argv[1]) / (fixture + peer + ".json")).read_text()) for peer in ("go", "rust")]
        for entry in INPUTS:
            issue = entry.get("issue")
            if issue not in pins:
                continue
            key = entry["id"]
            expected, actual = (canonical(entry, peer[key]) for peer in (go, rust))
            assert expected == actual, (fixture, key, entry["path"])
            result.append(dict(issue=issue, id=key, fixture=fixture, **pins[issue],
                               expected=[row[0] for row in expected], actual=[row[0] for row in actual],
                               result="PASS"))
    assert len(result) == 54
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
