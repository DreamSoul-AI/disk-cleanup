"""Independent stdio client for a built wheel; no installation or user-directory scan."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4
import zipfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    wheel, output = args.wheel.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel) as archive:
        entry = next(name for name in archive.namelist() if name.endswith(".dist-info/entry_points.txt"))
        assert "disk-cleanup-mcp = disk_cleanup.mcp_server:main" in archive.read(entry).decode()
        assert "disk_cleanup/mcp_server.py" in archive.namelist()
        assert "disk_cleanup/agent_service.py" in archive.namelist()
    fixture = Path(tempfile.mkdtemp(prefix="wheel-fixture-", dir=output))
    root, state = fixture / "source", fixture / "state"
    root.mkdir(); state.mkdir()
    payload = "isolated wheel fixture"
    (root / "sample.txt").write_text(payload, encoding="utf-8")
    operation_id = uuid4().hex
    requests = [
        {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18",
         "capabilities":{},"clientInfo":{"name":"independent-wheel-client","version":"1"}}},
        {"jsonrpc":"2.0","method":"notifications/initialized"},
        {"jsonrpc":"2.0","id":2,"method":"tools/list"},
        {"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"get_capabilities"}},
    ]
    if os.name == "nt":
        requests.extend([
            {"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"scan_scope",
             "arguments":{"scope_id":"fixture","operation_id":operation_id,"seconds":1,"file_limit":10}}},
            {"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"read_report",
             "arguments":{"operation_id":operation_id}}},
        ])
    child = subprocess.run([sys.executable,"-S","-B","-m","disk_cleanup.mcp_server",
                            "--state-dir",str(state),"--scope","fixture="+str(root)],
                           input="".join(json.dumps(item)+"\n" for item in requests).encode(),
                           capture_output=True,env={**os.environ,"PYTHONPATH":str(wheel)},timeout=45)
    assert child.returncode == 0, child.stderr.decode(errors="replace")
    replies = [json.loads(line) for line in child.stdout.splitlines()]
    assert [r["id"] for r in replies] == ([1,2,3,4,5] if os.name == "nt" else [1,2,3])
    assert {t["name"] for t in replies[1]["result"]["tools"]} == {"get_capabilities","scan_scope","read_report"}
    scan_status = "unsupported_on_host"
    recovery_verified = False
    if os.name == "nt":
        assert not replies[3]["result"]["isError"]
        assert replies[3]["result"]["structuredContent"] == replies[4]["result"]["structuredContent"]
        scan_status = replies[3]["result"]["structuredContent"]["operation"]["status"]
        # Read the built package again after replacing a previously available report.
        # All writes below are confined to this probe's newly created fixture state.
        report = state / (operation_id + ".scan.json")
        replaced = json.loads(report.read_bytes())
        replaced["root_identity"] = ["fixture", "different-root"]
        report.write_text(json.dumps(replaced), encoding="utf-8")
        running_id, missing_id = uuid4().hex, uuid4().hex
        (state / (running_id + ".operation.json")).write_text(json.dumps({
            "schema_version": 1, "mode": "agent_operation", "operation_id": running_id,
            "status": "running"}), encoding="utf-8")
        recovery_requests = requests[:2] + [
            {"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"read_report",
             "arguments":{"operation_id":operation_id}}},
            {"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"read_report",
             "arguments":{"operation_id":running_id}}},
            {"jsonrpc":"2.0","id":8,"method":"tools/call","params":{"name":"read_report",
             "arguments":{"operation_id":missing_id}}},
        ]
        recovered = subprocess.run(child.args,
            input="".join(json.dumps(item)+"\n" for item in recovery_requests).encode(),
            capture_output=True,env={**os.environ,"PYTHONPATH":str(wheel)},timeout=45)
        assert recovered.returncode == 0, recovered.stderr.decode(errors="replace")
        recovery = [json.loads(line) for line in recovered.stdout.splitlines()]
        replaced_result = recovery[1]["result"]["structuredContent"]
        assert replaced_result["report_status"] == "unverified" and "report" not in replaced_result
        for response, expected_id, status in ((recovery[2], running_id, "unknown"), (recovery[3], missing_id, "rejected")):
            data = response["result"]["structuredContent"]
            assert response["result"]["isError"] is True
            assert data["operation"]["operation_id"] == expected_id
            assert data["operation"]["status"] == status
            assert data["operation"]["retry_execution"] is False
        (output / "wheel-recovery-responses.json").write_text(json.dumps(recovery,ensure_ascii=False,indent=2),encoding="utf-8")
        recovery_verified = True
    assert (root / "sample.txt").read_text(encoding="utf-8") == payload
    result = {"passed":True,"wheel":str(wheel),"wheel_sha256":hashlib.sha256(wheel.read_bytes()).hexdigest(),
              "client":"separate JSON-RPC subprocess client; python -S disables site-packages", "scan_status":scan_status,
              "replaced_report_and_unknown_envelope_verified":recovery_verified,
              "source_unchanged":True,"installed":False,"host_registered":False,"real_user_disk_scanned":False}
    (output / "wheel-stdio-verification.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    (output / "wheel-stdio-responses.json").write_text(json.dumps(replies,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(result,ensure_ascii=True))


if __name__ == "__main__":
    main()
