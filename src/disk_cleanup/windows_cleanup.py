"""Windows default cleanup. Rules only cover verified cache and temp layouts."""

from collections import Counter
from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from hashlib import sha1
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import time
import uuid


READ_ATTRIBUTES = 0x80
GENERIC_READ = 0x80000000
DELETE = 0x10000
SHARE_READ = 1
SHARE_READ_WRITE = 3
SHARE_ALL = 7
OPEN_EXISTING = 3
OPEN_REPARSE_POINT = 0x00200000
BACKUP_SEMANTICS = 0x02000000
FILE_DISPOSITION_INFO = 4
FILETIME_EPOCH = 11644473600
MIN_AGE_DAYS = 7
DRIVE_FIXED = 3
REPARSE_OR_DIRECTORY = stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY
HTTP_KEY = re.compile(r"[0-9a-f]{56}")
PACKAGE = re.compile(r"[\w.-]+-\d[\w.+-]*-(?:full|delta)\.nupkg", re.IGNORECASE)
RELEASE = re.compile(r"[0-9a-fA-F]{40}\s+([^\\/:*\x22<>|?\s]+)\s+([0-9]{1,18})")


class FileInformation(ctypes.Structure):
    _fields_ = [
        ("attributes", wintypes.DWORD),
        ("created", wintypes.FILETIME),
        ("accessed", wintypes.FILETIME),
        ("written", wintypes.FILETIME),
        ("volume", wintypes.DWORD),
        ("size_high", wintypes.DWORD),
        ("size_low", wintypes.DWORD),
        ("links", wintypes.DWORD),
        ("index_high", wintypes.DWORD),
        ("index_low", wintypes.DWORD),
    ]


@dataclass(frozen=True)
class FileSnapshot:
    volume: int
    file_id: int
    size: int
    last_write: int
    created: int
    links: int


@dataclass(frozen=True)
class PackageManifestRecord:
    size: int
    sha1: str
    line_number: int
    excerpt: str


@dataclass(frozen=True)
class CandidateFile:
    path: Path
    identity: FileSnapshot
    expected_sha1: str | None = None
    manifest: PackageManifestRecord | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Rule:
    name: str
    directory: Path


CleanupGroups = dict[str, dict[Rule, set[tuple[CandidateFile, ...]]]]


kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.CreateFileW.argtypes = (
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
)
kernel.CreateFileW.restype = wintypes.HANDLE
kernel.GetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.POINTER(FileInformation))
kernel.GetFileInformationByHandle.restype = wintypes.BOOL
kernel.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
kernel.SetFileInformationByHandle.argtypes = (
    wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
)
kernel.SetFileInformationByHandle.restype = wintypes.BOOL
kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel.CloseHandle.restype = wintypes.BOOL
kernel.ReadFile.argtypes = (
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
)
kernel.ReadFile.restype = wintypes.BOOL
kernel.GetLogicalDrives.argtypes = ()
kernel.GetLogicalDrives.restype = wintypes.DWORD
kernel.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
kernel.GetDriveTypeW.restype = wintypes.UINT
kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
kernel.CreateMutexW.restype = wintypes.HANDLE
kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
kernel.ReleaseMutex.restype = wintypes.BOOL
shell = ctypes.WinDLL("shell32")
shell.SHGetKnownFolderPath.argtypes = (
    ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p),
)
shell.SHGetKnownFolderPath.restype = ctypes.c_long
ole = ctypes.WinDLL("ole32")
ole.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
ole.CoTaskMemFree.restype = None


def local_absolute(path: Path) -> bool:
    return path.is_absolute() and re.fullmatch(r"[A-Za-z]:", path.drive) is not None


@contextmanager
def open_file(path: Path, access: int, share: int, *, directory: bool = False):
    if not local_absolute(path) or ".." in path.parts or any(":" in part for part in path.parts[1:]):
        raise ValueError("需要本地卷上的绝对路径")
    flags = OPEN_REPARSE_POINT | (BACKUP_SEMANTICS if directory else 0)
    handle = kernel.CreateFileW("\\\\?\\" + str(path), access, share, None, OPEN_EXISTING, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield handle
    finally:
        kernel.CloseHandle(handle)


def file_information(handle: int) -> FileInformation:
    info = FileInformation()
    if not kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info


@contextmanager
def pinned_directories(path: Path, *, share: int = SHARE_READ):
    """Hold each parent without delete sharing until the action completes."""
    with ExitStack() as stack:
        for directory in (*reversed(path.parents), path):
            handle = stack.enter_context(open_file(directory, READ_ATTRIBUTES, share, directory=True))
            if file_information(handle).attributes & REPARSE_OR_DIRECTORY != stat.FILE_ATTRIBUTE_DIRECTORY:
                raise ValueError("目录为重解析点或已经变化")
        yield


def filetime_ticks(value: wintypes.FILETIME) -> int:
    return (value.dwHighDateTime << 32) | value.dwLowDateTime


def identify(handle: int, *, protect_system: bool = False) -> FileSnapshot:
    info = file_information(handle)
    if info.attributes & REPARSE_OR_DIRECTORY:
        raise ValueError("重解析点或目录")
    if protect_system and info.attributes & (stat.FILE_ATTRIBUTE_SYSTEM | stat.FILE_ATTRIBUTE_READONLY):
        raise ValueError("系统文件或只读文件")
    return FileSnapshot(
        info.volume, (info.index_high << 32) | info.index_low,
        (info.size_high << 32) | info.size_low,
        filetime_ticks(info.written), filetime_ticks(info.created), info.links,
    )


def snapshot(path: Path) -> FileSnapshot:
    with open_file(path, READ_ATTRIBUTES, SHARE_ALL) as handle:
        return identify(handle)


def only_unnamed_data_stream(handle: int, size: int) -> bool:
    buffer = ctypes.create_string_buffer(4096)
    file_stream_info = 7
    if not kernel.GetFileInformationByHandleEx(handle, file_stream_info, buffer, len(buffer)):
        raise ctypes.WinError(ctypes.get_last_error())
    next_offset, name_bytes, stream_size, _ = struct.unpack_from("<IIqq", buffer)
    return next_offset == 0 and stream_size == size and name_bytes == len("::$DATA".encode("utf-16-le")) and (
        buffer[24:24 + name_bytes] == "::$DATA".encode("utf-16-le")
    )


def old_enough(info: FileSnapshot, cutoff: int) -> bool:
    return max(info.last_write, info.created) <= cutoff


def status_for(error: OSError) -> str:
    code = getattr(error, "winerror", None)
    if isinstance(error, FileNotFoundError) or code in (2, 3):
        return "skipped_missing"
    if code in (32, 33):
        return "skipped_in_use"
    if isinstance(error, PermissionError) or code == 5:
        return "skipped_access_denied"
    return "failed"


def package_sha1(handle: int) -> str:
    digest = sha1()
    buffer = ctypes.create_string_buffer(1024**2)
    count = wintypes.DWORD()
    while True:
        if not kernel.ReadFile(handle, buffer, len(buffer), ctypes.byref(count), None):
            raise ctypes.WinError(ctypes.get_last_error())
        if count.value == 0:
            return digest.hexdigest()
        digest.update(buffer[:count.value])


def remove_group(files: tuple[CandidateFile, ...], *,
                 outcomes: dict[CandidateFile, str] | None = None,
                 protect_system: bool = False) -> tuple[dict, int]:
    """Recheck every member under pinned directories and exclusive file handles."""
    stats = Counter()
    marked = []

    def record(status: str, affected: tuple[CandidateFile, ...]) -> None:
        stats[status] += len(affected)
        if outcomes is not None:
            outcomes.update((item, status) for item in affected)

    try:
        with ExitStack() as stack:
            for parent in dict.fromkeys(item.path.parent for item in files):
                stack.enter_context(pinned_directories(parent))
            handles = []
            for item in files:
                access = READ_ATTRIBUTES | DELETE
                if item.expected_sha1 is not None:
                    access |= GENERIC_READ
                handles.append(stack.enter_context(open_file(item.path, access, 0)))
            current = [identify(handle, protect_system=protect_system) for handle in handles]
            if any(info.links != 1 for info in current):
                record("skipped_multiple_links", files)
                return dict(stats), 0
            if any(info != item.identity for item, info in zip(files, current)):
                record("skipped_changed", files)
                return dict(stats), 0
            if any(item.expected_sha1 is not None and package_sha1(handle) != item.expected_sha1
                   for item, handle in zip(files, handles)):
                record("protected_checksum_mismatch", files)
                return dict(stats), 0
            for item, handle in zip(files, handles):
                delete = ctypes.c_bool(True)
                if not kernel.SetFileInformationByHandle(
                    handle, FILE_DISPOSITION_INFO, ctypes.byref(delete), ctypes.sizeof(delete),
                ):
                    raise ctypes.WinError(ctypes.get_last_error())
                marked.append(item)
    except ValueError:
        record("skipped_protected", files[len(marked):])
    except OSError as error:
        record(status_for(error), files[len(marked):])

    removed_bytes = 0
    for item in marked:
        try:
            item.path.lstat()
        except FileNotFoundError:
            record("removed", (item,))
            removed_bytes += item.identity.size
        except OSError:
            record("unverified", (item,))
        else:
            record("pending_or_recreated", (item,))
    return dict(stats), removed_bytes


def is_fixed_volume(root: Path) -> bool:
    return kernel.GetDriveTypeW(str(root)) == DRIVE_FIXED


def fixed_volumes() -> dict[str, Path]:
    mask = kernel.GetLogicalDrives()
    if mask == 0:
        raise ctypes.WinError(ctypes.get_last_error())
    volumes = {}
    for index, drive in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
        root = Path(f"{drive}:\\")
        if mask & (1 << index) and is_fixed_volume(root):
            volumes[drive] = root
    return volumes


def local_appdata() -> Path:
    folder = (ctypes.c_ubyte * 16).from_buffer_copy(
        uuid.UUID("F1B32785-6FBA-4FCF-9D55-7B8E7F157091").bytes_le,
    )
    result = ctypes.c_void_p()
    status = shell.SHGetKnownFolderPath(ctypes.byref(folder), 0, None, ctypes.byref(result))
    try:
        if status or not result.value:
            raise OSError(f"无法读取当前 Windows 用户的 LocalAppData，HRESULT 0x{status & 0xffffffff:08x}")
        return Path(ctypes.wstring_at(result))
    finally:
        ole.CoTaskMemFree(result)


@contextmanager
def cleanup_lock():
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, True, r"Local\DreamSoul.WindowsDiskCleanup")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        kernel.CloseHandle(handle)
        raise ValueError("已有一轮清理在运行")
    try:
        yield
    finally:
        kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def rules_for(volume: Path, local_data: Path | None, pip_cache: Path | None) -> list[Rule]:
    rules = [Rule("squirrel", volume / "SquirrelTemp")]
    if local_data is not None and local_absolute(local_data) and local_data.is_relative_to(volume):
        rules.extend((Rule("temp", local_data / "Temp"), Rule("squirrel", local_data / "SquirrelTemp")))
    if pip_cache is not None and local_absolute(pip_cache) and pip_cache.is_relative_to(volume):
        if pip_cache != volume and pip_cache != Path(pip_cache.anchor):
            rules.extend(Rule(name, pip_cache / name) for name in ("http", "http-v2", "wheels"))
    return rules


def top_files(directory: Path, stats: Counter, *, recursive: bool = False, deadline: float | None = None):
    pending = [directory]
    while pending:
        if deadline is not None and time.monotonic() >= deadline:
            stats["scan_budget_exhausted"] += 1
            return
        parent = pending.pop()
        try:
            with pinned_directories(parent), os.scandir(parent) as entries:
                for entry in entries:
                    if deadline is not None and time.monotonic() >= deadline:
                        stats["scan_budget_exhausted"] += 1
                        return
                    try:
                        metadata = entry.stat(follow_symlinks=False)
                    except OSError as error:
                        stats[status_for(error)] += 1
                        continue
                    if metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        stats["skipped_reparse"] += 1
                    elif stat.S_ISDIR(metadata.st_mode) and recursive:
                        pending.append(Path(entry.path))
                    elif stat.S_ISREG(metadata.st_mode):
                        yield Path(entry.path), metadata
        except FileNotFoundError:
            if parent != directory:
                stats["skipped_missing"] += 1
        except ValueError:
            stats["skipped_reparse"] += 1
        except OSError as error:
            stats[status_for(error)] += 1


def squirrel_packages(directory: Path, cutoff: int) -> dict[str, PackageManifestRecord]:
    with pinned_directories(directory), \
            open_file(directory / "SquirrelSetup.log", READ_ATTRIBUTES, SHARE_READ) as log, \
            open_file(directory / "RELEASES", GENERIC_READ, SHARE_READ) as manifest:
        if not all(old_enough(identify(handle), cutoff) for handle in (log, manifest)):
            return {}
        buffer = ctypes.create_string_buffer(65_537)
        count = wintypes.DWORD()
        if not kernel.ReadFile(manifest, buffer, len(buffer), ctypes.byref(count), None):
            raise ctypes.WinError(ctypes.get_last_error())
        if count.value > 65_536:
            raise ValueError("Squirrel 清单超出读取范围")
        content = buffer[:count.value]
    packages = {}
    for number, line in enumerate(content.decode("utf-8-sig").splitlines(), start=1):
        entry = line.strip()
        match = RELEASE.fullmatch(entry)
        if match and PACKAGE.fullmatch(match[1]):
            excerpt = entry if len(entry) <= 360 else entry[:359] + "…"
            packages[match[1].casefold()] = PackageManifestRecord(
                int(match[2]), entry[:40].lower(), number, excerpt,
            )
    return packages


def candidate_paths(rule: Rule, cutoff: int, stats: Counter, *, deadline: float | None = None):
    name = rule.name
    declared = squirrel_packages(rule.directory, cutoff) if name == "squirrel" else {}
    if name == "squirrel" and not declared:
        stats["protected_unverified_updater"] += 1
        return

    for path, metadata in top_files(rule.directory, stats, recursive=name in ("http", "http-v2", "wheels"), deadline=deadline):
        if name in ("http", "http-v2"):
            key = path.name
            if name == "http-v2" and key.endswith(".body"):
                continue
            parts = path.relative_to(rule.directory).parts
            if HTTP_KEY.fullmatch(key) and parts[:-1] == tuple(key[:5]):
                paths = (path, path.with_name(key + ".body")) if name == "http-v2" else (path,)
                yield paths, None, metadata
        elif name == "wheels":
            if path.suffix.lower() == ".whl" and "-" in path.name:
                yield (path,), None, metadata
        elif name == "temp" and path.suffix.lower() == ".tmp":
            yield (path,), None, metadata
        elif name == "squirrel":
            package = declared.get(path.name.casefold())
            if package is not None and package.size == metadata.st_size:
                yield (path,), package, metadata


def find_candidates(rule: Rule, cutoff: int, stats: Counter, *, deadline: float | None = None):
    cutoff_ns = (cutoff - FILETIME_EPOCH * 10_000_000) * 100
    try:
        for paths, manifest, metadata in candidate_paths(rule, cutoff, stats, deadline=deadline):
            created = getattr(metadata, "st_birthtime_ns", metadata.st_ctime_ns)
            if max(metadata.st_mtime_ns, created) > cutoff_ns:
                stats["protected_recent"] += len(paths)
                continue
            try:
                digest = manifest.sha1 if manifest is not None else None
                files = tuple(CandidateFile(path, snapshot(path), digest, manifest) for path in paths)
            except OSError as error:
                stats[status_for(error)] += len(paths)
                continue
            except ValueError:
                stats["skipped_protected"] += len(paths)
                continue
            if not all(old_enough(file.identity, cutoff) for file in files):
                stats["protected_recent"] += len(files)
            elif any(file.identity.links != 1 for file in files):
                stats["skipped_multiple_links"] += len(files)
            else:
                yield files
    except FileNotFoundError:
        return
    except OSError as error:
        stats[status_for(error)] += 1
    except ValueError:
        stats["protected_unverified_updater"] += 1


def volume_free(root: Path, stats: Counter) -> int | None:
    if root != Path(root.anchor):
        return None
    try:
        return shutil.disk_usage(root).free
    except OSError:
        stats["volume_read_error"] += 1
        return None


def clean_volumes(
    volumes: dict[str, Path], local_data: Path | None, pip_cache: Path | None, *, execute: bool,
    capture: CleanupGroups | None = None, approved: CleanupGroups | None = None,
) -> dict:
    """Clean discovered rule locations. Only real volume roots receive a free-space delta."""
    cutoff = (int(time.time()) - MIN_AGE_DAYS * 86400 + FILETIME_EPOCH) * 10_000_000
    results = {}
    partial_statuses = ("failed", "unverified", "pending_or_recreated", "volume_read_error", "volume_unavailable",
                        "skipped_not_revalidated",
                        "skipped_access_denied",
                        "skipped_in_use", "skipped_changed", "skipped_missing")
    for label in volumes if approved is None else approved:
        root = volumes.get(label)
        stats = Counter()
        rule_locations = []
        bytes_removed = 0
        candidate_bytes = 0
        scoped = None if approved is None else approved[label]
        remaining = None if scoped is None else {rule: set(groups) for rule, groups in scoped.items()}
        outcomes = None if scoped is None else {}
        baseline = volume_free(root, stats) if root is not None else None
        if capture is not None:
            capture[label] = {}
        try:
            if root is None:
                raise ValueError("卷不可用")
            with pinned_directories(root):
                pass
        except (OSError, ValueError):
            stats["volume_unavailable"] += 1
        else:
            for rule in dict.fromkeys(rules_for(root, local_data, pip_cache)):
                targets = remaining.get(rule) if remaining is not None else None
                if remaining is not None and not targets:
                    continue
                rule_stats = Counter()
                discovered = list(find_candidates(rule, cutoff, rule_stats))
                size_of_candidates = 0
                for files in discovered:
                    if targets is not None:
                        if files not in targets:
                            continue
                        targets.remove(files)
                    if capture is not None:
                        capture[label].setdefault(rule, set()).add(files)
                    rule_stats["candidates"] += len(files)
                    size_of_candidates += sum(item.identity.size for item in files)
                    if execute:
                        counts, size = remove_group(files, outcomes=outcomes)
                        rule_stats.update(counts)
                        bytes_removed += size
                rule_stats.setdefault("candidates", 0)
                candidate_bytes += size_of_candidates
                stats.update(rule_stats)
                rule_locations.append({
                    "rule": rule.name,
                    "path": str(rule.directory),
                    "counts": dict(rule_stats),
                    "candidate_logical_bytes": size_of_candidates,
                })
        if remaining:
            unresolved = sum(len(files) for groups in remaining.values() for files in groups)
            if unresolved:
                stats["skipped_not_revalidated"] += unresolved
        final_free = volume_free(root, stats) if execute and root is not None else None
        results[label] = {
            "status": "partial" if any(stats[key] for key in partial_statuses) else "complete",
            "rule_locations": rule_locations,
            "counts": dict(stats),
            "candidate_logical_bytes": candidate_bytes,
            "removed_logical_bytes": bytes_removed,
            "free_before_bytes": baseline,
            "free_after_bytes": final_free,
            "free_change_bytes": final_free - baseline if baseline is not None and final_free is not None else None,
        }
        if scoped is not None:
            results[label]["file_results"] = sorted((
                {"path": str(item.path), "rule": rule.name, "logical_bytes": item.identity.size,
                 "status": outcomes.get(item, "skipped_not_revalidated")}
                for rule, groups in scoped.items()
                for files in groups
                for item in files
            ), key=lambda item: item["path"].casefold())
    return {
        "mode": "cleanup" if execute else "preview",
        "scope": "fixed_volumes_known_rule_locations",
        "minimum_age_days": MIN_AGE_DAYS,
        "volumes": results,
    }
