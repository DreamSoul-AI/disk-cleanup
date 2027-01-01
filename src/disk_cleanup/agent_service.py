"""Scoped Agent adapter. No execution tools and no arbitrary command passthrough."""
from argparse import Namespace
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

MAX_RECORD_BYTES = 16 * 1024**2
ID = re.compile(r"[0-9a-f]{32}\Z")
SCOPE_ID = re.compile(r"[A-Za-z0-9_-]{1,40}\Z")


def plain_directory(value):
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or path == Path(path.anchor):
        raise ValueError("需要非卷根的绝对目录路径")
    if os.name == "nt" and not re.fullmatch(r"[A-Za-z]:", path.drive):
        raise ValueError("仅支持本地盘符目录，不读取网络路径")
    for parent in (*reversed(path.parents), path):
        info = parent.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise ValueError("目录链含链接或重解析点")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("目录链含非目录项")
    return path


def contains(root, other):
    return any(os.path.samefile(root, part) for part in (other, *other.parents))


def now():
    return datetime.now(timezone.utc).isoformat()


def report_digest(value):
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def operation_failure(operation_id, status, message, **details):
    return {"operation": {"operation_id": operation_id, "status": status, "message": message,
                          "retry_execution": False, **details}, "execution_supported": False}


class AgentService:
    def __init__(self, state_dir, scopes=None):
        self.state_dir = plain_directory(state_dir)
        self.scopes = {}
        self.identities = {}
        for name, value in (scopes or {}).items():
            if not SCOPE_ID.fullmatch(name):
                raise ValueError("范围标识无效")
            root = plain_directory(value)
            if contains(root, self.state_dir) or contains(self.state_dir, root):
                raise ValueError("报告状态目录与盘点范围不得重叠")
            self.scopes[name] = root
        for path in [self.state_dir, *self.scopes.values()]:
            with self.guard(path):
                self.identities[str(path)] = self.directory_identity(path)

    @staticmethod
    def directory_identity(path):
        if os.name == "nt":
            from .targeted_cleanup import root_identity
            return root_identity(path)
        info = path.stat()
        return [str(info.st_dev), str(info.st_ino)]

    @contextmanager
    def guard(self, *paths):
        with ExitStack() as stack:
            for path in paths:
                plain_directory(path)
                if os.name == "nt":
                    from .windows_cleanup import pinned_directories, SHARE_READ_WRITE
                    stack.enter_context(pinned_directories(path, share=SHARE_READ_WRITE))
                expected = self.identities.get(str(path))
                if expected is not None and self.directory_identity(path) != expected:
                    raise ValueError("配置目录身份已变化，需要重新核定配置")
            yield

    def capabilities(self):
        return {
            "schema_version": 1, "adapter": "disk-cleanup-agent", "version": "0.1.0",
            "scan_supported": os.name == "nt", "platform": os.name,
            "scopes": [{"scope_id": name, "root": str(root), "root_identity": self.identities[str(root)]}
                       for name, root in self.scopes.items()],
            "limits": {"seconds": [1, 30], "file_limit": [1, 500]},
            "execution_supported": False, "migration_supported": False,
            "report_semantics": "Scope observations only; complete does not mean cleaned or movable.",
        }

    def _path(self, operation_id, suffix):
        if not isinstance(operation_id, str) or not ID.fullmatch(operation_id):
            raise ValueError("operation_id 无效")
        return self.state_dir / (operation_id + suffix)

    def _write(self, operation_id, value, *, initial=False):
        target = self._path(operation_id, ".operation.json")
        body = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
        if len(body.encode()) > MAX_RECORD_BYTES:
            raise ValueError("回执过大")
        if initial:
            with target.open("x", encoding="utf-8") as stream:
                stream.write(body); stream.flush(); os.fsync(stream.fileno())
        else:
            temporary = self._path(operation_id, "." + uuid4().hex + ".tmp")
            with temporary.open("x", encoding="utf-8") as stream:
                stream.write(body); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, target)

    def _read(self, path):
        meta = path.lstat()
        if not stat.S_ISREG(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & 1024 or meta.st_nlink > 1:
            raise ValueError("回执不是独立普通文件")
        with path.open("rb") as stream:
            body = stream.read(MAX_RECORD_BYTES + 1)
        if len(body) > MAX_RECORD_BYTES:
            raise ValueError("回执过大")
        value = json.loads(body)
        if not isinstance(value, dict):
            raise ValueError("回执格式无效")
        return value

    def _backend_scan(self, root, seconds, file_limit, report, markdown):
        from .targeted_cleanup import scan
        return scan(Namespace(root=root, drive=None, seconds=seconds, limit=20,
                              file_limit=file_limit, report=report, markdown=markdown, json=True))

    def scan_scope(self, scope_id, operation_id, seconds=10, file_limit=100):
        if scope_id not in self.scopes:
            raise ValueError("范围未在启动配置中授权")
        if type(seconds) is not int or not 1 <= seconds <= 30:
            raise ValueError("seconds 须为 1 到 30")
        if type(file_limit) is not int or not 1 <= file_limit <= 500:
            raise ValueError("file_limit 须为 1 到 500")
        if os.name != "nt":
            raise ValueError("真实范围盘点仅支持 Windows")
        root = self.scopes[scope_id]
        state_path = self._path(operation_id, ".operation.json")
        from .targeted_cleanup import fixed_root
        fixed_root(root)
        report = self._path(operation_id, ".scan.json")
        markdown = self._path(operation_id, ".scan.md")
        value = {"schema_version": 1, "mode": "agent_operation", "operation_id": operation_id,
                 "scope_id": scope_id, "scope_root": str(root), "seconds": seconds, "file_limit": file_limit,
                 "scope_root_identity": self.identities[str(root)],
                 "status": "running", "started_at": now(),
                 "execution_supported": False, "release": {"status": "not_run", "free_change_bytes": None}}
        with self.guard(root, self.state_dir):
            if contains(root, self.state_dir) or contains(self.state_dir, root):
                raise ValueError("状态目录与范围重叠")
            if os.path.lexists(state_path):
                existing = self._read(state_path)
                if any(existing.get(k) != value[k] for k in ("scope_id", "scope_root", "seconds", "file_limit")):
                    raise ValueError("operation_id 已绑定其他盘点参数")
                return self.read_report(operation_id)
            self._write(operation_id, value, initial=True)
            try:
                result = self._backend_scan(root, seconds, file_limit, report, markdown)
                if result.get("mode") != "scope_scan" or result.get("schema_version") != 1:
                    raise ValueError("底层报告类型不符")
                persisted = self._read(report)
                if (persisted.get("directory") != str(root)
                    or persisted.get("root_identity") != value["scope_root_identity"]
                    or report_digest(persisted) != report_digest(result)):
                    raise ValueError("落盘报告与本次扫描范围或返回结果不符")
                value.update(status="complete" if result.get("status") == "complete" else "partial",
                             scan_status=result.get("status"), completed_at=now(),
                             report_binding={"operation_id": operation_id, "sha256": report_digest(persisted)})
            except (OSError, ValueError) as error:
                value.update(status="failed", message=str(error), completed_at=now())
            try:
                self._write(operation_id, value)
            except (OSError, ValueError):
                return operation_failure(operation_id, "unknown", "Completion was not persisted; do not replay.",
                                         persistence="failed")
        return self.read_report(operation_id)

    def read_report(self, operation_id):
        with self.guard(self.state_dir):
            try:
                value = self._read(self._path(operation_id, ".operation.json"))
            except FileNotFoundError:
                raise
            except (OSError, ValueError):
                return operation_failure(operation_id, "unknown", "Durable record unreadable or incomplete; do not replay.")
            if (value.get("mode") != "agent_operation" or value.get("schema_version") != 1
                or value.get("operation_id") != operation_id):
                return operation_failure(operation_id, "unknown", "Record identity mismatch.")
            if value.get("status") == "running":
                value = {**value, "status": "unknown", "retry_execution": False,
                         "reason": "No durable completion; do not replay automatically."}
            result = {"operation": value, "execution_supported": False}
            try:
                report = self._read(self._path(operation_id, ".scan.json"))
            except FileNotFoundError:
                report = None
                result["report_status"] = "missing"
            except (OSError, ValueError):
                report = None
                result["report_status"] = "unverified"
            if report is not None:
                binding = value.get("report_binding")
                try:
                    verified = (isinstance(binding, dict) and binding.get("operation_id") == operation_id
                                and value.get("status") in {"complete", "partial"}
                                and report.get("mode") == "scope_scan" and report.get("schema_version") == 1
                                and isinstance(value.get("scope_root"), str)
                                and isinstance(value.get("scope_root_identity"), list)
                                and report.get("directory") == value["scope_root"]
                                and report.get("root_identity") == value["scope_root_identity"]
                                and report_digest(report) == binding.get("sha256"))
                except ValueError:
                    verified = False
                if not verified:
                    result["report_status"] = "unverified"
                else:
                    result["report"] = report
                    result["report_status"] = "available"
            result["artifacts"] = {"json": str(self._path(operation_id, ".scan.json")),
                                   "markdown": str(self._path(operation_id, ".scan.md")),
                                   "markdown_status": "unverified_display_copy"}
            return result
