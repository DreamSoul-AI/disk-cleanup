"""Exercise the batch workflow through its installed-compatible CLI entry."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Native Windows handles and DPAPI")
TOOL = Path(__file__).resolve().parents[2] / "src/disk_cleanup/disk_tool.py"


def cli(*args):
    process = subprocess.run([sys.executable, "-B", "-X", "utf8", str(TOOL), "cleanup-duplicates", *map(str, args)],
                             capture_output=True, encoding="utf-8", timeout=30)
    assert process.stdout, process.stderr
    return process.returncode, json.loads(process.stdout)


def fixtures(tmp_path):
    old, kept = tmp_path / "old", tmp_path / "kept"
    old.mkdir()
    kept.mkdir()
    return old, kept, tmp_path / "plan.json"


def preview(old, kept, plan):
    return cli("--root", old, "--keep-root", kept, "--min-bytes", 1, "--plan", plan)


def execute(plan, prepared):
    return cli("--plan", plan, "--confirm", prepared["confirmation_id"])


def test_scan_batch_delete_exact_files_and_read_durable_receipt(tmp_path):
    old, kept, plan = fixtures(tmp_path)
    second = tmp_path / "second"
    second.mkdir()
    for name, data in {"copy1": b"one", "copy2": b"second"}.items():
        (old / name).write_bytes(data)
        (kept / name).write_bytes(data)
    (second / "renamed").write_bytes(b"one")
    (old / "unique").write_bytes(b"unique history")
    (old / "internal-a").write_bytes(b"internal")
    (old / "internal-b").write_bytes(b"internal")
    code, prepared = cli("--root", old, "--root", second, "--keep-root", kept,
                         "--min-bytes", 1, "--plan", plan)
    assert code == 0 and prepared["candidate_logical_bytes"] == 12
    assert prepared["release"]["status"] == "not_run" and (old / "copy1").exists()
    (old / "new-after-preview").write_bytes(b"one")
    code, receipt = execute(plan, prepared)
    assert code == 0 and receipt["counts"] == {"removed": 3}
    assert receipt["removed_logical_bytes"] == 12
    assert sum(v["removed_logical_bytes"] for v in receipt["volumes"].values()) == 12
    assert isinstance(receipt["free_change_bytes"], int)
    assert not (old / "copy1").exists() and not (old / "copy2").exists() and not (second / "renamed").exists()
    assert (kept / "copy1").read_bytes() == b"one" and (kept / "copy2").read_bytes() == b"second"
    assert all((old / p).exists() for p in ("unique", "internal-a", "internal-b", "new-after-preview"))
    assert cli("--plan", plan, "--result") == (0, receipt)
    assert execute(plan, prepared)[1]["status"] == "rejected"


def test_changes_busy_copy_and_added_named_stream_skip_while_good_item_cleans(tmp_path):
    from disk_cleanup import windows_cleanup as win
    old, kept, plan = fixtures(tmp_path)
    names = ("changed-target", "changed-keeper", "busy-keeper", "stream", "good")
    for name in names:
        (old / name).write_bytes(name.encode())
        (kept / name).write_bytes(name.encode())
    _, prepared = preview(old, kept, plan)
    (old / "changed-target").write_bytes(b"modified target")
    (kept / "changed-keeper").write_bytes(b"modified keeper")
    with open(str(old / "stream") + ":unique", "wb") as stream:
        stream.write(b"unique historical bytes")
    with win.open_file(kept / "busy-keeper", win.GENERIC_READ, 0):
        code, result = execute(plan, prepared)
    assert code == 1 and result["status"] == "partial"
    assert result["counts"] == {"skipped_changed": 2, "skipped_in_use": 1, "skipped_named_stream": 1, "removed": 1}
    assert all((old / n).exists() for n in names[:-1])
    assert not (old / "good").exists()
    assert result["removed_logical_bytes"] == 4
    assert cli("--plan", plan, "--result") == (1, result)


def test_plan_tamper_wrong_confirmation_boundaries_and_cancel_are_safe(tmp_path):
    old, kept, plan = fixtures(tmp_path)
    (old / "copy").write_bytes(b"same")
    (kept / "copy").write_bytes(b"same")
    assert cli("--root", old, "--keep-root", old, "--plan", plan)[1]["status"] == "rejected"
    assert cli("--root", old, "--keep-root", kept, "--plan", old / "plan.json")[1]["status"] == "rejected"
    assert not (old / "plan.json").exists()
    _, prepared = preview(old, kept, plan)
    assert (old / "copy").exists()  # Cancel by leaving the preview unapplied.
    assert cli("--plan", plan, "--confirm", "wrong")[1]["status"] == "rejected"
    changed = json.loads(plan.read_text(encoding="utf-8"))
    changed["file_results"][0]["path"] = "../outside"
    plan.write_text(json.dumps(changed), encoding="utf-8")
    assert execute(plan, prepared)[1]["status"] == "rejected"
    assert (old / "copy").exists() and (kept / "copy").exists()
    assert not plan.with_name(plan.name + ".used").exists()


def test_linked_and_stream_files_are_excluded_from_preview(tmp_path):
    old, kept, plan = fixtures(tmp_path)
    for n in ("hard", "stream"):
        (old / n).write_bytes(n.encode())
        (kept / n).write_bytes(n.encode())
    os.link(old / "hard", old / "hard-alias")
    with open(str(old / "stream") + ":history", "wb") as f:
        f.write(b"historical stream")
    _, prepared = preview(old, kept, plan)
    assert prepared["seal"] is None and prepared["file_results"] == []
    assert all((old / n).exists() for n in ("hard", "hard-alias", "stream"))


def test_directory_substitution_rejected_before_delete(tmp_path, monkeypatch):
    from disk_cleanup import duplicate_cleanup, windows_cleanup as win
    old, kept, plan = fixtures(tmp_path)
    child = old / "nested"
    child.mkdir()
    (child / "copy").write_bytes(b"same")
    (kept / "copy").write_bytes(b"same")
    _, prepared = preview(old, kept, plan)
    row = prepared["file_results"][0]
    original = win.pinned_directories

    def reject_child(path, **kwargs):
        if path == child:
            raise ValueError("fixture directory replaced by reparse point")
        return original(path, **kwargs)

    monkeypatch.setattr(win, "pinned_directories", reject_child)
    result = duplicate_cleanup.attempt(row, prepared["roots"], float("inf"))
    assert result["status"] == "skipped_protected" and (child / "copy").is_file()


def test_interrupted_run_reports_known_and_unknown_without_replaying(tmp_path):
    _, _, plan = fixtures(tmp_path)
    journal = plan.with_name(plan.name + ".events.jsonl")
    events = [
        {"event": "started"},
        {"event": "verified_before_delete", "root": 0, "path": "uncertain"},
        {"event": "result", "root": 0, "path": "finished", "status": "removed", "logical_bytes": 4},
    ]
    journal.write_text("".join(json.dumps(e) + "\n" for e in events) + '{"partial":', encoding="utf-8")
    code, result = cli("--plan", plan, "--result")
    assert code == 1 and result["reason"] == "interrupted_execution"
    assert result["outcome_unknown"][0]["path"] == "uncertain"
    assert result["file_results"][0]["path"] == "finished"
    assert result["free_change_bytes"] is None
    assert result["journal_incomplete"] is True


def test_keeper_content_is_rehashed_even_when_metadata_matches(tmp_path):
    old, kept, plan = fixtures(tmp_path)
    (old / "copy").write_bytes(b"same")
    survivor = kept / "copy"
    survivor.write_bytes(b"same")
    _, prepared = preview(old, kept, plan)
    metadata = survivor.stat()
    survivor.write_bytes(b"edit")
    os.utime(survivor, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    code, receipt = execute(plan, prepared)
    assert code == 1 and receipt["counts"] == {"skipped_content_changed": 1}
    assert (old / "copy").read_bytes() == b"same"


def test_native_junction_rejected_and_outside_file_preserved(tmp_path):
    import _winapi

    old, kept, plan = fixtures(tmp_path)
    batch = old / "batch"
    batch.mkdir()
    (batch / "copy").write_bytes(b"same")
    (kept / "copy").write_bytes(b"same")
    _, prepared = preview(old, kept, plan)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "copy").write_bytes(b"same")
    batch.rename(old / "original")
    try:
        _winapi.CreateJunction(str(outside), str(batch))
    except OSError as error:
        pytest.skip(f"Native junction fixture unavailable, winerror={error.winerror}")
    try:
        code, receipt = execute(plan, prepared)
        assert code == 1 and receipt["counts"] == {"skipped_protected": 1}
        assert (outside / "copy").read_bytes() == b"same"
        assert (old / "original/copy").read_bytes() == b"same"
    finally:
        batch.rmdir()


def test_partial_scan_stays_partial_after_selected_files_are_removed(tmp_path, monkeypatch):
    from argparse import Namespace
    from disk_cleanup import duplicate_cleanup

    old, kept, plan = fixtures(tmp_path)
    (old / "copy").write_bytes(b"same")
    (kept / "copy").write_bytes(b"same")
    review = duplicate_cleanup.review.review

    def partial(args):
        result = review(args)
        result["status"] = "partial"
        return result

    monkeypatch.setattr(duplicate_cleanup.review, "review", partial)
    prepared = duplicate_cleanup.prepare(
        Namespace(root=[old], keep_root=[kept], plan=plan, seconds=30, limit=25, min_bytes=1)
    )
    assert prepared["status"] == "partial"
    receipt = duplicate_cleanup.execute(
        Namespace(root=[], keep_root=[], plan=plan, confirm=prepared["confirmation_id"])
    )
    assert receipt["counts"] == {"removed": 1}
    assert receipt["status"] == "partial" and receipt["scan_status"] == "partial"


@pytest.mark.parametrize("plan_available", [True, False])
def test_consumed_plan_without_journal_returns_unknown_scope(tmp_path, plan_available):
    old, kept, plan = fixtures(tmp_path)
    for name in ("one", "two"):
        (old / name).write_bytes(name.encode())
        (kept / name).write_bytes(name.encode())
    _, prepared = preview(old, kept, plan)
    marker = plan.with_name(plan.name + ".used")
    marker.write_text(prepared["confirmation_id"] + "\n", encoding="utf-8")
    if not plan_available:
        plan.unlink()
    code, result = cli("--plan", plan, "--result")
    assert code == 1 and result["status"] == "partial"
    assert result["reason"] == "journal_missing_after_consumption"
    assert result["journal_missing"] and result["journal_incomplete"]
    assert result["free_change_bytes"] is None and result["file_results"] == []
    assert result["outcome_unknown_complete"] == plan_available
    if plan_available:
        assert result["scope_status"] == "plan_available"
        assert {r["path"] for r in result["outcome_unknown"]} == {"one", "two"}
        assert execute(plan, prepared)[1]["status"] == "rejected"
    else:
        assert result["scope_status"] == "unavailable" and result["roots"] is None
    assert marker.read_text(encoding="utf-8") == prepared["confirmation_id"] + "\n"
    assert all((old / name).exists() and (kept / name).exists() for name in ("one", "two"))
    assert not plan.with_name(plan.name + ".events.jsonl").exists()


@pytest.mark.parametrize("tail", [b'{"path":"\xe4\xb8', b'{"event":', b'{"event":"completed"}'])
def test_recovery_keeps_complete_events_and_marks_remaining_plan_unknown(tmp_path, tail):
    old, kept, plan = fixtures(tmp_path)
    for name in ("finished", "verified", "unrecorded"):
        (old / name).write_bytes(name.encode())
        (kept / name).write_bytes(name.encode())
    _, prepared = preview(old, kept, plan)
    plan.with_name(plan.name + ".used").write_text(prepared["confirmation_id"], encoding="utf-8")
    events = [
        {"event": "started"},
        {"event": "result", "root": 0, "path": "finished", "status": "removed", "logical_bytes": 8},
        {"event": "result", "root": 0, "path": "earlier", "status": "skipped_changed", "logical_bytes": 2},
        {"event": "verified_before_delete", "root": 0, "path": "verified"},
    ]
    journal = plan.with_name(plan.name + ".events.jsonl")
    content = b"".join((json.dumps(e, ensure_ascii=False) + "\n").encode("utf-8") for e in events) + tail
    journal.write_bytes(content)
    code, result = cli("--plan", plan, "--result")
    assert code == 1 and result["status"] == "partial" and result["journal_incomplete"]
    assert [r["path"] for r in result["file_results"]] == ["finished", "earlier"]
    assert {r["path"] for r in result["outcome_unknown"]} == {"verified", "unrecorded"}
    assert result["outcome_unknown_complete"] and result["free_change_bytes"] is None
    assert journal.read_bytes() == content
    assert execute(plan, prepared)[1]["status"] == "rejected"
    assert all((old / name).exists() for name in ("finished", "verified", "unrecorded"))
