"""Sealed batch duplicate cleanup and durable per-file receipts."""

import base64
from collections import Counter
from contextlib import ExitStack
import ctypes
from ctypes import wintypes
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import time

from . import duplicate_review as review
from . import targeted_cleanup as plans


def add_command(actions):
    command = actions.add_parser("cleanup-duplicates", help="扫描生成批量计划、确认执行或回读结果")
    command.add_argument("--root", action="append", type=Path, default=[])
    command.add_argument("--keep-root", action="append", type=Path, default=[])
    command.add_argument("--plan", type=Path, required=True)
    operation = command.add_mutually_exclusive_group()
    operation.add_argument("--confirm", help="独立授权后传入已审阅计划的确认 ID")
    operation.add_argument("--result", action="store_true", help="回读已保存的执行回执")
    command.add_argument("--seconds", type=int, default=30)
    command.add_argument("--min-bytes", type=int, default=1024**2)
    command.add_argument("--limit", type=int, default=25)
    command.add_argument("--json", action="store_true", help="始终输出 JSON")


def artifact(plan_path, suffix):
    return plan_path.with_name(plan_path.name + suffix)


def durable_line(stream, data):
    stream.write(json.dumps(data, ensure_ascii=False) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def hash_handle(handle, size, deadline):
    from . import windows_cleanup as win

    buffer = ctypes.create_string_buffer(1024**2)
    count = wintypes.DWORD()
    hashed = sha256()
    remaining = size
    while remaining:
        if time.monotonic() >= deadline:
            raise TimeoutError("内容复核达到时间上限")
        if not win.kernel.ReadFile(handle, buffer, min(remaining, len(buffer)), ctypes.byref(count), None):
            raise ctypes.WinError(ctypes.get_last_error())
        if not count.value:
            raise ValueError("读取时文件发生变化")
        hashed.update(memoryview(buffer)[:count.value])
        remaining -= count.value
    return hashed.hexdigest()


def path_for(root, value):
    path = plans.target_path(root, value)
    if path == root or any(review.protected_name(part) for part in (path, *path.parents)):
        raise ValueError("文件位于保护路径")
    return path


def check_pair(row, roots, deadline, journal=None):
    from . import windows_cleanup as win

    deleting = journal is not None
    old_root, keep_root = roots[row["root"]], roots[row["keep_root"]]
    old = path_for(Path(old_root["path"]), row["path"])
    keep = path_for(Path(keep_root["path"]), row["keep_path"])
    if old_root["preferred"] or not keep_root["preferred"]:
        raise ValueError("目标与保留目录角色错误")
    if any(p.casefold() in review.TEMPORARY_NAMES for p in keep.relative_to(Path(keep_root["path"])).parts):
        raise ValueError("保留文件位于缓存或临时目录")
    with ExitStack() as held:
        for root in (old_root, keep_root):
            p = Path(root["path"])
            held.enter_context(win.pinned_directories(p))
            if plans.root_identity(p) != root["identity"]:
                return {**row, "status": "skipped_root_changed"}
        held.enter_context(win.pinned_directories(old.parent))
        held.enter_context(win.pinned_directories(keep.parent))
        survivor = held.enter_context(win.open_file(keep, win.GENERIC_READ | win.READ_ATTRIBUTES, win.SHARE_READ))
        candidate = held.enter_context(win.open_file(old, win.GENERIC_READ | win.READ_ATTRIBUTES | win.DELETE, 0))
        a, b = win.identify(candidate, protect_system=True), win.identify(survivor, protect_system=True)
        if not a.file_id or not b.file_id or (a.volume, a.file_id) == (b.volume, b.file_id):
            return {**row, "status": "skipped_same_or_unknown_identity"}
        if a.links != 1 or b.links != 1:
            return {**row, "status": "skipped_multiple_links"}
        if any(win.file_information(h).attributes & review.PROTECTED_FLAGS for h in (candidate, survivor)):
            return {**row, "status": "skipped_protected"}
        if a.size != row["logical_bytes"] or b.size != a.size:
            return {**row, "status": "skipped_changed"}
        if not all(win.only_unnamed_data_stream(h, a.size) for h in (candidate, survivor)):
            return {**row, "status": "skipped_named_stream"}
        if deleting and (plans.file_identity(a) != row["identity"] or plans.file_identity(b) != row["keep_identity"]):
            return {**row, "status": "skipped_changed"}
        if any(hash_handle(h, a.size, deadline) != row["sha256"] for h in (candidate, survivor)):
            return {**row, "status": "skipped_content_changed"}
        verified = {**row, "identity": plans.file_identity(a), "keep_identity": plans.file_identity(b)}
        if not deleting:
            return {**verified, "status": "ready"}
        durable_line(journal, {"event": "verified_before_delete", **verified})
        disposition = ctypes.c_bool(True)
        if not win.kernel.SetFileInformationByHandle(candidate, win.FILE_DISPOSITION_INFO,
                                                     ctypes.byref(disposition), ctypes.sizeof(disposition)):
            raise ctypes.WinError(ctypes.get_last_error())
    try:
        os.lstat("\\\\?\\" + str(old))
    except FileNotFoundError:
        return {**verified, "status": "removed"}
    return {**verified, "status": "unverified_after_delete"}


def attempt(row, roots, deadline, journal=None):
    from . import windows_cleanup as win

    try:
        return check_pair(row, roots, deadline, journal)
    except TimeoutError:
        return {**row, "status": "skipped_time_budget"}
    except OSError as error:
        return {**row, "status": win.status_for(error)}
    except ValueError:
        return {**row, "status": "skipped_protected"}


def prepare(args):
    from . import windows_cleanup as win

    if not args.root or not args.keep_root:
        raise ValueError("预览需要 --root 和 --keep-root")
    started = time.monotonic()
    selected = review.checked_roots(args)
    plan_path = args.plan.absolute()
    plans.validate_parts(plan_path)
    with win.pinned_directories(plan_path.parent, share=win.SHARE_READ_WRITE):
        for root, _ in selected:
            if plan_path.parent == root or root in plan_path.parent.parents:
                raise ValueError("计划及回执须位于扫描目录之外")
        if any(os.path.lexists(artifact(plan_path, suffix)) for suffix in ("", ".used", ".receipt.json", ".events.jsonl")):
            raise ValueError("需要全新的计划路径")
    roots = []
    for root, preferred in selected:
        with win.pinned_directories(root, share=win.SHARE_READ_WRITE):
            roots.append({"path": str(root), "preferred": preferred, "identity": plans.root_identity(root)})
    observed = review.review(args)
    rows = []
    for group in observed["groups"]:
        if group["preferred_copy"] is None:
            continue
        keep = Path(group["preferred_copy"])
        keep_index = next(i for i, r in enumerate(roots) if plans.within(keep, Path(r["path"])))
        for value in group["matching_paths_outside_keep_roots"]:
            path = Path(value)
            index = next(i for i, r in enumerate(roots) if plans.within(path, Path(r["path"])))
            row = {"root": index, "path": str(path.relative_to(Path(roots[index]["path"]))),
                   "keep_root": keep_index, "keep_path": str(keep.relative_to(Path(roots[keep_index]["path"]))),
                   "sha256": group["sha256"], "logical_bytes": group["file_logical_bytes"]}
            rows.append(attempt(row, roots, started + args.seconds))
    ready = [r for r in rows if r["status"] == "ready"]
    plan = {
        "schema_version": 1, "mode": "duplicate_preview", "plan_path": str(plan_path),
        "status": "complete" if observed["status"] == "complete" and len(ready) == len(rows)
                  and not observed["duplicate_groups_omitted"] else "partial",
        "roots": roots, "scan": observed, "file_results": rows,
        "candidate_logical_bytes": sum(r["logical_bytes"] for r in ready),
        "expires_at_unix": int(time.time()) + plans.PLAN_SECONDS,
        "release": {"status": "not_run", "free_change_bytes": None},
    }
    plan["confirmation_id"] = sha256(plans.canonical(plan)).hexdigest()
    plan["seal"] = base64.b64encode(plans.windows_protect(plans.canonical(plan))).decode("ascii") if ready else None
    with win.pinned_directories(plan_path.parent, share=win.SHARE_READ_WRITE):
        plans.write_new(plan_path, plans.json_text(plan))
    return plan


def execute(args):
    from . import windows_cleanup as win

    if args.root or args.keep_root:
        raise ValueError("执行只接受已审阅的计划和确认 ID")
    plan_path = args.plan.absolute()
    plan = plans.read_json(plan_path, "duplicate_preview")
    seal = plan.pop("seal", None)
    if not seal or not hmac.compare_digest(plan["confirmation_id"], args.confirm):
        raise ValueError("需要已审阅计划的确认 ID")
    if plans.windows_protect(base64.b64decode(seal, validate=True), unprotect=True) != plans.canonical(plan):
        raise ValueError("计划已变化")
    if str(plan_path) != plan["plan_path"] or time.time() >= plan["expires_at_unix"]:
        raise ValueError("计划已移动或过期")
    results, volumes = [], {}
    journal_path = artifact(plan_path, ".events.jsonl")
    receipt_path = artifact(plan_path, ".receipt.json")
    with win.cleanup_lock(), win.pinned_directories(plan_path.parent, share=win.SHARE_READ_WRITE):
        if os.path.lexists(journal_path) or os.path.lexists(receipt_path):
            raise ValueError("已有执行记录，请回读结果")
        plans.write_new(artifact(plan_path, ".used"), plan["confirmation_id"] + "\n")
        stats = Counter()
        drives = sorted({Path(plan["roots"][r["root"]]["path"]).anchor
                         for r in plan["file_results"] if r["status"] == "ready"})
        for drive in drives:
            volumes[drive] = {"free_before_bytes": win.volume_free(Path(drive), stats)}
        with journal_path.open("x", encoding="utf-8", buffering=1) as journal:
            durable_line(journal, {"event": "started", "confirmation_id": plan["confirmation_id"], "volumes": volumes})
            for row in plan["file_results"]:
                result = attempt(row, plan["roots"], time.monotonic() + 30, journal) if row["status"] == "ready" else row
                results.append(result)
                durable_line(journal, {"event": "result", **result})
            for drive, volume in volumes.items():
                after = win.volume_free(Path(drive), stats)
                before = volume["free_before_bytes"]
                volume.update(free_after_bytes=after, free_change_bytes=after - before
                              if after is not None and before is not None else None,
                              removed_logical_bytes=sum(r["logical_bytes"] for r in results if r["status"] == "removed"
                                                        and Path(plan["roots"][r["root"]]["path"]).anchor == drive))
            counts = Counter(r["status"] for r in results)
            receipt = {
                "schema_version": 1, "mode": "duplicate_cleanup", "plan_path": str(plan_path),
                "confirmation_id": plan["confirmation_id"], "roots": plan["roots"],
                "status": "complete" if counts["removed"] == len(results) and not stats
                          and plan["status"] == "complete" else "partial",
                "scan_status": plan["scan"]["status"],
                "duplicate_groups_omitted": plan["scan"]["duplicate_groups_omitted"],
                "counts": dict(counts), "file_results": results, "volumes": volumes,
                "removed_logical_bytes": sum(v["removed_logical_bytes"] for v in volumes.values()),
                "free_change_bytes": sum(v["free_change_bytes"] for v in volumes.values())
                                     if all(v["free_change_bytes"] is not None for v in volumes.values()) else None,
                "measurement_errors": dict(stats), "receipt_path": str(receipt_path), "journal_path": str(journal_path),
            }
            durable_line(journal, {"event": "completed", "receipt": receipt})
        plans.write_new(receipt_path, plans.json_text(receipt))
    return receipt


def read_result(args):
    path = args.plan.absolute()
    receipt = artifact(path, ".receipt.json")
    if os.path.lexists(receipt):
        return plans.read_json(receipt, "duplicate_cleanup")
    rows = []
    journal_incomplete = False
    journal_missing = False
    journal = artifact(path, ".events.jsonl")
    try:
        stream = journal.open("rb")
    except FileNotFoundError:
        if not os.path.lexists(artifact(path, ".used")):
            raise
        journal_missing = journal_incomplete = True
    else:
        with stream:
            for raw_line in stream:
                # Writers flush newline-terminated UTF-8 events. A torn last
                # line cannot establish a completed operation.
                if not raw_line.endswith(b"\n"):
                    journal_incomplete = True
                    break
                try:
                    rows.append(json.loads(raw_line.decode("utf-8")))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    journal_incomplete = True
                    break
    completed = [r["receipt"] for r in rows if r["event"] == "completed"]
    if completed:
        return completed[-1]
    results = [r for r in rows if r["event"] == "result"]
    known = {(r["root"], r["path"]) for r in results}
    unknown = {(r["root"], r["path"]): r for r in rows
               if r["event"] == "verified_before_delete" and (r["root"], r["path"]) not in known}
    roots = None
    scope_status = "unavailable"
    scope_error = None
    try:
        plan = plans.read_json(path, "duplicate_preview")
        roots = plan["roots"]
        for row in plan["file_results"]:
            key = (row["root"], row["path"])
            if row["status"] == "ready" and key not in known:
                unknown.setdefault(key, row)
        scope_status = "plan_available"
    except (OSError, ValueError, TypeError, KeyError) as error:
        scope_error = str(error)
    return {
        "schema_version": 1, "mode": "duplicate_cleanup", "status": "partial",
        "reason": "journal_missing_after_consumption" if journal_missing else "interrupted_execution",
        "plan_path": str(path), "roots": roots, "scope_status": scope_status, "scope_error": scope_error,
        "file_results": results, "outcome_unknown": list(unknown.values()),
        "outcome_unknown_complete": scope_status == "plan_available",
        "journal_missing": journal_missing, "journal_incomplete": journal_incomplete,
        "free_change_bytes": None, "journal_path": str(journal),
    }

def run_command(args):
    from . import windows_cleanup as win

    try:
        if args.result:
            result = read_result(args)
        elif args.confirm is not None:
            result = execute(args)
        else:
            result = prepare(args)
    except (OSError, ValueError, TypeError, KeyError) as error:
        result = {"schema_version": 1, "mode": "cleanup-duplicates", "status": "rejected",
                  "reason": win.status_for(error) if isinstance(error, OSError) else "invalid_request",
                  "message": str(error)}
    print(plans.json_text(result), end="")
    return int(result["status"] != "complete")
