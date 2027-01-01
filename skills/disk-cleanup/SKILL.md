---
name: disk-cleanup
description: 使用 Disk Cleanup 盘点固定磁盘、预览缓存、模拟清理，或按已确认范围清理可重建的缓存。用户询问磁盘空间、文件占用、可清理项、重复文件整理或磁盘清理结果时使用。
---

# 磁盘清理

先判断用户要看容量、试交互、腾空间，还是整理需要保留的数据。先按数据用途汇总，再显示来源应用、处理状态和清理项。用户要追查时提供对应盘符、路径和判断依据。

## 结果分组

默认按应用缓存、临时文件与安装残留、大文件、个人与账号数据呈现。有已支持的系统更新或回收站操作时，另列为系统维护。来源应用用于查找和追溯，同一个应用可跨组出现，例如 Chrome 的网页缓存和登录数据。是否默认勾选由清理项的证据和下列分级决定，同一文件只统计一次。 [Windows 清理建议](https://support.microsoft.com/en-us/windows/experience/storage-filemanagement/free-up-drive-space-in-windows) · [macOS 储存空间](https://support.apple.com/guide/mac-help/change-storage-settings-mchl3d437fbc/mac)

## 清理分级

| **级别** | **判断依据和例子** | **处置** |
| --- | --- | --- |
| 1. 可默认勾选 | 工具支持当前应用和缓存格式，明确归属、规则范围及可重建方式。当前 Windows 工作台可选的是已验证格式的 pip 25.3 HTTP 和 wheel 缓存 | 从预览选中。经授权和文件复核后按本轮清单执行，说明可能需要重新下载 |
| 2. 待复核 | 历史 `.tmp` 仅由目录、后缀和时间识别。Squirrel 安装包需核对清单、旧版身份和更新状态。未知浏览器缓存、应用日志或安装残留也在此级 | 默认保留。提供应用、路径、证据和待核条件，有受支持的限定操作时按确切范围单独确认 |
| 3. 空间整理 | 大文件、重复文件、归档、下载、工作区产物有独立用途。名称和大小只能用于筛选，重复内容在已授权的范围内做内容校验 | 优先核对保留副本、迁移目的地和相关引用。移动或删除走单独的已授权操作 |
| 4. 保留或未核验 | 聊天数据库、聊天收藏、可能是唯一副本的接收文件、Cookie、登录信息、书签、离线数据、凭据、系统保留目录和云同步原件。路径不明、拒绝访问或遍历超时也按未核验处理 | 保留原状，记录原因。遇到目录重解析点、多条硬链接、文件占用或扫描后变化时跳过受影响的项 |

系统更新缓存及系统盘回收站走受支持的系统维护入口，沿用户确认的对象和恢复条件执行。分组页面用合成样本展示浏览器缓存和微信头像缓存。接入真实规则时，先验证应用版本、已知根目录、具体类型和对应保护条件。

## 工作流

1. **确定模式和范围。** 询问占用、要求查看或只说「试跑一下」时做只读盘点。体验页面或「模拟清理」用隔离演示。用户明确要求清理时，先按其指定的应用、磁盘或目录拿到实际候选。笼统的「清理一下电脑」可以先完成盘点和第 1 级预览，再核对实际删除范围。
2. **盘点并呈现。** 确认当前平台和工具版本。用最窄的只读入口，必要时限时盘点固定盘。按「数据用途 → 来源应用 → 清理项」展示预计逻辑大小、证据、默认选中和保留原因。部分覆盖与读取失败单列，结果缺失按未知处理。
3. **确认并复检。** Windows 工作台的真实清理直接删除文件。确认用户已授权本轮范围，并让工具核对规则、路径边界、占用和文件身份。预览变化、凭证过期或范围不匹配时重新盘点。选用能约束到已确认清单的执行入口，粒度不足时停在预览并说明缺口。
4. **返回回执。** 按应用及盘符说明实际处理、跳过和失败。区分已选预计逻辑量、实际删除的文件逻辑量与卷空闲空间净变化。没有实测值时写「未测得」。从部分成功的结构化结果提取有效回执，重新盘点后再决定是否处理失败项。

## 一句话批量处理

使用者说“清理旧目录中已有完整副本的文件”时，用 `cleanup-duplicates --root <旧目录> --keep-root <保留目录> --plan <范围外的新计划路径>` 一次完成扫描和逐项预览。读取 `scan`、`file_results`、`candidate_logical_bytes`，将保留副本和旧路径用途一起核对。当前授权已覆盖这些确切项时，以本次 `confirmation_id` 执行同一命令的 `--confirm`，不用让使用者逐项催问。

默认只规划在指定保留目录中核实到副本的文件。新规则只负责重复副本，缓存仍用已支持的规则入口。没有可用保留目录时使用原只读核对。部分扫描按缺口汇报，未纳入的组和独有历史文件保留。执行后取 `volumes` 与 `file_results` 汇报，后续可用 `cleanup-duplicates --plan <路径> --result` 回读。返回中断时先回读记录，结果未知项逐路径核实，已消费的计划不能重放。

## 当前工具入口

旧工作区、备份或历史归档先调用一次 `disk-cleanup review-duplicates --root <旧归档> --keep-root <现行工作区>`。`roots` 给占用热点，`groups` 给相同内容与可核实的保留位置，`comparison` 给覆盖缺口。按大小汇总为一份结果，将需要判断的项目集中说明。归档内路径引用、占用和文件身份仍须在实际处理前复核，执行沿用确切名单。

| **用途** | **入口与范围** |
| --- | --- |
| 查看已安装工具 | `disk-cleanup --tool-info` 返回 Windows 工具元数据 |
| 查看某个固定盘空间 | `disk-cleanup --tool disk_inventory --drive C --json`，替换或重复盘符，按需加 `--seconds-per-drive` |
| 只看实际 pip 缓存 | Windows 工作台的「只读预览 pip 缓存」检查受支持版本自报的缓存目录，返回文件、证据和未核验范围，此模式的清理凭证为空 |
| 接手指定盘符或目录 | `disk-cleanup scan-scope --root <绝对目录> --report scan.json --markdown scan.md`，固定盘也可用 `--drive`。读 `coverage` 和 `files` 后按确切路径挑选 |
| 预览与执行确切文件 | `disk-cleanup preview-targets --report scan.json --file <报告内路径> --plan preview.json`。审阅 `file_results`，获得单独授权后才用 `disk-cleanup apply-plan --plan preview.json --confirm <已审阅的确认ID>` |
| 体验分类和清理 | `disk-cleanup-dashboard --demo --open`，进入「磁盘清理演示」。顶部按钮依次扫描、模拟清理 |
| 在已有清单上清理第 1 级 | 正常 Windows 工作台先按盘盘点，核对自动候选和本轮凭证的全部目标。凭证五分钟内有效且只能用一次，按该清单复检后执行 |

旧 CLI 的 `disk-cleanup --tool disk_cleanup --preview` 会检查可访问固定盘的已知规则位置。对应的 `--confirm` 会重新扫描并处理包括旧临时文件和经核验的 Squirrel 包在内的默认规则，执行范围是符合默认规则的所有可访问固定盘。常规 Skill 清理以正常工作台的限定凭证为执行边界。macOS 的实盘规则待验证。

读 JSON 时，盘点使用 `cleanup_summary.observed_candidate_logical_bytes` 和 `cleanup_summary.unverified_locations`，工作台实际选中量取 `cleanup_plan.targets`。真实清理回执使用 `removed_logical_bytes`、`free_change_bytes` 和 `file_results`。

路径交接优先核对 `coverage`、`file_details_omitted` 及清单原因。要按目录选取，先对目标子目录取得完整明细，再用 `preview-targets --directory` 展开；只让 Agent 基于实际依据选定目标。扫描报告与独立执行权限分开。退出码 1 仍读取 JSON，并按项核对部分结果。禁止将准确名单改走固定盘通用确认入口。

## Agent MCP 候选入口

需要工具发现、限定盘点与回执回读时，先阅读产品仓 [MCP 使用说明](<../../docs/MCP 使用说明.md>)。本候选只注册 `get_capabilities`、`scan_scope`、`read_report`，不提供清理或迁移执行。

启动时由操作者配置获准 scope 和独立状态目录。Agent 先发现能力，发送扫描前生成并保留 operation_id，按 scope_id 调用，完成或断线后按同一 ID 读取历史回执。重复 ID 不重扫，unknown 不自动重放。扫描完成不表示已腾出空间，部分覆盖、报告缺失和无法核验分别记录。

成功和业务错误均从 structuredContent.operation 读取状态及原 operation_id，unknown/rejected 的 retry_execution=false。只有 report_status=available 时才使用 report；它已与该持久操作的摘要、源根路径和身份绑定。被替换、变化或无绑定证据的旧报告为 unverified，不能引用为当前操作的扫描结果。Markdown 是未核验的展示副本，不能代替 JSON 核验。

当前为本地源码候选，尚未安装、注册宿主或发布。Knowledge 只保留本产品的简介和权威入口，完整 Skill、实现和安装调用说明由产品仓维护。真实清理继续走前文已授权的独立流程，不能把本 MCP 报告改作执行凭证。

## 依据

默认选中可重建项参考 360，应用子项和占用保护参考 BleachBit，预览、范围授权和记录回读参考 Mole。系统维护范围按 Windows 自己的支持条件判断。 [360 磁盘清理](https://weishi.360.cn/download/diskclean/) · [BleachBit CleanerML](https://docs.bleachbit.org/cml/cleanerml/) · [Mole Skill](https://github.com/tw93/Mole/blob/72b1e42b051e3ff482274ebf4f69be3da93ca49c/skills/mole/SKILL.md#L35-L43) · [Windows 存储感知](https://support.microsoft.com/en-us/windows/experience/storage-filemanagement/manage-drive-space-with-storage-sense)

产品仓维护完整 Skill、工具和运行说明。 [产品使用说明](../../README.md) · [磁盘清理调研](<../../docs/磁盘清理 通用调研.md>)
