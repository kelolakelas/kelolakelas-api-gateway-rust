"""Compare synthetic responses, publishing only digests, status codes and classifications."""
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
inventory = json.loads((ROOT / "inventory.json").read_text())
routes = [row for row in inventory["contracts"] if row["owner"] == "identity-rust"]
routes.extend(inventory["identityInternalContracts"])


def normalize(data, ids):
    if isinstance(data, dict):
        return {key: normalize(value, ids) if key not in ("token", "challenge", "secret") or not value
                else "<issued>" for key, value in sorted(data.items())}
    if isinstance(data, list):
        if data and all(isinstance(item, dict) and "name" in item and "description" in item for item in data):
            data = sorted(data, key=lambda item: item["name"])
        return [normalize(value, ids) for value in data]
    if isinstance(data, str):
        if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)", data):
            return "<timestamp>"
        if re.fullmatch(r"[0-9a-f-]{36}", data) and not data.startswith("00000000-"):
            return ids.setdefault(data, f"<id-{len(ids)}>")
        return data.replace("rust@example.test", "go@example.test").replace("Fixture rust", "Fixture go")
    return data


def canonical(entry, rows):
    if entry["path"].endswith("/approve"):
        rows = sorted(rows[:2], key=lambda x: x[0]) + rows[2:]
    return normalize(rows, {})


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def compare(folder):
    result = []
    for arm in ("fresh", "legacy"):
        def read(name):
            return json.loads((folder / (arm+"-"+name+".json")).read_text())
        entries = {}
        for suite in ("checkout", "platform-finance", "tenant"):
            go = read(suite)["result"]
            if suite == "tenant":
                rust = {key: rows[len(rows)//2:] for key, rows in go.items()}
                go = {key: rows[:len(rows)//2] for key, rows in go.items()}
            else:
                rust = read(suite+"-reverse")["result"]
                if suite == "platform-finance":
                    go, rust = go["http"], rust["http"]
            assert go.keys() == rust.keys()
            for key in go:
                if key in entries:
                    continue
                entry = next(row for row in routes if row["id"] == key)
                expected, actual = [canonical(entry, peer[key]) for peer in (go, rust)]
                assert [x[0] for x in expected] == [x[0] for x in actual], entry["path"]
                entries[key] = dict(id=key, fixture=arm, expected=digest(expected), actual=digest(actual),
                                    status=[x[0] for x in expected], result="pass" if expected==actual else "different")
        assert set(entries) == set(inventory["identityGate"]) == {v["id"] for v in routes}
        assert all(row["result"] == "pass" for row in entries.values())
        result.extend(entries.values())
        probes = read("operators")["result"]
        assert all(a == b for a, b in probes.values())
        clients = read("clients")
        assert clients["go"] == clients["rust"] and clients["outage"] == [503] * 3
        runtime = {
            "health": ["health"], "ready": ["healthy", "ready"], "grpc": ["grpc"],
            "logging": ["health"], "listeners": ["health", "grpc"],
            "timeouts": ["health", "ready"], "drain": ["grpc"], "config": ["healthy"],
            "pool": ["healthy", "ready"], "descriptor": ["False-clients", "False-initial"],
        }
        for entry in inventory["identityRuntimeContracts"] + inventory["grpcContracts"]:
            key = entry["id"]
            cases = runtime[key.split(".")[-1]] if "identity.runtime." in key else [
                name for name in probes if name.startswith(("False-", "True-"))]
            expected, actual = [[probes[name][index] for name in cases] for index in (0, 1)]
            result.append(dict(id=key, fixture=arm, expected=digest(expected), actual=digest(actual),
                               cases=cases, result="pass"))
        for entry in inventory["identityIntegrationContracts"]:
            name = entry["id"].split(".")[-1]
            expected, actual = {
                "callers": (clients["go"], clients["rust"]),
                "seed": ("2", read("tenant")["state"]["roles"]),
                "platform-admin": (read("platform-finance")["result"]["factor_version"],
                                   read("platform-finance-reverse")["result"]["factor_version"]),
                "migrations": ("17|f", read("operators")["state"]["migration"]),
            }[name]
            assert expected == actual
            result.append(dict(id=entry["id"], fixture=arm, expected=expected, actual=actual, result="pass"))
    return {"pins": json.loads((Path(__file__).parent / "pins.json").read_text()),
            "descriptor": json.loads((ROOT / "operators/identity.rpc.json").read_text()),
            "results": result}


if __name__ == "__main__":
    print(json.dumps(compare(Path(sys.argv[1])), indent=2))
