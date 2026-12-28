"""Verify the two histories and publish only contract digests and timings."""
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def compare(directory):
    inventory = json.loads((ROOT / "inventory.json").read_text())
    rows = [row for group in inventory.values()
            if isinstance(group, list) and group and isinstance(group[0], dict)
            for row in group]
    owners = {"api-gateway-rust", "identity-rust", "academic-rust", "billing-rust", "chat-rust"}
    if len({row["id"] for row in rows}) != len(rows) or any(row["owner"] not in owners for row in rows):
        raise ValueError("duplicate contract or missing Rust owner")
    routes = {row["id"]: row for row in inventory["contracts"]}
    report = {"inventory": len(rows), "histories": {}}
    for history in ("fresh", "legacy"):
        def read(name):
            return json.loads((directory / f"{history}-{name}.log").read_text().splitlines()[-1])

        expected, actual = read("routes-go"), read("routes-rust")
        if set(expected) != set(routes) or set(actual) != set(routes):
            raise ValueError(f"{history}: missing or unexpected route")
        results = {}
        for key in sorted(routes):
            if digest(expected[key]) != digest(actual[key]):
                raise ValueError(f"{history}: {key} differs")
            if expected[key][0] >= 500:
                raise ValueError(f"{history}: {key} failed on both stacks")
            results[key] = {"owner": routes[key]["owner"], "expected": digest(expected[key]),
                            "actual": digest(actual[key]), "status": actual[key][0]}
        baseline, switch = read("baseline"), read("switch")
        if baseline["digest"] != switch["digest"]:
            raise ValueError(f"{history}: switch changed persistent state")
        for result in (baseline, switch):
            if result["requests"] != 90 or result["errors"] != 0:
                raise ValueError(f"{history}: incomplete catalog sample")
        report["histories"][history] = {"routes": results, "baseline": baseline, "switch": switch}
    return report


if __name__ == "__main__":
    print(json.dumps(compare(Path(sys.argv[1])), indent=2, sort_keys=True))
