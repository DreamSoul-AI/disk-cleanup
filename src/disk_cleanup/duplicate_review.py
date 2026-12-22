"""Read-only archive review with one bounded inventory and content comparison."""

import argparse
from collections import Counter, defaultdict
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import os
import stat
from time import monotonic

from .disk_tool import inventory_volume
from .targeted_cleanup import fixed_root, json_text, protected, root_identity, validate_parts, write_new


SCHEMA_VERSION = 1
PROTECTED_NAMES = frozenset({".git", ".agents", ".codex", ".ssh", ".aws", ".shared", ".env",
                             "credentials.json", "user.md", "id_ed25519", "id_rsa"})
PROTECTED_SUFFIXES = frozenset({".pfx", ".p12", ".key", ".pem"})
TEMPORARY_NAMES = frozenset({"tmp", ".tmp", "__pycache__", ".cache", ".pytest_cache", "node_modules",
                             ".venv", "venv"})
PROTECTED_FLAGS = (stat.FILE_ATTRIBUTE_OFFLINE | stat.FILE_ATTRIBUTE_ENCRYPTED
                   | stat.FILE_ATTRIBUTE_SYSTEM | stat.FILE_ATTRIBUTE_REPARSE_POINT)


def add_command(actions) -> None:
    command = actions.add_parser("review-duplicates", help="按范围盘点并核实相同内容，生成只读结果")
    command.add_argument("--root", action="append", type=Path, required=True, help="待整理目录，可重复")
    command.add_argument("--keep-root", action="append", type=Path, default=[], help="优先保留副本的目录，可重复")
    command.add_argument("--seconds", type=int, default=30, help="遍历和比对共用时间预算")
    command.add_argument("--min-bytes", type=int, default=1024**2, help="参与内容比较的最小文件大小")
    command.add_argument("--limit", type=int, default=25, help="返回的重复组和每层热点上限")
    command.add_argument("--report", type=Path, help="另外保存为新的 JSON")
    command.add_argument("--json", action="store_true", help="命令始终输出 JSON")


@dataclass(frozen=True)
class ObservedFile:
    root: Path
    path: Path
    size: int
    mtime_ns: int
    preferred: bool


def protected_name(path: Path) -> bool:
    name = path.name.casefold()
    return name in PROTECTED_NAMES or name.startswith(".env.") or path.suffix.casefold() in PROTECTED_SUFFIXES


class DuplicateInventory:
    def __init__(self, root: Path, preferred: bool, min_bytes: int, by_size: dict):
        self.root = root
        self.preferred = preferred
        self.min_bytes = min_bytes
        self.by_size = by_size
        self.gaps: Counter = Counter()
        self.examples: list[dict] = []
        self.eligible = 0

    def gap(self, path: Path, reason: str) -> None:
        if reason == "system_directory":
            reason = "excluded_directory"
        self.gaps[reason] += 1
        if len(self.examples) < 25:
            self.examples.append({"path": str(path.relative_to(self.root)), "reason": reason})

    def protected(self, path: Path) -> bool:
        return protected(path) or protected_name(path) or (
            self.preferred and path.name.casefold() in TEMPORARY_NAMES
        )

    def file(self, path: Path, metadata: os.stat_result) -> None:
        if metadata.st_size < self.min_bytes:
            return
        if self.protected(path) or metadata.st_file_attributes & PROTECTED_FLAGS:
            self.gap(path, "protected_file")
        elif metadata.st_nlink != 1:
            self.gap(path, "multiple_links")
        else:
            self.eligible += 1
            self.by_size[metadata.st_size].append(
                ObservedFile(self.root, path, metadata.st_size, metadata.st_mtime_ns, self.preferred)
            )


def checked_roots(args) -> list[tuple[Path, bool]]:
    from .windows_cleanup import SHARE_READ_WRITE, pinned_directories

    roots = []
    seen_ids = set()
    for paths, preferred in ((args.root, False), (args.keep_root, True)):
        for path in paths:
            root = fixed_root(path)
            if root == Path(root.anchor) or any(protected_name(parent) for parent in (root, *root.parents)):
                raise ValueError("需提供普通目录，不能选择整个盘或保护目录")
            if preferred and root.name.casefold() in TEMPORARY_NAMES:
                raise ValueError("优先保留目录不能是临时目录或缓存")
            if any(root == previous or root in previous.parents or previous in root.parents for previous, _ in roots):
                raise ValueError("待整理目录与优先保留目录须互不重叠")
            with pinned_directories(root, share=SHARE_READ_WRITE):
                identity = tuple(root_identity(root)[:2])
            if identity in seen_ids:
                raise ValueError("两个目录指向同一位置")
            seen_ids.add(identity)
            roots.append((root, preferred))
    return roots


def compare_content(item: ObservedFile, buffer, deadline: float):
    from . import windows_cleanup as win

    with win.pinned_directories(item.path.parent), win.open_file(
        item.path, win.GENERIC_READ | win.READ_ATTRIBUTES, win.SHARE_READ,
    ) as handle:
        attrs = win.file_information(handle).attributes
        identity = win.identify(handle, protect_system=True)
        if attrs & PROTECTED_FLAGS or not identity.file_id:
            return "protected_file", None
        if identity.links != 1:
            return "multiple_links", None
        modified_ns = (identity.last_write - win.FILETIME_EPOCH * 10_000_000) * 100
        if identity.size != item.size or modified_ns != item.mtime_ns:
            return "skipped_changed", None
        if not win.only_unnamed_data_stream(handle, item.size):
            return "named_stream", None
        hashed = sha256()
        remaining = item.size
        count = wintypes.DWORD()
        while remaining:
            if monotonic() >= deadline:
                raise TimeoutError("time_budget")
            if not win.kernel.ReadFile(handle, buffer, min(remaining, len(buffer)), ctypes.byref(count), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if not count.value:
                return "skipped_changed", None
            hashed.update(memoryview(buffer)[:count.value])
            remaining -= count.value
        return "verified", (hashed.hexdigest(), identity.volume, identity.file_id)


def group_result(size: int, checksum: str, files: list[ObservedFile]) -> dict:
    ordered = sorted(files, key=lambda f: (not f.preferred, str(f.path).casefold(), str(f.path)))
    keep = next((str(f.path) for f in ordered if f.preferred), None)
    targets = [str(f.path) for f in ordered if keep is not None and not f.preferred]
    return {
        "sha256": checksum, "file_logical_bytes": size, "extra_copy_logical_bytes": size * (len(ordered) - 1),
        "preferred_copy": keep, "matching_paths_outside_keep_roots": targets,
        "paths": [str(f.path) for f in ordered],
        "status": "preferred_copy_found" if targets else "references_need_review",
    }


def review(args) -> dict:
    from .windows_cleanup import status_for

    if not 1 <= args.seconds <= 300 or not 1 <= args.limit <= 5000 or args.min_bytes < 1:
        raise ValueError("秒数须为 1 至 300，结果上限为 1 至 5000，最小字节须为正整数")
    started = monotonic()
    deadline = started + args.seconds
    roots = checked_roots(args)
    reports = []
    by_size: dict[int, list[ObservedFile]] = defaultdict(list)
    for root, preferred in roots:
        details = DuplicateInventory(root, preferred, args.min_bytes, by_size)
        report = inventory_volume(root, max(0.0, deadline - monotonic()), args.limit, details=details, depth=3)
        observation_gaps = details.gaps.keys() - {"excluded_directory", "protected_file", "multiple_links"}
        if observation_gaps:
            report["status"] = "partial"
        report.update(preferred=preferred, eligible_files=details.eligible, gaps=dict(details.gaps),
                      gap_examples=details.examples)
        reports.append(report)

    groups = []
    outcomes: Counter = Counter()
    examples = []
    compared_groups = ((size, files) for size, files in sorted(by_size.items(), reverse=True)
                       if len(files) > 1 and any(not row.preferred for row in files))
    files_in_buckets = 0
    buffer = ctypes.create_string_buffer(1024**2)
    time_budget = False
    for size, candidates in compared_groups:
        files_in_buckets += len(candidates)
        same_bytes = defaultdict(dict)
        for item in candidates:
            if time_budget or monotonic() >= deadline:
                time_budget = True
                break
            try:
                status, result = compare_content(item, buffer, deadline)
            except TimeoutError:
                time_budget = True
                break
            except OSError as exc:
                status, result = status_for(exc), None
            except ValueError:
                status, result = "skipped_protected", None
            outcomes[status] += 1
            if result is None:
                if len(examples) < 25:
                    examples.append({"path": str(item.path), "reason": status})
                continue
            checksum, volume, file_id = result
            same_bytes[checksum][volume, file_id] = item
        for checksum, files in same_bytes.items():
            if len(files) > 1 and any(not f.preferred for f in files.values()):
                groups.append(group_result(size, checksum, list(files.values())))

    groups.sort(key=lambda row: (-row["extra_copy_logical_bytes"], row["paths"][0]))
    matched_bytes = sum(r["file_logical_bytes"] * len(r["matching_paths_outside_keep_roots"]) for r in groups)
    partial = time_budget or any(r["status"] != "complete" for r in reports) or bool(
        outcomes.keys() - {"verified", "protected_file", "skipped_protected", "multiple_links", "named_stream"}
    )
    return {
        "schema_version": SCHEMA_VERSION, "mode": "duplicate_review", "status": "partial" if partial else "complete",
        "roots": reports, "min_file_bytes": args.min_bytes, "elapsed_seconds": round(monotonic() - started, 3),
        "duplicate_group_count": len(groups), "duplicate_groups_omitted": max(0, len(groups) - args.limit),
        "observed_extra_copy_logical_bytes": sum(r["extra_copy_logical_bytes"] for r in groups),
        "with_preferred_copy_logical_bytes": matched_bytes,
        "groups": groups[:args.limit], "comparison": {
            "files_with_observed_size_match": files_in_buckets, "outcomes": dict(outcomes),
            "time_budget_reached": time_budget, "gap_examples": examples,
        },
        "release": {"status": "not_run", "free_change_bytes": None},
    }


def run_command(args: argparse.Namespace) -> int:
    from .windows_cleanup import SHARE_READ_WRITE, pinned_directories, status_for

    try:
        report_path = None
        if args.report is not None:
            report_path = args.report.absolute()
            validate_parts(report_path)
            with pinned_directories(report_path.parent, share=SHARE_READ_WRITE):
                parent = report_path.parent.resolve(strict=True)
                for root in (*args.root, *args.keep_root):
                    resolved_root = fixed_root(root).resolve(strict=True)
                    if parent == resolved_root or resolved_root in parent.parents:
                        raise ValueError("报告文件须保存在核对目录之外")
        report = review(args)
        if report_path is not None:
            with pinned_directories(report_path.parent, share=SHARE_READ_WRITE):
                write_new(report_path, json_text(report))
    except (OSError, ValueError) as error:
        report = {
            "schema_version": SCHEMA_VERSION, "mode": "duplicate_review", "status": "rejected",
            "reason": status_for(error) if isinstance(error, OSError) else "invalid_request", "message": str(error),
        }
    print(json_text(report), end="")
    return int(report["status"] != "complete")
