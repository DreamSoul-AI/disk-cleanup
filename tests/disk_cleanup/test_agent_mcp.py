"""Agent/MCP contract tests; all scan inputs are isolated synthetic directories."""
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest
from disk_cleanup.agent_service import AgentService, plain_directory
from disk_cleanup.mcp_server import Server, serve, PROTOCOL, MAX_MESSAGE


@pytest.fixture
def service(tmp_path):
    root, state = tmp_path / "fixture", tmp_path / "state"
    root.mkdir(); state.mkdir()
    (root / "keep.txt").write_text("synthetic content", encoding="utf-8")
    return AgentService(state, {"fixture": root})


def initialized(service):
    server = Server(service)
    response = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": PROTOCOL, "capabilities": {},
                                         "clientInfo": {"name": "test-client", "version": "1"}}})
    assert response["result"]["protocolVersion"] == PROTOCOL
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    return server


def test_discovery_is_finite_and_nonexecuting(service):
    server = initialized(service)
    tools = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in tools} == {"get_capabilities", "scan_scope", "read_report"}
    assert all(t["annotations"]["destructiveHint"] is False for t in tools)
    result = server.call({"name": "get_capabilities"})
    assert result["structuredContent"]["execution_supported"] is False
    assert not list(service.state_dir.iterdir())


@pytest.mark.parametrize("args", [{"operation_id": "../secret"}, {"operation_id": "/file"}, {"operation_id": "0"*31}])
def test_report_id_cannot_escape(service, args):
    response = initialized(service).call({"name": "read_report", "arguments": args})
    assert response["isError"] is True
    assert not list(service.state_dir.iterdir())


def test_interrupted_record_is_unknown_and_never_replayed(service, monkeypatch):
    operation_id = uuid4().hex
    value = {"mode": "agent_operation", "schema_version": 1, "operation_id": operation_id,
             "scope_id": "fixture", "scope_root": str(service.scopes["fixture"]),
             "seconds": 10, "file_limit": 100, "status": "running"}
    service._write(operation_id, value, initial=True)
    assert service.read_report(operation_id)["operation"]["status"] == "unknown"
    if os.name == "nt":
        monkeypatch.setattr(service, "_backend_scan", lambda *_: pytest.fail("must not replay"))
        assert service.scan_scope("fixture", operation_id)["operation"]["status"] == "unknown"


def test_truncated_record_is_unknown(service):
    operation_id = uuid4().hex
    service._path(operation_id, ".operation.json").write_bytes(b'{"status":')
    result = service.read_report(operation_id)
    assert result["operation"]["status"] == "unknown"
    assert "report" not in result


@pytest.mark.parametrize("body,expected", [(None,"missing"),(b'{"mode":',"unverified")])
def test_missing_or_invalid_report_not_claimed_available(service, body, expected):
    operation_id = uuid4().hex
    service._write(operation_id, {"mode":"agent_operation","schema_version":1,
                                 "operation_id":operation_id,"status":"complete"}, initial=True)
    if body is not None:
        service._path(operation_id, ".scan.json").write_bytes(body)
    result = service.read_report(operation_id)
    assert result["report_status"] == expected
    assert "report" not in result


def test_state_and_source_must_be_disjoint(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    state = root / "state"; state.mkdir()
    with pytest.raises(ValueError):
        AgentService(state, {"fixture": root})
    with pytest.raises(ValueError):
        AgentService(root, {"fixture": state})


@pytest.mark.skipif(os.name != "nt", reason="Windows UNC input validation")
def test_unc_rejected_without_touching_network(monkeypatch):
    monkeypatch.setattr(os, "lstat", lambda *_: pytest.fail("UNC must reject before filesystem access"))
    with pytest.raises(ValueError, match="网络"):
        plain_directory(Path(r"\\server\share\folder"))


@pytest.mark.skipif(os.name != "nt", reason="Native scope scan uses Windows")
def test_replaced_scope_is_rejected_before_report_writes(service):
    root = service.scopes["fixture"]
    moved = root.with_name("old-fixture")
    root.rename(moved)
    root.mkdir()
    (root / "replacement.txt").write_text("leave replacement unchanged")
    with pytest.raises(ValueError, match="身份"):
        service.scan_scope("fixture", uuid4().hex)
    assert not list(service.state_dir.iterdir())
    assert (root / "replacement.txt").read_text() == "leave replacement unchanged"


def test_link_configuration_is_rejected(tmp_path):
    root = tmp_path / "root"; root.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(root, target_is_directory=True)
    except OSError as error:
        pytest.skip("Host does not allow test directory symlinks: " + str(error))
    with pytest.raises(ValueError):
        AgentService(alias)


@pytest.mark.parametrize("value", [False, 0, 31, "10"])
def test_invalid_limits_do_not_start_scan(service, value):
    with pytest.raises(ValueError):
        service.scan_scope("fixture", uuid4().hex, seconds=value)
    assert not list(service.state_dir.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Native scan uses Windows")
def test_scoped_scan_report_and_repeat_are_safe(service, monkeypatch):
    source = service.scopes["fixture"]
    before = {p.name: p.read_bytes() for p in source.iterdir()}
    operation_id = uuid4().hex
    result = service.scan_scope("fixture", operation_id)
    assert result["operation"]["status"] in {"complete", "partial"}
    assert result["report"]["mode"] == "scope_scan"
    assert result["report"]["release"]["status"] == "not_run"
    assert {p.name: p.read_bytes() for p in source.iterdir()} == before
    monkeypatch.setattr(service, "_backend_scan", lambda *_: pytest.fail("must not replay completed ID"))
    assert service.scan_scope("fixture", operation_id) == result
    with pytest.raises(ValueError):
        service.scan_scope("fixture", operation_id, seconds=1)


@pytest.mark.skipif(os.name != "nt", reason="Native scan uses Windows")
def test_persistence_failure_is_unknown_not_success(service, monkeypatch):
    write = service._write
    def fail_final(operation_id, value, *, initial=False):
        if not initial:
            raise OSError("fixture final write failure")
        return write(operation_id, value, initial=True)
    monkeypatch.setattr(service, "_write", fail_final)
    operation_id = uuid4().hex
    result = service.scan_scope("fixture", operation_id)
    assert result["operation"]["status"] == "unknown"
    assert result["operation"]["operation_id"] == operation_id
    assert result["operation"]["retry_execution"] is False
    recovered = service.read_report(operation_id)
    assert recovered["operation"]["status"] == "unknown"
    assert recovered["report_status"] == "unverified"


@pytest.mark.skipif(os.name != "nt", reason="Native scan uses Windows")
@pytest.mark.parametrize("different_scope", [False, True])
def test_other_operation_report_is_unverified(service, tmp_path, different_scope):
    other = tmp_path / "other"; other.mkdir()
    service = AgentService(service.state_dir, {**service.scopes, "other": other})
    first, second = uuid4().hex, uuid4().hex
    assert service.scan_scope("fixture", first)["report_status"] == "available"
    assert service.scan_scope("other" if different_scope else "fixture", second)["report_status"] == "available"
    service._path(first, ".scan.json").write_bytes(service._path(second, ".scan.json").read_bytes())
    result = service.read_report(first)
    assert result["operation"]["operation_id"] == first
    assert result["report_status"] == "unverified"
    assert "report" not in result


def test_legacy_report_without_binding_is_unverified(service):
    operation_id = uuid4().hex
    service._write(operation_id, {"mode": "agent_operation", "schema_version": 1,
                   "operation_id": operation_id, "status": "complete"}, initial=True)
    service._path(operation_id, ".scan.json").write_text(
        json.dumps({"mode": "scope_scan", "schema_version": 1}), encoding="utf-8")
    assert service.read_report(operation_id)["report_status"] == "unverified"


@pytest.mark.skipif(os.name != "nt", reason="Native scan uses Windows")
@pytest.mark.parametrize("field", ["directory", "root_identity"])
def test_scan_refuses_report_outside_its_bound_scope(service, monkeypatch, field):
    backend = service._backend_scan
    def altered(root, seconds, file_limit, report, markdown):
        result = backend(root, seconds, file_limit, report, markdown)
        result[field] = "another-root" if field == "directory" else ["another", "identity"]
        report.write_text(json.dumps(result), encoding="utf-8")
        return result
    monkeypatch.setattr(service, "_backend_scan", altered)
    result = service.scan_scope("fixture", uuid4().hex)
    assert result["operation"]["status"] == "failed"
    assert result["report_status"] == "unverified"
    assert "report" not in result


def test_rejection_preserves_operation_envelope(service):
    operation_id = uuid4().hex
    result = initialized(service).call({"name": "read_report", "arguments": {"operation_id": operation_id}})
    data = result["structuredContent"]
    assert result["isError"] is True
    assert data["operation"]["status"] == "rejected"
    assert data["operation"]["operation_id"] == operation_id
    assert data["operation"]["retry_execution"] is False


@pytest.mark.skipif(os.name != "nt", reason="Native scan uses Windows")
def test_unexpected_failure_keeps_operation_envelope_and_never_replays(service, monkeypatch):
    operation_id = uuid4().hex
    def fail(*_):
        raise RuntimeError("fixture unexpected failure")
    monkeypatch.setattr(service, "_backend_scan", fail)
    server = initialized(service)
    response = server.call({"name": "scan_scope", "arguments": {
        "scope_id": "fixture", "operation_id": operation_id}})
    data = response["structuredContent"]
    assert response["isError"] is True
    assert json.loads(response["content"][0]["text"]) == data
    assert data["operation"]["operation_id"] == operation_id
    assert data["operation"]["status"] == "unknown"
    assert data["operation"]["retry_execution"] is False
    monkeypatch.setattr(service, "_backend_scan", lambda *_: pytest.fail("must not replay"))
    assert server.call({"name": "scan_scope", "arguments": {
        "scope_id": "fixture", "operation_id": operation_id}})["structuredContent"]["operation"]["status"] == "unknown"


def test_protocol_errors_and_oversized_frames(service):
    server = Server(service)
    assert server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["error"]["code"] == -32000
    assert server.handle({"jsonrpc": "2.0", "id": [], "method": "ping"})["id"] is None
    output = BytesIO()
    serve(service, BytesIO(b'{invalid}\n'), output)
    assert json.loads(output.getvalue())["error"]["code"] == -32700
    output = BytesIO()
    serve(service, BytesIO(b"x"*(MAX_MESSAGE+1)), output)
    assert json.loads(output.getvalue())["error"]["code"] == -32700


def test_no_unknown_or_shell_tool(service):
    server = initialized(service)
    for name in ("apply-plan", "disk_cleanup", "migrate-scope", "exec", "scan"):
        response = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": name}})
        assert response["error"]["code"] == -32602
    response = server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
        "name": "scan_scope", "arguments": {"scope_id": "fixture", "operation_id": uuid4().hex, "command": "anything"}}})
    assert response["error"]["code"] == -32602


def test_stdio_subprocess_roundtrip(service):
    """Separate client process messages exercise actual server framing and native fixture scan."""
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": PROTOCOL,
         "capabilities": {}, "clientInfo": {"name": "independent-wire-client", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_capabilities"}},
    ]
    operation_id = uuid4().hex
    if os.name == "nt":
        requests.extend([
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "scan_scope",
             "arguments": {"scope_id": "fixture", "operation_id": operation_id, "seconds": 1, "file_limit": 10}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "read_report", "arguments": {"operation_id": operation_id}}},
        ])
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    child = subprocess.run([sys.executable, "-B", "-m", "disk_cleanup.mcp_server", "--state-dir", str(service.state_dir),
                            "--scope", "fixture="+str(service.scopes["fixture"])],
                           input="".join(json.dumps(x)+"\n" for x in requests).encode(), capture_output=True, env=env, timeout=45)
    assert child.returncode == 0, child.stderr.decode(errors="replace")
    replies = [json.loads(line) for line in child.stdout.splitlines()]
    assert [r["id"] for r in replies] == ([1,2,3,4,5] if os.name == "nt" else [1,2,3])
    if os.name == "nt":
        assert replies[3]["result"]["isError"] is False
        assert replies[3]["result"]["structuredContent"] == replies[4]["result"]["structuredContent"]
