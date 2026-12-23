from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from hashlib import sha1
from http.client import HTTPConnection
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path, PureWindowsPath
import sys
from threading import Thread
from types import SimpleNamespace

import pytest

from disk_cleanup import category_demo, dashboard, disk_tool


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


@pytest.mark.parametrize("demo", [True, False])
def test_figma_frontend_assets_are_only_served_in_demo_mode(demo):
    with dashboard.create_server(0, demo=demo) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            for route, mime in (
                ("/cleanup-demo", "text/html"),
                ("/cleanup-demo.js", "text/javascript"),
                ("/cleanup-demo.css", "text/css"),
                ("/design-folder.svg", "image/svg+xml"),
                ("/design-storage.svg", "image/svg+xml"),
                ("/design-chevron.svg", "image/svg+xml"),
            ):
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                try:
                    connection.request("GET", route)
                    response = connection.getresponse()
                    body = response.read()
                    assert response.status == (200 if demo else 404)
                    if demo:
                        assert response.getheader("Content-Type").startswith(mime)
                        assert body
                finally:
                    connection.close()
        finally:
            server.shutdown()
            worker.join(timeout=10)


def test_category_demo_validates_scan_scope_and_review_only_categories():
    route = "/api/category-demo"
    with dashboard_client(demo=True) as post:
        assert post(f"{route}/scan", {"drives": ["D", "D"]})[0] == 400
        assert post(f"{route}/scan", {"drives": ["C"], "path": "C:/"})[0] == 400
        status, report = post(f"{route}/scan", {"drives": ["D", "E"]})
        assert status == 200 and report["drives"] == ["D", "E"]
        assert set(report["coverage"]) == {"D", "E"}
        categories = {item["id"]: item for item in report["categories"]}
        assert {key for key, value in categories.items() if value["selected_by_default"]} == {"pip", "browser"}
        assert {key for key, value in categories.items() if not value["selectable"]} == {"installer", "large"}
        assert {file["drive"] for cat in categories.values() for option in cat["options"] for file in option["files"]} == {"D", "E"}
        select = {"scan_id": report["scan_id"]}
        assert post(f"{route}/prepare", {**select, "options": ["squirrel"]})[0] == 400
        assert post(f"{route}/prepare", {**select, "options": ["http-v2"]})[0] == 400
        status, plan = post(f"{route}/prepare", {**select, "options": ["wheels"]})
        assert status == 200 and plan["volumes"]["D"]["files"] == 0 and plan["volumes"]["E"]["files"] == 2
        assert post(f"{route}/scan", {"drives": ["F"]})[0] == 200
        assert post(f"{route}/execute", {"token": plan["token"]})[0] == 409
        assert post(f"{route}/prepare", {**select, "options": ["wheels"]})[0] == 409


def test_category_stream_reports_actual_file_results_and_rejects_replay():
    with dashboard.create_server(0, demo=True) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()

        def post(action, body):
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=20)
            try:
                connection.request("POST", f"/api/category-demo/{action}", json.dumps(body), {
                    "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}",
                })
                response = connection.getresponse()
                if action == "execute-stream":
                    assert response.getheader("Content-Type").startswith("application/x-ndjson")
                    return [json.loads(line) for line in response]
                return json.loads(response.read())
            finally:
                connection.close()

        try:
            scan = post("scan", {})
            options = [option["id"] for cat in scan["categories"] for option in cat["options"] if option["selectable"]]
            plan = post("prepare", {"scan_id": scan["scan_id"], "options": options})
            events = post("execute-stream", {"token": plan["token"]})
            assert events[0]["type"] == "started" and events[-1]["type"] == "result"
            files = [event for event in events if event["type"] == "file"]
            assert [event["completed"] for event in files] == list(range(1, events[0]["total"] + 1))
            receipt = {file["path"]: file for volume in events[-1]["result"]["volumes"].values() for file in volume["files"]}
            assert all(receipt[event["path"]]["status"] == event["status"] for event in files)
            assert {event["status"] for event in files} >= {"removed", "skipped_changed", "skipped_in_use", "failed"}
            for index, event in enumerate(events):
                if event["type"] == "file":
                    assert any(previous["type"] == "working" and previous["path"] == event["path"] for previous in events[:index])
            assert post("execute-stream", {"token": plan["token"]})[0]["status"] == 409
            assert post("execute-stream", {"token": "bad", "path": "C:/"})[0]["type"] == "error"
        finally:
            server.shutdown()
            worker.join(timeout=20)


def test_category_demo_scan_defaults_to_all_demo_drives():
    with dashboard_client(demo=True) as post:
        status, scan = post("/api/category-demo/scan", {})
        assert status == 200
        assert scan["drives"] == ["C", "D", "E", "F"]


@pytest.mark.parametrize(("app_id", "default_rules", "protected_rules"), [
    ("chrome", {"browser_http"}, {"chrome_cookies"}),
    ("wechat", {"wechat_avatars"}, {"wechat_media", "wechat_history"}),
])
def test_category_demo_default_selection_excludes_app_data(app_id, default_rules, protected_rules):
    route = "/api/category-demo"
    with dashboard_client(demo=True) as post:
        status, scan = post(f"{route}/scan", {})
        assert status == 200
        options = next(app["options"] for app in scan["applications"] if app["id"] == app_id)
        assert {item["id"] for item in options if item["selected_by_default"]} == default_rules
        assert {item["id"] for item in options if not item["selectable"]} == protected_rules
        assert {item["id"] for item in options if item["data_group"] == "应用缓存"} == default_rules
        assert {item["id"] for item in options if item["data_group"] == "个人与账号数据" and item["protected"]} == protected_rules
        for rule in protected_rules:
            assert post(f"{route}/prepare", {"scan_id": scan["scan_id"], "options": sorted(default_rules | {rule})})[0] == 400


def test_category_demo_cancellation_and_fixture_receipt(monkeypatch):
    def no_real_backend(*args, **kwargs):
        pytest.fail("The category demo must use only its own fixture execution")

    def observe_fixture_results(demo, paths):
        outcomes = real_apply(demo, paths)
        for path, status in outcomes.items():
            fixture, before, _ = demo.fixtures[path]
            assert fixture.is_relative_to(Path(demo.directory.name))
            assert fixture.exists() == (status != "removed")
            if status == "skipped_changed":
                assert category_demo.identity(fixture) != before
            observed[path] = status
        return outcomes

    observed = {}
    real_apply = category_demo.CategoryDemo.apply_fixture_group
    monkeypatch.setattr(category_demo.CategoryDemo, "apply_fixture_group", observe_fixture_results)
    monkeypatch.setattr(dashboard, "live_inventory", no_real_backend)
    monkeypatch.setattr(dashboard, "execute_cleanup", no_real_backend)
    route = "/api/category-demo"
    with dashboard_client(demo=True) as post:
        status, scan = post(f"{route}/scan", {"drives": ["C", "E", "F"]})
        assert status == 200
        selected = {"scan_id": scan["scan_id"], "options": ["http-v2", "wheels", "browser_http", "wechat_avatars"]}
        status, plan = post(f"{route}/prepare", selected)
        assert status == 200
        assert post("/api/cleanup", {"token": plan["token"]})[0] == 409
        assert post(f"{route}/cancel", {"token": plan["token"]}) == (
            200, {"status": "cancelled", "released_logical_bytes": 0},
        )
        assert post(f"{route}/execute", {"token": plan["token"]})[0] == 409
        assert observed == {}
        status, plan = post(f"{route}/prepare", selected)
        assert status == 200
        status, result = post(f"{route}/execute", {"token": plan["token"]})
        assert status == 200 and result["estimated"] == plan["selection"]
        volumes = result["volumes"]
        assert volumes["C"]["counts"] == {"removed": 4, "skipped_in_use": 2, "review_only": 5}
        assert volumes["E"]["counts"] == {"removed": 1, "failed": 1, "skipped_changed": 1, "review_only": 1}
        assert volumes["F"]["counts"] == {"not_selected": 1}
        for drive, row in volumes.items():
            assert row["free_change_bytes"] is None
            assert row["estimated"] == plan["volumes"][drive]
            assert row["released_logical_bytes"] == sum(file["logical_bytes"] for file in row["files"] if file["status"] == "removed")
        assert result["released_logical_bytes"] == sum(row["released_logical_bytes"] for row in volumes.values())
        assert 0 < result["released_logical_bytes"] < result["estimated"]["logical_bytes"]
        assert post(f"{route}/execute", {"token": plan["token"]})[0] == 409


def test_category_demo_routes_do_not_exist_in_live_mode():
    with dashboard_client(demo=False) as post:
        for action in ("scan", "prepare", "cancel", "execute"):
            assert post(f"/api/category-demo/{action}", {})[0] == 404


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
        assert len(files) == plan["targets"]["C"]["files"] == 4
        assert sum(file["logical_bytes"] for file in files) == plan["targets"]["C"]["logical_bytes"]
        assert {file["evidence"]["kind"] for file in files} == {"cache_layout"}
        pending = preview["volumes"]["C"]["review_files"]
        assert len(pending) == 2 and all(file["evidence"]["kind"] == "metadata" for file in pending)
        installer, = preview["volumes"]["E"]["review_files"]
        assert installer["evidence"]["kind"] == "manifest"
        assert installer["evidence"]["source"].endswith("RELEASES")
        token = {"token": plan["token"]}
        assert post("/api/cleanup", token, cross_origin=True)[0] == 403
        assert post("/api/cleanup", {**token, "path": "C:/unrelated"})[0] == 400
        assert post("/api/cleanup", {"token": "wrong"})[0] == 409
        status, result = post("/api/cleanup", token)
        assert status == 200
        assert result["mode"] == "demo_cleanup"
        assert list(result["volumes"]) == ["C"]
        entry = result["volumes"]["C"]
        assert entry["counts"]["removed"] == 2 and entry["skipped_files"] == 2
        assert {file["path"] for file in entry["file_results"]} == {file["path"] for file in files}
        assert all(file["status"] == "skipped_in_use" for file in entry["file_results"] if file["status"] != "removed")
        assert not {file["path"] for file in entry["file_results"]}.intersection(file["path"] for file in pending)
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


@pytest.fixture
def windows_fixture_helpers():
    from disk_cleanup import windows_cleanup as native

    spec = spec_from_file_location("disk_cleanup_fixture_helpers", Path(__file__).with_name("verify.py"))
    helpers = module_from_spec(spec)
    spec.loader.exec_module(helpers)
    native.kernel.SetFileTime.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    )
    native.kernel.SetFileTime.restype = wintypes.BOOL
    return native, helpers


@pytest.fixture
def scoped_pip_backend(monkeypatch, windows_fixture_helpers):
    native, _ = windows_fixture_helpers

    def forbidden(*args, **kwargs):
        raise AssertionError("pip preview touched a disk-wide scan or cleanup backend")

    monkeypatch.setattr(native, "fixed_volumes", forbidden)
    monkeypatch.setattr(native, "local_appdata", forbidden)
    monkeypatch.setattr(dashboard, "live_inventory", forbidden)
    monkeypatch.setattr(dashboard, "execute_cleanup", forbidden)
    monkeypatch.setattr(disk_tool, "inventory_volume", forbidden)

    def configure(root):
        def pip_output(*args):
            return {("--version",): "pip 25.3 fixture", ("cache", "dir"): str(root)}[args]

        monkeypatch.setattr(disk_tool, "pip_output", pip_output)

    return configure


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native Windows file metadata")
def test_pip_preview_http_returns_native_candidate_evidence_without_cleanup_token(
    tmp_path, monkeypatch, windows_fixture_helpers, scoped_pip_backend,
):
    native, helpers = windows_fixture_helpers
    cache = tmp_path / "pip-cache"
    metadata, body = helpers.http_pair(cache, "verified-pair", 2048)
    helpers.fixture(cache / "wheels" / "recent-1.0-py3-none-any.whl", 64, days=1)
    helpers.fixture(cache / "unrelated" / "outside-rules-1.0-py3-none-any.whl", 64)
    scoped_pip_backend(cache)
    original_open = native.open_file

    def read_attributes_only(path, access, *args, **kwargs):
        assert access == native.READ_ATTRIBUTES
        assert path.is_relative_to(cache) or path in cache.parents
        return original_open(path, access, *args, **kwargs)

    monkeypatch.setattr(native, "open_file", read_attributes_only)
    with dashboard_client(demo=False) as post:
        assert post("/api/pip-preview", {}, cross_origin=True)[0] == 403
        status, preview = post("/api/pip-preview", {})
        assert status == 200
        assert preview["mode"] == "pip_preview" and preview["status"] == "complete"
        assert preview["cache_root"] == str(cache)
        assert preview["cleanup_plan"] is None
        assert preview["unverified_locations"] == []
        assert preview["candidate_logical_bytes"] == 2176
        assert {file["path"] for file in preview["files"]} == {str(metadata), str(body)}
        for file in preview["files"]:
            evidence = file["evidence"]
            assert evidence["kind"] == "cache_layout" and evidence["source"] == str(cache / "http-v2")
            assert any("缓存键" in fact for fact in evidence["facts"])
            assert "未读取缓存内容" in evidence["limit"]
        assert post("/api/cleanup", {"token": "pip-preview"})[0] == 409
    assert metadata.exists() and body.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native Windows junctions")
def test_pip_preview_rejects_request_paths_and_never_follows_fixture_junctions(
    tmp_path, monkeypatch, windows_fixture_helpers, scoped_pip_backend,
):
    import _winapi

    native, helpers = windows_fixture_helpers
    cache = tmp_path / "pip-cache"
    outside = helpers.fixture(tmp_path / "outside" / "external-1.0-py3-none-any.whl", 4096)
    wheel_dir = cache / "wheels"
    wheel_dir.mkdir(parents=True)
    junction = wheel_dir / "linked-directory"
    alias = tmp_path / "cache-link"
    _winapi.CreateJunction(str(outside.parent), str(junction))
    _winapi.CreateJunction(str(cache), str(alias))
    scoped_pip_backend(cache)

    def guarded_scandir(path):
        assert path in (cache / name for name in disk_tool.PIP_ROOTS)
        return os.scandir(path)

    monkeypatch.setattr(native, "os", SimpleNamespace(scandir=guarded_scandir))
    with dashboard_client(demo=False) as post:
        assert post("/api/pip-preview", {"directory": str(outside.parent)})[0] == 400
        assert post("/api/pip-preview", {"drives": [cache.drive[0]]})[0] == 400
        status, preview = post("/api/pip-preview", {})
        assert status == 200 and preview["status"] == "partial"
        assert preview["files"] == []
        assert preview["unverified_locations"] == [
            {"path": str(wheel_dir), "rule": "wheels", "reason_counts": {"skipped_reparse": 1}},
        ]
        scoped_pip_backend(alias)
        status, preview = post("/api/pip-preview", {})
        assert status == 200 and preview["status"] == "unavailable"
        assert preview["files"] == [] and preview["candidate_logical_bytes"] is None
        assert preview["unverified_locations"] == [
            {"path": str(alias), "rule": "pip", "reason_counts": {"skipped_reparse": 1}},
        ]
        scoped_pip_backend(Path(cache.anchor))
        status, preview = post("/api/pip-preview", {})
        assert status == 200 and preview["status"] == "unavailable"
        assert preview["cache_root"] is None and "超出支持范围" in preview["message"]


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native Windows file metadata")
def test_pip_preview_keeps_readable_cache_when_a_rule_directory_denies_access(
    tmp_path, monkeypatch, windows_fixture_helpers, scoped_pip_backend,
):
    native, helpers = windows_fixture_helpers
    cache = tmp_path / "pip-cache"
    wheel_dir = cache / "wheels"
    wheel_dir.mkdir(parents=True)
    files = helpers.http_pair(cache, "readable", 512)
    scoped_pip_backend(cache)

    def scandir_with_denial(path):
        if path == wheel_dir:
            raise PermissionError(13, "isolated fixture access denied", str(path))
        assert path.is_relative_to(cache / "http-v2")
        return os.scandir(path)

    monkeypatch.setattr(native, "os", SimpleNamespace(scandir=scandir_with_denial))
    with dashboard_client(demo=False) as post:
        status, preview = post("/api/pip-preview", {})
        assert status == 200 and preview["status"] == "partial"
        assert {file["path"] for file in preview["files"]} == {str(path) for path in files}
        assert preview["unverified_locations"] == [
            {"path": str(wheel_dir), "rule": "wheels", "reason_counts": {"skipped_access_denied": 1}},
        ]
        assert preview["cleanup_plan"] is None


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native Windows directory metadata")
def test_pip_preview_budget_exhaustion_does_not_start_directory_traversal(
    tmp_path, monkeypatch, windows_fixture_helpers, scoped_pip_backend,
):
    native, _ = windows_fixture_helpers
    scoped_pip_backend(tmp_path)
    monkeypatch.setattr(dashboard, "PIP_PREVIEW_SECONDS", 0)

    def unexpected_scan(path):
        raise AssertionError(f"Enumerated {path} after the preview budget expired")

    monkeypatch.setattr(native, "os", SimpleNamespace(scandir=unexpected_scan))
    with dashboard_client(demo=False) as post:
        status, preview = post("/api/pip-preview", {})
        assert status == 200 and preview["status"] == "partial"
        assert preview["files"] == []
        assert {issue["rule"] for issue in preview["unverified_locations"]} == set(disk_tool.PIP_ROOTS)
        assert all(issue["reason_counts"] == {"scan_budget_exhausted": 1} for issue in preview["unverified_locations"])


def test_demo_evidence_can_be_reviewed_without_a_cleanup_plan():
    sample = json.loads((dashboard.ASSETS / "sample.json").read_text(encoding="utf-8"))
    examples = sample.pop("cleanup_examples")
    review_examples = sample.pop("review_examples")
    report = dashboard.project_sample(sample, ["E"])
    assert dashboard.cleanup_preview(report, {}, examples=examples, review_examples=review_examples) is None
    installer, = report["volumes"]["E"]["review_files"]
    assert report["cleanup_plan"] is None
    assert installer["evidence"]["line"] > 0
    assert PureWindowsPath(installer["path"]).name in installer["evidence"]["excerpt"]
    temp_only = dashboard.project_sample(sample, ["C"])
    assert dashboard.cleanup_preview(temp_only, {}, examples={"C": review_examples["C"]}) is None
    assert temp_only["volumes"]["C"]["automatic_files"] == []
    assert len(temp_only["volumes"]["C"]["review_files"]) == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Requires native Windows file metadata")
def test_read_only_preview_cites_real_manifest_line_without_reading_candidate_contents(
    tmp_path, monkeypatch, windows_fixture_helpers,
):
    native, helpers = windows_fixture_helpers
    root = tmp_path / "volume"
    app_data = root / "AppData" / "Local"
    ordinary = helpers.fixture(app_data / "Temp" / "draft.tmp", 512)
    package = helpers.squirrel_package(root, 1024)
    manifest = package.with_name("RELEASES")
    line = manifest.read_text(encoding="utf-8").strip()
    manifest.write_text(f"# generated manifest\n\n{line}\n", encoding="utf-8")
    helpers.set_age(manifest, 10)
    opened_for_contents = []
    original_open_file = native.open_file

    def track_open_file(path, access, *args, **kwargs):
        if access & native.GENERIC_READ:
            opened_for_contents.append(path)
        return original_open_file(path, access, *args, **kwargs)

    monkeypatch.setattr(native, "open_file", track_open_file)
    groups = {}
    report = native.clean_volumes({"C": root}, app_data, None, execute=False, capture=groups)
    plan = dashboard.cleanup_preview(report, groups, examples=None)
    volume = report["volumes"]["C"]
    entry, = (file for file in volume["review_files"] if file["rule"] == "squirrel")
    assert entry["evidence"]["source"] == str(manifest)
    assert entry["evidence"]["line"] == 3
    assert entry["evidence"]["excerpt"] == line
    assert opened_for_contents == [manifest]
    assert ordinary.exists() and package.exists()
    temp, = (file for file in volume["review_files"] if file["rule"] == "temp")
    assert temp["path"] == str(ordinary)
    assert temp["evidence"]["kind"] == "metadata"
    assert "excerpt" not in temp["evidence"]
    assert not volume["automatic_files"] and plan is None


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows file identity and locking")
def test_live_pipeline_deletes_only_revalidated_scanned_files(tmp_path, monkeypatch, windows_fixture_helpers):
    native, helpers = windows_fixture_helpers
    fixture, set_times, squirrel_package = helpers.fixture, helpers.set_times, helpers.squirrel_package
    root = tmp_path / "virtual-c"
    second = tmp_path / "virtual-d"
    app_data = root / "AppData" / "Local"
    temp = app_data / "Temp"
    cache = second / "pip-cache"
    manual_temp = fixture(temp / "manual.tmp", 512)
    fresh = fixture(temp / "fresh.tmp", 256, days=1)
    package = squirrel_package(root, 1024)
    wheels = cache / "wheels"
    eligible = fixture(wheels / "eligible-1.0-py3-none-any.whl", 4096)
    changed = fixture(wheels / "changed-1.0-py3-none-any.whl", 1024)
    locked = fixture(wheels / "locked-1.0-py3-none-any.whl", 1024)
    monkeypatch.setattr(native, "fixed_volumes", lambda: {"C": root, "D": second})
    monkeypatch.setattr(disk_tool, "discover_rule_inputs", lambda _volumes: (app_data, cache, {}))
    monkeypatch.setattr(dashboard, "discover_rule_inputs", disk_tool.discover_rule_inputs)
    with dashboard_client(demo=False) as post:
        status, preview = post("/api/inventory", {"drives": ["C", "D"]})
        assert status == 200, preview
        assert preview["cleanup_plan"]["targets"] == {"D": {"files": 3, "logical_bytes": 6144}}
        assert all(file.exists() for file in (eligible, changed, locked, fresh, package, manual_temp))
        installer, = (file for file in preview["volumes"]["C"]["review_files"] if file["rule"] == "squirrel")
        assert installer["path"] == str(package)
        assert installer["evidence"]["source"] == str(package.with_name("RELEASES"))
        assert sha1(package.read_bytes()).hexdigest() in installer["evidence"]["facts"][1]
        assert not preview["volumes"]["C"]["automatic_files"]
        assert any(file["path"] == str(manual_temp) for file in preview["volumes"]["C"]["review_files"])
        assert preview["volumes"]["D"]["automatic_files"][0]["evidence"]["kind"] == "cache_layout"
        identity = native.snapshot(changed)
        replacement = fixture(changed.with_name("replacement.tmp"), 1024)
        set_times(replacement, identity.last_write)
        os.replace(replacement, changed)
        newly_created = fixture(wheels / "after-scan-1.0-py3-none-any.whl", 4096)
        with native.open_file(locked, native.GENERIC_READ, 0):
            token = {"token": preview["cleanup_plan"]["token"]}
            status, result = post("/api/cleanup", token)
        assert status == 200, result
        assert result["mode"] == "cleanup"
        assert result["status"] == "partial"
        assert list(result["volumes"]) == ["D"]
        assert result["volumes"]["D"]["removed_logical_bytes"] == 4096
        assert result["volumes"]["D"]["skipped_files"] == 2
        initial_files = {file["path"] for file in preview["volumes"]["D"]["automatic_files"]}
        outcomes = {file["path"]: file["status"] for file in result["volumes"]["D"]["file_results"]}
        assert initial_files == outcomes.keys() == {str(eligible), str(changed), str(locked)}
        assert outcomes[str(eligible)] == "removed"
        assert all(outcomes[str(file)] != "removed" for file in (changed, locked))
        assert result["volumes"]["D"]["free_change_bytes"] is None
        assert post("/api/cleanup", token)[0] == 409
    assert not eligible.exists()
    assert all(file.exists() for file in (changed, locked, fresh, package, manual_temp, newly_created))
