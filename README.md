# gxp-lowcode-readonly

GXP 低代码只读诊断 MCP。服务不会执行数据库写入、画布保存或发布。Windows/macOS/Linux 本地 stdio 包含 16 个 Look 工具、5 个 CPM 快照工具、7 个开发库 Schema/可信关系工具、8 个本地源码与动作取证工具、6 个本地业务图谱工具、2 个本机交接工具、1 个 Windows 调试快照工具和 1 个本机数据库设置工具，共 46 个。公网 Streamable HTTP 8890 注册 16 个 Look 工具。关系否决和恢复、业务关系图、编辑交接及数据库设置仅在本机。

## 文档入口

| 要做什么 | 从这里开始 |
| --- | --- |
| 开发、修改契约、选择回归或评估性能 | [开发主文档](DEVELOPMENT.md)，唯一持续维护的开发入口 |
| 安装、更新或迁移到 Codex / Claude Code | [安装指南](AI-SETUP.md)；安装命令及验收以该文档为准 |
| 提问、定位、保存后复核或发布后复核 | [使用手册](GXP低代码只读排查使用手册.md) |
| 让模型按证据排查 | [技能入口](skills/gxp-lowcode-debug/SKILL.md)，只读取当前分支需要的参考文档 |
| 配置 Look / Write 数据库 | [统一设置说明](skills/gxp-lowcode-debug/references/database-settings.md) |
| 查详细契约、测量附件及历史设计 | [参考及历史资料索引](docs/README.md)，日常开发统一从开发主文档进入 |
| 启动 stdio 或部署 HTTP / systemd | 本文的[运行方式](#运行方式)与[Linux 部署](#linux-systemd-部署) |

当前插件版本以 [.codex-plugin/plugin.json](.codex-plugin/plugin.json) 为准，源码索引为 v4。CPM CLI 独立版本管理。

## 读取大配置

遵循“定位节点 → 精读相关字段 → 查看差异摘要”。过滤审计与异常追踪默认 `response_detail="summary"`，默认预算 16 KiB；按需使用完整当前页或单项续读，不自动遍历所有页。摘要、截断或预算中断不能证明证据完整。完整值、分页绑定及异常候选字段见 [诊断输出契约](skills/gxp-lowcode-debug/references/diagnostic-output.md)。

## 数据库统一设置入口

在任一插件目录运行 `python scripts/database_settings.py`（macOS/Linux 可用 `python3`），即可打开 Look/Write 共用设置窗口。地址、端口、库名统一管理，各自账户和插件专属设置保留；密码隐藏输入，仅保存在操作系统凭据库。也可以对模型说“打开数据库设置”，或明确给出要更换的地址、端口、库名，由本机 `database_settings` 工具先读取 revision，再测试并保存指定字段。未配置数据库时同样可用；失败保留原配置，旧编辑流程尚未结束时阻止切换。

只在用户要求配置时进入，不因安装或普通排查自动修改。模型不接收密码或连接串。操作说明见 [database-settings.md](skills/gxp-lowcode-debug/references/database-settings.md)。

## 排查与编辑交接、耗时观测

`export_edit_handoff(identifier, targets, change_spec, diagnosis_source, record_kind="edit_snapshot")` 默认保存 1–10 个精确节点及当前草稿的设计证据；`record_kind="diagnosis_only"` 配合 `targets=[]` 可保存尚未定位节点或没有草稿时的诊断，仍核对诊断来源。`read_edit_handoff` 支持按动作和环境筛选候选、分页续查及按 ID 读取。Write 普通启动提示同环境、同动作的少量候选，按需明确选择并通过可选 `handoff_ref` 核对复用；不继承旧会话或审批。参数和边界见 [edit-handoff.md](skills/gxp-lowcode-debug/references/edit-handoff.md)。

Look 留下问题现象、证据和已有的原因、修复建议，可通过 `change_spec.diagnosis` 保存本机节点留证；尚无根因或方案时也可保存。记录与 `handoff_ref` 均为可选，不强制交接。Write 正常使用时先检查已有相关材料，证据足够则复用，不足时自行分析或调用 Look 补证；编译、人工审批和保存后核对照常执行。旧交接包仍可读取。

每次 MCP 响应外层返回 `trace_id`、`total_elapsed_ms`、`timings`；数据库读取和交接分段计时，失败也保留耗时。不记录参数、代码或凭据到性能日志，不把计时放入业务指纹。源码更新不触发安装、升级、Codex 重启或业务保存。

### 出错或卡住时查哪里

按出错时间或 `trace_id` 查 `%LOCALAPPDATA%\GxpLowcodeReadonly\logs\incidents.jsonl`。macOS、Linux 在[运行数据目录](#本地-stdio)的 `logs/` 下；设置了 `GXP_LOWCODE_RUNTIME_ROOT` 时用该目录下的 `logs/`。HTTP 工具的日志在服务端。每行一条，时间为 UTC；当前文件达到 1 MiB 后保留上一份 `incidents.1.jsonl`。

MCP 工具抛出异常记为 `exception`，直接返回错误记为 `returned_error`。超过 30 秒未返回时先记一次 `stalled`，继续响应后记 `resumed`；慢请求不等于失败。只记录版本、进程、工具、阶段、耗时，以及可获取的异常类型和源码位置，不保存参数、查询、业务数据、异常原文或凭据。反馈问题时提供同一 `trace_id` 的记录即可。进程被强制结束、解释器完全停顿或磁盘不可写时可能没有记录。

## 一键安装与快速上手

详细前置环境与安全凭据配置见 [AI-SETUP.md](AI-SETUP.md)。

- **Codex 平台**：
  ```powershell
  python .\scripts\install_codex_plugin.py    # macOS/Linux: python3 ./scripts/install_codex_plugin.py
  ```
- **Claude Code 平台**：
  ```powershell
  python .\scripts\install_claude.py          # macOS/Linux: python3 ./scripts/install_claude.py
  ```

## 本地自检

在仓库根目录执行（PowerShell、Windows Git Bash、Linux/macOS 终端通用；只有 `python3` 时替换命令名）：

```bash
python scripts/run_tests.py
python scripts/run_tests.py -p test_local_entrypoints.py -v
python scripts/install_claude.py --verify-only
```

- 测试入口优先选择已安装的 Look 虚拟环境，遵循 `GXP_LOWCODE_RUNTIME_ROOT`；不存在时使用当前 Python。不会安装依赖或修改插件配置。当前 Python 必须已具备 `requirements.txt` 依赖，可用 `--current-python` 显式指定。
- 自动设置模块路径并发现测试，不需要 `pytest` 或手工设置 `PYTHONPATH`。无匹配测试、导入错误或断言失败均返回非零退出码。测试数量、耗时以实际输出为准。
- 默认跳过真实数据库测试，即使外部设置了 `GXP_LIVE_TEST=1`；只有显式传入 `--live` 才启用在线只读检查。
- Claude 安装默认验证 MCP，`--verify` 显式启用，`--no-verify` 跳过；`--verify-only` 只验证，不安装、不改配置。`--verify-timeout 15` 设置协议交互超时，另预留最多 15 秒清理子进程。
- 自检通过实际 `scripts/start_mcp.mjs` 启动服务，执行 `initialize`、`ping`、`tools/list`，要求 46 个不重名工具。失败返回非零退出码。业务功能和数据库连接需另行验证。
- Windows 使用目录联接，Linux/macOS 使用目录软链接。相同链接重复安装保持不变；仅替换已有链接，遇到真实文件或目录会报错并保留内容，请先手工确认并迁移冲突目录。

## 本地业务关系网与数据流转图

每次排查贡献已确认实体、事实和完整证据支持集合；不同案例通过稳定共享实体自动融合。业务关系网和数据流转图使用同一份 SQLite，保留真实循环与合法孤立实体，不靠猜连边让全图连通。

- search_business_logic_graph：兼容旧案例检索；历史必须核对当前发布／证据。
- upsert_business_logic_graph：兼容 v2，同时接受 format_version=3；事务去重融合，返回新增、复用、更新、待复核数量。
- invalidate_business_logic_graph：撤销一个案例的支持，保留其他独立有效支持与历史。
- get_business_graph：统一 ID 的邻域、业务／数据投影、目录开关、证据与 Mermaid。
- trace_business_data_flow：字段上／下游或有向起终点路径，带条件、映射、粒度和逐边证据。
- analyze_business_graph：分量、循环、SCC 收缩视图、边界、缺口及已知目录覆盖。截断分析不制造假孤岛。

存储位于 Windows %LOCALAPPDATA%/GxpLowcodeReadonly/business-graph.sqlite3，其他系统沿用数据目录，支持 GXP_LOWCODE_RUNTIME_ROOT。启用外键／WAL／5 秒锁等待。首次初始化按指纹导入现有 JSON 和 .legacy-v1.json，原文件不动、不双写；旧表／字段没有明确数据源和 Schema 时保留待消歧，不补造身份。

邻域默认 2、最多 5 跳，200 节点／400 边／256 KiB；路径默认 8、最多 20 跳／5 条，完整支持集合不可切半。显式共享 request_id 的目录补查最多 3 次／1 跳／30 秒，仅使用已有新鲜 CPM、Schema、源码，不查询业务行、不全量刷新、不递归。缺证据保留任务，不影响正常报告。

不保存凭据、业务记录值、完整参数、SQL／源码正文或完整 C#；不写业务库或平台设计。图缓存失败继续只读排查。六个图工具只在本地 stdio，HTTP 保持 16 工具。覆盖率只针对声明 scope 与已知目录，不意味着未知全平台取证完成。

字段与门禁见[图谱契约](docs/business-logic-graph-contract.md)和[技能图谱流程](skills/gxp-lowcode-debug/references/business-logic-graph.md)。整案替换必须读取精确案例的完整快照并绑定并发令牌，不能用邻域或截断结果拼整案。脱敏协议验收：`python scripts/verify_business_graph_stdio.py`，仅向临时缓存写夹具。

## CPM 本地快照定位

CPM 快照补充页面全貌、菜单、组件、模型、数据集、字典、事件、审批流程、接口和公共动作定位；Look 当前发布副本、画布节点、生成 C#、历史异常和业务记录仍是运行结论的权威证据。

- `cpm_snapshot_status()`：查看成功检查时间、CLI 版本、刷新错误和 90 分钟 TTL。
- `refresh_cpm_snapshot(force=true, page_identifier=null)`：重新拉取已保存的表单开发草稿，无需发布，默认跳过缓存；完整草稿基线存在时可安全更新单页。尚未保存的设计器改动不可拉取。
- `search_platform_snapshot(...)`：在本地快照中有界搜索平台资源。
- `inspect_page_snapshot(...)`：按 Route/Id/OutId 检查本地页面结构、绑定和规则文件。指定 `source="live_draft"` 可使用当前项目已存在的 CPM 会话读取精确页面的草稿摘要。
- `get_cpm_knowledge(...)`：只读快照中 `cpm-platform` 技能的一个白名单主题。

默认查询直接读取本地。过期候选会附刷新时间和状态。显式刷新在临时副本完成后才原子换入，失败时保留旧快照。同一范围重复刷新返回当前状态。`evidence_binding` 可作为后续页面、动作和记录取证的 `expected_binding`。

## 开发库 Schema 快照与可信关系

本地 Schema 快照在需要关系证据且快照缺失或过期时刷新，读取 `information_schema` 中的表、字段、备注、索引与约束。关系判断先由 Codex 结合任务语义和 Schema 证据提出、解释并筛选候选；当 Codex 无法形成明确且可验证的结论时，回退到脚本候选生成，再由数据库聚合验证。逻辑关系只有在目标键唯一、字段类型兼容、至少 20 个不同非空来源键且开发库全量匹配率为 100% 时进入可信图谱。验证仅保存计数，不保存或上传业务值。刷新失败保留上次成功结果，非强制刷新在 60 秒内不会重试。

- `schema_snapshot_status()`：查看刷新时间、Schema 指纹、关系数量和策略 revision。
- `refresh_schema_snapshot(force=false)`：刷新本地 Schema 与全量验证关系。
- `search_database_schema(...)`：按名称、备注查找表和字段。优先读当前索引；缺失、过期或旧版时限定 5 秒 SQL 查询预算，只读元数据，不触发全库刷新。查询失败时可返回标记为不完整的旧索引结果。
- `describe_table(table=...)` / `inspect_table_schema(...)`：已知表名且只需字段和索引时直接查单表；需要完整结构和关系证据时查 Schema 快照。
- `resolve_table_relation(...)`：关系不新鲜、歧义或冲突时实时查开发库；结果不回写每日快照。
- `reject_table_relation(...)`：用户明确确认关系错误时写入本机持久否决。
- `restore_table_relation(...)`：恢复一个已否决 relation ID，并强制重新验证。

否决、恢复版本和审计保存在系统数据目录的 `GxpLowcodeReadonly/relation-policy-local.json`，不再访问策略服务器或跨电脑同步。首次使用会一次性导入本机已有、同 scope 的 `relation-policy-cache.json`，保留该缓存文件；不会下载服务器历史。旧配置中的 `policy_url` 被忽略，重新保存配置时移除。可选配置本地 scope：

```powershell
./scripts/configure_schema.ps1 --scope DEV_DB_SCOPE
```

本地 scope 自动创建，无需部署策略服务。已有服务器历史文件不会由客户端删除。

## 可信门禁与兼容升级

- 源码索引 v4 自动按需重建；每层记录实际解析字节的 SHA-256，与 generation 原子发布。即时读取验证并复用同一份字节；旧 layer、仓库歧义、源文件变化或索引代次冲突返回明确状态，健康 layer 的结果保留。
- 前端请求通过词法边界与函数作用域解析；后端通过全限定符号、签名和接收类型连接，保留包装器不确定性与未解析调用。
- 自动关系要求同组候选验证完整；超时、异常、截断均不等同于排除候选。显式目标验证通过返回 `verification_scope=explicit_target`。
- 本地记录保留逐关系恢复版本；恢复会使本机旧验证及同组候选的旧唯一性失效。切换前的关系验证按需重验，表结构缓存保留。
- 安装器更新客户端后即可使用本地记录，无需连接或升级策略服务器。

现行协议见[源码证据](skills/gxp-lowcode-debug/references/source-code-evidence.md)与[平台定位](skills/gxp-lowcode-debug/references/platform-map.md)；[旧修复契约](docs/optimization-repair-contract.md)保留早期索引及远程策略协议的历史设计。

## 页面与组件定位

- `search_pages(query, limit=20)`：先按 Route/Id/OutId、中文显示名精确或包含匹配；无结果时只在命中中文二元词的有界候选中排序，不读取整个应用页面列表。
- `list_page_actions(page_identifier, limit=50)`：接收精确 Route、Id 或 OutId，列出页面全部未删除表单动作及 code、RefId、显示名称。
- `inspect_component_filters(identifier, component, ...)`：聚合同一组件跨分组的全部 `DataFilter` 写入点，返回执行阶段、完整过滤事实、父级分支和相邻节点；不返回生成 C#。

`inspect_action` 为每个命中节点增量返回最小 `control_flow` 配对元数据。`inspect_control_flow(identifier, ...)` 先解析完整动作分组，再按节点或范围裁剪最小完整控制块，可返回结构化块、文本树、控制流 Mermaid、数据依赖 Mermaid，以及最多 20 个命名场景的三态静态路径。它覆盖 IF/ElseIf/Else、循环和 Try/Catch/Finally；结构漂移、孤立分支、闭合错误或未知插件块会显式返回 `valid | partial | invalid`，不会把不完整窗口伪装成确定配对。

排查“重复申请为什么又建任务”时，给同一完整分组传入正常与异常的 `scenarios`，用 `expected_paths` 指定已确认的分支或写入预期。`path_comparison` 会指出第一个不符合预期的检查点和决定它的条件、早退或覆盖位置。若同一状态判断了两次，用 `variable_changes` 确认中间有没有赋值，不能把入口值一直套用到末尾。见[输入示例和证据边界](skills/gxp-lowcode-debug/references/branch-verification.md#按预期检查点定位差异)。

`inspect_action` 默认 `include_generated_csharp=false`，新增 `max_nodes=20`。传入 `terms` 不再隐式搜索生成 C#；旧调用方必须显式传 `include_generated_csharp=true`。精确 `csharp_line` 不受该默认值影响。节点超过 `max_nodes`、生成 C# 超过 20 处或完整参数命中超过 10 个节点时，响应返回截断/缩小范围元数据。

## 命中驱动源码排查

`diagnose_codex_input`、`inspect_action`、`inspect_component_filters` 和 `trace_dynamic_exception` 会增量返回不超过 4 KB 的 `source_hints`。它只包含动作、设计、组件、API、Service/Controller、精确词和组合词等逻辑锚点，不读取本机源码，也不会绕过生成 C# 的显式开关。

- 组件身份建议前端层；普通字段名或表名不会单独触发源码扫描。
- API Route、Service/Controller 或真实 `GxP2.*` 后端栈建议后端层。
- `CallAction`/`CallPublicAction` 只建议继续追踪低代码动作。
- 动态生成类名不会进入本地源码关键词。

Skill 仅在低代码证据不足且 `source_hints.candidate_layers` 非空时使用本地源码能力。默认同时保留 F/G 两套仓库候选，多个不同 commit/remote 的副本要求显式 preferred；不会向其他目录扩散。

- `source_repository_status()` / `refresh_source_index(force=false)`：查看候选 Git 身份并原子刷新本地元数据索引。
- `inspect_component_source(...)`：检查组件 designer、runtime、API、注册、模型与过滤契约。
- `trace_api_contract(...)`：串联前端调用、组合 Route、Controller、DTO 和 Service；外部包装器未知时返回 `wrapper_unresolved`。
- `trace_backend_call_chain(...)`：从 Controller/Service/异常栈追踪有源码证据的调用边和异常流。
- `inspect_dataset_usage(...)`：区分数据集定义、发布引用与不影响运行的草稿引用。
- `audit_action_writers(table, field, ...)`：按精确表字段发现直接映射和可静态证明的字典写入，返回动作、分组、节点、父条件和可复用的版本固定批读参数。项目刷新会生成发布写入索引。已知动作或页面时可以直接限定范围，草稿须指定精确范围。项目范围覆盖以刷新时刻为准，命中项再实读校验当前副本。
- `trace_component_filter_contract(...)`：核对 DataFilter 到前后端过滤字段的历史命名反转。

索引位于系统数据目录的 `GxpLowcodeReadonly/source-index/`，只保存路径、符号、路由、DTO、组件契约和调用边，不保存源码正文。兼容脚本 `skills/gxp-lowcode-debug/scripts/search_source_evidence.py` 只用于结构化工具未覆盖的窄检索。

额外仓库或 preferred 配置：

```powershell
./scripts/configure_source_repositories.ps1 --frontend F:\cpm\gxp2.components --frontend G:\hoyi\updateComponents\gxp2.components --preferred-frontend F:\cpm\gxp2.components --backend F:\cpm\gxp2.web --backend G:\hoyi\updateWeb\gxp2.web --preferred-backend F:\cpm\gxp2.web
```

## 运行方式

### 本地 stdio

Windows 本地注册见 [.mcp.json](.mcp.json)。首次使用：

```powershell
./scripts/setup.ps1
./scripts/configure_connection.ps1
./scripts/configure_cpm.ps1
./scripts/start_mcp.ps1
```

数据库元数据默认保存到 `%APPDATA%/GxpLowcodeReadonly/database.json`，密码保存到 Windows Credential Manager，不进入插件目录。

新电脑或 macOS/Linux 使用时，让 Codex 完整读取根目录 `AI-SETUP.md`，然后执行跨平台安装器：Windows 使用 `python scripts/install_codex_plugin.py`，macOS/Linux 使用 `python3 scripts/install_codex_plugin.py`。安装器会建立独立本地 marketplace、安装插件和运行环境；安装后必须新建 Codex 会话。凭据不随仓库迁移，需在新电脑的操作系统钥匙串中重新隐藏输入。

CPM 独立配置保存到 `%APPDATA%/GxpLowcodeReadonly/cpm.json`，不修改 `database.json`。版本化 CLI 安装到 `%LOCALAPPDATA%/GxpLowcodeReadonly/cpm-cli/0.3.1`，快照固定在 `%LOCALAPPDATA%/GxpLowcodeReadonly/cpm-snapshot`。`configure_cpm.ps1` 隐藏输入平台密码，保存凭据后执行首次登录和全量快照；需要有效平台地址、账号和密码才能完成真实验收。

手动拉取使用 Look 的安全包装命令（默认强制刷新，不需要传密码）：

```powershell
./scripts/pull_cpm.ps1                         # 强制全量拉取
./scripts/pull_cpm.ps1 -Page <Route或Id或OutId> # 强制单页拉取
./scripts/pull_cpm.ps1 -IfStale                # 仅超过配置 TTL 时拉取
./scripts/pull_cpm.ps1 -Json                   # 完整 JSON 报告
```

`setup.ps1` 同时在当前用户 PATH 中安装全局 `cpm` 命令，任意目录可运行：

```powershell
cpm status
cpm whoami                         # 轻量在线验证缓存 token
cpm pull
cpm pull --page <Route或Id或OutId>
cpm pull --if-stale
cpm pull --json
cpm --version
```

macOS/Linux 对应入口为 `sh scripts/setup.sh`、`sh scripts/configure_cpm.sh`、`sh scripts/configure_connection.sh` 和 `sh scripts/pull_cpm.sh`。运行数据使用 macOS `~/Library/Application Support/GxpLowcodeReadonly` 或 Linux `${XDG_DATA_HOME:-~/.local/share}/GxpLowcodeReadonly`，配置使用系统标准配置目录；密码只进入 macOS Keychain 或 Linux Secret Service，不提供明文回退。

### Streamable HTTP

[mcp/http_server.py](mcp/http_server.py) 默认监听 `0.0.0.0:8890`，MCP 路径为 `/mcp`：

```bash
python mcp/http_server.py
```

可通过 `GXP_LOWCODE_HTTP_HOST` 和 `GXP_LOWCODE_HTTP_PORT` 覆盖监听地址。当前 ActionDesign 浏览器配置固定为：

```text
id=gxp-lowcode-readonly
transport=streamable_http
url=http://43.135.137.212:8890/mcp
headers={}
timeoutSeconds=30
sseReadTimeoutSeconds=120
enabled=true
```

HTTP 服务只允许精确 Origin `http://cpm.gxp2.com` 与 `https://cpm.gxp2.com`，允许 `POST/GET/DELETE/OPTIONS` 和 MCP Session/Protocol Header，并暴露 `Mcp-Session-Id`。浏览器直接执行 `initialize → notifications/initialized → tools/list → tools/call`，不经过 Gateway MCP 代理。

该 HTTP 入口按当前产品决策不配置 MCP 身份认证。它一旦暴露公网，任何能直接访问端口的客户端都可能调用只读查询工具；精确 CORS 不是身份认证。部署时必须继续使用专用只读数据库账号、网络白名单、最小公网端口和服务端查询限制。

## Linux systemd 部署

[deploy/gxp-lowcode-readonly-http.service](deploy/gxp-lowcode-readonly-http.service) 使用 systemd credential 注入数据库密码：

```text
GXP_LOWCODE_CONFIG=/home/ubuntu/gxp-lowcode-readonly/database.json
GXP_LOWCODE_DB_PASSWORD_FILE=%d/db-password
LoadCredential=db-password:/etc/gxp-lowcode-readonly/db-password
```

`database.json` 只保存 host、port、database、user 和超时等非密码配置。密码不得进入浏览器 MCP Header、Gateway 配置、日志、Prompt、Trace 或 checkpoint。

## 只读边界

- 优先使用结构化工具定位动作、版本、画布、表结构和窄条件记录；`readonly_sql` 只在结构化工具无法表达时使用。
- SQL 仅允许单条 AST 校验后的只读语句，禁止跨库、危险节点和危险函数。
- 数据库会话设置执行超时，查询结果有行数和大小上限；`get_records` 强制窄条件和有界 `limit`。
- MCP 无数据库写入、动作 JSON 修改、保存、发布或历史版本修改工具。

## 验收边界

本机 `initialize/tools/list` 成功只证明服务进程可用。真实浏览器验收还要求：

1. 腾讯云安全组允许所需来源访问 TCP 8890。
2. 数据库白名单/ACL 允许服务主机 `43.135.137.212` 使用专用只读账号连接。
3. CPM 页面 Network 中请求直达 `43.135.137.212:8890/mcp`，完成 Session、CORS 和至少一次真实只读工具调用。

历史服务器验收曾列出 11 个工具。当前本地 stdio 定义为 46 个工具，HTTP MCP 入口注册 16 个 Look 工具。关系否决记录、开发库 Schema 快照、源码索引、动作写入索引、业务关系图及数据库设置均留在本地。
