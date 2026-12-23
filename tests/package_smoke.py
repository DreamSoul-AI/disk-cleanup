"""Verify the installed Disk Cleanup commands and dashboard assets."""

from importlib.metadata import distribution
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile

from disk_cleanup import dashboard


def main() -> None:
    installed = distribution("disk-cleanup")
    expected_files = {
        "disk_cleanup/web/index.html",
        "disk_cleanup/web/app.js",
        "disk_cleanup/web/styles.css",
        "disk_cleanup/web/sample.json",
        "disk_cleanup/web/category-demo.html",
        "disk_cleanup/web/category-demo.js",
        "disk_cleanup/web/category-drive-hero.png",
        "disk_cleanup/web/cleanup-demo.html",
        "disk_cleanup/web/cleanup-demo.js",
        "disk_cleanup/web/cleanup-demo.css",
        "disk_cleanup/web/design-folder.svg",
        "disk_cleanup/web/design-storage.svg",
        "disk_cleanup/web/design-chevron.svg",
    }
    assert expected_files.issubset(str(file) for file in installed.files or ())
    assert Path(dashboard.__file__).is_relative_to(Path(sys.prefix))
    commands = {
        "disk-cleanup": "Windows 磁盘占用排序和应用缓存预览",
        "disk-cleanup-dashboard": "磁盘清理本地工作台",
    }
    environment = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    with tempfile.TemporaryDirectory() as workdir:
        for name, description in commands.items():
            command = shutil.which(name, path=sysconfig.get_path("scripts"))
            assert command, f"{name} is missing from the installed scripts directory"
            result = subprocess.run(
                [command, "--help"], cwd=workdir, env=environment, capture_output=True, timeout=30
            )
            assert result.returncode == 0, f"{name} --help failed: {result.stderr!r}"
            assert description in result.stdout.decode("utf-8")
    with dashboard.create_server(0, demo=True) as server:
        assert server.server_address[0] == "127.0.0.1"
    print(f"Disk Cleanup {installed.version}: installed commands and demonstration assets verified")


if __name__ == "__main__":
    main()
