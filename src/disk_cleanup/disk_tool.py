"""Windows disk inventory, cache preview, and default cleanup CLI."""

import argparse
from collections import Counter, defaultdict, deque
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from io import TextIOWrapper
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
from typing import TYPE_CHECKING

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "disk_cleanup"

if TYPE_CHECKING:
    from .duplicate_review import DuplicateInventory
    from .targeted_cleanup import FileDetails


GIB = 1024**3
PIP_ROOTS = ("http", "http-v2", "wheels")
UNVERIFIED_REASONS = {
    "skipped_access_denied": "拒绝访问",
    "skipped_in_use": "文件占用",
    "skipped_missing": "扫描时消失",
    "skipped_changed": "文件已变化",
    "skipped_reparse": "跳过重解析点",
    "skipped_protected": "受保护或身份未确认",
    "protected_unverified_updater": "更新器状态未核验",
    "unverified": "复核未完成",
    "failed": "检查失败",
    "volume_read_error": "卷信息读取失败",
    "volume_unavailable": "卷无法访问",
    "inventory_incomplete": "目录盘点部分完成",
    "preview_incomplete": "规则预览部分完成",
    "scan_budget_exhausted": "达到扫描时间上限",
    "discovery_unavailable": "规则路径未找到",
}


@dataclass
class Coverage:
    reparse_points: int = 0
    errors: dict[str, int] = field(default_factory=dict)
    duplicate_hard_links: int = 0

    def record_error(self, error: OSError) -> None:
        name = type(error).__name__
        self.errors[name] = self.errors.get(name, 0) + 1


@dataclass
class Usage:
    files: int = 0
    logical_bytes: int = 0
    single_link_logical_bytes: int = 0
    newest_mtime_ns: int = 0
    modified_within_14_days: int = 0

    def add(self, metadata: os.stat_result, recent_cutoff_ns: int) -> None:
        self.files += 1
        self.logical_bytes += metadata.st_size
        if metadata.st_nlink == 1:
            self.single_link_logical_bytes += metadata.st_size
        self.newest_mtime_ns = max(self.newest_mtime_ns, metadata.st_mtime_ns)
        if metadata.st_mtime_ns >= recent_cutoff_ns:
            self.modified_within_14_days += 1


def is_reparse_point(metadata: os.stat_result) -> bool:
    return bool(metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def checked_directory(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for directory in (*reversed(path.parents), path):
        metadata = directory.lstat()
        if is_reparse_point(metadata) or not stat.S_ISDIR(metadata.st_mode):
            raise ValueError(f"目录路径含重解析点或非目录项：{directory}")
    return path


def regular_files(root: Path, coverage: Coverage):
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            if is_reparse_point(directory.lstat()):
                coverage.reparse_points += 1
                continue
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    try:
                        metadata = path.lstat()
                    except OSError as error:
                        coverage.record_error(error)
                        continue
                    if is_reparse_point(metadata):
                        coverage.reparse_points += 1
                    elif stat.S_ISDIR(metadata.st_mode):
                        pending.append(path)
                    elif stat.S_ISREG(metadata.st_mode):
                        yield path, metadata
        except OSError as error:
            coverage.record_error(error)


def disk_entries(root: Path) -> dict:
    root = checked_directory(root)
    cutoff = time.time_ns() - 14 * 86400 * 10**9
    usage = defaultdict(Usage)
    coverage = Coverage()
    seen = set()
    for path, metadata in regular_files(root, coverage):
        identity = (metadata.st_dev, metadata.st_ino)
        if metadata.st_nlink > 1 and metadata.st_ino:
            if identity in seen:
                coverage.duplicate_hard_links += 1
                continue
            seen.add(identity)
        name = path.relative_to(root).parts[0]
        usage[name].add(metadata, cutoff)
    entries = [{"name": name, **asdict(tally)} for name, tally in usage.items()]
    return {"directory": str(root), "coverage": asdict(coverage), "entries": entries}


def inventory_volume(
    root: Path, seconds: float, limit: int, *,
    details: "FileDetails | DuplicateInventory | None" = None, depth: int = 1,
) -> dict:
    """Rank observed paths by depth without following reparse points."""
    from .windows_cleanup import SHARE_READ_WRITE, pinned_directories

    deadline = time.monotonic() + seconds
    cutoff = time.time_ns() - 14 * 86400 * 10**9
    pending = deque([root])
    usage = defaultdict(Usage)
    subdirectories = [defaultdict(Usage) for _ in range(depth - 1)]
    coverage = Coverage()
    seen = set()
    total = free = None
    directories = 0
    interrupted_directory = False
    try:
        if root == Path(root.anchor):
            total, _, free = shutil.disk_usage(root)
    except OSError as error:
        coverage.record_error(error)

    while pending and time.monotonic() < deadline:
        directory = pending.popleft()
        try:
            with pinned_directories(directory, share=SHARE_READ_WRITE), os.scandir(
                "\\\\?\\" + str(directory)
            ) as entries:
                for entry in entries:
                    if time.monotonic() >= deadline:
                        interrupted_directory = True
                        break
                    path = directory / entry.name
                    try:
                        metadata = os.lstat(entry.path)
                    except OSError as error:
                        coverage.record_error(error)
                        if details is not None:
                            details.gap(path, type(error).__name__)
                        continue
                    if is_reparse_point(metadata):
                        coverage.reparse_points += 1
                        if details is not None:
                            details.gap(path, "reparse_point")
                    elif stat.S_ISDIR(metadata.st_mode):
                        if details is not None and details.protected(path):
                            details.gap(path, "system_directory")
                            continue
                        pending.append(path)
                    elif stat.S_ISREG(metadata.st_mode):
                        if details is not None:
                            details.file(path, metadata)
                        if metadata.st_nlink > 1:
                            identity = (metadata.st_dev, metadata.st_ino)
                            if not metadata.st_ino:
                                coverage.errors["FileIdentityUnavailable"] = (
                                    coverage.errors.get("FileIdentityUnavailable", 0) + 1
                                )
                                if details is not None:
                                    details.gap(path, "file_identity_unavailable")
                                continue
                            if identity in seen:
                                coverage.duplicate_hard_links += 1
                                continue
                            seen.add(identity)
                        parts = path.relative_to(root).parts
                        usage[parts[0]].add(metadata, cutoff)
                        for level in range(2, min(depth, len(parts) - 1) + 1):
                            subdirectories[level - 2][parts[:level]].add(metadata, cutoff)
                directories += not interrupted_directory
        except ValueError:
            coverage.reparse_points += 1
            if details is not None:
                details.gap(directory, "reparse_point_or_changed")
        except OSError as error:
            coverage.record_error(error)
            if details is not None:
                details.gap(directory, type(error).__name__)
        if interrupted_directory:
            if details is not None:
                details.gap(directory, "time_budget")
            break

    unfinished = len(pending) + interrupted_directory
    if details is not None:
        for directory in pending:
            details.gap(directory, "time_budget")
    entries = [{"name": name, **asdict(tally)} for name, tally in usage.items()]
    report = {
        "status": "partial" if unfinished or coverage.errors or not directories else "complete",
        "directory": str(root),
        "capacity_bytes": total,
        "free_bytes": free,
        "observed_logical_bytes": sum(tally.logical_bytes for tally in usage.values()),
        "entries": ranked(entries, limit),
        "coverage": {
            **asdict(coverage),
            "directories_listed": directories,
            "unfinished_directories": unfinished,
            "time_budget_reached": bool(unfinished),
        },
    }
    if subdirectories:
        report["subdirectory_hotspots"] = [
            {
                "depth": level,
                "entries": ranked([
                    {"name": str(Path(*parts)), **asdict(tally)} for parts, tally in paths.items()
                ], limit),
            }
            for level, paths in enumerate(subdirectories, start=2)
        ]
    return report


def pip_output(*arguments: str) -> str:
    command = [sys.executable, "-I", "-B", "-X", "utf8", "-m", "pip", "--disable-pip-version-check"]
    result = subprocess.run(
        [*command, *arguments], capture_output=True, text=True, encoding="utf-8",
        timeout=60,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()


def pip_cache_location() -> Path:
    cache_directory = Path(pip_output("cache", "dir"))
    if not cache_directory.is_absolute():
        raise ValueError(f"pip 未返回绝对缓存路径：{cache_directory}")
    return cache_directory


def read_pip_cache_info() -> tuple[Path, str, str]:
    return pip_cache_location(), pip_output("--version"), pip_output("cache", "info")


def pip_matches(path: Path, group: str) -> bool:
    if group in ("http", "http-v2"):
        return True
    return group == "wheels" and "-" in path.name and path.suffix.lower() == ".whl"


def cache_preview(cache_root: Path) -> dict:
    root = checked_directory(cache_root)
    cutoff = time.time_ns() - 14 * 86400 * 10**9
    coverage = Coverage()
    groups = []
    for name in PIP_ROOTS:
        folder = root / name
        try:
            metadata = folder.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            coverage.record_error(error)
            continue
        if is_reparse_point(metadata):
            coverage.reparse_points += 1
            continue
        if not stat.S_ISDIR(metadata.st_mode):
            continue
        usage = Usage()
        for path, metadata in regular_files(folder, coverage):
            if pip_matches(path, name):
                usage.add(metadata, cutoff)
        if usage.files:
            groups.append({"path": str(folder), **asdict(usage)})
    return {
        "cache_root": str(root),
        "rule": "pip 25.3 的 HTTP 缓存文件及 wheel 包匹配范围",
        "coverage": asdict(coverage),
        "in_use": "未复核文件锁",
        "groups": groups,
    }


def ranked(entries: list[dict], limit: int) -> list[dict]:
    return sorted(entries, key=lambda row: (-row["logical_bytes"], row["name"].casefold()))[:limit]


def read_snapshot(path: Path, drives: list[str] | None, limit: int) -> dict:
    snapshot = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("volumes"), dict):
        raise ValueError("快照缺少 volumes 对象")
    volumes = snapshot["volumes"]
    selected = {}
    for drive in drives or sorted(volumes):
        if drive not in volumes:
            raise ValueError(f"快照中没有 {drive} 盘")
        volume = volumes[drive]
        if not isinstance(volume, dict) or not isinstance(volume.get("entries"), list):
            raise ValueError(f"{drive} 盘快照缺少 entries 列表")
        if type(volume.get("free_bytes")) is not int or volume["free_bytes"] < 0:
            raise ValueError(f"{drive} 盘快照的 free_bytes 无效")
        for row in volume["entries"]:
            if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                    or type(row.get("logical_bytes")) is not int or row["logical_bytes"] < 0):
                raise ValueError(f"{drive} 盘快照包含无效的占用条目")
        selected[drive] = {**volume, "entries": ranked(volume["entries"], limit)}
    return {**snapshot, "volumes": selected}


def print_entries(entries: list[dict]) -> None:
    for row in entries:
        print(f"  {format_size(row['logical_bytes']):>13}  {row['name']}")


def format_size(size: int) -> str:
    for unit, divisor in (("GiB", GIB), ("MiB", 1024**2), ("KiB", 1024)):
        if size >= divisor:
            return f"{size / divisor:.2f} {unit}"
    return f"{size} B"


def supported_pip_cache() -> Path:
    from .windows_cleanup import local_absolute

    if not pip_output("--version").startswith("pip 25.3 "):
        raise ValueError("当前 pip 版本尚未验证缓存格式")
    candidate = pip_cache_location()
    if not local_absolute(candidate) or candidate == Path(candidate.anchor) or ".." in candidate.parts:
        raise ValueError("pip 缓存路径超出支持范围")
    return candidate


def discover_rule_inputs(volumes: dict[str, Path]) -> tuple[Path | None, Path | None, dict]:
    from .windows_cleanup import local_absolute, local_appdata

    discovery_errors = {}
    local_data = pip_cache = None
    try:
        candidate = local_appdata()
        if not local_absolute(candidate) or candidate.drive[0].upper() not in volumes:
            raise ValueError("LocalAppData 位于未纳入范围的卷")
        local_data = candidate
    except (OSError, ValueError) as error:
        discovery_errors["local_temp"] = str(error)
    try:
        candidate = supported_pip_cache()
        if candidate.drive[0].upper() not in volumes:
            raise ValueError("pip 缓存位于未纳入范围的卷")
        pip_cache = candidate
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        discovery_errors["pip"] = str(error)
    return local_data, pip_cache, discovery_errors


def inventory_report(volumes: dict[str, Path], requested: list[str] | None, seconds: int, limit: int,
                     *, capture: dict | None = None) -> dict:
    from .windows_cleanup import clean_volumes

    selected = dict.fromkeys(requested or volumes)
    results = {}
    for label in selected:
        if label in volumes:
            results[label] = inventory_volume(volumes[label], seconds, limit)
        else:
            results[label] = {"status": "unavailable", "reason": "not_detected_as_fixed_volume"}
    present = {label: volumes[label] for label in selected if label in volumes}
    errors = {}
    if present:
        local_data, pip_cache, errors = discover_rule_inputs(volumes)
        preview_options = {"capture": capture} if capture is not None else {}
        previews = clean_volumes(present, local_data, pip_cache, execute=False, **preview_options)["volumes"]
        for label, preview in previews.items():
            results[label]["cleanup_preview"] = preview
    for row in results.values():
        row["cleanup_summary"] = inventory_cleanup_summary(row, errors)
    partial = bool(errors) or any(
        row["status"] != "complete" or row["cleanup_preview"]["status"] != "complete"
        for row in results.values()
    )
    return {
        "mode": "inventory",
        "status": "partial" if partial else "complete",
        "seconds_per_drive": seconds,
        "volumes": results,
        "discovery_errors": errors,
    }


def inventory_cleanup_summary(row: dict, discovery_errors: dict) -> dict:
    """Separate observed matches, unknown coverage, and execution results."""
    locations = []
    directory = row.get("directory")
    preview = row.get("cleanup_preview", {})
    coverage = row.get("coverage", {})

    def add_location(path, reasons, rule=None):
        if reasons:
            locations.append({"path": path, "rule": rule, "reason_counts": reasons})

    inventory_reasons = {}
    if row["status"] == "unavailable":
        inventory_reasons["volume_unavailable"] = 1
    elif row["status"] == "partial":
        inventory_reasons["inventory_incomplete"] = 1
    if coverage.get("reparse_points"):
        inventory_reasons["skipped_reparse"] = coverage["reparse_points"]
    add_location(directory, inventory_reasons)

    remaining = Counter(preview.get("counts", {}))
    for location in preview.get("rule_locations", ()):
        reasons = {key: count for key, count in location.get("counts", {}).items()
                   if key in UNVERIFIED_REASONS and count > 0}
        add_location(location["path"], reasons, location["rule"])
        remaining.subtract(reasons)
    rule_reasons = {key: count for key, count in remaining.items()
                    if key in UNVERIFIED_REASONS and count > 0}
    if preview.get("status") == "partial" and not (
        rule_reasons or any(location["rule"] for location in locations)
    ):
        rule_reasons["preview_incomplete"] = 1
    add_location(directory, rule_reasons)
    for rule in discovery_errors:
        add_location(None, {"discovery_unavailable": 1}, rule)

    observed = preview.get("candidate_logical_bytes")
    if preview.get("counts", {}).get("volume_unavailable") and not observed:
        observed = None
    return {
        "observed_candidate_logical_bytes": observed,
        "observed_candidate_files": preview.get("counts", {}).get("candidates", 0) if observed is not None else None,
        "unverified_locations": locations,
        "unverified_logical_bytes": None if locations else 0,
        "release": {"status": "not_run", "free_change_bytes": None},
    }


def print_inventory(report: dict) -> None:
    for label, row in report["volumes"].items():
        if row["status"] == "unavailable":
            print(f"{label}:  未发现固定盘")
        else:
            free = row["free_bytes"]
            space = f"可用 {format_size(free)}" if free is not None else "可用空间未测得"
            coverage = row["coverage"]
            print(f"{label}:  {space}，目录盘点{'部分完成' if row['status'] == 'partial' else '完成'}，"
                  f"共观察到 {format_size(row['observed_logical_bytes'])} 文件逻辑大小")
            print_entries(row["entries"])
            print(f"  未扫完的目录 {coverage['unfinished_directories']}，"
                  f"跳过重解析点 {coverage['reparse_points']}，读取错误 {sum(coverage['errors'].values())}")
        summary = row.get("cleanup_summary")
        if summary is None:
            summary = inventory_cleanup_summary(row, report["discovery_errors"])
        observed = summary["observed_candidate_logical_bytes"]
        if observed is None:
            print("  已观察候选体积未测得")
        else:
            print(f"  已观察候选 {summary['observed_candidate_files']} 项，逻辑体积 {format_size(observed)}")
        if summary["unverified_locations"]:
            print("  未核验体积未知")
            for location in summary["unverified_locations"]:
                name = location["path"] or location["rule"] or f"{label} 盘"
                reasons = "、".join(
                    f"{UNVERIFIED_REASONS[key]}（{count}）"
                    for key, count in location["reason_counts"].items()
                )
                print(f"    {name}  {reasons}")
        print("  实际释放空间未测得（本次未执行清理）")
    for rule, message in report["discovery_errors"].items():
        print(f"{rule} 未覆盖：{message}")


def drive_letter(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z]:?", value):
        raise argparse.ArgumentTypeError("盘符示例：C 或 C:")
    return value[0].upper()


def cleanup_command(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="一次检查所有固定盘上的已知缓存和临时位置")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--tool", choices=("disk_inventory", "disk_cleanup"))
    action.add_argument("--tool-info", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--confirm", action="store_true", help="按默认规则执行本次清理")
    mode.add_argument("--preview", action="store_true", help="只查看匹配项")
    parser.add_argument("--drive", action="append", type=drive_letter, help="盘点指定盘符，可重复")
    parser.add_argument("--seconds-per-drive", type=int, help="每盘目录盘点秒数，默认 10")
    parser.add_argument("--limit", type=int, help="每盘返回的最大条目数，默认 8")
    parser.add_argument("--json", action="store_true", help="输出逐盘 JSON")
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("需要 Windows")
    if args.tool != "disk_inventory" and any(
        value is not None for value in (args.drive, args.seconds_per_drive, args.limit)
    ):
        parser.error("盘点选项仅适用于 disk_inventory")
    if args.tool_info:
        print(json.dumps({
            "platform": "windows", "version": "0.2",
            "tools": [
                {"name": "disk_inventory", "read_only": True,
                 "options": ["--drive", "--seconds-per-drive", "--limit"]},
                {"name": "disk_cleanup", "required_for_execution": "--confirm",
                 "preview_option": "--preview", "scope": "fixed_volumes_known_rule_locations"},
                {"name": "scan-scope", "read_only": True, "scope": "one_drive_or_directory", "schema_version": 1},
                {"name": "review-duplicates", "read_only": True, "scope": "explicit_directories", "schema_version": 1},
                {"name": "cleanup-duplicates", "scope": "explicit_directories_with_keep_copy",
                 "required_for_execution": "--confirm", "result_option": "--result"},
                {"name": "preview-targets", "read_only": True, "inputs": ["report", "file", "directory", "plan"]},
                {"name": "apply-plan", "required_for_execution": "--confirm", "scope": "sealed_plan_only"},
            ],
        }, ensure_ascii=False, indent=2))
        return 0
    if args.tool == "disk_inventory":
        if args.confirm or args.preview:
            parser.error("disk_inventory 始终只读，无需清理选项")
        seconds = 10 if args.seconds_per_drive is None else args.seconds_per_drive
        limit = 8 if args.limit is None else args.limit
        if not 1 <= seconds <= 300 or limit < 1:
            parser.error("--seconds-per-drive 必须为 1 到 300，--limit 必须为正整数")
        from .windows_cleanup import fixed_volumes

        try:
            volumes = fixed_volumes()
            if not volumes and not args.drive:
                raise ValueError("没有发现固定盘")
            report = inventory_report(volumes, args.drive, seconds, limit)
        except (OSError, ValueError) as error:
            print(f"无法启动盘点：{error}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print_inventory(report)
        return 1 if report["status"] == "partial" else 0
    if not (args.confirm or args.preview):
        parser.error("执行使用 --confirm，查看候选使用 --preview")

    from .windows_cleanup import clean_volumes, cleanup_lock, fixed_volumes

    try:
        with cleanup_lock() if args.confirm else nullcontext():
            volumes = fixed_volumes()
            if not volumes:
                raise ValueError("没有发现可访问的固定盘")
            local_data, pip_cache, discovery_errors = discover_rule_inputs(volumes)
            report = clean_volumes(volumes, local_data, pip_cache, execute=args.confirm)
    except (OSError, ValueError) as error:
        print(f"无法启动清理：{error}", file=sys.stderr)
        return 1

    report["discovery_errors"] = discovery_errors
    partial = bool(discovery_errors) or any(row["status"] == "partial" for row in report["volumes"].values())
    report["status"] = "partial" if partial else "complete"
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("Windows 固定盘清理" if args.confirm else "Windows 固定盘清理预览")
        for label, row in report["volumes"].items():
            if args.preview:
                print(f"{label}:  {row['counts'].get('candidates', 0)} 个候选，"
                      f"{format_size(row['candidate_logical_bytes'])} 逻辑大小")
            else:
                delta = row["free_change_bytes"]
                change = "未测得" if delta is None else f"{'+' if delta >= 0 else '-'}{format_size(abs(delta))}"
                print(f"{label}:  处理 {row['counts'].get('removed', 0)} 个文件，"
                      f"已删逻辑量 {format_size(row['removed_logical_bytes'])}，可用空间净变化 {change}"
                      f"{'（部分完成）' if row['status'] == 'partial' else ''}")
            if row["counts"].get("skipped_access_denied", 0):
                print(f"  拒绝访问 {row['counts']['skipped_access_denied']} 项")
        for rule, message in discovery_errors.items():
            print(f"{rule} 未覆盖：{message}")
    return 1 if partial else 0


def configure_cli_output() -> None:
    # Windows uses a legacy code page for redirected output unless UTF-8 is selected.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        configure_cli_output()
        argv = sys.argv[1:]
    if argv and argv[0] in ("--tool", "--tool-info"):
        return cleanup_command(argv)
    parser = argparse.ArgumentParser(description="Windows 磁盘占用排序和应用缓存预览")
    actions = parser.add_subparsers(dest="command", required=True)
    rank = actions.add_parser("rank", help="排序已有扫描快照")
    rank.add_argument("snapshot", type=Path)
    rank.add_argument("--drive", action="append", type=str.upper)
    scan = actions.add_parser("scan", help="只读扫描一个指定目录")
    scan.add_argument("directory", type=Path)
    preview = actions.add_parser("pip-preview", help="核对当前 Python 的 pip 缓存")
    from .duplicate_review import add_command, run_command
    from . import duplicate_cleanup
    from .targeted_cleanup import add_commands, dispatch
    add_commands(actions, drive_letter)
    add_command(actions)
    duplicate_cleanup.add_command(actions)
    for command in (rank, scan):
        command.add_argument("--limit", type=int, default=15)
    for command in (rank, scan, preview):
        command.add_argument("--json", action="store_true", help="输出 UTF-8 JSON")
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("需要 Windows")
    if args.command == "review-duplicates":
        return run_command(args)
    if args.command == "cleanup-duplicates":
        return duplicate_cleanup.run_command(args)
    if args.command in ("scan-scope", "preview-targets", "apply-plan"):
        return dispatch(args)
    if getattr(args, "limit", 1) < 1:
        parser.error("--limit 必须为正整数")

    try:
        if args.command == "rank":
            result = read_snapshot(args.snapshot, args.drive, args.limit)
            if not args.json:
                print(f"快照 {result.get('scan_date', '日期未知')}，目录为文件逻辑大小")
                for drive, volume in result["volumes"].items():
                    print(f"{drive}:  快照可用 {volume['free_bytes'] / GIB:.2f} GiB")
                    print_entries(volume["entries"])
        elif args.command == "scan":
            result = disk_entries(args.directory)
            result["entries"] = ranked(result["entries"], args.limit)
            if not args.json:
                print(result["directory"])
                print_entries(result["entries"])
                print(f"扫描覆盖：{result['coverage']}")
        else:
            directory, version, official_info = read_pip_cache_info()
            result = cache_preview(directory)
            result.update(pip_version=version, pip_cache_info=official_info)
            result["verified_pip_version"] = version.startswith("pip 25.3 ")
            if not args.json:
                print(version)
                print(official_info)
                print(f"预览按文件逻辑大小估算。占用状态：{result['in_use']}。")
                if not result["verified_pip_version"]:
                    print("当前 pip 版本的规则尚未核对，请对照上面的官方统计。")
                for group in result["groups"]:
                    print(f"  {format_size(group['logical_bytes']):>13}  "
                          f"{group['files']} 个文件  {group['path']}")
                print(f"扫描覆盖：{result['coverage']}")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"无法完成：{error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
