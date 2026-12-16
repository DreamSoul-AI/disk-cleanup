"""Native Windows verification of the explicit CLI plan and its boundaries."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows file identity and DPAPI")
TOOL = Path(__file__).resolve().parents[2] / "src" / "disk_cleanup" / "disk_tool.py"


def cli(*args):
    run = subprocess.run(
        [sys.executable, "-B", str(TOOL), *map(str, args)], capture_output=True, encoding="utf-8", timeout=45
    )
    assert run.stdout, run.stderr
    return run.returncode, json.loads(run.stdout)


def fixture(tmp_path):
    root = tmp_path / "scope"
    root.mkdir()
    return root, tmp_path / "scan.json", tmp_path / "plan.json"


def test_directory_preview_is_exact_and_requires_untampered_confirmation(tmp_path):
    root, report, plan = fixture(tmp_path)
    batch = root / "batch"
    batch.mkdir()
    selected = batch / "selected.tmp"
    selected.write_bytes(b"selected")
    (root / "keep.tmp").write_bytes(b"keep")
    markdown = tmp_path / "scan.md"

    code, scanned = cli("scan-scope", "--root", root, "--report", report, "--markdown", markdown)
    assert code == 0 and scanned["observed_logical_bytes"] == 12
    assert scanned["capacity_bytes"] >= scanned["free_bytes"] > 0
    assert scanned["markdown_path"] == str(markdown) and "(scan.json)" in markdown.read_text(encoding="utf-8")

    code, preview = cli("preview-targets", "--report", report, "--directory", "batch", "--plan", plan)
    assert code == 0
    assert [(row["path"], row["status"]) for row in preview["file_results"]] == [
        (str(Path("batch/selected.tmp")), "ready")
    ]
    assert selected.exists()
    assert cli("apply-plan", "--plan", plan, "--confirm", "wrong")[1]["status"] == "rejected"
    original = plan.read_bytes()
    preview["file_results"][0]["path"] = "keep.tmp"
    plan.write_text(json.dumps(preview), encoding="utf-8")
    confirmation = preview["confirmation_id"]
    assert cli("apply-plan", "--plan", plan, "--confirm", confirmation)[1]["status"] == "rejected"
    plan.write_bytes(original)
    late = batch / "late.tmp"
    late.write_bytes(b"after preview")

    code, receipt = cli("apply-plan", "--plan", plan, "--confirm", confirmation)
    assert code == 0 and receipt["counts"] == {"removed": 1}
    assert receipt["removed_logical_bytes"] == 8 and isinstance(receipt["free_change_bytes"], int)
    assert not selected.exists() and late.exists() and (root / "keep.tmp").exists() and batch.is_dir()
    assert cli("apply-plan", "--plan", plan, "--confirm", confirmation)[1]["status"] == "rejected"


def test_preview_rejects_unobserved_outside_and_multiple_links(tmp_path):
    root, report, plan = fixture(tmp_path)
    (root / "first.tmp").write_bytes(b"first")
    (root / "second.tmp").write_bytes(b"second")
    outside = tmp_path / "outside.tmp"
    outside.write_bytes(b"outside")
    os.link(root / "first.tmp", root / "alias.tmp")
    limited = tmp_path / "limited.json"
    code, truncated = cli("scan-scope", "--root", root, "--file-limit", 1, "--report", limited)
    assert code == 0 and truncated["file_details_omitted"] == 2
    _, directory_preview = cli(
        "preview-targets", "--report", limited, "--directory", ".", "--plan", tmp_path / "limited-plan.json"
    )
    assert directory_preview["file_results"][0]["status"] == "skipped_incomplete_directory"

    code, scanned = cli("scan-scope", "--root", root, "--report", report)
    assert code == 0 and scanned["observed_logical_bytes"] == 11
    assert scanned["coverage"]["duplicate_hard_links"] == 1
    (root / "unobserved.tmp").write_bytes(b"created after scan")
    code, preview = cli(
        "preview-targets", "--report", report, "--plan", plan,
        "--file", outside, "--file", "../outside.tmp", "--file", "first.tmp", "--file", "unobserved.tmp",
    )
    assert code == 1 and preview["seal"] is None
    assert [row["status"] for row in preview["file_results"]].count("skipped_outside_scope_or_protected") == 2
    assert {row["status"] for row in preview["file_results"]} == {
        "skipped_outside_scope_or_protected", "skipped_not_in_report", "skipped_multiple_links"
    }
    assert outside.exists() and (root / "first.tmp").exists()


def test_execute_rechecks_changes_sharing_and_directory_reparse_points(tmp_path):
    from disk_cleanup.windows_cleanup import GENERIC_READ, SHARE_READ, open_file

    root, report, plan = fixture(tmp_path)
    batch = root / "batch"
    batch.mkdir()
    for path in (batch / "link-target.tmp", root / "changed.tmp", root / "busy.tmp", root / "delete.tmp"):
        path.write_bytes(b"sample")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "link-target.tmp"
    sentinel.write_bytes(b"outside")
    assert cli("scan-scope", "--root", root, "--report", report)[0] == 0
    code, preview = cli(
        "preview-targets", "--report", report, "--directory", ".", "--plan", plan
    )
    assert code == 0 and len(preview["file_results"]) == 4

    (root / "changed.tmp").write_bytes(b"changed after preview")
    batch.rename(root / "renamed")
    junction = subprocess.run(["cmd", "/c", "mklink", "/J", str(batch), str(outside)], capture_output=True)
    if junction.returncode:
        pytest.fail("The Windows junction fixture could not be created")
    try:
        code, scanned = cli("scan-scope", "--root", root)
        assert code == 1 and scanned["coverage"]["gap_counts"]["reparse_point"] == 1
        assert all(not row["path"].startswith("batch") for row in scanned["files"])
        with open_file(root / "busy.tmp", GENERIC_READ, SHARE_READ):
            code, receipt = cli("apply-plan", "--plan", plan, "--confirm", preview["confirmation_id"])
        assert code == 1 and receipt["counts"] == {
            "skipped_protected": 1, "skipped_changed": 1, "skipped_in_use": 1, "removed": 1
        }
        assert receipt["removed_logical_bytes"] == 6
        assert sentinel.read_bytes() == b"outside" and (root / "renamed/link-target.tmp").exists()
        assert all((root / name).exists() for name in ("changed.tmp", "busy.tmp"))
        assert not (root / "delete.tmp").exists()
    finally:
        batch.rmdir()


def test_scan_keeps_readable_files_when_directory_access_is_denied(tmp_path, monkeypatch, capsys):
    from disk_cleanup import disk_tool

    root, _, _ = fixture(tmp_path)
    blocked = root / "blocked"
    blocked.mkdir()
    (blocked / "hidden.tmp").write_bytes(b"not enumerated")
    (root / "readable.tmp").write_bytes(b"readable")
    scandir = os.scandir

    def limited_scandir(path):
        if str(path).endswith(str(blocked)):
            raise PermissionError("fixture directory denied")
        return scandir(path)

    monkeypatch.setattr(disk_tool.os, "scandir", limited_scandir)
    assert disk_tool.main(["scan-scope", "--root", str(root)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["coverage"]["gaps"] == [{"path": "blocked", "reason": "PermissionError"}]
    assert [row["path"] for row in report["files"]] == ["readable.tmp"]
