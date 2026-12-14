"""Serve the disk dashboard on the local loopback interface."""

import argparse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import threading
import time
import webbrowser

from disk_tool import discover_rule_inputs, inventory_report


ASSETS = Path(__file__).with_name("web")
AUTOMATIC_RULES = frozenset({"http", "http-v2", "wheels", "temp"})
PLAN_SECONDS = 300
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


@dataclass
class PendingCleanup:
    token: str
    expires_at: float
    groups: dict
    targets: dict
    demo_items: dict


def live_volumes() -> dict:
    from windows_cleanup import fixed_volumes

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
    from windows_cleanup import fixed_volumes

    return inventory_report(fixed_volumes(), drives, seconds=6, limit=12, capture=capture)


def cleanup_preview(report: dict, groups: dict, *, examples: dict | None) -> PendingCleanup | None:
    approved = {}
    totals = {}
    for label, row in report["volumes"].items():
        if examples is not None:
            files = [
                {key: item[key] for key in ("path", "rule", "logical_bytes")}
                for item in examples.get(label, ())
            ]
        else:
            selected = {rule: files for rule, files in groups.get(label, {}).items() if rule.name in AUTOMATIC_RULES}
            files = [
                {"path": str(item.path), "rule": rule.name, "logical_bytes": item.identity.size}
                for rule, groups_for_rule in selected.items()
                for group in groups_for_rule
                for item in group
            ]
            if files:
                approved[label] = selected
        files.sort(key=lambda item: item["path"].casefold())
        total = {"files": len(files), "logical_bytes": sum(item["logical_bytes"] for item in files)}
        row["automatic_candidates"] = total
        row["automatic_files"] = files
        if files:
            totals[label] = total
    if not totals:
        report["cleanup_plan"] = None
        return None
    plan = PendingCleanup(
        secrets.token_urlsafe(24), time.monotonic() + PLAN_SECONDS, approved, totals,
        {label: examples[label] for label in totals} if examples is not None else {},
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
        from windows_cleanup import clean_volumes, cleanup_lock, fixed_volumes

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
    documents = {route: ((ASSETS / name).read_bytes(), mime) for route, (name, mime) in PAGES.items()}
    sample = json.loads((ASSETS / "sample.json").read_text(encoding="utf-8")) if demo else None
    examples = sample.pop("cleanup_examples") if sample is not None else None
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
                self.json_response(403, {"error": "仅接受本地工作台发起的操作。"})
                return
            if self.path not in ("/api/inventory", "/api/cleanup"):
                self.json_response(404, {"error": "入口不存在。"})
                return
            if self.headers.get_content_type() != "application/json":
                self.json_response(415, {"error": "请求需要 JSON。"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024:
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
                if self.path == "/api/cleanup":
                    self.handle_cleanup(request)
                else:
                    self.handle_inventory(request)
            finally:
                scan_lock.release()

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
                pending = cleanup_preview(result, captured, examples=examples)
                self.json_response(200, result)
            except (OSError, ValueError):
                self.json_response(503, {"error": "盘点未完成。请刷新磁盘列表后重试。"})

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

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> None:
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
