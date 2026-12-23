"""Application cleanup preview backed only by disposable, synthetic files."""

from collections import Counter, defaultdict
from pathlib import Path
import secrets
import stat
import tempfile
import time


MIB = 1024**2
CATEGORIES = (
    ("pip", "pip 缓存", "缓存结构已匹配，下载来源可用时可以重建。", True, (
        ("http-v2", "HTTP 下载缓存"), ("wheels", "wheel 缓存"),
    )),
    ("browser", "浏览器缓存", "演示规则只匹配可重取的资源和可重建的着色器缓存。", True, (
        ("browser_http", "网页资源缓存"), ("browser_gpu", "着色器缓存"),
    )),
    ("browser_data", "浏览器账户数据", "登录信息需要保留。", False, (
        ("chrome_cookies", "Cookie 与登录状态"),
    )),
    ("chat_cache", "聊天应用缓存", "样本中的头像缩略图可以重新下载。", True, (
        ("wechat_avatars", "头像缩略图缓存"),
    )),
    ("chat_data", "聊天应用文件", "接收文件可能是唯一副本，聊天记录也需要保留。", False, (
        ("wechat_media", "接收的视频"), ("wechat_history", "聊天记录"),
    )),
    ("temp", "用户临时文件", "只核对了位置、扩展名和时间，文件用途还需确认。", False, (
        ("temp", "旧 .tmp 文件"),
    )),
    ("installer", "安装残留", "能对到安装清单，更新器是否仍依赖该文件待复核。", False, (
        ("squirrel", "Squirrel 安装包"),
    )),
    ("large", "大文件", "只定位占用。模型和归档需要根据用途决定是否迁移。", False, (
        ("large", "历史模型"),
    )),
)
APPLICATIONS = (
    ("chrome", "Chrome", "浏览器", ("browser_http", "chrome_cookies")),
    ("edge", "Microsoft Edge", "浏览器", ("browser_gpu",)),
    ("wechat", "微信", "聊天应用", ("wechat_avatars", "wechat_media", "wechat_history")),
    ("pip", "pip", "开发工具", ("http-v2", "wheels")),
    ("other", "其他待复核", "", ("temp", "squirrel", "large")),
)
DISPLAY_GROUPS = {
    "应用缓存": ("pip", "browser", "chat_cache"),
    "临时文件与安装残留": ("temp", "installer"),
    "大文件": ("large",),
    "个人与账号数据": ("browser_data", "chat_data"),
}
CATEGORY_DISPLAY_GROUP = {
    category_id: group for group, category_ids in DISPLAY_GROUPS.items() for category_id in category_ids
}
SELECTABLE_RULES = frozenset(rule for _, _, _, allowed, options in CATEGORIES if allowed for rule, _ in options)


class DemoRequestError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def sample_item(path: str, rule: str, size_mib: int, fact: str, *, event: str = "") -> dict:
    return {
        "path": path, "rule": rule, "logical_bytes": size_mib * MIB, "event": event,
        "evidence": {
            "kind": "cache_layout" if rule in SELECTABLE_RULES else "metadata",
            "source": path.rsplit("\\", 1)[0],
            "facts": [fact],
            "limit": "判断依据来自合成样本。",
        },
    }


def identity(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("样本不再是普通文件")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def summary(files: list[dict]) -> dict:
    return {"files": len(files), "logical_bytes": sum(file["logical_bytes"] for file in files)}


class CategoryDemo:
    def __init__(self, drives: dict, examples: dict, review_examples: dict, plan_seconds: float):
        self.drives = drives
        self.plan_seconds = plan_seconds
        self.examples = {drive: [*examples.get(drive, []), *review_examples.get(drive, [])] for drive in drives}
        self.examples["C"].extend([
            sample_item(r"C:\Demo\Chrome\Default\Cache\page-cache.bin", "browser_http", 64,
                        "样本匹配 Chrome 网页资源缓存目录，资源可重新下载。"),
            sample_item(r"C:\Demo\Chrome\Default\Network\Cookies", "chrome_cookies", 4,
                        "样本路径对应 Chrome 的 Cookie 数据库，包含登录状态。"),
            sample_item(r"C:\Demo\WeChat\AvatarCache\thumb-cache.bin", "wechat_avatars", 72,
                        "样本匹配头像缩略图缓存目录，缩略图可重新下载。"),
            sample_item(r"C:\Demo\WeChat\Received\video.mp4", "wechat_media", 640,
                        "这是接收视频样本，备份状态未知。"),
            sample_item(r"C:\Demo\WeChat\Message\chat.db", "wechat_history", 48,
                        "样本路径对应聊天数据库。"),
        ])
        self.examples["D"].append(sample_item(r"D:\Demo\Experiments\archived-model.bin", "large", 2048,
                                              "文件逻辑大小超过演示筛选阈值。"))
        self.examples["E"].extend([
            sample_item(r"E:\Demo\pip\Cache\wheels\ExampleKit-2.0-py3-none-any.whl", "wheels", 96,
                        "样本匹配 pip 的 wheel 缓存目录。"),
            sample_item(r"E:\Demo\pip\Cache\wheels\ExampleAddon-1.0-py3-none-any.whl", "wheels", 16,
                        "样本匹配 pip 的 wheel 缓存目录。", event="failed"),
            sample_item(r"E:\Demo\Chrome\Default\Cache\updated-entry.bin", "browser_http", 48,
                        "样本匹配 Chrome 网页资源缓存目录。", event="changed"),
        ])
        self.examples["F"].append(sample_item(r"F:\Demo\Edge\Default\GPUCache\shader-cache.bin", "browser_gpu", 32,
                                              "样本匹配 Edge 着色器缓存目录，浏览器可以重建。"))
        self.directory = None
        self.scan_id = ""
        self.selected_drives = []
        self.files = []
        self.fixtures = {}
        self.pending = None

    def close(self) -> None:
        if self.directory is not None:
            self.directory.cleanup()
            self.directory = None
        self.pending = None

    def scan(self, body: dict) -> dict:
        drives = body.get("drives", list(self.drives))
        if body.keys() - {"drives"} or not isinstance(drives, list) or not drives or any(
            not isinstance(drive, str) or drive not in self.drives for drive in drives
        ) or len(set(drives)) != len(drives):
            raise DemoRequestError("请选择有效的演示磁盘。")

        self.close()
        self.scan_id = ""
        self.directory = tempfile.TemporaryDirectory(prefix="disk-cleanup-category-")
        self.selected_drives = sorted(drives)
        self.files = []
        self.fixtures = {}
        grouped = defaultdict(list)
        for drive in self.selected_drives:
            for item in self.examples[drive]:
                file = {key: item[key] for key in ("path", "rule", "logical_bytes", "evidence")}
                file["drive"] = drive
                self.files.append(file)
                grouped[file["rule"]].append(file)
                if file["rule"] in SELECTABLE_RULES:
                    fixture = Path(self.directory.name) / f"sample-{len(self.files)}"
                    fixture.write_bytes(b"Disk Cleanup demo fixture\n")
                    event = item.get("event", item.get("status", ""))
                    self.fixtures[file["path"]] = (fixture, identity(fixture), event)

        categories = []
        options_by_id = {}
        for category_id, name, reason, allowed, options in CATEGORIES:
            protected = category_id in ("browser_data", "chat_data")
            candidates = [
                {"id": rule, "name": label, "reason": reason, "data_group": CATEGORY_DISPLAY_GROUP[category_id],
                 "selectable": allowed, "selected_by_default": allowed, "protected": protected,
                 "files": sorted(grouped[rule], key=lambda item: -item["logical_bytes"])}
                for rule, label in options if grouped[rule]
            ]
            if candidates:
                categories.append({"id": category_id, "name": name, "reason": reason, "selectable": allowed,
                                   "selected_by_default": allowed, "options": candidates})
                options_by_id.update((option["id"], option) for option in candidates)
        applications = []
        for app_id, name, group, rule_ids in APPLICATIONS:
            options = [options_by_id[rule] for rule in rule_ids if rule in options_by_id]
            if options:
                applications.append({"id": app_id, "name": name, "group": group, "options": options})
        self.scan_id = secrets.token_urlsafe(18)
        coverage = {drive: self.drives[drive]["cleanup_summary"]["unverified_locations"] for drive in self.selected_drives}
        return {"scan_id": self.scan_id, "drives": self.selected_drives, "categories": categories,
                "applications": applications, "data_groups": list(DISPLAY_GROUPS), "coverage": coverage}

    def prepare(self, body: dict) -> dict:
        options = body.get("options")
        if set(body) != {"scan_id", "options"} or not isinstance(options, list) or not options or any(
            not isinstance(rule, str) or rule not in SELECTABLE_RULES for rule in options
        ) or len(set(options)) != len(options):
            raise DemoRequestError("请选择可以模拟清理的选项。")
        if not self.scan_id or body["scan_id"] != self.scan_id:
            raise DemoRequestError("盘点结果已失效，请重新盘点。", 409)
        selected = [file for file in self.files if file["rule"] in options]
        if {file["rule"] for file in selected} != set(options):
            raise DemoRequestError("选择包含本轮范围以外的选项。")
        token = secrets.token_urlsafe(24)
        self.pending = (token, self.scan_id, time.monotonic() + self.plan_seconds, selected)
        return {"token": token, "selection": summary(selected), "volumes": {
            drive: summary([file for file in selected if file["drive"] == drive]) for drive in self.selected_drives
        }}

    def finish(self, body: dict, *, execute: bool, emit=None) -> dict:
        token = body.get("token")
        if set(body) != {"token"} or not isinstance(token, str) or not token.isascii():
            raise DemoRequestError("请使用本轮复核凭证。")
        if self.pending is None or not secrets.compare_digest(token, self.pending[0]):
            raise DemoRequestError("复核已取消或失效，请重新确认。", 409)
        _, scan_id, expires_at, selected = self.pending
        self.pending = None
        if scan_id != self.scan_id or time.monotonic() >= expires_at:
            raise DemoRequestError("复核已失效，请重新确认。", 409)
        if not execute:
            return {"status": "cancelled", "released_logical_bytes": 0}

        self.scan_id = ""
        if emit:
            emit({"type": "started", "total": len(selected)})
        outcomes = {}
        groups = defaultdict(list)
        for file in selected:
            path = file["path"]
            # A pip HTTP cache entry and its body are rechecked together.
            pair_key = path.removesuffix(".body") if file["rule"] == "http-v2" else path
            groups[pair_key].append(path)
        for paths in groups.values():
            if emit:
                for path in paths:
                    emit({"type": "working", "path": path})
            group_results = self.apply_fixture_group(paths)
            outcomes.update(group_results)
            if emit:
                for index, (path, status) in enumerate(group_results.items(), 1):
                    emit({"type": "file", "path": path, "status": status,
                          "completed": len(outcomes) - len(group_results) + index,
                          "total": len(selected)})

        rows = defaultdict(list)
        for file in self.files:
            default = "not_selected" if file["rule"] in SELECTABLE_RULES else "review_only"
            rows[file["drive"]].append({**file, "status": outcomes.get(file["path"], default)})
        volumes = {}
        for drive in self.selected_drives:
            files = rows[drive]
            counts = Counter(file["status"] for file in files)
            removed = [file for file in files if file["status"] == "removed"]
            attempted = [file for file in files if file["path"] in outcomes]
            volumes[drive] = {"files": files, "counts": dict(counts), "estimated": summary(attempted),
                              "released_logical_bytes": summary(removed)["logical_bytes"], "free_change_bytes": None}
        return {"mode": "category_demo", "estimated": summary(selected), "volumes": volumes,
                "released_logical_bytes": sum(row["released_logical_bytes"] for row in volumes.values())}

    def apply_fixture_group(self, paths: list[str]) -> dict:
        try:
            for path in paths:
                fixture, before, event = self.fixtures[path]
                if event == "changed" and identity(fixture) == before:
                    with fixture.open("ab") as stream:
                        stream.write(b"changed after preview\n")
                if identity(fixture) != before:
                    return dict.fromkeys(paths, "skipped_changed")
        except (FileNotFoundError, ValueError):
            return dict.fromkeys(paths, "skipped_changed")
        except OSError:
            return dict.fromkeys(paths, "failed")

        if any(self.fixtures[path][2] == "skipped_in_use" for path in paths):
            return dict.fromkeys(paths, "skipped_in_use")
        result = {}
        for path in paths:
            fixture, _, event = self.fixtures[path]
            try:
                if event == "failed":
                    raise PermissionError("示例文件删除失败")
                fixture.unlink()
            except OSError:
                result[path] = "failed"
            else:
                result[path] = "removed"
        return result
