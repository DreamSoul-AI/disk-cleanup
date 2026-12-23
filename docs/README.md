# 磁盘清理研发文档

[使用与开发验证](../README.md) · [仓库约定](../REPO.md)

| 工作内容 | 入口 |
| --- | --- |
| 通用调研 | [当前方案依据](#research) |
| 代码架构设计 | [职责与流程](#architecture) |
| 代码结构设计 | [源码与验证入口](#modules) |
| 开发计划 | [交付与待验证](#plan) |
| 缺陷记录 | [当前限制与缺陷入口](#issues) |
| 开发记录 | [独立打包与 CI](#development) |
| 运行记录 | [运行命令与回执](#runs) |

<a id="research"></a>
## 当前方案依据

磁盘占用盘点使用文件逻辑大小，清理发生后的卷空闲空间变化单独测量。当前 Windows 规则结合缓存布局、文件创建与修改时间、硬链接数量及应用清单判断。只凭临时目录路径、扩展名和时间识别的文件留待单独复核。识别逻辑及受保护条件以[规则实现](../src/disk_cleanup/windows_cleanup.py)为准。

[磁盘清理通用调研](<磁盘清理 通用调研.md>) 记录 360 的应用清理界面和本机组件静态拆解，比较 GitHub 上的应用规则、保护策略和 Agent Skill，并给出工作台按应用展示的方案。

<a id="architecture"></a>
## 职责与流程

新版 [交互试用](../README.md#新版交互试用) 沿用本地工作台服务，以独立的 `cleanup-demo.html`、CSS 和 JavaScript 实现 Figma 界面。checkbox 的选择和箭头原位展开独立；前端可以选择保留项，但只把已支持的规则送到执行预览。扫描、封存预览和取消复用 `category-demo` 接口；`execute-stream` 复用同一个 `finish` 执行器，通过可选事件回调输出 started、working、file、result 或 error 的 NDJSON 完整行，不连接真实清理。后端校验凭证、复核样本、返回逐文件结果，前端依据完成文件数推进，回执结束后才能显示完成。旧 execute JSON 接口兼容；流断开不重放，已返回行保留在页面，尚未确认范围显示未知。断线回执持久化仍未实现。

工作台和命令行发起盘点与规则预览。Windows 层提供目录边界检查、文件身份复核和清理执行。工作台的 pip 只读预览限定在 pip 自报的受支持缓存目录中，提供逐文件依据和未核验原因。执行入口独立校验适用范围与清理凭证。

Agent 交接入口沿用 Windows 层的目录和文件句柄。范围扫描输出逐文件身份，预览从该报告提取明确目标，执行前在锁定的目录链和排他文件句柄下复核。能力与调用示例见[按名单清理](../README.md#agent-按名单清理)。

磁盘清理演示由页面上方的同一个按钮依次完成扫描和清理。扫描结果和回执先按数据用途分组，再显示来源应用和清理项。选中状态由各项合成规则决定。清理操作用演示凭证锁定选中样本并复检身份。覆盖不足可单独展开查看，接口保留逐盘回执，真实执行入口使用自己的凭证。

历史归档可通过 `review-duplicates` 一次核对。命令接收待整理目录和可选的保留目录，先在同一次遍历中汇总三层热点，再按尺寸从大到小比对相同大小的文件。到达总时间预算后返回已核验结果和覆盖缺口。相同内容提供副本证据，路径引用、保留副本复核和执行授权由后续逐文件流程负责。

<a id="modules"></a>
## 源码与验证入口

| 职责 | 入口 |
| --- | --- |
| 命令行、目录统计与规则摘要 | [disk_tool.py](../src/disk_cleanup/disk_tool.py) |
| Agent 范围扫描、逐文件预览和执行凭证 | [targeted_cleanup.py](../src/disk_cleanup/targeted_cleanup.py) |
| 归档占用、重复内容与保留位置 | [duplicate_review.py](../src/disk_cleanup/duplicate_review.py) 复用目录扫描元数据，并用 Windows 只读句柄核对文件身份和内容 |
| Windows 原生访问、候选匹配与执行 | [windows_cleanup.py](../src/disk_cleanup/windows_cleanup.py) |
| 本地工作台、只读接口与演示数据 | [dashboard.py](../src/disk_cleanup/dashboard.py)、[web](../src/disk_cleanup/web/) |
| 应用清理演示与隔离样本 | [category_demo.py](../src/disk_cleanup/category_demo.py)、[应用清理演示页面](../src/disk_cleanup/web/category-demo.html) |
| 独立包、命令与资源清单 | [pyproject.toml](../pyproject.toml) |
| 盘点、工作台接口与隔离执行测试 | [项目测试](../tests/disk_cleanup/) |
| 安装后命令与资源检查 | [package_smoke.py](../tests/package_smoke.py) |

<a id="plan"></a>
## 交付与待验证

[批量重复文件清理](批量重复文件清理.md) 将指定范围的扫描、封存预览、确认执行和回执查询接入同一个 CLI。实现与本轮验证情况见该文档，普通文件扫描和既有确切名单入口继续适用。

Windows 是本机扫描与清理的首个目标。Ubuntu 路径覆盖演示和安装验证。macOS 原生规则及验证留待后续迭代。仓库分支、验证流程和交付范围见[仓库约定](../REPO.md)。

<a id="issues"></a>
## 当前限制与缺陷入口

目录受限、变化或到达遍历预算时，按部分覆盖或不可用报告。候选逻辑大小和实测释放空间分别呈现。缺陷可在[项目 Issues](https://github.com/DreamSoul-AI/disk-cleanup/issues)登记，附运行模式、规则和脱敏回执。

<a id="development"></a>
## 独立打包与 CI

发行包名为 disk-cleanup，入口为 disk-cleanup 和 disk-cleanup-dashboard。从源码直接运行的原有路径继续可用。测试和安装检查使用 Disk Cleanup 自己的代码、样本和页面资源。原始模板的历史可由 Git 初始提交 f49503a 查阅。

<a id="runs"></a>
## 运行命令与回执

本地测试和隔离执行命令见[开发验证](../README.md#开发验证)。GitHub Actions 运行[单元与集成测试](../.github/workflows/unit-tests.yml)，分别进行 [wheel 与源码包安装验证](../.github/workflows/package-check.yml)。真实盘点与本地验证的详细回执保存在本机的忽略目录 .tmp/disk-cleanup/。

2026-12-17 在 Windows、Python 3.13.9 上验证 Agent 交接入口。测试覆盖精确名单、目录展开、权限缺口、计划篡改与重放、文件变化、硬链接、文件占用和目录联接。隔离安装的 wheel 通过包检查，真实验证仅只读扫描已有交接回执目录。


## 当前文档与记录入口

- [2026-12-24 前端交互与设计交付](<记录 Records/开发记录 Development Record/2026-12-24 前端交互与设计交付.md>)
- [2026-12-24 前端与安装验证](<记录 Records/运行记录 Run Record/2026-12-24 前端与安装验证.md>)
- [Figma 设计快照](../design/README.md)

当前设计、计划、使用说明及各课题调研在本目录直接维护。按日记录归入 `记录 Records/`，分别沿开发、运行和研究记录定位。

- [磁盘清理 通用调研](<磁盘清理 通用调研.md>)
- [磁盘清理 通用调研大纲](<磁盘清理 通用调研大纲.md>)
