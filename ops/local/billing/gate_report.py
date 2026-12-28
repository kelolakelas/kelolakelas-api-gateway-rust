"""Assemble KEL-242 evidence from completed local runs. Keep raw captures private."""
import json
from pathlib import Path
import sys

import compare

ROOT = Path(__file__).resolve().parent
PINS = json.loads((ROOT / "gate-pins.json").read_text())
INVENTORY = compare.inventory


def result(folder, history, paired, finance):
    def lines(test):
        return (folder / f"{history}-{test}.log").read_text().splitlines()

    rows = [row for row in paired if row["fixture"] == history]
    rows += [row for row in finance if row["fixture"] == history and row["issue"] == "KEL-266"]
    assert all(row["result"].lower() == "pass" and row["expected"] == row["actual"] for row in rows)
    observed = {row["id"] for row in rows}
    assert observed == (set(INVENTORY["billingReadGate"].values()) |
                        {x["id"] for x in INVENTORY["billingWorkerContracts"]} |
                        {x["id"] for x in INVENTORY["contracts"] if x.get("issue") == "KEL-266"})
    callbacks = lines("callback")
    assert [line.split()[:3] for line in callbacks] == [
        ["Callback", str(n), "OK:"] for n in (1000, 1020, 1040, 1060)]
    checkout = [line for line in lines("checkout") if line.startswith("KEL-260 ")]
    assert len(checkout) == 1 and "passed" in checkout[0]
    for direction in ("go", "rust"):
        assert lines("restart-" + direction) == [
            "private-email: two requests, one idempotency key, one persisted acknowledgement"]
    browser = lines("browser")
    assert browser[:2] == ["Login OK", "Catalog and checkout OK"]
    assert browser[3:] == ["Active enrollment and chat OK"]
    handoff = [json.loads(line) for line in (folder / f"{history}-gate.jsonl").read_text().splitlines()]
    assert len(handoff) == 2
    for state, count in zip([json.loads(browser[2]), *handoff], (1, 4, 8), strict=True):
        assert state == dict(currency="IDR", invoices=count, ledger=count, available=count * 10000,
                             enrollment=count, inquiries=count, emails=count)
    return {
        "readRequests": sum(row.get("requests", 0) for row in rows),
        "workerResults": {row["id"]: row["actual"] for row in rows if row["issue"] == "KEL-268"},
        "financeStatusCodes": {row["id"]: row["actual"] for row in rows if row["issue"] == "KEL-266"},
        "callbacks": callbacks,
        "checkout": checkout[0],
        "restart": lines("restart-go")[0],
        "handoff": dict(academicGo=handoff[0], cumulativeWithAcademicRust=handoff[1]),
        "browser": browser,
    }


def main(folder):
    # The older comparators attach their own historical pins. This run
    # takes revisions from gate-pins.json and compares the new observations.
    paired = compare.compare(folder)["results"]
    finance = json.loads((folder / "platform.json").read_text())
    evidence = {h: result(folder, h, paired, finance) for h in ("fresh", "legacy")}
    contracts = {x["id"]: x for x in INVENTORY["contracts"] if x.get("issue") in
                 ("KEL-256", "KEL-261", "KEL-265", "KEL-266") and x["id"].startswith("gateway.http.")}
    for key in ("billingInvoiceContracts", "billingCallbackContracts", "billingInternalContracts",
                "billingWorkerContracts"):
        contracts.update({x["id"]: x for x in INVENTORY[key]})
    ids = set(INVENTORY["billingReadGate"].values()) | set(evidence["fresh"]["workerResults"])
    ids.update(evidence["fresh"]["financeStatusCodes"])
    ids.update(x["id"] for x in INVENTORY["billingInvoiceContracts"] + INVENTORY["billingCallbackContracts"])
    ids.update(x["id"] for x in INVENTORY["contracts"] if x.get("issue") == "KEL-265")
    assert len(ids) == 39
    mapping = {key: entry for key, entry in contracts.items() if key in ids}
    assert set(mapping) == ids
    routes = {key: f"{entry['method']} {entry['path']}" for key, entry in mapping.items() if "path" in entry}
    assert len(routes) == 32
    return dict(pins=PINS, routes=routes, fixtures=evidence)


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1])), indent=2, sort_keys=True))
