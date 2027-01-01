# MCP Agent 接入设计

## 一、设计大纲

本次先固定以下大纲，再展开实现与验收。范围是独立 MCP 只读候选，不接执行，不并写 migrate-scope 的五文件。

### （一）代码架构设计大纲

- Agent 发现能力、选择启动时明确允许的范围、拿到盘点结果，断线后通过 operation_id 读取已持久化回执
- 区分“扫描完整但未执行清理”和“通信中断、结果未知”。扫描完整不能推断已清理，无法证明完成的旧记录不得自动重跑
- stdio 协议适配层调用既有 scan-scope 业务逻辑，只写显式状态目录中的报告与任务记录
- 能力和回执读取不扫描磁盘。没有通用命令透传，不提供删除、复制、联接切换或迁移工具
- MCP 客户端连接、协议异常、范围拒绝、部分扫描、持久化失败和旧回执读回分别验收

### （二）代码结构设计大纲

- `src/disk_cleanup/agent_service.py`：范围配置、状态目录保护、盘点调用、回执读取
- `src/disk_cleanup/mcp_server.py`：有限 JSON-RPC stdio 生命周期、tools/list、tools/call
- 新测试覆盖协议往返与服务合同。复用既有 targeted_cleanup，不修改其执行行为
- 产品仓 Skill 提供权威调用说明，Knowledge 交接稿只链接产品入口，不复制实现或完整 Skill
- CLI 源码启动使用 `python -m disk_cleanup.mcp_server`，安装入口在本项目 pyproject 中增量声明

## 二、既有证据与边界

冻结公开基线：`89630638a7d0f8591e5ac0b42033637d11be41c1`。现有 CLI 有 scan-scope、preview-targets、apply-plan 和重复文件接口。MCP 不借此暴露执行能力。

迁移盘点由同一 Cursor 独立隔离切片维护。已有隔离回归证据，但不同深度路径别名的范围判断仍待返修，尚未接纳或整合到 dev，故不注册迁移工具。本候选与该切片没有源码文件交集。原主工作树文档和 Skill 的并行改动保留，后续整合需要逐项比较。

协议参考：[MCP stdio](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)、[工具](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)、[生命周期](https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle)。仅声称支持本次固定协议版本与有限工具子集，第三方宿主采用另行验证。

## 三、代码架构设计

Agent 通过 stdio JSON-RPC 调用三项工具。`get_capabilities` 返回启动配置的范围和限制，`scan_scope` 只读取其中一个范围的文件元数据，`read_report` 从状态目录读取历史结果。协议层只做生命周期、参数和消息封装，业务层复用原 scan-scope。没有 HTTP、远程认证、通用 shell 或执行能力。

客户端先生成唯一32位小写十六进制 operation_id，在发送前记住它。扫描前将 running 回执写入显式状态目录，再调用底层扫描，完整或部分结果完成后持久化状态。相同 ID 和相同参数只读旧结果，不重扫。更换参数会拒绝。同一 ID 既不能恢复中断扫描，也不能执行文件清理。

“扫描 complete”和“文件已清理”必须分开。前者仅表示本次元数据扫描完整，实际释放始终 not_run。若客户端断线，可按原 ID 读取持久化结果。仅有 running、截断或身份不符的回执返回 unknown，不自动重放。已完成操作的报告缺失时，单列 missing/unverified，不假装报告可用。

状态目录必须已存在、位于所有源范围之外，也不能包含源范围。启动时记录目录身份，每次操作重新校验并在 Windows 上固定目录链。输出只写该状态目录中生成的 ID 文件。调用方不提供路径参数，不能通过工具扩大允许范围或指定任意报告位置。

扫描结束后先核对实际落盘 JSON 与底层返回值一致，报告根路径及根身份与本次授权范围一致，再把整份报告的规范 JSON SHA-256 和源根身份写入本次持久操作记录。读取历史报告必须同时核对操作 ID、绑定摘要及报告范围；缺少旧绑定、内容变化或混入其他操作报告均返回 report_status=unverified，不附 report。此绑定依赖显式状态目录及操作记录可信，不是抵抗能够同时篡改报告和操作记录的攻击者的签名机制。Markdown 只是展示副本，不属于已核验的 report 对象。

操作工具的成功、拒绝、持久化失败和未知异常统一返回 operation 对象；保留调用方原 operation_id。unknown 明确 retry_execution=false，持久化失败不把内存中的完成状态当作持久化完成，不自动重放。协议参数与生命周期错误仍使用 JSON-RPC error。

本版串行处理请求，扫描预算为1–30秒，文件明细上限500。没有中途取消或并发任务调度承诺。停止进程后未持久化完成的记录按未知处理。Task Manager 可负责外部调度，Disk Cleanup 保留盘点及回执职责。

## 四、代码结构设计

`agent_service.py` 独占状态记录与输出目录校验，公开 capabilities、scan_scope、read_report。`mcp_server.py` 只注册这三项，支持 initialize、initialized 通知、ping、tools/list、tools/call。输入有大小与类型上限，未知工具和额外参数拒绝，stdout 只输出协议消息。扫描会写回执，因此其 readOnlyHint=false、destructiveHint=false，避免把报告写入隐藏为纯读取。

`targeted_cleanup.py`、`windows_cleanup.py` 和原 CLI 执行器不修改。pyproject 只追加独立进程入口。产品 Skill 保存完整调用规则，Knowledge 交接文件仅提供简介、适用条件和权威链接。移植主工作树文档改名或 Cursor 迁移模块均不属于本次修改。

## 五、验收与未覆盖项

使用独立合成目录测试范围限制、替换目录、未知与损坏回执、参数变化、输出持久化失败和源内容保持。独立子进程客户端完成初始化、工具发现、限定扫描及按 ID 读取结果的 stdio 往返，真实用户盘未扫描。

标准库实现选择是为保持当前零运行依赖及不安装环境的边界。没有声称官方 SDK 或所有宿主兼容。宿主注册、官方 SDK 互操作、非 Windows 盘点、迁移候选接入与正式发布留待后续单独验收。
