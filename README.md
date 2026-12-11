# 磁盘清理 Disk Cleanup

Windows 本地磁盘盘点与清理原型。按盘列出主要占用、可用空间和清理候选。当前通过 Python 3.13 在 Windows x64 验证，直接运行源码即可。

## 使用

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
