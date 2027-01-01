# Disk Cleanup MCP 使用说明

本地候选提供 MCP 2025-06-18 stdio 接口，仅盘点启动时明确配置的目录并读取回执。没有删除、迁移或固定盘通用执行工具。

## 一、源码启动

需 Python 3.10+。Windows 支持原生限定盘点，其他平台只用于协议发现与已有状态读取。状态目录和允许盘点目录必须是两个已存在、互不重叠的普通绝对目录。不得使用卷根、目录链接或重解析祖先。

从本候选检出运行，不需要安装 SDK 或修改用户配置：

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
python -B -m disk_cleanup.mcp_server --state-dir '<独立报告目录绝对路径>' --scope 'project=<获准目录绝对路径>'
```

由 MCP 客户端启动该子进程，stdin/stdout 用于协议。不要把普通终端文本写入 stdin。CLI `disk-cleanup-mcp` 是本候选新增安装入口，本轮没有执行安装或发布。

客户端配置示例，路径均需按本机授权替换，不写入个人配置文件：

```json
{
  "mcpServers": {
    "disk-cleanup": {
      "command": "<Python绝对路径>",
      "args": ["-B", "-m", "disk_cleanup.mcp_server", "--state-dir", "<报告目录绝对路径>", "--scope", "project=<获准目录绝对路径>"],
      "env": {"PYTHONPATH": "<本候选checkout绝对路径>/src"}
    }
  }
}
```

只配置本次用户要求的最小范围。未配置 scope 时仍可发现能力和读取该状态目录的旧回执，不能发起盘点。重启并重新配置才可增加范围，工具调用没有扩权入口。

## 二、Agent 调用顺序

1. 调 `get_capabilities`，核对范围、平台和扫描上限
2. 生成新的 `uuid.uuid4().hex` 等32位小写十六进制 operation_id，发送前保存到调用方任务记录
3. 调 `scan_scope`，传 `scope_id`、`operation_id`，可选 seconds（默认10，最多30）和 file_limit（默认100，最多500）
4. 读取 structuredContent.operation.status 和 report.coverage、file_details_omitted、release；partial 不等于失败，也不等于完整覆盖
5. 返回丢失时，用原 ID 调 `read_report`。重复调用原 ID 不重扫。新的一次盘点必须另用 ID，不能把未知记录视为可自动重试的执行许可

完整扫描示例参数：

```json
{"scope_id":"project","operation_id":"<调用方预先生成的32位小写hex>","seconds":10,"file_limit":100}
```

此参数用于 MCP tools/call 的 arguments，不是删除凭证。MCP 不接受 --confirm、shell 命令、任意路径或迁移计划。

## 三、状态与结果

- operation.complete / partial：已持久化的扫描结论，数据清理未运行
- operation.failed：本次扫描报错，可能留有部分报告，按 report_status 查看
- operation.unknown：未能证明持久化完成、旧记录损坏或读取失败，不自动重放
- operation.rejected：请求未被接受或记录不存在，保留传入的 operation_id；不得据此重放未知操作
- 操作工具的成功与业务错误都使用 structuredContent.operation，未知或拒绝结果带 retry_execution=false。MCP 参数或协议错误仍使用 JSON-RPC error
- report_status：available、missing 或 unverified。只有实际落盘报告与本次持久操作的 SHA-256、根路径及根身份全部匹配时才为 available 并提供 report。其他操作的报告、被改动的报告及缺少绑定证据的旧报告均为 unverified
- release.status 始终为 not_run。不能把 logical_bytes 当实际释放空间，不能据此判断文件用途、可重建性或可迁移性

历史状态不代表当前磁盘状态。重复读取同一 ID 返回历史报告，文件之后可能变化。报告缺失需另行决定是否重新扫描，工具不会自动重建。

operation.complete 表示曾持久化本次扫描完成，不保证报告之后未被改动；必须同时检查 report_status。绑定以显式状态目录中的操作记录可信为前提，不能抵御同时篡改操作记录和报告。artifacts.markdown 仅供展示，markdown_status=unverified_display_copy，不属于已校验的 JSON report。

## 四、当前交付边界

已提供模块入口、安装入口声明和本地协议往返测试。源码候选沿工作分支及面向 dev 的 PR 评审，实际固定提交和 CI 由交付回执记录。本轮未安装、注册到真实宿主或正式发布。迁移盘点候选由另一隔离切片维护，尚未接入本 MCP。原 CLI、工作台和已授权清理流程继续按各自合同使用。

产品完整 Skill 位于 [磁盘清理 Skill](../skills/disk-cleanup/SKILL.md)，设计与协议依据见 [MCP Agent 接入设计](<MCP Agent 接入设计.md>)。Knowledge 接入需审阅 [交接说明](../handoff/knowledge/采用说明.md)，本轮未改其共享工作树。
