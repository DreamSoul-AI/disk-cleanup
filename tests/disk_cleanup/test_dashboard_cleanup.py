from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from http.client import HTTPConnection
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sys
from threading import Thread

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "disk_cleanup"))

import dashboard
import disk_tool


pytestmark = [
    pytest.mark.integration,
    pytest.mark.content,
    pytest.mark.p1,
    pytest.mark.cost(cost_class="c1"),
    pytest.mark.result_type("categorical", detail="summary"),
]


@contextmanager
def dashboard_client(*, demo):
    with dashboard.create_server(0, demo) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()

        def post(route, body, *, cross_origin=False):
            port = server.server_port
            origin = "https://example.invalid" if cross_origin else f"http://127.0.0.1:{port}"
            connection = HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                connection.request("POST", route, json.dumps(body), {
                    "Content-Type": "application/json", "Origin": origin,
                })
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        try:
            yield post
        finally:
            server.shutdown()
            thread.join(timeout=10)


def test_demo_cleanup_is_single_use_and_never_calls_the_live_backend(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Demo must not access the local inventory")

    monkeypatch.setattr(dashboard, "live_inventory", unexpected)
    with dashboard_client(demo=True) as post:
        status, preview = post("/api/inventory", {"drives": ["C", "E"]})
        assert status == 200
        plan = preview["cleanup_plan"]
        assert list(plan["targets"]) == ["C"]
        assert preview["volumes"]["E"]["cleanup_summary"]["observed_candidate_files"] == 1
        files = preview["volumes"]["C"]["automatic_files"]
        assert len(files) == plan["targets"]["C"]["files"] == 6
        assert sum(file["logical_bytes"] for file in files) == plan["targets"]["C"]["logical_bytes"]
        token = {"token": plan["token"]}
        assert post("/api/cleanup", token, cross_origin=True)[0] == 403
        assert post("/api/cleanup", {**token, "path": "C:/unrelated"})[0] == 400
        assert post("/api/cleanup", {"token": "wrong"})[0] == 409
        status, result = post("/api/cleanup", token)
        assert status == 200
        assert result["mode"] == "demo_cleanup"
        assert list(result["volumes"]) == ["C"]
        entry = result["volumes"]["C"]
        assert entry["counts"]["removed"] == 5 and entry["skipped_files"] == 1
        assert {file["path"] for file in entry["file_results"]} == {file["path"] for file in files}
        retained, = (file for file in entry["file_results"] if file["status"] != "removed")
        assert retained["path"].endswith("background-export.tmp")
        assert retained["status"] == "skipped_in_use"
        assert entry["removed_logical_bytes"] == sum(file["logical_bytes"] for file in entry["file_results"]
                                                    if file["status"] == "removed")
        assert post("/api/cleanup", token)[0] == 409


def test_new_scan_replaces_plan_and_expired_plan_is_rejected(monkeypatch):
    with dashboard_client(demo=True) as post:
        status, first = post("/api/inventory", {"drives": ["C"]})
        assert status == 200
        first_token = {"token": first["cleanup_plan"]["token"]}
        status, clean_only_manually = post("/api/inventory", {"drives": ["E"]})
        assert status == 200
        assert clean_only_manually["cleanup_plan"] is None
        assert post("/api/cleanup", first_token)[0] == 409
        monkeypatch.setattr(dashboard, "PLAN_SECONDS", 0)
        status, expired = post("/api/inventory", {"drives": ["C"]})
        assert status == 200
        assert post("/api/cleanup", {"token": expired["cleanup_plan"]["token"]})[0] == 409


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows file identity and locking")
def test_live_pipeline_deletes_only_revalidated_scanned_files(tmp_path, monkeypatch):
    import windows_cleanup as native

    spec = spec_from_file_location("disk_cleanup_fixture_helpers", Path(__file__).with_name("verify.py"))
    helpers = module_from_spec(spec)
    spec.loader.exec_module(helpers)
    fixture, set_times, squirrel_package = helpers.fixture, helpers.set_times, helpers.squirrel_package

    native.kernel.SetFileTime.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    )
    native.kernel.SetFileTime.restype = wintypes.BOOL
    root = tmp_path / "virtual-c"
    second = tmp_path / "virtual-d"
    app_data = root / "AppData" / "Local"
    temp = app_data / "Temp"
    cache = second / "pip-cache"
    eligible = fixture(temp / "eligible.tmp", 4096)
    changed = fixture(temp / "changed.tmp", 1024)
    locked = fixture(temp / "locked.tmp", 1024)
    fresh = fixture(temp / "fresh.tmp", 256, days=1)
    package = squirrel_package(root, 1024)
    wheel = fixture(cache / "wheels" / "example-1.0-py3-none-any.whl", 2048)
    monkeypatch.setattr(native, "fixed_volumes", lambda: {"C": root, "D": second})
    monkeypatch.setattr(disk_tool, "discover_rule_inputs", lambda _volumes: (app_data, cache, {}))
    monkeypatch.setattr(dashboard, "discover_rule_inputs", disk_tool.discover_rule_inputs)
    with dashboard_client(demo=False) as post:
        status, preview = post("/api/inventory", {"drives": ["C", "D"]})
        assert status == 200, preview
        assert preview["cleanup_plan"]["targets"] == {
            "C": {"files": 3, "logical_bytes": 6144},
            "D": {"files": 1, "logical_bytes": 2048},
        }
        assert all(file.exists() for file in (eligible, changed, locked, fresh, package, wheel))
        identity = native.snapshot(changed)
        replacement = fixture(changed.with_name("replacement.tmp"), 1024)
        set_times(replacement, identity.last_write)
        os.replace(replacement, changed)
        newly_created = fixture(temp / "after-scan.tmp", 4096)
        with native.open_file(locked, native.GENERIC_READ, 0):
            token = {"token": preview["cleanup_plan"]["token"]}
            status, result = post("/api/cleanup", token)
        assert status == 200, result
        assert result["mode"] == "cleanup"
        assert result["status"] == "partial"
        assert result["volumes"]["C"]["removed_logical_bytes"] == 4096
        assert result["volumes"]["C"]["skipped_files"] == 2
        assert result["volumes"]["D"]["removed_logical_bytes"] == 2048
        initial_files = {file["path"] for file in preview["volumes"]["C"]["automatic_files"]}
        outcomes = {file["path"]: file["status"] for file in result["volumes"]["C"]["file_results"]}
        assert initial_files == outcomes.keys() == {str(eligible), str(changed), str(locked)}
        assert outcomes[str(eligible)] == "removed"
        assert all(outcomes[str(file)] != "removed" for file in (changed, locked))
        assert result["volumes"]["D"]["file_results"] == [{
            "path": str(wheel), "rule": "wheels", "logical_bytes": 2048, "status": "removed",
        }]
        assert result["volumes"]["C"]["free_change_bytes"] is None
        assert post("/api/cleanup", token)[0] == 409
    assert not eligible.exists() and not wheel.exists()
    assert all(file.exists() for file in (changed, locked, fresh, package, newly_created))
