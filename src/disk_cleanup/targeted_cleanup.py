"""Explicit scan, preview, and confirmed file cleanup for a local Windows scope."""

import base64
from collections import Counter
import ctypes
from ctypes import wintypes
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import html
import json
import os
from pathlib import Path
import re
import shutil
import time
from urllib.parse import quote


SCHEMA_VERSION = 1
PLAN_SECONDS = 600
MAX_ARTIFACT_SIZE = 32 * 1024**2
PROTECTED_DIRECTORIES = {
    "$recycle.bin", "system volume information", "windows", "program files", "program files (x86)",
}
IDENTITY_STRINGS = ("volume", "file_id", "created", "last_write")


def add_commands(actions, drive_letter) -> None:
    scan = actions.add_parser("scan-scope", help="只读扫描一个盘符或目录，并返回逐文件信息")
    scope = scan.add_mutually_exclusive_group(required=True)
    scope.add_argument("--drive", type=drive_letter)
    scope.add_argument("--root", type=Path)
    scan.add_argument("--seconds", type=int, default=10)
    scan.add_argument("--limit", type=int, default=20, help="目录热点返回上限")
    scan.add_argument("--file-limit", type=int, default=500)
    scan.add_argument("--report", type=Path, help="另存为新的扫描 JSON")
    scan.add_argument("--markdown", type=Path, help="与 --report 一起另存 Markdown")

    preview = actions.add_parser("preview-targets", help="从扫描 JSON 预览明确选中的文件")
    preview.add_argument("--report", required=True, type=Path)
    preview.add_argument("--file", action="append", default=[])
    preview.add_argument("--directory", action="append", default=[])
    preview.add_argument("--plan", required=True, type=Path, help="保存为新的预览清单")

    apply = actions.add_parser("apply-plan", help="经独立确认执行指定预览清单")
    apply.add_argument("--plan", required=True, type=Path)
    apply.add_argument("--confirm", required=True, help="经过审阅的 confirmation_id")

    for command in (scan, preview, apply):
        command.add_argument("--json", action="store_true", help="命令始终输出 JSON")


def validate_parts(path: Path) -> None:
    parts = path.parts[1:] if path.anchor else path.parts
    if any(part == ".." or part != part.rstrip(" .") or re.search(r'[<>:"|?*\x00-\x1f]', part)
           for part in parts):
        raise ValueError("路径包含不支持的组件")


def protected(path: Path) -> bool:
    return len(path.parts) > 1 and path.parts[1].casefold() in PROTECTED_DIRECTORIES


def fixed_root(path: Path) -> Path:
    from .windows_cleanup import is_fixed_volume, local_absolute

    validate_parts(path)
    if not local_absolute(path) or not is_fixed_volume(Path(path.anchor)):
        raise ValueError("需要本地固定盘上的绝对路径")
    if protected(path):
        raise ValueError("系统保护目录不在此入口的范围内")
    return path


def target_path(root: Path, value: str) -> Path:
    path = Path(value)
    validate_parts(path)
    if not path.anchor:
        path = root / path
    if not path.is_absolute() or not within(path, root) or protected(path):
        raise ValueError("文件超出扫描根或位于系统保护目录")
    return path


def within(path: Path, root: Path) -> bool:
    # Windows volumes can contain case-sensitive directories.
    return path.anchor.casefold() == root.anchor.casefold() and path.parts[1:len(root.parts)] == root.parts[1:]


def file_identity(info) -> dict:
    data = asdict(info)
    for name in IDENTITY_STRINGS:
        data[name] = str(data[name])
    return data


def root_identity(root: Path) -> list[str]:
    from .windows_cleanup import READ_ATTRIBUTES, SHARE_ALL, file_information, filetime_ticks, open_file

    # Call only while the directory chain is pinned.
    with open_file(root, READ_ATTRIBUTES, SHARE_ALL, directory=True) as handle:
        info = file_information(handle)
    return [str(info.volume), str((info.index_high << 32) | info.index_low), str(filetime_ticks(info.created))]


class FileDetails:
    def __init__(self, root: Path, limit: int):
        self.root = root
        self.limit = limit
        self.files = []
        self.omitted = 0
        self.gaps = []
        self.gap_counts = Counter()

    protected = staticmethod(protected)

    def gap(self, path: Path, reason: str) -> None:
        self.gap_counts[reason] += 1
        if len(self.gaps) < 100:
            self.gaps.append({"path": str(path.relative_to(self.root)), "reason": reason})

    def file(self, path: Path, _metadata: os.stat_result) -> None:
        from .windows_cleanup import snapshot, status_for

        if len(self.files) >= self.limit:
            self.omitted += 1
            return
        try:
            identity = snapshot(path)
        except OSError as error:
            self.gap(path, status_for(error))
        except ValueError:
            self.gap(path, "skipped_protected")
        else:
            if not identity.file_id:
                self.gap(path, "file_identity_unavailable")
                return
            self.files.append({
                "path": str(path.relative_to(self.root)), "logical_bytes": identity.size,
                "identity": file_identity(identity),
            })


def canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def write_new(path: Path, content: str) -> None:
    if len(content.encode("utf-8")) > MAX_ARTIFACT_SIZE:
        raise ValueError("输出超过文件大小上限，请缩小范围")
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(content)


def read_json(path: Path, mode: str) -> dict:
    with path.open("rb") as stream:
        content = stream.read(MAX_ARTIFACT_SIZE + 1)
    if len(content) > MAX_ARTIFACT_SIZE:
        raise ValueError("输入超过文件大小上限")
    data = json.loads(content)
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION or data.get("mode") != mode:
        raise ValueError("文件类型或版本不受支持")
    return data


def json_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def markdown(report: dict, json_path: Path, markdown_path: Path) -> str:
    def escape(value: str) -> str:
        return (html.escape(value).replace("|", "&#124;").replace("\n", "&#10;")
                .replace("[", "&#91;").replace("]", "&#93;").replace("*", "&#42;"))

    reference = quote(Path(os.path.relpath(json_path, markdown_path.parent)).as_posix())
    lines = [
        "# 磁盘扫描交接", "",
        f"- 扫描根 {escape(report['directory'])}", f"- 盘点状态 {report['status']}",
        f"- 盘点时间 {report['started_at']} 至 {report['completed_at']}",
        f"- 卷容量与空闲字节 {report['capacity_bytes']} / {report['free_bytes']}",
        f"- 已观察逻辑字节 {report['observed_logical_bytes']}",
        f"- 未出现在文件明细中的已观察路径 {report['file_details_omitted']}",
        "- 实际释放空间未测量", f"- [机器可读扫描报告]({reference})", "",
        "## 目录热点", "", "| 顶层条目 | 逻辑字节 |", "| --- | ---: |",
    ]
    lines.extend(f"| {escape(row['name'])} | {row['logical_bytes']} |" for row in report["entries"])
    lines.extend(("", "## 覆盖缺口", "", "| 路径 | 原因 |", "| --- | --- |"))
    lines.extend(f"| {escape(gap['path'])} | {gap['reason']} |" for gap in report["coverage"]["gaps"])
    lines.extend(("", "完整计数、逐文件身份和硬链接数见扫描 JSON。需要深入时以对应子目录为扫描根。",
                  "选出明确的文件后运行 preview-targets，并由用户单独确认执行。"))
    return "\n".join(lines) + "\n"


def scan(args) -> dict:
    from .disk_tool import inventory_volume
    from .windows_cleanup import SHARE_READ_WRITE, pinned_directories

    root = fixed_root(args.root or Path(args.drive + ":\\"))
    if not 1 <= args.seconds <= 300 or not 1 <= args.limit <= 5000 or not 1 <= args.file_limit <= 5000:
        raise ValueError("秒数须在 1 至 300 之间，条目上限须在 1 至 5000 之间")
    if args.markdown and not args.report:
        raise ValueError("--markdown 需要 --report")
    if args.markdown and (args.markdown.exists() or args.markdown.absolute() == args.report.absolute()):
        raise ValueError("Markdown 需要一个与 JSON 不同的新文件")
    if args.markdown and args.report.absolute().drive != args.markdown.absolute().drive:
        raise ValueError("Markdown 和 JSON 需要保存在同一盘")

    started = datetime.now(timezone.utc).isoformat()
    details = FileDetails(root, args.file_limit)
    with pinned_directories(root, share=SHARE_READ_WRITE):
        identity = root_identity(root)
        report = inventory_volume(root, args.seconds, args.limit, details=details)
    if root != Path(root.anchor):
        try:
            capacity, _, free = shutil.disk_usage(root.anchor)
            report.update(capacity_bytes=capacity, free_bytes=free)
        except OSError:
            details.gap(root, "volume_read_error")
    if details.gap_counts:
        report["status"] = "partial"
    report["coverage"].update(gaps=details.gaps, gap_counts=dict(details.gap_counts))
    report.update(
        schema_version=SCHEMA_VERSION, mode="scope_scan", root_identity=identity, started_at=started,
        completed_at=datetime.now(timezone.utc).isoformat(), files=details.files, file_details_omitted=details.omitted,
        markdown_path=str(args.markdown.absolute()) if args.markdown else None,
        release={"status": "not_run", "free_change_bytes": None},
    )
    if args.report:
        write_new(args.report, json_text(report))
    if args.markdown:
        write_new(args.markdown, markdown(report, args.report.absolute(), args.markdown.absolute()))
    return report


def check_target(root: Path, value: str, entry: dict | None) -> dict:
    from .windows_cleanup import DELETE, READ_ATTRIBUTES, identify, open_file, pinned_directories, status_for

    row = {"path": value, "status": "skipped_not_in_report", "logical_bytes": None}
    try:
        path = target_path(root, value)
    except ValueError:
        return {**row, "status": "skipped_outside_scope_or_protected"}
    if entry is None:
        return row
    row = {**entry, "status": "ready"}
    if entry["identity"]["links"] != 1:
        return {**row, "status": "skipped_multiple_links"}
    try:
        with pinned_directories(path.parent), open_file(path, READ_ATTRIBUTES | DELETE, 0) as handle:
            current = identify(handle, protect_system=True)
        if current.links != 1:
            row["status"] = "skipped_multiple_links"
        elif file_identity(current) != entry["identity"]:
            row["status"] = "skipped_changed"
    except ValueError:
        row["status"] = "skipped_protected"
    except OSError as error:
        row["status"] = status_for(error)
    return row


def preview(args) -> dict:
    from .windows_cleanup import SHARE_READ_WRITE, pinned_directories

    report = read_json(args.report, "scope_scan")
    root = fixed_root(Path(report["directory"]))
    observed = {}
    for row in report["files"]:
        path = target_path(root, row["path"])
        if path == root:
            raise ValueError("文件不能是扫描根")
        observed[path.parts[1:]] = (path, row)

    selected = {}
    skipped = []
    for value in args.file:
        try:
            path = target_path(root, value)
        except ValueError:
            skipped.append(check_target(root, value, None))
        else:
            selected.setdefault(path.parts[1:], value)
    for value in args.directory:
        try:
            directory = target_path(root, value)
        except ValueError:
            skipped.append({"path": value, "status": "skipped_outside_scope_or_protected", "logical_bytes": None})
            continue
        if report["status"] != "complete" or report["file_details_omitted"]:
            skipped.append({"path": value, "status": "skipped_incomplete_directory", "logical_bytes": None})
            continue
        children = [(key, row) for key, (path, row) in observed.items()
                    if len(path.parts) > len(directory.parts) and within(path, directory)]
        if not children:
            skipped.append({"path": value, "status": "skipped_no_observed_children", "logical_bytes": None})
        for key, row in children:
            selected.setdefault(key, row["path"])
    if not selected and not skipped:
        raise ValueError("至少提供一个 --file 或 --directory")

    with pinned_directories(root, share=SHARE_READ_WRITE):
        identity = root_identity(root)
        if identity != report["root_identity"]:
            raise ValueError("扫描根身份已变化，需重新扫描")
        rows = [check_target(root, value, observed[key][1] if key in observed else None)
                for key, value in selected.items()] + skipped
    approved = [row for row in rows if row["status"] == "ready"]
    plan_path = Path(os.path.abspath(args.plan))
    plan = {
        "schema_version": SCHEMA_VERSION, "mode": "target_preview",
        "status": "complete" if len(approved) == len(rows) else "partial",
        "directory": str(root), "root_identity": identity, "file_results": rows,
        "candidate_logical_bytes": sum(row["logical_bytes"] for row in approved),
        "expires_at_unix": int(time.time()) + PLAN_SECONDS, "plan_path": str(plan_path),
        "release": {"status": "not_run", "free_change_bytes": None},
    }
    plan["confirmation_id"] = sha256(canonical(plan)).hexdigest()
    if approved:
        plan["seal"] = base64.b64encode(windows_protect(canonical(plan))).decode("ascii")
    else:
        plan["seal"] = None
    with pinned_directories(plan_path.parent, share=SHARE_READ_WRITE):
        write_new(plan_path, json_text(plan))
    return plan


def windows_protect(data: bytes, *, unprotect: bool = False) -> bytes:
    """Seal the preview with the current Windows user's data protection key."""
    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt.CryptUnprotectData if unprotect else crypt.CryptProtectData
    operation.argtypes = (
        ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob),
    )
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source, output = Blob(len(data), ctypes.addressof(buffer)), Blob()
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(output.data)


def apply(args) -> dict:
    from .windows_cleanup import (
        CandidateFile, FileSnapshot, SHARE_READ_WRITE, cleanup_lock, pinned_directories, remove_group, volume_free,
    )

    plan_path = Path(os.path.abspath(args.plan))
    plan = read_json(plan_path, "target_preview")
    seal = plan.pop("seal", None)
    if not seal or not hmac.compare_digest(str(plan.get("confirmation_id", "")), args.confirm):
        raise ValueError("需要与已审阅预览匹配的确认 ID")
    if windows_protect(base64.b64decode(seal, validate=True), unprotect=True) != canonical(plan):
        raise ValueError("预览内容已变化")
    if plan["plan_path"] != str(plan_path) or time.time() >= plan["expires_at_unix"]:
        raise ValueError("预览已过期或已移动")

    root = fixed_root(Path(plan["directory"]))
    results = []
    stats = Counter()
    removed = 0
    with (cleanup_lock(), pinned_directories(root, share=SHARE_READ_WRITE),
          pinned_directories(plan_path.parent, share=SHARE_READ_WRITE)):
        if root_identity(root) != plan["root_identity"]:
            raise ValueError("扫描根身份已变化，需重新扫描")
        marker = plan_path.with_name(plan_path.name + ".used")
        try:
            write_new(marker, plan["confirmation_id"] + "\n")
        except FileExistsError as error:
            raise ValueError("该预览已执行或已标记为使用，请重新预览") from error
        before = volume_free(Path(root.anchor), stats)
        for row in plan["file_results"]:
            if row["status"] != "ready":
                results.append(row)
                continue
            path = target_path(root, row["path"])
            info = {name: int(value) for name, value in row["identity"].items()}
            target = CandidateFile(path, FileSnapshot(**info))
            outcomes = {}
            _, size = remove_group((target,), outcomes=outcomes, protect_system=True)
            removed += size
            results.append({**row, "status": outcomes[target]})
        after = volume_free(Path(root.anchor), stats)
    counts = Counter(row["status"] for row in results)
    measured = before is not None and after is not None
    return {
        "schema_version": SCHEMA_VERSION, "mode": "target_cleanup", "directory": str(root),
        "status": "complete" if counts["removed"] == len(results) and measured else "partial",
        "confirmation_id": plan["confirmation_id"], "counts": dict(counts), "file_results": results,
        "removed_logical_bytes": removed, "free_before_bytes": before, "free_after_bytes": after,
        "free_change_bytes": after - before if measured else None, "measurement_errors": dict(stats),
    }


def dispatch(args) -> int:
    from .windows_cleanup import status_for

    try:
        result = {"scan-scope": scan, "preview-targets": preview, "apply-plan": apply}[args.command](args)
    except (OSError, ValueError, TypeError, KeyError) as error:
        result = {
            "schema_version": SCHEMA_VERSION, "mode": args.command, "status": "rejected",
            "reason": status_for(error) if isinstance(error, OSError) else "invalid_request", "message": str(error),
        }
    print(json_text(result), end="")
    return int(result["status"] != "complete")
