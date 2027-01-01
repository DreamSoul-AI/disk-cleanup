# 磁盘清理 Disk Cleanup

本地 Agent 工具化候选新增 [MCP 使用说明](<docs/MCP 使用说明.md>)：独立 stdio 进程提供能力发现、限定范围盘点与回执读取。MCP 不提供删除或迁移执行，本候选尚未安装、注册宿主或发布。完整规则由 [产品 Skill](skills/disk-cleanup/SKILL.md) 维护。

Disk Cleanup 是 Windows 本地磁盘盘点与清理工具。先用 Python 3.10 或更新版本[从源码安装并启动工作台](#使用)，选盘扫描后查看实际候选和未核验范围，确认清理清单后再执行，最后到「清理回执」查看结果。Agent 接到指定文件或目录时，按[名单清理流程](#agent-按名单清理)生成预览，另行取得逐文件授权后才执行。当前可从源码安装，正式安装包待发，见[产品发布页](https://github.com/DreamSoul-AI/disk-cleanup/releases)。

## 使用

在 Windows 上用 Python 3.10 或更新版本安装并启动工作台。下面从已集成本轮 CLI 的 `dev` 获取源码；已经下载该版本时，从源码根目录执行最后两行。运行时只使用 Python 标准库。

```powershell
git clone --branch dev https://github.com/DreamSoul-AI/disk-cleanup.git
Set-Location disk-cleanup
python -m pip install .
disk-cleanup-dashboard --open
```

在仓库中可以直接运行源码。

```powershell
python -B .\src\disk_cleanup\dashboard.py --open
```

1. 勾选磁盘并点「开始盘点」，查看主要目录、未核验范围和清理前路径清单。
2. 核对清单及「判断依据」，确认要执行时再点「一键清理」。工作台按本次凭证复核 pip 缓存。仅靠路径、后缀和时间识别的用户临时文件，以及 Squirrel 安装包，在工作台中留待单独复核。候选凭证有效期五分钟，只能使用一次。
3. 打开「清理回执」，查看按盘汇总与逐文件结果。

文件清单默认按逻辑大小从大到小排序，可切换为从小到大或按路径排序。回执还可以把未删除的文件排在前面。加 `--demo` 可体验模拟清理。服务只监听 `127.0.0.1`，可在启动终端用 Ctrl+C 退出。

演示模式提供「磁盘清理演示」。点击页面上方的「扫描」即检查全部演示范围，结果先按应用缓存、临时文件与安装残留、大文件、个人与账号数据分组，再显示来源应用及预计释放量。展开应用可查看清理项，样本中可重建的缓存默认勾选。同一个按钮原位变成「模拟一键清理」，回执沿用同样的分组。

盘点后可展开单个候选的「判断依据」。页面区分文件元数据、缓存结构和已读的安装清单内容，并显示来源路径及待核验项。Squirrel 候选会引用 `RELEASES` 中对应的行号和片段。盘点本身不验证安装包内容，也不读取普通文件正文。

只想检查 pip 时，点「只读预览 pip 缓存」。工作台只检查当前 pip 25.3 报告的本机固定盘缓存目录，按原有规则匹配 `http`、`http-v2` 和 `wheels`。逐文件展示判断依据，读取受限、跳过重解析点或达到扫描时间上限时列出未核验范围。这个入口不接受用户指定路径，不会启动按盘盘点，也不生成清理凭证。

## 新版交互试用

[Figma 设计与原生 .fig 快照](design/README.md) · [本阶段工作总结](<docs/记录 Records/开发记录 Development Record/2026-12-24 前端交互与设计交付.md>)

按 [Figma 交互设计](https://www.figma.com/design/OkpME7aDjEcnMlZH7oR24w?node-id=3-304) 实现的前端可在本地演示模式试用：

```powershell
python -B .\src\disk_cleanup\dashboard.py --demo --port 14809
```

打开 `http://127.0.0.1:14809/cleanup-demo`。顶部同一按钮依次扫描、模拟清理和重新扫描；列表按数据用途分组，应用按大小排序。checkbox 只负责选择，右侧箭头在当前条目下方展开确切文件、来源和依据，不弹窗。默认只选样本中可重建的缓存；其他项可以选择，但当前规则仍保留，界面分别列出已选择容量与可执行容量。清理前可取消，执行时逐项显示当前文件、已完成数量、处理或跳过原因，完成后原位保留回执，并可下载 JSON。网络返回结果未知时不会自动重复执行。

这个页面仅连接隔离样本接口，非演示模式不提供入口。扫描阶段为演示进度，清理进度与逐文件状态来自服务端 NDJSON 事件；服务对隔离样本复检、执行并回传结果。容量采用既有合成样本，和设计稿的示例数字不同；不表示真实缓存容量或实测本机释放空间。原工作台与旧演示保留。

## 命令行盘点与规则预览

```powershell
disk-cleanup --tool disk_inventory
disk-cleanup --tool disk_inventory --drive C --drive D --drive E --drive F --seconds-per-drive 30 --json
disk-cleanup --tool disk_cleanup --preview --json
```

盘点默认检查所有固定盘，每盘目录扫描默认 10 秒。盘点按已读到的文件逻辑大小排列顶层目录和文件，跳过重解析点，同一盘内的硬链接只统计一次。扫描超时或遇到读取错误时保留结果，状态为 `partial`，退出码为 1。规则候选按逻辑大小单独估算，实测释放量以执行回执为准。

逐盘 JSON 保留原有 `cleanup_preview`。`cleanup_summary` 另列本次观察到的候选、未核验路径与原因、实际释放状态。容量为 `null` 表示未知或未测得，盘点的实际释放状态始终为 `not_run`。

## 一次核对历史归档

```powershell
disk-cleanup review-duplicates --root "<旧归档>" --keep-root "<现行工作区>" --report review.json
```

一次返回三层占用热点、内容相同的文件、指定保留目录里的副本和覆盖缺口。`--root` 和 `--keep-root` 均可重复。默认总预算 30 秒，按大小优先比较至少 1 MiB 的文件。用 `--min-bytes 1` 纳入小文件，用 `--seconds` 调整预算。

`observed_extra_copy_logical_bytes` 是已找到的多余副本逻辑大小，`with_preferred_copy_logical_bytes` 是待整理目录中已在指定保留目录核实到副本的文件大小。两项有重叠。同一归档里内容相同的文件也会列出，需要核对各自的路径引用。命令输出 JSON，`--report` 可另存到被核对目录之外的新文件。实际删除沿用下方的逐文件授权流程。

## 批量清理重复副本

Agent 收到“把旧目录里已有完整副本的文件清掉”后，可一次生成包含扫描结果的批量预览。指定保留目录，审阅清理项和旧路径用途，已有授权覆盖时直接接着执行。

```powershell
disk-cleanup cleanup-duplicates --root "<旧目录>" --keep-root "<保留目录>" --plan "<范围外的新计划.json>"
disk-cleanup cleanup-duplicates --plan "<范围外的新计划.json>" --confirm "<本次 confirmation_id>"
disk-cleanup cleanup-duplicates --plan "<范围外的新计划.json>" --result
```

预览默认 30 秒、最小文件 1 MiB、最多 25 个重复组。可用 `--seconds`、`--min-bytes`、`--limit` 调整。待整理目录和保留目录均可重复指定，须互不重叠。计划列出确切文件及其保留副本，默认只纳入保留目录中有相同内容的文件。同一旧目录内的重复件、独有文件和保护项留在扫描结果中。

执行凭证由当前 Windows 用户封存，十分钟内有效，同路径只执行一次。写前重新锁定文件和保留副本，检查身份、内容、链接及占用。部分失败继续返回逐项状态。回执区分已删逻辑字节和每盘空闲净变化，保存在计划旁的 `.receipt.json`，过程记录在 `.events.jsonl`。`--result` 可在返回中断后回查已完成项和结果未知项。取消时保留预览即可。详见[批量清理设计与验证](docs/批量重复文件清理.md)。

## Agent 按名单清理

先读[磁盘清理 Skill](skills/disk-cleanup/SKILL.md)，再按任务范围选择一个绝对目录，或用 `--drive` 盘点一个固定盘。文件明细默认返回前 500 个观察到的路径。需要深入时，直接把目标子目录作为新的扫描根。JSON 包含卷容量与空闲、目录热点、逐文件身份和覆盖缺口。Markdown 与 JSON 互相指向，输出文件需要使用新路径。

```powershell
disk-cleanup scan-scope --root "<待盘点目录的绝对路径>" --report scan.json --markdown scan.md
disk-cleanup preview-targets --report scan.json --file "<扫描报告中的文件路径>" --plan preview.json
```

可重复传入 `--file`，用报告中的相对路径或对应绝对路径。显式传入 `--directory` 时，只有扫描覆盖完整且逐文件明细没有截断，才会从报告展开该目录内的确切文件。执行前审阅 `file_results` 中状态为 `ready` 的项目，保留其他状态和原因。工具检查身份和占用，文件用途及可重建依据由接手方核对。

把待清理的确切文件与预览交给用户确认，获准后才用该计划的 `confirmation_id` 执行。预览由当前 Windows 用户的 DPAPI 封存，有效期十分钟，同机、同用户和同计划路径下只能执行一次。

```powershell
disk-cleanup apply-plan --plan preview.json --confirm "<用户已确认的 confirmation_id>"
```

执行后从标准输出读取 JSON 回执和 `file_results`；退出码为 1 时也要回读部分结果或拒绝原因。盘点大小、已删逻辑字节和卷空闲净变化分开报告。计划旁的 `.used` 文件记录凭证已消费。目录、未选文件和预览后新增的文件均保留。[Windows 数据保护说明](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)

## 旧版规则清理入口

旧版 `disk-cleanup --tool disk_cleanup --confirm --json` 会重新扫描可访问的固定盘，再按规则复核文件身份和占用后执行。当前规则覆盖 pip 25.3 缓存、用户 Temp 顶层旧 `.tmp` 及经 Squirrel 清单核实的旧安装包。这个入口需要用户另外授权固定盘规则清理。指定文件或目录的清理请使用已确认的逐文件计划。

## 开发验证

运行项目测试，或在 Windows 上用独立的样本目录复现清理流程。

```powershell
python -m pip install -e ".[dev]"
python -m pytest
New-Item -ItemType Directory -Path .tmp/disk-cleanup -Force
python -B .\tests\disk_cleanup\verify.py .tmp/disk-cleanup
```

验证只在新建的四组测试目录里删除样本，包含占用文件、硬链接和目录联接。真实盘点使用只读入口。`rank <快照>`、`scan <目录>` 和 `pip-preview` 可用 `disk-cleanup` 或原来的 `python -B .\src\disk_cleanup\disk_tool.py` 调用。源码、测试和打包入口见[研发文档导航](docs/README.md)。
