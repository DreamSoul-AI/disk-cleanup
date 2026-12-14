# 磁盘清理 Disk Cleanup

Windows 本地磁盘盘点与清理原型。按盘列出主要占用、可用空间和清理候选。当前通过 Python 3.13 在 Windows x64 验证，直接运行源码即可。

## 使用

```powershell
python -B .\src\disk_cleanup\dashboard.py --open
```

本地工作台启动后先读取固定磁盘容量。勾选磁盘并点「开始盘点」，查看主要目录、未核验范围和可搜索的清理前路径清单。点「一键清理」只处理清单中再次通过复核的 pip 缓存与用户临时文件。Squirrel 安装包需单独复核。候选凭证五分钟内有效且只能用一次，清理后可查看按盘汇总和逐文件回执。

文件清单默认按逻辑大小从大到小排序，可切换为从小到大或按路径排序。回执还可以把未删除的文件排在前面。加 `--demo` 可体验模拟清理。服务只监听 `127.0.0.1`，可在启动终端用 Ctrl+C 退出。

```powershell
python -B .\src\disk_cleanup\disk_tool.py --tool disk_inventory
python -B .\src\disk_cleanup\disk_tool.py --tool disk_inventory --drive C --drive D --drive E --drive F --seconds-per-drive 30 --json
python -B .\src\disk_cleanup\disk_tool.py --tool disk_cleanup --preview --json
```

盘点默认检查所有固定盘，每盘目录扫描默认 10 秒。盘点按已读到的文件逻辑大小排列顶层目录和文件，跳过重解析点，同一盘内的硬链接只统计一次。扫描超时或遇到读取错误时保留结果，状态为 `partial`，退出码为 1。规则候选按逻辑大小单独估算，实测释放量以执行回执为准。

逐盘 JSON 保留原有 `cleanup_preview`。`cleanup_summary` 另列本次观察到的候选、未核验路径与原因、实际释放状态。容量为 `null` 表示未知或未测得，盘点的实际释放状态始终为 `not_run`。

真实清理入口是 `--tool disk_cleanup --confirm --json`，由用户明确要求清理时调用。当前仅处理符合规则的 pip 25.3 缓存、用户 Temp 顶层旧 `.tmp` 及经 Squirrel 清单核实的旧安装包。执行时复核文件身份及占用，结果分开报告已删文件逻辑量和所在卷可用空间净变化。

## 开发验证

```powershell
New-Item -ItemType Directory -Path .tmp/disk-cleanup -Force
python -B .\tests\disk_cleanup\verify.py .tmp/disk-cleanup
```

验证只在新建的四组测试目录里删除样本，包含占用文件、硬链接和目录联接。真实盘点使用只读入口。旧的 `rank <快照>`、`scan <目录>` 和 `pip-preview` 入口继续提供。仓库由 [RPipe 模板](https://github.com/DreamSoul-AI/RPipe) 生成，旧模板使用说明见 [RPipe 文档](https://github.com/DreamSoul-AI/RPipe/blob/main/README.md)。
