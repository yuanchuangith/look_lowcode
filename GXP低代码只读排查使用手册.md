# GXP 低代码只读排查使用手册

适用插件：`gxp-lowcode-readonly`  
适用 Skill：`gxp-lowcode-debug`  
文档对应版本：`Look 0.5.4（Windows/macOS/Linux 本地 stdio，44 个工具）`；`CPM CLI 0.3.1` 为独立版本。

安装和更新见 [AI-SETUP.md](AI-SETUP.md)；模型执行规则见 [SKILL.md](skills/gxp-lowcode-debug/SKILL.md)；契约、验收及历史报告见[文档索引](docs/README.md)。本手册面向使用者，详细工具字段以技能参考及当前工具 schema 为准。

## 1. 用途

本 Skill 用于只读排查 GXP 低代码的页面、动作、草稿/发布副本、画布节点、字段映射、组件过滤、生成 C# 和业务数据证据。

适合以下问题：

- 通过页面或流程中文名称反查表单动作。
- 公共动作、表单动作的 code、RefId 或显示名称定位。
- 试卷下拉可以选择全部、没有可选值或值被清空。
- `DataFilter` 被初始化、默认值或后续字段事件覆盖。
- 草稿已经保存但运行结果没有变化。

- 动态 C# 异常、字段映射或画布节点定位。
- 跨动作字段的创建、读取、更新和保留生命周期排查。
- 低代码配置正确但组件运行异常，需要按 MCP 命中只读查看前端组件实现。
- API、Controller、Service 或后端异常栈已有精确锚点，需要按需查看后端源码。

不适用于：

- 修改业务数据、数据库结构或 ActionDesign JSON。
- 保存草稿、发布动作或修改历史版本。
- 常规功能开发和纯前端组件样式问题。
- 绕过审批执行任何数据库写入。

## 2. 快速调用

推荐直接提供当前现象、期望规则和无匹配行为：

- **Codex 会话开头添加**：`[$gxp-lowcode-readonly:gxp-lowcode-debug]`
- **Claude Code 会话**：直接输入 `/gxp-lowcode-debug` 或在提问中描述低代码排查

```text
当前现象：<用户实际看到的结果>
期望规则：<允许选择或写入的值>
无匹配时行为：<为空且不可选择 / 允许全部 / 尚未确认>

涉及页面或流程：<页面名称>
动作 code/RefId：<已知时填写>
组件或字段：<已知时填写>
发生时间和记录 ID：<排查运行样本时填写>

请只读排查，不修改业务数据、设计或草稿；区分当前草稿、当前发布和历史发布，说明结论适用的环境及版本。
```

如果信息不完整，也可以直接粘贴用户原话、动作编号或完整异常栈。Skill 会先定位候选，但在三项业务规则未确认前只报告当前配置，不判断配置正确或错误。

## 3. 核心原则

### 3.1 先锁定业务规则极性

“现在可以选择全部”可能是故障现象，也可能是业务期望，必须先区分：

```text
当前现象：用户实际看到什么
期望规则：哪些值允许被选择
无匹配时行为：为空且不可选择 / 允许全部 / 尚未确认
```

用户纠正规则后，只重算结论，不重复搜索已经确认的页面、动作和节点。

### 3.2 复用会话锚点

已经确认的 action code、RefId、页面 Route、分组、组件 key 和业务不变量都属于会话锚点。除非动作身份或设计版本可能变化，否则后续追问应直接复用。

### 3.3 分两阶段读取

第一阶段只定位页面、动作、分组、节点和紧凑 `facts`：

```text
include_params=false
include_generated_csharp=false
```

第二阶段必须先缩小到分组、节点 Key 或不超过 10 个节点的画布范围，才读取完整 `paramsValue`。只有异常栈给出精确 C# 行，或节点事实仍不足时，才读取生成 C#。

过滤审计和异常追踪默认返回摘要（`response_detail="summary"`，默认 16 KiB）。只续读当前问题需要的页或字段；显式 `full` 仍受当前页预算约束，不自动遍历全部分页。游标绑定查询及证据版本，证据变化后重新定位。完整参数、超大单项续读及异常候选 `runtime_published_candidates` 见[诊断输出契约](skills/gxp-lowcode-debug/references/diagnostic-output.md)。

### 3.4 区分草稿和发布

- 草稿副本可编辑，保存草稿不影响运行。
- 发布副本是运行副本，只有发布才更新运行配置。
- “已同步”只表示当前草稿与发布副本内容相同，不表示逻辑正确或已经运行验证。
- 历史发布是过去运行过的快照；排查历史异常时不能把当前草稿当作运行证据。

每次版本复核都应明确输出：

```text
发布同步状态：已同步 / 存在未发布草稿改动 / 当前副本缺失
运行副本：发布副本
草稿修改是否影响运行：否
```

### 3.5 先命中，再按需查看源码

四个诊断接口会返回紧凑 `source_hints`。只有低代码证据不足且其中出现明确层级和关键词时才读源码：

- 组件 type/key/model key → `inspect_component_source`。
- API Route 或跨端请求字段 → `trace_api_contract`。
- Controller、Service、方法或真实后端栈 → `trace_backend_call_chain`。
- 数据集影响面 → `inspect_dataset_usage`；DataFilter 前后端契约 → `trace_component_filter_contract`。
- 同时命中请求构造与接收字段 → 先前端、再后端。
- 只有字段、表名、`CallAction` 或动态类名 → 不扫源码，继续低代码链路。
- 没有源码锚点但缺真实交互 → 升级浏览器运行取证。

默认保留 F/G 两套只读仓库路径；`source_repository_status` 返回实际选择的 path、branch、commit 和 dirty 数量。索引仅保存结构元数据。受限脚本 `search_source_evidence.py` 只作为结构化工具未覆盖时的窄检索，不构建、不修改、不自动扩大目录。

## 4. 标准排查流程

1. 页面全貌、菜单、组件、模型、流程或接口问题先用 `search_platform_snapshot`；已知页面 Route/Id/OutId 时直接用 `inspect_page_snapshot`。CPM 结果标记为候选证据。
2. 将用户原始输入完整交给 `diagnose_codex_input`，异常栈不要预先改写。
3. 有页面或流程名称时，用 Look 的 `search_pages` 定位当前页面 Route、Id 或 OutId，再用 `list_page_actions` 枚举页面动作。
4. 有动作 code/RefId 时使用 `resolve_action`；只有中文业务名称或精确标识未命中时使用 `search_actions`。
5. 用 `get_design_versions` 读取当前草稿与发布；只有历史异常才加载发布历史。
6. 用 `inspect_action` 做第一阶段紧凑定位，缩小范围后再读取完整参数。
7. 两层嵌套或涉及 Else/ElseIf/结束节点归属时，用 `inspect_control_flow` 读取完整闭合块、文本树和最小场景矩阵；`structure_status` 非 `valid` 时不判逻辑 Bug。
8. 下拉、过滤、值被清空或覆盖问题必须使用 `inspect_component_filters`，审计同一组件的全部 `DataFilter` 写入点。
9. 表、字段或关系问题先用 `search_database_schema` 与 `inspect_table_schema`；关系过期、歧义或与当前证据冲突时，用 `resolve_table_relation(..., force_live=true)` 实时验证。具体业务数据仍先 `describe_table`，再用 `get_records` 进行索引等值、小列集、小数量查询。
10. 沿 `CallAction`、`CallPublicAction` 追踪到最终数据动作、显式返回或首个异常点，再形成结论和画布修改方案。

## 5. MCP 工具

本地 Windows/macOS/Linux stdio 共 44 个工具；公网 HTTP MCP 仅注册 16 个 Look 工具。本地另有 CPM、Schema、源码、图谱、诊断留证和数据库设置能力。

| 分类 | 工具 | 用途 |
| --- | --- | --- |
| 连接 | `connection_status` | 检查外部配置和只读数据库连接。 |
| 输入路由 | `diagnose_codex_input` | 解析自然语言、动作标识、页面语义或异常栈并推荐下一步。 |
| 页面定位 | `search_pages` | 按 Route、Id、OutId、中文名称或受限中文相似度查找页面。 |
| 页面动作 | `list_page_actions` | 枚举一个精确页面的全部有效表单动作。 |
| 动作搜索 | `search_actions` | 按中文名称、code 或 RefId 搜索公共/表单动作。 |
| 动作解析 | `resolve_action` | 精确解析动作 code/RefId，必要时回退名称搜索。 |
| 版本读取 | `get_design_versions` | 读取当前草稿与当前发布的版本摘要；仅在需要历史证据时显式加载历史快照。 |
| 版本对比 | `compare_designs` | 比较当前发布与草稿的内容、控制流配对和结构有效性变化。 |
| 画布检查 | `inspect_action` | 返回有界节点事实、必要参数和按需生成 C# 证据。 |
| 控制流检查 | `inspect_control_flow` | 返回完整控制块、文本树、控制流/依赖 Mermaid 和三态场景矩阵。 |
| 过滤审计 | `inspect_component_filters` | 汇总同一组件跨分组、跨阶段的全部过滤写入点。 |
| 条件验证 | `evaluate_node_predicate` | 使用给定记录验证一个画布节点条件中的字面量部分。 |
| 异常追踪 | `trace_dynamic_exception` | 将动态 C# 异常行映射到发布时间、动作和候选画布节点。 |
| 表结构 | `describe_table` | 在读取业务表前返回字段和索引。 |
| 业务记录 | `get_records` | 使用结构化、窄条件和硬限制读取业务记录。 |
| 受控 SQL | `readonly_sql` | 结构化工具无法表达时执行一条 AST 校验的只读 SQL。 |
| CPM 状态（仅本地） | `cpm_snapshot_status` | 查看快照成功检查时间、CLI 版本、TTL 与 failures。 |
| CPM 刷新（仅本地） | `refresh_cpm_snapshot` | 强制或按需刷新本地快照；不写平台。 |
| CPM 搜索（仅本地） | `search_platform_snapshot` | 有界搜索页面、菜单、组件、模型、流程、接口等候选。 |
| CPM 页面（仅本地） | `inspect_page_snapshot` | 按 Route/Id/OutId 查看页面结构、绑定和规则文件。 |
| CPM 知识（仅本地） | `get_cpm_knowledge` | 按白名单读取一个组件、元件或平台专题。 |
| Schema 状态（仅本地） | `schema_snapshot_status` | 查看每日快照、Schema 指纹、可信关系和策略 revision。 |
| Schema 刷新（仅本地） | `refresh_schema_snapshot` | 读取开发库元数据并全量验证候选关系。 |
| Schema 搜索（仅本地） | `search_database_schema` | 按表名、字段名和备注有界搜索。 |
| Schema 表详情（仅本地） | `inspect_table_schema` | 返回表、字段、索引、约束和当前可信关系。 |
| 关系解析（仅本地） | `resolve_table_relation` | 按策略、快照新鲜度和实时数据库验证解析关系。 |
| 关系否决（仅本地） | `reject_table_relation` | 用户明确确认错误后将 opaque relation ID 和原因保存在本机。 |
| 关系恢复（仅本地） | `restore_table_relation` | 恢复永久否决，随后重新进行数据验证。 |
| 源码仓库状态（仅本地） | `source_repository_status` | 查看 F/G/自定义候选、Git 身份和索引新鲜度。 |
| 源码索引刷新（仅本地） | `refresh_source_index` | 原子刷新本地结构索引，不写源码仓库。 |
| 组件源码（仅本地） | `inspect_component_source` | 返回组件 designer/runtime/API、注册、模型与过滤锚点。 |
| API 契约（仅本地） | `trace_api_contract` | 串联前端调用、ASP.NET Route、DTO 和 Service。 |
| 后端调用链（仅本地） | `trace_backend_call_chain` | 从符号或真实栈追踪调用、实现、数据访问和异常流。 |
| 数据集影响面（仅本地） | `inspect_dataset_usage` | 区分定义、发布引用、工作台引用和草稿引用。 |
| 组件过滤契约（仅本地） | `trace_component_filter_contract` | 核对 DataFilter 历史命名反转与后端 DTO 字段。 |
| 图谱检索（仅本地） | `search_business_logic_graph` | 检索历史案例；运行结论仍需核对当前证据。 |
| 图谱维护（仅本地） | `upsert_business_logic_graph` / `invalidate_business_logic_graph` | 合并已确认的 metadata-only 支持，或撤销指定案例支持。 |
| 图谱查询（仅本地） | `get_business_graph` / `trace_business_data_flow` / `analyze_business_graph` | 邻域、数据路径及有界结构分析；中断不宣称完整或全局孤岛。 |
| 诊断留证（仅本地） | `export_edit_handoff` / `read_edit_handoff` | 可选保存和读取本机诊断；不继承编辑会话或审批。 |
| 统一设置（仅本地） | `database_settings` | 仅按用户明确要求读取非敏感设置或打开配置窗口。 |

### CPM 配置和刷新

```powershell
./scripts/setup.ps1
./scripts/configure_cpm.ps1
```

- 配置：`%APPDATA%\GxpLowcodeReadonly\cpm.json`，与 `database.json` 独立。
- 密码：Windows Credential Manager 目标 `Codex.GxpLowcodeReadonly.Cpm`，不进入参数、JSON 或日志。
- 快照：`%LOCALAPPDATA%\GxpLowcodeReadonly\cpm-snapshot`。
- 默认 TTL：5400 秒（90 分钟），以实际配置为准；单次刷新超时：300 秒。
- 首次、全局搜索或基线缺失执行全量刷新；精确页面在完整基线上执行单页刷新。
- 超时或失败保留旧快照。`manifest.pulledAt` 表示内容最后变化时间，TTL 使用外部状态中的成功检查时间。

诊断输出单独列出 `CPM快照` 证据层和刷新时间。当前发布配置、运行行为或业务数据结论必须再由 Look live DB 复核；数据库不可用时只能报告“快照候选，当前发布未确认”。

命令行手动拉取：`./scripts/pull_cpm.ps1`；指定页面使用 `-Page <Route或Id或OutId>`，只在过期时刷新使用 `-IfStale`。

执行 `setup.ps1` 后也可在任意目录使用全局命令：`cpm status`、`cpm whoami`（在线验证 token）、`cpm pull`、`cpm pull --page <Route或Id或OutId>`、`cpm pull --if-stale`。

### Schema 快照和本机关系否决

- Schema 与关系明细只保存在本地系统数据目录，TTL 为 86400 秒。
- 推断关系要求目标唯一键、兼容字段类型、至少 20 个不同非空来源键以及 100% 全量匹配。
- 否决、恢复版本和审计只保存在本机 `relation-policy-local.json`，不上传服务器或跨电脑同步。
- 每次使用推断关系前读取本机否决记录；文件无法读取时只展示数据库声明外键。
- 用户明确指出关系错误时保存本机持久否决，次日刷新会在查询数据前跳过该关系；恢复后重新验证。首次使用只导入本机已有的同 scope 旧缓存，不下载服务器历史。
- 快照关系过期、歧义或与故障证据冲突时实时查询开发库，实时结果不写回快照。

新电脑可让 Codex 完整读取根目录 `AI-SETUP.md` 后执行 `scripts/install_codex_plugin.py`。macOS/Linux 使用对应 `.sh` 入口；快照分别位于 `~/Library/Application Support/GxpLowcodeReadonly/cpm-snapshot` 或 `${XDG_DATA_HOME:-~/.local/share}/GxpLowcodeReadonly/cpm-snapshot`，密码保存到 macOS Keychain 或 Linux Secret Service。

### `inspect_action` 限流规则

- 默认 `include_generated_csharp=false`。
- 传入 `terms` 不代表允许返回生成 C#。
- 默认 `max_nodes=20`，超限时返回截断信息和缩小范围建议。
- `include_params=true` 命中超过 10 个节点时只返回紧凑预览，不返回大块参数。
- 生成 C# 搜索结果最多返回 20 处。
- 传入精确 `csharp_line` 时仍可返回该行上下文。

## 6. 组件过滤回归用例

> 本节只演示如何表达“当前现象、期望规则、无匹配行为”，不固化任何页面、动作、组件或字段组合。具体约束必须从当前对话和当前发布设计中提取。

### 推荐提问

```text
[$gxp-lowcode-readonly:gxp-lowcode-debug]

当前现象：<哪些页面或交互中，组件实际显示了什么>
期望规则：<只允许选择满足哪些关联字段、状态和范围条件的数据>
无匹配时行为：<空集合 / 允许全部 / 保留原值 / 其他已确认行为>

请先定位当前页面对应的表单动作和目标组件，再检查该组件的全部 DataFilter 写入点，确认初始化、默认值、字段变更和事件绑定是否存在后写入覆盖。如果期望规则未说清，只报当前配置，不判定正确性。只读排查，不修改或发布。
```

### 定位范围

- 只有页面或流程名称时，先用 `search_pages` 定位 Route/Id/OutId，再用 `list_page_actions` 枚举表单动作。
- 按当前命中结果记录 action code、RefId、分组和组件 key；这些只是本次会话锚点，不是其他问题的默认值。
- 最终结论必须来自当前发布副本中该组件的全部过滤写入点，不能只看单个初始化节点。

### 必须回答的验收问题

- 用户点名的每个页面是否都定位到正确 Route 和表单动作。
- 同一目标组件共有多少个过滤写入点，是否覆盖全部分组和执行阶段。
- 父级 IF/Else 条件是否与用户实际操作路径一致。
- 哪个可达的后写入节点最终决定候选范围。
- 最终过滤是否同时满足用户本次确认的全部关联字段、运算符、状态和范围条件。
- 找不到对应关系时是否得到空集合，还是因过滤缺失退化为全部候选。
- 当前结论属于静态发布设计验证，还是已经完成真实页面运行验收。

## 7. 其他常用提问模板

### 保存草稿后复核

```text
[$gxp-lowcode-readonly:gxp-lowcode-debug]
动作：<code 或 RefId>
我已经保存草稿。请先确认这个平台对象的保存是否会立即影响运行，再检查当前运行实际读取的配置和目标节点。如果 ActionDesign 存在独立草稿与发布副本，请在同一轮分别核对目标内容并报告差异；不要发布。
```

### 发布后复核

```text
[$gxp-lowcode-readonly:gxp-lowcode-debug]
动作：<code 或 RefId>
我已经发布。请重读当前发布副本，核对目标节点和草稿/发布同步状态，并区分静态验证与运行验证。
```

### 动态异常追踪

```text
[$gxp-lowcode-readonly:gxp-lowcode-debug]
异常发生时间：<时间>
完整异常栈：
<原样粘贴异常栈>

请按异常时间选择当时运行的发布快照，定位生成 C# 行和候选画布节点。
```

## 8. 诊断输出要求

诊断回答第一行直接给结论：

```text
问题1：<一句话结论>
```

每个位置都应完整给出：

```text
位置1
动作：<code>／<显示名称>
RefId：<RefId>
分组：<显示名称>／<group_key>
画布行／索引：<1-based 行>／<0-based 索引>
节点：<node_key>／<显示名称>
类型：<节点类型>
上一节点：<显示名称>
下一节点：<显示名称>
当前：<完整条件、映射或过滤事实>
生成 C#：<精确行 / 候选行 / 未读取>
```

随后按证据补充失败机制、只读数据、下游约束、画布修改、生命周期保留项和验证状态。没有证据的段落应省略，不写“同上”。

修改步骤不能只使用内部 Key 指路，必须同时提供动作显示名称、分组显示名称、画布行、节点显示名称和上下相邻节点。

## 9. 证据和验收边界

- 当前发布设计证据：证明线上配置当前是什么。
- 草稿/发布哈希同步：证明两个副本相同。
- 只读业务样本：用于验证实际记录值和可能命中的写入路径。
- 页面运行证据：用于确认真实交互、请求、响应和最终行为。
- 静态检查通过不等于部署成功，也不等于真实业务运行验收通过。

只有 ActionDesign、生成 C#、只读数据和历史快照仍无法解释问题时，才升级到已授权的 `js-reverse-extension` 页面取证。不得点击创建、保存、提交、推送或发布类控件。

## 10. 强制安全边界

- 只允许 `SELECT`、`SHOW`、`DESCRIBE`、`EXPLAIN`。
- 不读取、询问、输出或转述数据库密码与连接凭据。
- 不直接调用 `mysql.exe`，不自行拼接数据库连接参数。
- 不修改业务数据、表结构、动作 JSON、草稿、发布状态或历史记录。
- `readonly_sql` 只用于结构化工具不能表达的窄查询，并必须说明原因。
- 工具故障只能报告为工具故障，不能据此认定业务 Bug。

## 11. 项目文件

- 插件部署和接口说明：`README.md`
- Skill 主规则：`skills/gxp-lowcode-debug/SKILL.md`
- 平台和版本定位：`skills/gxp-lowcode-debug/references/platform-map.md`
- 诊断输出契约：`skills/gxp-lowcode-debug/references/report-contract.md`
- 组件过滤审计：`skills/gxp-lowcode-debug/references/component-filter-audit.md`
- 页面运行取证：`skills/gxp-lowcode-debug/references/runtime-browser-evidence.md`
- MCP 入口：`mcp/server.py`
- HTTP MCP 入口：`mcp/http_server.py`

安装、配置和迁移步骤以 [AI-SETUP.md](AI-SETUP.md) 为准；HTTP 与 systemd 部署见 [README.md](README.md#运行方式)。图谱整案替换使用[精确案例完整快照与并发令牌](skills/gxp-lowcode-debug/references/business-logic-graph.md)，不能从邻域拼接。
