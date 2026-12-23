"""Serve the disk dashboard on the local loopback interface."""

import argparse
from collections import Counter
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "disk_cleanup"

from .disk_tool import (
    PIP_ROOTS,
    UNVERIFIED_REASONS,
    configure_cli_output,
    discover_rule_inputs,
    inventory_report,
    supported_pip_cache,
)
from .category_demo import CategoryDemo, DemoRequestError


ASSETS = Path(__file__).with_name("web")
AUTOMATIC_RULES = frozenset(PIP_ROOTS)
REVIEW_RULES = frozenset({"temp", "squirrel"})
PLAN_SECONDS = 300
PIP_PREVIEW_SECONDS = 6
MAX_POST_BYTES = 1024
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
CATEGORY_PAGES = {
    "/cleanup-demo": ("cleanup-demo.html", "text/html; charset=utf-8"),
    "/cleanup-demo.css": ("cleanup-demo.css", "text/css; charset=utf-8"),
    "/cleanup-demo.js": ("cleanup-demo.js", "text/javascript; charset=utf-8"),
    "/category-demo": ("category-demo.html", "text/html; charset=utf-8"),
    "/category-demo.js": ("category-demo.js", "text/javascript; charset=utf-8"),
    "/category-drive-hero.png": ("category-drive-hero.png", "image/png"),
}
CATEGORY_PAGES.update({
    f"/design-{name}.svg": (f"design-{name}.svg", "image/svg+xml")
    for name in ("folder", "storage", "chevron", "chevron-mask", "check", "check-mask")
})
CATEGORY_ROUTES = tuple(f"/api/category-demo/{action}" for action in ("scan", "prepare", "cancel", "execute", "execute-stream"))


@dataclass
class PendingCleanup:
    token: str
    expires_at: float
    groups: dict
    targets: dict
    demo_items: dict


def live_volumes() -> dict:
    from .windows_cleanup import fixed_volumes

    volumes = {}
    for label, root in fixed_volumes().items():
        try:
            usage = shutil.disk_usage(root)
        except OSError:
            volumes[label] = {"status": "unavailable", "capacity_bytes": None, "free_bytes": None}
        else:
            volumes[label] = {"status": "complete", "capacity_bytes": usage.total, "free_bytes": usage.free}
    return {"mode": "live", "volumes": volumes}


def live_inventory(drives: list[str], capture: dict) -> dict:
    from .windows_cleanup import fixed_volumes

    return inventory_report(fixed_volumes(), drives, seconds=6, limit=12, capture=capture)


def candidate_entry(rule, item) -> dict:
    source = str(rule.directory)
    facts = ["创建和修改时间均符合扫描保留期，文件只有一个硬链接。"]
    if rule.name == "squirrel":
        kind = "manifest"
        source = str(rule.directory / "RELEASES")
        facts = [
            f"清单记录的包名和大小与此文件相符（{item.identity.size:,} 字节）。",
            f"清单中的 SHA-1：{item.expected_sha1}",
        ]
        limit = "此次盘点只读取了清单。包的内容哈希及更新器是否仍依赖它需要单独复核。"
    elif rule.name == "temp":
        kind = "metadata"
        facts.insert(0, "文件位于当前用户的 Temp 顶层，扩展名为 .tmp。")
        limit = "未读取正文，也无法凭路径和时间判断应用是否还能重建该文件。"
    else:
        kind = "cache_layout"
        facts.insert(0, "文件位于本机 pip 报告的缓存目录，符合当前支持的缓存布局。")
        if rule.name == "http-v2":
            facts.append("匹配到同一个缓存键的元数据与内容文件，按组复核。")
        limit = "未读取缓存内容。后续安装可能需要从仍可访问的来源重新下载或构建。"
    evidence = {"kind": kind, "source": source, "facts": facts, "limit": limit}
    if item.manifest is not None:
        evidence.update(line=item.manifest.line_number, excerpt=item.manifest.excerpt)
    return {
        "path": str(item.path),
        "rule": rule.name,
        "logical_bytes": item.identity.size,
        "evidence": evidence,
    }


def live_pip_preview() -> dict:
    from .windows_cleanup import (
        FILETIME_EPOCH, MIN_AGE_DAYS, Rule, find_candidates, is_fixed_volume, pinned_directories, status_for,
    )

    report = {"mode": "pip_preview", "status": "unavailable", "cache_root": None,
              "files": [], "candidate_logical_bytes": None, "unverified_locations": [], "cleanup_plan": None}
    try:
        root = supported_pip_cache()
        report["cache_root"] = str(root)
        if not is_fixed_volume(Path(root.anchor)):
            raise ValueError("pip 缓存不在本机固定盘上")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        report["message"] = f"无法确认受支持的 pip 缓存目录。{error}"
        return report

    files = report["files"]
    issues = report["unverified_locations"]
    cutoff = (int(time.time()) - MIN_AGE_DAYS * 86400 + FILETIME_EPOCH) * 10_000_000
    deadline = time.monotonic() + PIP_PREVIEW_SECONDS
    try:
        with pinned_directories(root):
            for name in PIP_ROOTS:
                rule = Rule(name, root / name)
                stats = Counter()
                for group in find_candidates(rule, cutoff, stats, deadline=deadline):
                    files.extend(candidate_entry(rule, item) for item in group)
                reasons = {key: value for key, value in stats.items() if key in UNVERIFIED_REASONS}
                if reasons:
                    issues.append({"path": str(rule.directory), "rule": rule.name, "reason_counts": reasons})
    except (OSError, ValueError) as error:
        reason = "skipped_reparse" if isinstance(error, ValueError) else status_for(error)
        issues.append({"path": str(root), "rule": "pip", "reason_counts": {reason: 1}})
        return report

    files.sort(key=lambda item: item["path"].casefold())
    report["candidate_logical_bytes"] = sum(item["logical_bytes"] for item in files)
    report["status"] = "partial" if issues else "complete"
    return report


def cleanup_preview(report: dict, groups: dict, *, examples: dict | None,
                    review_examples: dict | None = None) -> PendingCleanup | None:
    approved = {}
    demo_approved = {}
    totals = {}
    for label, row in report["volumes"].items():
        if examples is not None:
            candidates = [*examples.get(label, ()), *(review_examples or {}).get(label, ())]
            eligible = [item for item in candidates if item["rule"] in AUTOMATIC_RULES]
            if eligible:
                demo_approved[label] = eligible
            files = [
                {key: item[key] for key in ("path", "rule", "logical_bytes", "evidence")}
                for item in eligible
            ]
            review = [
                {key: item[key] for key in ("path", "rule", "logical_bytes", "evidence")}
                for item in candidates
                if item["rule"] in REVIEW_RULES
            ]
        else:
            captured = groups.get(label, {})
            selected = {rule: files for rule, files in captured.items() if rule.name in AUTOMATIC_RULES}
            files = [
                candidate_entry(rule, item)
                for rule, groups_for_rule in selected.items()
                for group in groups_for_rule
                for item in group
            ]
            review = [
                candidate_entry(rule, item)
                for rule, rule_groups in captured.items()
                if rule.name in REVIEW_RULES
                for group in rule_groups
                for item in group
            ]
            if files:
                approved[label] = selected
        files.sort(key=lambda item: item["path"].casefold())
        total = {"files": len(files), "logical_bytes": sum(item["logical_bytes"] for item in files)}
        row["automatic_candidates"] = total
        row["automatic_files"] = files
        row["review_files"] = sorted(review, key=lambda item: item["path"].casefold())
        if files:
            totals[label] = total
    if not totals:
        report["cleanup_plan"] = None
        return None
    plan = PendingCleanup(
        secrets.token_urlsafe(24), time.monotonic() + PLAN_SECONDS, approved, totals,
        demo_approved,
    )
    report["cleanup_plan"] = {"token": plan.token, "targets": totals, "valid_for_seconds": PLAN_SECONDS}
    return plan


def execute_cleanup(plan: PendingCleanup, *, demo: bool) -> dict:
    if demo:
        volumes = {}
        for label, files in plan.demo_items.items():
            removed = [file for file in files if file["status"] == "removed"]
            released = sum(file["logical_bytes"] for file in removed)
            volumes[label] = {
                "status": "complete" if len(removed) == len(files) else "partial",
                "counts": {"removed": len(removed)},
                "removed_logical_bytes": released,
                "free_change_bytes": released,
                "file_results": files,
            }
        report = {"mode": "demo_cleanup", "volumes": volumes}
    else:
        from .windows_cleanup import clean_volumes, cleanup_lock, fixed_volumes

        with cleanup_lock():
            volumes = fixed_volumes()
            local_data, pip_cache, _ = discover_rule_inputs(volumes)
            report = clean_volumes(
                volumes, local_data, pip_cache, execute=True, approved=plan.groups,
            )
    for label, row in report["volumes"].items():
        target = plan.targets[label]
        row["planned_files"] = target["files"]
        row["planned_logical_bytes"] = target["logical_bytes"]
        row["skipped_files"] = max(0, target["files"] - row["counts"].get("removed", 0))
    report["status"] = "partial" if any(
        row["status"] == "partial" or row["skipped_files"] for row in report["volumes"].values()
    ) else "complete"
    return report


def project_sample(sample: dict, drives: list[str]) -> dict:
    volumes = {label: sample["volumes"][label].copy() for label in drives}
    partial = any(
        row["status"] != "complete" or row["cleanup_preview"]["status"] != "complete"
        for row in volumes.values()
    )
    return {**sample, "volumes": volumes, "status": "partial" if partial else "complete"}


def create_server(port: int, demo: bool) -> ThreadingHTTPServer:
    pages = {**PAGES, **CATEGORY_PAGES} if demo else PAGES
    documents = {route: ((ASSETS / name).read_bytes(), mime) for route, (name, mime) in pages.items()}
    sample = json.loads((ASSETS / "sample.json").read_text(encoding="utf-8")) if demo else None
    examples = sample.pop("cleanup_examples") if sample is not None else None
    review_examples = sample.pop("review_examples") if sample is not None else None
    category_demo = CategoryDemo(sample["volumes"], examples, review_examples, PLAN_SECONDS) if demo else None
    scan_lock = threading.Lock()
    pending: PendingCleanup | None = None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            pass

        def respond(self, status: int, content: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", (
                "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
            ))
            self.end_headers()
            self.wfile.write(content)

        def json_response(self, status: int, value: dict) -> None:
            content = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.respond(status, content, "application/json; charset=utf-8")

        def local_request(self) -> bool:
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def reject_post(self, status: int, message: str) -> None:
            # Closing a Windows TCP connection with unread request bytes can
            # reset the connection before the client receives the response.
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if 0 < length <= MAX_POST_BYTES:
                    self.connection.settimeout(1)
                    self.rfile.read(length)
            except (OSError, ValueError):
                pass
            self.json_response(status, {"error": message})

        def do_GET(self) -> None:
            if not self.local_request():
                self.json_response(403, {"error": "请从工作台的本地地址打开。"})
            elif self.path in documents:
                self.respond(200, *documents[self.path])
            elif self.path == "/api/volumes":
                try:
                    data = {"mode": "demo", "volumes": sample["volumes"], "sample": sample} if demo else live_volumes()
                    self.json_response(200, data)
                except OSError:
                    self.json_response(503, {"error": "暂时无法读取本地磁盘。"})
            else:
                self.json_response(404, {"error": "页面不存在。"})

        def do_POST(self) -> None:
            if not self.local_request() or self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}":
                self.reject_post(403, "仅接受本地工作台发起的操作。")
                return
            is_category_demo = category_demo is not None and self.path in CATEGORY_ROUTES
            if self.path not in ("/api/inventory", "/api/cleanup", "/api/pip-preview") and not is_category_demo:
                self.reject_post(404, "入口不存在。")
                return
            if self.headers.get_content_type() != "application/json":
                self.reject_post(415, "请求需要 JSON。")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_POST_BYTES:
                    raise ValueError
                request = json.loads(self.rfile.read(length))
                if not isinstance(request, dict):
                    raise ValueError
            except (TypeError, ValueError):
                self.json_response(400, {"error": "操作请求无效。"})
                return
            if not scan_lock.acquire(blocking=False):
                self.json_response(409, {"error": "已有一轮盘点或清理在进行。"})
                return
            try:
                if is_category_demo:
                    self.handle_category_demo(request)
                elif self.path == "/api/cleanup":
                    self.handle_cleanup(request)
                elif self.path == "/api/pip-preview":
                    self.handle_pip_preview(request)
                else:
                    self.handle_inventory(request)
            finally:
                scan_lock.release()

        def handle_category_demo(self, request: dict) -> None:
            action = self.path.rsplit("/", 1)[1]
            if action == "execute-stream":
                self.handle_category_stream(request)
                return
            try:
                if action == "scan":
                    result = category_demo.scan(request)
                elif action == "prepare":
                    result = category_demo.prepare(request)
                else:
                    result = category_demo.finish(request, execute=action == "execute")
                self.json_response(200, result)
            except DemoRequestError as error:
                self.json_response(error.status, {"error": str(error)})
            except OSError:
                self.json_response(503, {"error": "隔离样本无法访问，请重新盘点。"})

        def handle_category_stream(self, request: dict) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            connected = True

            def emit(event):
                nonlocal connected
                if not connected:
                    return
                try:
                    self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
                    self.wfile.flush()
                    # Pace disposable samples so each actual event remains visible.
                    if event["type"] in ("working", "file"):
                        time.sleep(0.15)
                except OSError:
                    connected = False

            try:
                result = category_demo.finish(request, execute=True, emit=emit)
                emit({"type": "result", "result": result})
            except DemoRequestError as error:
                emit({"type": "error", "status": error.status, "error": str(error)})
            except OSError:
                emit({"type": "error", "status": 503, "error": "样本处理未完成，请保留已返回的逐项结果。"})

        def handle_inventory(self, request: dict) -> None:
            nonlocal pending
            try:
                drives = request["drives"]
                if set(request) != {"drives"} or not isinstance(drives, list) or not 1 <= len(drives) <= 26 or any(
                    not isinstance(drive, str) or len(drive) != 1 or drive not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                    for drive in drives
                ) or len(set(drives)) != len(drives):
                    raise ValueError
                if demo and any(drive not in sample["volumes"] for drive in drives):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                self.json_response(400, {"error": "请选择有效的盘符。"})
                return
            pending = None
            try:
                captured = {}
                result = project_sample(sample, drives) if demo else live_inventory(drives, captured)
                pending = cleanup_preview(result, captured, examples=examples, review_examples=review_examples)
                self.json_response(200, result)
            except (OSError, ValueError):
                self.json_response(503, {"error": "盘点未完成。请刷新磁盘列表后重试。"})

        def handle_pip_preview(self, request: dict) -> None:
            nonlocal pending
            if request:
                self.json_response(400, {"error": "只读预览只使用本机 pip 报告的缓存目录。"})
                return
            if demo:
                self.json_response(400, {"error": "演示模式无法查看本机 pip 缓存。"})
                return
            pending = None
            self.json_response(200, live_pip_preview())

        def handle_cleanup(self, request: dict) -> None:
            nonlocal pending
            token = request.get("token")
            if set(request) != {"token"} or not isinstance(token, str) or not token.isascii():
                self.json_response(400, {"error": "清理请求需要本轮盘点凭证。"})
                return
            if pending is None or time.monotonic() >= pending.expires_at or not secrets.compare_digest(token, pending.token):
                self.json_response(409, {"error": "本轮候选已失效，请重新盘点后再清理。"})
                return
            plan, pending = pending, None
            try:
                self.json_response(200, execute_cleanup(plan, demo=demo))
            except (OSError, ValueError):
                self.json_response(503, {"error": "清理中断或未能启动。请重新盘点核对当前状态。"})

    class DashboardServer(ThreadingHTTPServer):
        def server_close(self) -> None:
            super().server_close()
            if category_demo is not None:
                category_demo.close()

    return DashboardServer(("127.0.0.1", port), Handler)


def main() -> None:
    configure_cli_output()
    parser = argparse.ArgumentParser(description="磁盘清理本地工作台")
    parser.add_argument("--port", type=int, default=14801)
    parser.add_argument("--demo", action="store_true", help="仅使用内置示例数据")
    parser.add_argument("--open", action="store_true", help="启动后打开浏览器")
    args = parser.parse_args()
    if os.name != "nt" and not args.demo:
        parser.error("本机盘点需要 Windows，其他环境可以用 --demo")
    if not 0 <= args.port <= 65535:
        parser.error("端口必须在 0 至 65535 之间")
    try:
        server = create_server(args.port, args.demo)
    except OSError as error:
        parser.exit(1, f"无法启动工作台：{error}\n")
    with server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
