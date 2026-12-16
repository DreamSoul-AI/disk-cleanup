# 磁盘清理 Disk Cleanup

Windows 本地磁盘盘点与清理原型。按盘列出主要占用、可用空间和清理候选。当前通过 Python 3.13 在 Windows x64 验证，直接运行源码即可。

Agent 的清理分级和执行流程见 [磁盘清理 Skill](skills/disk-cleanup/SKILL.md)。

## 使用

在 Windows 上用 Python 3.10 或更新版本安装并启动工作台。磁盘清理工具只使用 Python 标准库。

```powershell
python -m pip install .
disk-cleanup-dashboard --open
```

在仓库中可以直接运行源码。

```powershell
python -B .\src\disk_cleanup\dashboard.py --open
```

本地工作台启动后先读取固定磁盘容量。勾选磁盘并点「开始盘点」，查看主要目录、未核验范围和可搜索的清理前路径清单。点「一键清理」只处理清单中再次通过复核的 pip 缓存。仅靠路径、后缀和时间识别的用户临时文件，以及 Squirrel 安装包，均列入「待复核」。候选凭证五分钟内有效且只能用一次，清理后可查看按盘汇总和逐文件回执。

文件清单默认按逻辑大小从大到小排序，可切换为从小到大或按路径排序。回执还可以把未删除的文件排在前面。加 `--demo` 可体验模拟清理。服务只监听 `127.0.0.1`，可在启动终端用 Ctrl+C 退出。

演示模式提供「磁盘清理演示」。点击页面上方的「扫描」即检查全部演示范围，结果先按应用缓存、临时文件与安装残留、大文件、个人与账号数据分组，再显示来源应用及预计释放量。展开应用可查看清理项，样本中可重建的缓存默认勾选。同一个按钮原位变成「模拟一键清理」，回执沿用同样的分组。

盘点后可展开单个候选的「判断依据」。页面区分文件元数据、缓存结构和已读的安装清单内容，并显示来源路径及待核验项。Squirrel 候选会引用 `RELEASES` 中对应的行号和片段。盘点本身不验证安装包内容，也不读取普通文件正文。

只想检查 pip 时，点「只读预览 pip 缓存」。工作台只检查当前 pip 25.3 报告的本机固定盘缓存目录，按原有规则匹配 `http`、`http-v2` 和 `wheels`。逐文件展示判断依据，读取受限、跳过重解析点或达到扫描时间上限时列出未核验范围。这个入口不接受用户指定路径，不会启动按盘盘点，也不生成清理凭证。

```powershell
disk-cleanup --tool disk_inventory
disk-cleanup --tool disk_inventory --drive C --drive D --drive E --drive F --seconds-per-drive 30 --json
disk-cleanup --tool disk_cleanup --preview --json
```

盘点默认检查所有固定盘，每盘目录扫描默认 10 秒。盘点按已读到的文件逻辑大小排列顶层目录和文件，跳过重解析点，同一盘内的硬链接只统计一次。扫描超时或遇到读取错误时保留结果，状态为 `partial`，退出码为 1。规则候选按逻辑大小单独估算，实测释放量以执行回执为准。

逐盘 JSON 保留原有 `cleanup_preview`。`cleanup_summary` 另列本次观察到的候选、未核验路径与原因、实际释放状态。容量为 `null` 表示未知或未测得，盘点的实际释放状态始终为 `not_run`。

真实清理入口是 `--tool disk_cleanup --confirm --json`，由用户明确要求清理时调用。当前仅处理符合规则的 pip 25.3 缓存、用户 Temp 顶层旧 `.tmp` 及经 Squirrel 清单核实的旧安装包。执行时复核文件身份及占用，结果分开报告已删文件逻辑量和所在卷可用空间净变化。

## Agent 按名单清理

在 Windows 上，指定一个绝对目录或用 `--drive D` 盘点一个固定盘。文件明细默认返回前 500 个观察到的路径。需要深入时，直接把目标子目录作为新的扫描根。JSON 包含卷容量与空闲、目录热点、逐文件身份和覆盖缺口。Markdown 与 JSON 互相指向，输出文件需要使用新路径。

```powershell
disk-cleanup scan-scope --root "D:\workspace\scratch" --report scan.json --markdown scan.md
disk-cleanup preview-targets --report scan.json --file "cache\example.tmp" --plan preview.json
disk-cleanup apply-plan --plan preview.json --confirm "<用户已确认的 confirmation_id>"
```

可重复传入 `--file`，用报告中的相对路径或对应绝对路径。显式传入 `--directory` 时，只有扫描覆盖完整且逐文件明细没有截断，才会从报告展开该目录内的确切文件。执行前审阅 `file_results` 中状态为 `ready` 的项目，保留其他状态和原因。工具检查身份和占用，文件用途及可重建依据由接手方核对。

预览通过当前 Windows 用户的 DPAPI 封存，10 分钟内有效。同机、同用户、同计划路径下获得独立确认后执行一次，计划旁的 `.used` 文件记录凭证已消费。执行直接删除清单中再次通过检查的文件。目录、未选文件和预览后新增的文件均保留。部分结果或拒绝会返回退出码 1，仍可从标准输出读取 JSON。盘点大小、已删逻辑字节和卷空闲净变化分开报告。[Windows 数据保护说明](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)

## 开发验证

运行项目测试，或在 Windows 上用独立的样本目录复现清理流程。

```powershell
python -m pip install -e ".[dev]"
python -m pytest
New-Item -ItemType Directory -Path .tmp/disk-cleanup -Force
python -B .\tests\disk_cleanup\verify.py .tmp/disk-cleanup
```

验证只在新建的四组测试目录里删除样本，包含占用文件、硬链接和目录联接。真实盘点使用只读入口。`rank <快照>`、`scan <目录>` 和 `pip-preview` 可用 `disk-cleanup` 或原来的 `python -B .\src\disk_cleanup\disk_tool.py` 调用。源码、测试和打包入口见[研发文档导航](docs/README.md)。
