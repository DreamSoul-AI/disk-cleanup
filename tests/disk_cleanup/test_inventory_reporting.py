import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "disk_cleanup"))

import disk_tool


IS_WINDOWS = sys.platform == "win32"
WINDOWS_ONLY_REASON = "The disk inventory CLI requires Windows"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.content,
    pytest.mark.p1,
    pytest.mark.cost(cost_class="c1"),
    pytest.mark.result_type("categorical", detail="summary"),
    pytest.mark.skipif(not IS_WINDOWS, reason=WINDOWS_ONLY_REASON),
]

ROOT = Path("C:/")
TEMP = str(ROOT / "Sample" / "Temp")
CANDIDATE_BYTES = 4 * 1024**2


def inventory_row(status="complete"):
    return {
        "status": status,
        "directory": str(ROOT),
        "free_bytes": 1024**3,
        "entries": [],
        "observed_logical_bytes": 0,
        "coverage": {
            "unfinished_directories": 7 if status == "partial" else 0,
            "reparse_points": 0,
            "errors": {},
        },
    }


def preview_row(*, status="complete", skipped=0, candidate_bytes=CANDIDATE_BYTES):
    counts = {"candidates": 1 if candidate_bytes else 0}
    if skipped:
        counts["skipped_access_denied"] = skipped
    return {
        "status": status,
        "candidate_logical_bytes": candidate_bytes,
        "removed_logical_bytes": 0,
        "free_change_bytes": None,
        "counts": counts,
        "rule_locations": [{
            "rule": "temp",
            "path": TEMP,
            "candidate_logical_bytes": candidate_bytes,
            "counts": counts.copy(),
        }],
    }


def invoke_inventory(inventory, preview, discovery_errors=None, *, drives=()):
    import windows_cleanup

    output = io.StringIO()
    args = ["--tool", "disk_inventory", "--json"]
    for drive in drives:
        args.extend(("--drive", drive))
    with (
        patch.object(windows_cleanup, "fixed_volumes", return_value={"C": ROOT}),
        patch.object(disk_tool, "inventory_volume", return_value=inventory),
        patch.object(disk_tool, "discover_rule_inputs", return_value=(None, None, discovery_errors or {})),
        patch.object(windows_cleanup, "clean_volumes", return_value={"volumes": {"C": preview}}) as rules,
        contextlib.redirect_stdout(output),
    ):
        status = disk_tool.main(args)
    rules.assert_called_once_with({"C": ROOT}, None, None, execute=False)
    return status, json.loads(output.getvalue())


def render(report):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        disk_tool.print_inventory(report)
    return output.getvalue()


@unittest.skipUnless(IS_WINDOWS, WINDOWS_ONLY_REASON)
class InventoryReportingTest(unittest.TestCase):
    def test_complete_inventory_distinguishes_observed_candidates_from_release(self):
        preview = preview_row()
        status, report = invoke_inventory(inventory_row(), preview)
        row = report["volumes"]["C"]
        self.assertEqual(0, status)
        self.assertEqual(preview, row["cleanup_preview"])
        self.assertEqual({
            "observed_candidate_logical_bytes": CANDIDATE_BYTES,
            "observed_candidate_files": 1,
            "unverified_locations": [],
            "unverified_logical_bytes": 0,
            "release": {"status": "not_run", "free_change_bytes": None},
        }, row["cleanup_summary"])
        text = render(report)
        self.assertIn("已观察候选 1 项，逻辑体积 4.00 MiB", text)
        self.assertIn("实际释放空间未测得（本次未执行清理）", text)
        self.assertNotIn("可释放", text)

    def test_partial_preview_reports_exact_limited_rule_path_and_unknown_size(self):
        preview = preview_row(status="partial", skipped=3)
        status, report = invoke_inventory(inventory_row(), preview)
        row = report["volumes"]["C"]
        self.assertEqual(1, status)
        self.assertEqual(preview, row["cleanup_preview"])
        self.assertIsNone(row["cleanup_summary"]["unverified_logical_bytes"])
        self.assertEqual(
            [{"rule": "temp", "path": TEMP, "reason_counts": {"skipped_access_denied": 3}}],
            row["cleanup_summary"]["unverified_locations"],
        )
        expected = render(report)
        self.assertIn("已观察候选 1 项，逻辑体积 4.00 MiB", expected)
        self.assertIn("未核验体积未知", expected)
        self.assertIn(f"{TEMP}  拒绝访问（3）", expected)
        self.assertIn("实际释放空间未测得", expected)
        del row["cleanup_summary"]
        self.assertEqual(expected, render(report))

    def test_partial_inventory_and_discovery_keep_unknown_scope_despite_zero_matches(self):
        status, report = invoke_inventory(inventory_row("partial"), preview_row(candidate_bytes=0),
                                          {"pip": "无法定位 pip 缓存"}, drives=("C", "F"))
        self.assertEqual(1, status)
        row = report["volumes"]["C"]["cleanup_summary"]
        self.assertEqual(0, row["observed_candidate_logical_bytes"])
        self.assertIsNone(row["unverified_logical_bytes"])
        self.assertIsNone(report["volumes"]["F"]["cleanup_summary"]["observed_candidate_logical_bytes"])
        text = render(report)
        self.assertIn("目录盘点部分完成", text)
        self.assertIn("已观察候选 0 项，逻辑体积 0 B", text)
        self.assertIn("pip  规则路径未找到（1）", text)
        self.assertIn("F:  未发现固定盘", text)
        self.assertEqual(2, text.count("实际释放空间未测得"))

    def test_inaccessible_rule_volume_does_not_present_legacy_zero_as_an_observation(self):
        preview = preview_row(status="partial", candidate_bytes=0)
        preview.update(counts={"volume_unavailable": 1}, rule_locations=[])
        status, report = invoke_inventory(inventory_row(), preview)
        row = report["volumes"]["C"]
        self.assertEqual(1, status)
        self.assertEqual(0, row["cleanup_preview"]["candidate_logical_bytes"])
        self.assertIsNone(row["cleanup_summary"]["observed_candidate_logical_bytes"])
        self.assertIn("已观察候选体积未测得", render(report))
        self.assertIn("卷无法访问（1）", render(report))
