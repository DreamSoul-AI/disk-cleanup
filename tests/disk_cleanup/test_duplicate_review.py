"""Verify duplicate review from the normal CLI."""

from argparse import Namespace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from disk_cleanup import duplicate_review


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows file identities and streams")
TOOL = Path(__file__).resolve().parents[2] / "src" / "disk_cleanup" / "disk_tool.py"


def run_review(*arguments):
    process = subprocess.run(
        [sys.executable, "-B", str(TOOL), "review-duplicates", *map(str, arguments)],
        capture_output=True, encoding="utf-8", timeout=20,
    )
    assert process.stdout, process.stderr
    return process.returncode, json.loads(process.stdout)


def test_content_proof_and_internal_candidates_remain_read_only(tmp_path):
    archive, current = tmp_path / "archive", tmp_path / "current"
    archive.mkdir()
    current.mkdir()
    fixtures = {
        archive / "old-name": b"durable copy",
        current / "new-name": b"durable copy",
        archive / "same-length": b"other bytes!",
        archive / "first": b"same internal bytes",
        archive / "second": b"same internal bytes",
        archive / "with-stream": b"same internal bytes",
        archive / "linked": b"same internal bytes",
    }
    for path, data in fixtures.items():
        path.write_bytes(data)
    with open(str(archive / "with-stream") + ":unique", "wb") as stream:
        stream.write(b"historical data")
    os.link(archive / "linked", archive / "another-link")
    (current / ".tmp").mkdir()
    (current / ".tmp" / "volatile").write_bytes(b"same internal bytes")
    saved = tmp_path / "report.json"

    code, report = run_review("--root", archive, "--keep-root", current, "--min-bytes", 1, "--report", saved)

    assert code == 0 and json.loads(saved.read_text(encoding="utf-8")) == report
    assert report["release"] == {"status": "not_run", "free_change_bytes": None}
    assert report["duplicate_group_count"] == 2
    internal, external = report["groups"]
    assert internal["status"] == "references_need_review"
    assert internal["paths"] == [str(archive / "first"), str(archive / "second")]
    assert external["preferred_copy"] == str(current / "new-name")
    assert external["matching_paths_outside_keep_roots"] == [str(archive / "old-name")]
    assert report["with_preferred_copy_logical_bytes"] == len(b"durable copy")
    assert report["comparison"]["outcomes"]["named_stream"] == 1
    assert report["roots"][0]["gaps"]["multiple_links"] == 2
    assert all(p.read_bytes() == data for p, data in fixtures.items())
    assert run_review("--root", archive, "--keep-root", archive)[1]["status"] == "rejected"


def test_report_never_writes_within_scope_or_replaces_a_file(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "sample").write_bytes(b"old")
    inside = archive / "report.json"
    code, report = run_review("--root", archive, "--report", inside)
    assert code == 1 and report["status"] == "rejected"
    assert not inside.exists()

    outside = tmp_path / "report.json"
    outside.write_bytes(b"previous report")
    code, report = run_review("--root", archive, "--report", outside)
    assert code == 1 and report["status"] == "rejected"
    assert outside.read_bytes() == b"previous report"
    assert (archive / "sample").read_bytes() == b"old"


def test_deadline_preserves_inventory_and_marks_comparison_partial(tmp_path, monkeypatch):
    (tmp_path / "one").write_bytes(b"same")
    (tmp_path / "two").write_bytes(b"same")

    def deadline(*args):
        raise TimeoutError

    monkeypatch.setattr(duplicate_review, "compare_content", deadline)
    args = Namespace(root=[tmp_path], keep_root=[], min_bytes=1, seconds=10, limit=3)

    report = duplicate_review.review(args)

    assert report["status"] == "partial"
    assert report["comparison"]["time_budget_reached"]
    assert report["roots"][0]["observed_logical_bytes"] == 8
    assert report["duplicate_group_count"] == 0
