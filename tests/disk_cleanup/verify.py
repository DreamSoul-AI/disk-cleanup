"""Run the cleanup entry point on four newly created fixture roots."""

import argparse
import _winapi
from contextlib import redirect_stdout, redirect_stderr
import ctypes
from ctypes import wintypes
from hashlib import sha1, sha224
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from disk_cleanup import disk_tool
from disk_cleanup import windows_cleanup as cleanup


MIB = 1024**2
GENERIC_READ = 0x80000000
WRITE_ATTRIBUTES = 0x100


def set_times(path: Path, timestamp: int) -> None:
    value = wintypes.FILETIME(timestamp & 0xffffffff, timestamp >> 32)
    with cleanup.open_file(path, WRITE_ATTRIBUTES, cleanup.SHARE_ALL) as handle:
        if not cleanup.kernel.SetFileTime(handle, ctypes.byref(value), None, ctypes.byref(value)):
            raise ctypes.WinError(ctypes.get_last_error())


def set_age(path: Path, days: int) -> None:
    timestamp = (int(time.time()) - days * 86400 + cleanup.FILETIME_EPOCH) * 10_000_000
    set_times(path, timestamp)


def fixture(path: Path, size: int, *, days: int = 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    set_age(path, days)
    return path


def http_pair(cache: Path, key: str, size: int) -> tuple[Path, Path]:
    digest = sha224(key.encode()).hexdigest()
    meta = cache.joinpath("http-v2", *digest[:5], digest)
    body = meta.with_name(meta.name + ".body")
    return fixture(meta, 128), fixture(body, size)


def squirrel_package(root: Path, size: int) -> Path:
    folder = root / "SquirrelTemp"
    package = fixture(folder / "Fixture-1.2.3-full.nupkg", size)
    digest = sha1(package.read_bytes()).hexdigest()
    manifest = folder / "RELEASES"
    manifest.write_text(f"{digest} {package.name} {size}\n", encoding="utf-8")
    set_age(manifest, 10)
    fixture(folder / "SquirrelSetup.log", 80)
    return package


def invoke(volumes: dict[str, Path], app_data: Path, cache: Path, *arguments: str) -> tuple[int, dict]:
    def pip_output(*arguments: str) -> str:
        assert arguments == ("--version",)
        return "pip 25.3 fixture"

    output = StringIO()
    with patch.object(cleanup, "fixed_volumes", return_value=volumes), \
            patch.object(cleanup, "local_appdata", return_value=app_data), \
            patch.object(disk_tool, "pip_output", side_effect=pip_output), \
            patch.object(disk_tool, "pip_cache_location", return_value=cache), \
            redirect_stdout(output):
        code = disk_tool.main([*arguments, "--json"])
    return code, json.loads(output.getvalue())


def verify(output_directory: Path) -> Path:
    if not __debug__:
        raise ValueError("验证需要启用 Python 断言")
    cleanup.kernel.SetFileTime.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    )
    cleanup.kernel.SetFileTime.restype = wintypes.BOOL
    target = disk_tool.checked_directory(output_directory)
    run = disk_tool.checked_directory(Path(tempfile.mkdtemp(prefix="verification-", dir=target)))
    volumes = {drive: run / drive for drive in "CDEF"}
    for root in volumes.values():
        root.mkdir()

    cache = volumes["C"] / "pip-cache"
    metadata, body = http_pair(cache, "normal", 4 * MIB)
    locked_meta, locked_body = http_pair(cache, "busy", 512 * 1024)
    wheel_info = fixture(cache / "wheels" / "origin.json", 10)
    outside = fixture(run / "out-of-scope" / "external-1.0-py3-none-any.whl", 4096)
    _winapi.CreateJunction(str(outside.parent), str(cache / "wheels" / "linked-directory"))

    app_data = volumes["D"] / "AppData" / "Local"
    temp = app_data / "Temp"
    old_temp = fixture(temp / "aged.tmp", 2 * MIB)
    fresh = fixture(temp / "fresh.tmp", 100, days=1)
    log = fixture(temp / "session.log", 200)
    project = fixture(volumes["D"] / "workspace" / "tmp" / "project.tmp", 100)
    linked = fixture(temp / "linked.tmp", 300)
    other_link = run / "protected-hardlink"
    os.link(linked, other_link)
    volume_link = volumes["D"] / "workspace" / "second-hardlink"
    os.link(linked, volume_link)

    package_e = squirrel_package(volumes["E"], 3 * MIB)
    package_f = squirrel_package(volumes["F"], MIB)
    unlisted = fixture(package_e.parent / "Archive-1.0-full.nupkg", 4096)
    wrong_hash = fixture(package_e.parent / "Corrupt-1.0-full.nupkg", 256)
    manifest = package_e.parent / "RELEASES"
    with manifest.open("a", encoding="utf-8") as stream:
        stream.write(f"{'0' * 40} {wrong_hash.name} 256\n")
    set_age(manifest, 10)
    still_used = fixture(volumes["F"] / "games" / "local-save.bin", 100)
    protected = (fresh, log, project, linked, other_link, volume_link, unlisted, wrong_hash,
                 wheel_info, outside, still_used)

    with redirect_stderr(StringIO()):
        for args in (["--tool", "disk_cleanup"], ["--tool", "disk_inventory", "--confirm"]):
            try:
                disk_tool.main(args)
            except SystemExit as error:
                assert error.code == 2
            else:
                raise AssertionError(f"入口接受了无效清理请求：{args}")

    code, inventory = invoke(volumes, app_data, cache, "--tool", "disk_inventory", "--limit", "2")
    assert code == 0 and set(inventory["volumes"]) == set("CDEF"), inventory
    rows = inventory["volumes"]
    assert rows["C"]["coverage"]["reparse_points"] == 1, rows["C"]
    assert rows["D"]["coverage"]["duplicate_hard_links"] == 1, rows["D"]
    assert rows["F"]["entries"][0]["name"] == "SquirrelTemp", rows["F"]
    assert rows["F"]["entries"][1]["name"] == "games", rows["F"]
    assert rows["F"]["observed_logical_bytes"] > rows["F"]["cleanup_preview"]["candidate_logical_bytes"]
    assert rows["F"]["cleanup_preview"]["rule_locations"][0]["candidate_logical_bytes"] == MIB
    assert all(len(row["entries"]) <= 2 for row in rows.values())
    assert all(path.exists() for path in (*protected, metadata, body, old_temp, package_e, package_f))
    code, selected = invoke(volumes, app_data, cache, "--tool", "disk_inventory", "--drive", "f:", "--drive", "Z")
    assert code == 1 and list(selected["volumes"]) == ["F", "Z"], selected
    assert selected["volumes"]["F"]["status"] == "complete"
    assert selected["volumes"]["Z"]["status"] == "unavailable"
    capped = disk_tool.inventory_volume(volumes["C"], seconds=0, limit=2)
    assert capped["status"] == "partial" and capped["coverage"]["time_budget_reached"], capped

    with cleanup.open_file(fresh, GENERIC_READ, 0):
        code, preview = invoke(volumes, app_data, cache, "--tool", "disk_cleanup", "--preview")
    assert code == 0, preview
    expected_bytes = {"C": 4 * MIB + 128, "D": 2 * MIB, "E": 3 * MIB, "F": MIB}
    for label, size in expected_bytes.items():
        additions = {"C": 512 * 1024 + 128, "E": 256}
        candidate_size = size + additions.get(label, 0)
        assert preview["volumes"][label]["candidate_logical_bytes"] == candidate_size, preview
    assert all(path.exists() for path in (metadata, body, locked_meta, locked_body, old_temp, package_e, package_f))

    before = shutil.disk_usage(run).free
    with cleanup.open_file(locked_body, GENERIC_READ, 0):
        code, first = invoke(volumes, app_data, cache, "--tool", "disk_cleanup", "--confirm")
        assert code == 1 and first["status"] == "partial", first
        assert first["volumes"]["C"]["counts"]["skipped_in_use"] == 2, first
        assert locked_meta.exists()
    after_first = shutil.disk_usage(run).free
    assert not any(path.exists() for path in (metadata, body, old_temp, package_e, package_f))
    assert all(path.exists() for path in (*protected, locked_meta, locked_body))
    assert first["volumes"]["C"]["counts"]["skipped_reparse"] == 1
    assert first["volumes"]["D"]["counts"]["skipped_multiple_links"] == 1
    assert first["volumes"]["E"]["counts"]["protected_checksum_mismatch"] == 1
    for label, size in expected_bytes.items():
        row = first["volumes"][label]
        assert row["removed_logical_bytes"] == size, row
        assert row["status"] == ("partial" if label == "C" else "complete")
        assert row["free_change_bytes"] is None

    code, retry = invoke(volumes, app_data, cache, "--tool", "disk_cleanup", "--confirm")
    assert code == 0 and not locked_meta.exists() and not locked_body.exists(), retry
    assert retry["volumes"]["C"]["removed_logical_bytes"] == 512 * 1024 + 128
    code, repeat = invoke(volumes, app_data, cache, "--tool", "disk_cleanup", "--confirm")
    assert code == 0 and all(row["removed_logical_bytes"] == 0 for row in repeat["volumes"].values())
    after_retry = shutil.disk_usage(run).free

    code, unavailable = invoke({**volumes, "F": run / "unavailable"}, app_data, cache,
                               "--tool", "disk_cleanup", "--confirm")
    assert code == 1 and unavailable["volumes"]["F"]["counts"]["volume_unavailable"] == 1

    changed = fixture(run / "checks" / "changed.tmp", 64)
    original = cleanup.CandidateFile(changed, cleanup.snapshot(changed))
    replacement = fixture(changed.with_name("replacement.tmp"), 64)
    set_times(replacement, original.identity.last_write)
    os.replace(replacement, changed)
    assert cleanup.snapshot(changed).last_write == original.identity.last_write
    changed_status, _ = cleanup.remove_group((original,))
    assert changed_status == {"skipped_changed": 1} and changed.is_file()

    from_folder = run / "replace-directory"
    preserved = fixture(from_folder / "item.tmp", 64)
    prior = cleanup.CandidateFile(preserved, cleanup.snapshot(preserved))
    redirected = from_folder.with_name("redirected")
    from_folder.rename(redirected)
    _winapi.CreateJunction(str(redirected), str(from_folder))
    reparse_status, _ = cleanup.remove_group((prior,))
    assert reparse_status == {"skipped_protected": 1} and (redirected / preserved.name).is_file()
    assert all(path.exists() for path in protected)

    receipt = {
        "scope": "synthetic drive roots only",
        "inventory": inventory,
        "preview": preview,
        "cleanup": first,
        "retry": retry,
        "repeat": repeat,
        "unavailable_volume_test": unavailable,
        "revalidation": {"changed_file": changed_status, "redirected_directory": reparse_status},
        "physical_volume_measurement": {
            "drive": run.drive,
            "free_before_bytes": before,
            "free_after_first_bytes": after_first,
            "free_after_retry_bytes": after_retry,
            "free_change_bytes": after_retry - before,
        },
    }
    result = run / "receipt.json"
    with result.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return result


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="在新建测试目录复验四盘清理")
    parser.add_argument("output_directory", type=Path, help="已存在的验证记录目录")
    print(verify(parser.parse_args().output_directory))
