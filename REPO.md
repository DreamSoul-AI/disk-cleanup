# 磁盘清理仓库约定

## 产品与研发入口

- [项目首页](README.md) 维护 Windows 盘点、预览、清理和验证的使用入口。
- [研发文档导航](docs/README.md) 维护设计、代码职责、开发计划和验证入口。
- 项目代码在 [src/disk_cleanup](src/disk_cleanup/)，隔离验证在 [tests/disk_cleanup](tests/disk_cleanup/)。
- Agent MCP 候选入口及状态合同见 [MCP 使用说明](<docs/MCP 使用说明.md>)，设计见 [MCP Agent 接入设计](<docs/MCP Agent 接入设计.md>)。仅注册限定盘点与回执读取，状态目录与授权源分离，不从 MCP 透传通用执行命令。
- 工作分支经 PR 进入 dev，发布经 dev → main 的 PR。沿用 [分支流转检查](.github/workflows/branch-flow.yml)，提交、合并和发布按已获授权执行。

## 执行与验证

- 盘点只读取文件和卷信息，时间预算到达时保留部分结果。清理执行接受已验证的规则或用户独立确认的逐文件预览清单，删除前复核文件身份和占用。真实盘验证使用只读入口。删除测试使用新建的样本目录。
- Disk Cleanup 运行时使用 Python 标准库。Windows 验证本机行为，Ubuntu 验证跨平台演示。Package Check 分别验证已安装的 wheel 与源码发行包。GitHub Actions 入口见 [测试](.github/workflows/unit-tests.yml) 和 [打包](.github/workflows/package-check.yml)。
- 原始盘点、安装验证和测试回执放在 Git 忽略的 .tmp/disk-cleanup/。测试进程使用独立临时目录，避免误用真实输入或其他任务的样本。

## 共用协作约定



- 按读者任务和现有结构确定文档改动范围。现有结构满足要求时局部修改，需要改变组织方式时重排相关部分。保留有效事实和引用，核对入口及锚点。

- 提交对应一项完整、已验证的改动，PR 对应一个可独立评审的里程碑。分支和交付按本项目约定执行。

- 经验按主题记录问题、做法、适用条件与证据，沿用项目现有入口。新项目可按需使用 `docs/经验 Learnings/`。

- 新增双语调研文档采用“通用调研 General Search”和“文献调研 Literature Search”，按各自职责维护；同课题正文、大纲与来源索引就近组织，现行位置见下文文档布局与研发导航。



## 共享资源入口



- 使用共享资源时，从 [Knowledge](https://github.com/DreamSoul-AI/knowledge) 查找共享资源工具，按 Workspace 配套示例将数据、模型与项目产物接入 `.shared/`。本机路径从个人配置读取，实际链接与消费者按项目核对。



## Workspace 采用记录



- 来源 [Workspace 098bd2e](https://github.com/DreamSoul-AI/workspace/tree/098bd2eccf23eb1e6d77a3eec6db51e6bc387daf)。采用范围为Learnings 命名与分发、文档规范配置、长作业检查点与恢复、调研、研究计划与研究结论归档、发布前分支对齐、可选共享资源入口。项目专用流程见本文件。

- 单项更新：[Workspace 65657c5](https://github.com/DreamSoul-AI/workspace/tree/65657c50cf6d98ac1898ae0183cb9ca98498e0a9)。采用旧对话重读、新对话定位、文档主动补链接、浏览器收尾、飞书专节及 CLI 任务临时目录、共享资源主动检查；保留项目专有约定和原整版基线。共享 data/models 直接复用，仅 artifacts 按仓库隔离，接入示例见 [Workspace 教程](https://github.com/DreamSoul-AI/workspace/blob/main/templates/software-engineering/examples/shared-resources/README.md)。

- 单项更新：[Workspace f01fab8](https://github.com/DreamSoul-AI/workspace/tree/f01fab8598f570a45eca8320e546d636268b700a)。采用通用文档规范及飞书/GitHub 平台章节入口、首次接入默认值和已有选择保留、代码架构设计与代码结构设计并列命名；图表简洁要求随通用规范读取。保留本项目专有约定、既有文档路径及原整版基线。[规范分发副本](https://github.com/DreamSoul-AI/workspace/blob/f01fab8598f570a45eca8320e546d636268b700a/%E6%96%87%E6%A1%A3/%E8%A7%84%E8%8C%83/%E9%80%9A%E7%94%A8/%E9%80%9A%E7%94%A8%E6%96%87%E6%A1%A3%E8%A7%84%E8%8C%83.md)。
- 单项更新：[Workspace 823d496](https://github.com/DreamSoul-AI/workspace/tree/823d4965035899d66a2d57751f1d28fbf934f99a)。采用临时产物与共享入口分工、资料根定位、目录升级检查、双端文档先改本地及面向读者的汇报；源码、测试、项目 docs 与专有约定保留，原整版基线继续沿用。
- 单项更新：[Workspace ea16de5](https://github.com/DreamSoul-AI/workspace/tree/ea16de5eda676aadaeefc1897ce0b83c062de2b6)。采用常规问题直接处理、结合目标和进度主动建议下一步；Knowledge 能力更新沿 [Workspace 教程](https://github.com/DreamSoul-AI/workspace/blob/main/资料/教程和工具/使用教程.md#workspace-与-knowledge-更新) 默认接入，保留通用与个人来源、项目专有约定和原整版基线。
- 单项更新：[Workspace f020aa5](https://github.com/DreamSoul-AI/workspace/tree/f020aa5b6965766f7308fa31b0836e478c9da914)。采用加粗只包文字、所有标点放在外面的统一写法，移除未采用的本机配置默认目录及专门忽略项；配置位置和相应保护沿用项目约定，保留其他规则及原整版基线。
- 单项更新：[Workspace a9da11e](https://github.com/DreamSoul-AI/workspace/tree/a9da11e30412aa3ec52a88cf76150da129b5063b)。文档按用途和目标读者组织正文，补齐独立阅读所需的背景与依据；保留原整版采用基线及项目约定。


## 本轮文档布局

通用调研、文献调研按各自职责在 `docs/` 下维护，同课题的大纲与正文就近保存；导航见 [研发文档](docs/README.md)。已有设计、两类计划与记录沿现行位置分别维护，不为分类建立空目录。

- 目录职责局部采用 [Workspace 0f8d1f9](https://github.com/DreamSoul-AI/workspace/blob/0f8d1f9f5664ea817099ba5e52cd1e671f61475d/templates/software-engineering/AGENTS.template.md)：移除强制 Search 总目录约定，按实际材料维护入口、目录和引用；保留原整版基线及项目专有约定。


## 当前 docs 文档布局

当前生效的设计、计划、使用指南及各课题调研平铺在 `docs/` 根目录，由 [文档导航](docs/README.md) 提供入口。按日流水归入 `docs/记录 Records/` 下的开发、运行和研究记录目录。新增正文按主题分篇，不再建立计划、设计、开发或调研分类壳子。此约定承接 [Workspace 方案 A](https://github.com/DreamSoul-AI/workspace/blob/3031d8b68fbd3e173282ecd8120d8f0be782a486/templates/software-engineering/AGENTS.template.md)，文档角色和既有历史事实按原文保留。
