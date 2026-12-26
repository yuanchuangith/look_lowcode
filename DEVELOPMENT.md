# Look 开发文档

本文是 Look 唯一持续维护的开发主文档，说明代码入口、开发流程和验收口径。详细工具契约按需链接，历史方案与测量保留在 [参考及历史索引](docs/README.md)，不作为平行开发指南维护。安装与迁移以 [AI-SETUP.md](AI-SETUP.md) 为准；模型执行规则以 [SKILL.md](skills/gxp-lowcode-debug/SKILL.md) 及其引用为准。

## 架构与目录

调用链为 MCP 工具 → 服务/专用分析模块 → 受控数据库读取或本机证据缓存 → 有界结果。Look 负责只读诊断，Write 负责获授权的草稿编辑，两者不共享编辑会话或审批。

| 位置 | 开发职责 |
| --- | --- |
| [mcp/server.py](mcp/server.py) | 本地 stdio 工具注册、参数与响应边界；当前 46 个工具 |
| [mcp/http_server.py](mcp/http_server.py) | HTTP 入口，只注册 16 个 Look 工具，不开放本机扩展 |
| [mcp/gxp_core/service.py](mcp/gxp_core/service.py) | 动作、副本、画布、诊断与交接的服务编排 |
| [mcp/gxp_core/repository.py](mcp/gxp_core/repository.py)、[sql_guard.py](mcp/gxp_core/sql_guard.py) | 业务库只读访问、SQL 校验与查询限制 |
| `mcp/gxp_core/canvas*.py`、`call_flow.py`、`diagnostics.py` | 画布事实、控制流、跨动作追踪与异常定位 |
| `mcp/gxp_core/cpm_*.py`、`schema_*.py`、`relation_policy.py` | 平台/Schema 快照、可信关系与本机否决记录 |
| `mcp/gxp_core/source_*.py` | 按层源码索引、词法分析、调用链及指纹核对 |
| `mcp/gxp_core/business_graph*.py`、`graph_budget.py` | 本地 SQLite 图谱、证据支持、查询和工作预算 |
| `mcp/gxp_core/diagnostic_output.py`、`telemetry.py` | 响应投影、分页和分段耗时 |
| `skills/gxp-lowcode-debug/` | 模型工作流入口、条件路由和详细引用 |
| `scripts/`、`tests/`、`deploy/` | 启动/安装/验证、离线回归、HTTP 部署配置 |

## 修改时必须保持的契约

本机 `export_debug_snapshot` 使用 `debug_snapshot.py` 在开发库只读一致快照内核对活动版本，`debug_samples.py` 按机构和业务键形成覆盖范围。三条根记录不代表整个查询范围，按实际主键记录；关联结果必须读全。HTTP 不注册此工具。调试票据和生成代码只在 Windows 本机内存管道传输；`debug_transfer.py` 随 Look、Write 独立打包，与 Debug 的 `transfer.py` 保持同一协议。

- 数据库只读，不增加业务写入、草稿保存或发布能力。结构化工具优先，SQL 必须经过现有防护；凭据不进入工具参数、日志或报告。开发环境证据不能证明生产结论。
- 新增或改变业务规则先以业务语言说明旧行为、新行为、影响场景和失败后果，并取得明确确认；当前配置不自动等于已确认需求。异步结束路径不向外抛错，实际执行单元内留错并隔离失败；配套 Write 的候选差异和人工规则确认契约见技能引用。矩阵当前规则清单与生产补偿取证见[本次修复材料](docs/matrix-postflow-repair-20261205.md)。
- 同一动作的草稿和发布是两个副本，只有发布驱动运行。保持动作身份、设计 ID、节点 Key、环境和版本绑定；静态、数据型和真实运行证据分别表达。
- 默认先定位再精读。过滤审计和异常输出默认 `response_detail="summary"`、16 KiB，完整模式也受预算约束；分页游标绑定查询条件和证据版本。摘要、截断、零命中或预算中断不能证明完整或不存在。细节见 [诊断输出契约](skills/gxp-lowcode-debug/references/diagnostic-output.md)。
- 过滤审计的 `writers/writer_count` 始终表示 DataFilter。摘要将过滤输入赋值集中为 `input_assignment_catalog`，各 writer 用 `input_assignment_refs` 引用；完整记录保留 `input_assignment_candidates`。同一动作设计的全局变量跨组共享，局部变量保留分组作用域，属性写入与整变量替换分开。静态候选和分组排列不证明运行顺序；相关完整性及未解析范围见 `input_assignment_coverage` 和 [过滤审计](skills/gxp-lowcode-debug/references/component-filter-audit.md)。
- `inspect_action` 先定位全部命中，再按页提取节点事实。提供 `focus_fields` 时仍检查全部候选引用；`match_cursor` 与参数批读的 `batch_cursor` 分开。控制树和调用展开在同一请求、同一入口内共用闭合块范围，调用图的 `selected_scope` 表明实际入口；范围外的结构错误和未完成状态仍须报告。见[诊断输出契约](skills/gxp-lowcode-debug/references/diagnostic-output.md)和[大画布离线对照测量](docs/canvas-analysis-benchmark-20261219.json)。
- `load_design` 按明确的 RefId 和设计 ID 直接读取指定快照；当前副本绑定仍按活动角色取数并核对身份，历史时点仍按时点筛选。切勿把归档设计当成当前发布。
- 控制流按分组运行端解释原生条件，保留表达式原文，SQL 筛选独立处理。组件事件绑定和直接调用分别建边；`ExitAction` 的参数事实与锁内退出范围不代表 SDK 已转发。有效步骤按完整入口的全部分支和每次调用计数，核对边界及示例见[分支复核](skills/gxp-lowcode-debug/references/branch-verification.md#事件保护范围和有效步骤)。
- 源码索引为 v4：每层记录实际解析字节的 SHA-256，并与 generation 原子发布；即时读取必须核对并复用同一份字节，旧索引按层重建。见 [源码证据](skills/gxp-lowcode-debug/references/source-code-evidence.md)。
- 图谱仅保存已确认的 metadata-only 事实和完整支持集合。整案替换必须精确读取完整 `case_snapshot`，检查 `complete/replacement_safe` 并带并发令牌；不能拼接邻域。见 [图谱契约](docs/business-logic-graph-contract.md)和[图谱工作流](skills/gxp-lowcode-debug/references/business-logic-graph.md)。
- 图查询默认 5 秒工作预算不是包含初始化、旧 JSON 导入或锁等待的严格端到端上限。提前中断返回不完整状态，不给完整计数、案例不存在或全局孤岛结论。
- 诊断交接可选，不能继承旧会话或审批；编辑授权、显式启用和保存后的核对规则由现有技能维护。见 [编辑交接](skills/gxp-lowcode-debug/references/edit-handoff.md)。

## 日常开发流程

1. 从本页定位代码，再按任务读取一份相关契约。变更前核对调用方、工具参数、现有回归及本机/HTTP 差异；不要从历史计划推断当前协议。
2. 在最小相关模块修改；工具字段或默认值变化时同步服务边界、必要的兼容语义及对应技能引用。复用请求内已读取证据，不缓存跨请求的新鲜判断。
3. 先跑命中改动的离线测试。涉及版本、完整性、歧义或预算时，覆盖相应拒绝路径；测试夹具使用内存替身或临时目录。
4. 涉及响应体积或耗时才做成对测量，记录基线提交、运行环境、数据规模和输出一致性。结论与原始附件一起保留。
5. 检查差异后更新本页的持续规则或权威引用。提交代码不等于重新安装；安装、凭据配置和真实业务验收分别按用户任务执行。

## 针对性验证

### 定位工具异常和长时间未返回的调用（0.5.18）

用返回的 `trace_id` 在[本机故障日志](README.md#出错或卡住时查哪里)查同一次调用。超过 30 秒时由独立线程记录当时的阶段与代码位置，不中止请求。新增工具阶段只使用固定名称，不把参数、查询或异常消息写入事件。离线验证见 `tests/test_incidents.py`。

### 按顺序核对状态变化与退出范围（0.5.17）

`inspect_control_flow` 先按选定分组重建结构，再把同一条有序路径用于场景矩阵、预期检查点和最后赋值判断。例：初始为草稿，首次处理后标为完成，重复新增应当被排除。状态由动态查询决定时，给出最后能核实的位置；不沿用旧输入。只看后半段时仍分析影响它的前置路径。字段来源、作用域和异常边界见[按预期检查点定位差异](skills/gxp-lowcode-debug/references/branch-verification.md#按预期检查点定位差异)。

- `scenario_flow.py` 负责三态执行路径；`scenario_values.py` 跟踪可以证明的标量、赋值来源与覆盖关系。只推导有限的标量传递、布尔取反和整数加减。锁内退出不截断动作，跳出或继续只影响当前循环，异常路径仍处理收尾。分组之间的实际返回、提交与并发仍需其他证据。
- 控制图和调用展开共享请求内的节点事实。对入口中预算内的公共动作编号批量定位，按需加载具体设计，保留歧义和缺失。相同场景可在现有进程内有界缓存中复用响应；每次重新检查原查询、权限和内容，变更即重算。只缓存已限制大小的结果，不缓存连接或权限决定。
- `tests/test_ordered_scenarios.py` 覆盖提前退出、赋值后再次判断、同名变量、范围前缀、回调和异常、查询批读、版本与权限变化。`tests/test_path_comparison.py` 保留六类业务 24/24 正常场景与 12/12 已知错误定位。发布内容一致和实测结果分别报告，见[待实测清单的版本核对](skills/gxp-lowcode-debug/references/report-contract.md#待实测清单的版本核对)。

Windows / Python 3.12.7，基线 `4783bc1`，同一台机器交替七轮。每次新建服务，在固定的内存项目上下文运行允许和拒绝两个输入，每个输入检查三个写入点。冷请求清空诊断缓存，重复请求复核版本；同版本两次响应逐项相同。24 节点每轮取 11 对、1,000 节点每轮取 3 对的中位数，再取七轮中位数：

| 分组规模 | 冷请求：原版 → 本版 | 重复请求：原版 → 本版 |
| --- | --- | --- |
| 24 节点 | 4.22 → 3.41 ms | 4.04 → 0.72 ms |
| 1,000 节点 | 187.59 → 71.89 ms | 213.68 → 0.79 ms |

两组重复请求的完整设计正文读取均从 1 次降至 0 次，查询证明仍要复核。早期未固定项目上下文的一组小画布冷请求从 8.27 ms 上升至 12.61 ms；性能分析发现每次重复加载开发机项目配置。正式测量使用与 MCP 请求内部一致的固定上下文，排除本机配置切换成本。以上为服务分析耗时，不代表启动、网络或真实库查询速度。[原始样本](docs/scenario-flow-benchmark-20261227.json)可用 `python scripts/benchmark_scenario_flow.py --baseline-ref 4783bc1 --rounds 7 --output output/flow.json` 重测。

### 按已确认路径定位首个差异（0.5.16）

`inspect_control_flow` 可选传入 `expected_paths`，与既有 `scenarios` 共用分组选择和三态求值。对照只涵盖一个完整分组、指定输入与检查点；按画布顺序指出首个不符的条件、同级分支、提前退出或后续直接赋值。缺少影响判断的证据时，返回最后一个匹配点和未决位置，不跳过它给后面的节点判责。使用方法和边界见[按预期检查点定位差异](skills/gxp-lowcode-debug/references/branch-verification.md#按预期检查点定位差异)。

2026-12-27 用 `tests/test_path_comparison.py` 对文件新增、修订、流程、模板记录申请、纸质分发、批处理各给四组固定输入和独立预期，每组设计再各改错一次运算符、一次 AND/OR。未传预期时只提供路径事实，无法自动与业务规则比较；传入后，24/24 组原始场景与预期一致，12/12 个错误变体均定位到预设动作、分组、判断节点及受影响的操作；同一输入的原始场景矩阵逐项一致。未知输入、缺失节点、无效结构和动态赋值另验，未计入通过数。

按上述六个正确设计每轮各调用一次（共 24 场景），同一进程、内存目录、预热后交替六轮；仅取树形视图且关闭关系图。未传预期中位数 9.87 ms（9.14–18.68），传入预期 11.22 ms（8.01–17.57）。这是本机静态检查的额外成本，不代表线上耗时或模型判断质量。

### 原生输出参数溯源（0.5.15）

文件新增流程 `aI0sWVQt` 的“提交前验证”第 9 行把子动作输出 `validationMessage` 接到 `rowChoiceMessage`。原生分组用 `key/title/type` 声明，调用点的键对应声明 Key，`paramName` 对应声明名称。旧识别只看 `name/paramName`，误报 `return_binding_unresolved`。离线回归 `tests/test_accuracy_evidence.py` 覆盖原生声明、输出对象赋值、接收变量及冲突和重名。图中 `assigns_output` 不代表退出或事件拦截；还需核对实际命中与消费。见[分支复核](skills/gxp-lowcode-debug/references/branch-verification.md#结构与场景)。

### 目标、反证与业务键（0.5.14）

2026-12-27 合成对照：同一内存目录和 7 条输入，真实服务路由从 `364f8f0` 的 4/7 到 7/7。修复了两种纠正目标和部分命中后沿用旧动作的问题。

另用同一模型的独立盲评会话，按 `make_prompt` 提供同样的固定证据和不同版本技能，按 `evaluate_answers` 评分。共 14 个原案例和 30 个新增案例，35 个开发案例、9 个留出案例。每版每组一次，非线上总体准确率。以下均为命中数，分母在列名中；“原因标签”只核对类别，不证明自由文本的因果链正确。

| 版本 | 定位 /44 | 决策 /44 | 分类完全一致 /44 | 原因标签 /44 | 证据层级 /44 | 误报 /31 | 漏报 /13 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 原版 | 43 | 44 | 39 | 34 | 38 | 1 | 0 |
| 首轮 | 43 | 44 | 36 | 33 | 38 | 0 | 0 |
| 区分旧推断、已查行为与待补证项后 | 43 | 44 | 38 | 36 | 39 | 0 | 0 |

最终版留出集定位与决策各 9/9，原因标签 8/9，分类 7/9（原版 8/9）。严格整答评分中 13 个有字段不符，31 个自由改述需人工复核，自动整答通过 0 个；不能将 44 个正确决策换算为整答准确率。保留了分类回退和未核实的改述，未放宽评分规则。本次分组明细及复核队列见相邻 Write 仓库 `output/accuracy-20261227/look-review.json`。

- 多目标先按当前原话区分明确排除项和实际目标。仅当前目标全部精确解析到同一身份时才提供单目标续读。部分命中返回 `partial`，不继承旧节点、版本和待复核问题；多目标分别命中不同身份时沿用 `ambiguous`，用 `resolution_complete` 区分是否逐项成功。复测 `test_conversation_accuracy.py`、`test_diagnostics.py` 和 `test_diagnose_mcp.py`。
- `inspect_control_flow`、`evaluate_node_predicate`、`audit_action_writers`、`get_records` 在各自范围内给出 `coverage_status`、`counterevidence` 和 `evidence_gaps`。静态条件排除只针对所给输入；类型差异、动态调用与截断不是已确认缺陷。可选 `get_records(expected_keys=...)` 在查询结果内比较类型敏感的键及重复次数，不修改查询和实际记录绑定。复测 `test_evidence_binding.py`、`test_call_flow_scopes.py`、`test_writer_audit.py`；具体读法见[反证核对](skills/gxp-lowcode-debug/references/report-contract.md#反证核对)。
- `python scripts/run_tests.py -p test_accuracy_replay.py` 离线核对评分器与独立用例；`python scripts/check_accuracy_routing.py` 用内存目录运行真实服务定位。另行授权模型用量后，运行 `python scripts/replay_accuracy.py --baseline <旧源码根目录> --output <独立输出目录>`，按相同模型、证据和案例对比两个版本。分别报告定位、固定证据问答、独立验收集和人工复核项，不合并成真实业务总体准确率。

### 诊断缓存与有限补查

两个诊断分页工具复用进程内纯分析快照，按数据源/账号作用域、参数和分析器版本隔离。LRU 上限32项，单项8 MiB、累计序列化64 MiB，闲置5分钟淘汰（不是 Python 堆硬上限）。每次命中用本请求数据库会话重验全部实际读取依赖，含空候选、历史、当前副本与访问权限；无法完整记录、截断或验证失败时不使用缓存。大字段以同谓词 UTF-8 SHA2 重读，淘汰重建继续核对现有 v1/v2 游标指纹。缓存不落盘、不缓存新鲜度或授权结论。

`diagnose_codex_input` 的动态异常分支复用同一摘要、分页和依赖重验缓存，默认16 KiB预算覆盖完整嵌套结构；上下文纳入游标绑定并支持 envelope 片段恢复。自然语言返回唯一且完整的动作身份时，技能直接复用身份读取当前版本。CPM 搜索返回查全状态和停止原因；达到上限立即停止并保守标记不完整，不能按零命中证明不存在。源码重建按当前字节摘要、配置和解析器版本复用进程内纯解析结果，跨文件关联及 generation 仍完整重建；`force=true` 强制重解析。实现、验证及未测范围见[本轮修复记录](docs/speed-accuracy-repairs-20261028.md)。

`evidence_gaps` 和 `fallback` 是计入相应载荷预算的传输指导，不进入诊断指纹。字段包括缺口代码、受影响结论、`next_read`、可继续工作、已尝试路径和停止原因。跨工具有限补查由技能维护同问题累计3次/30秒预算；不增加通用执行器。详情见[有限补查](skills/gxp-lowcode-debug/references/diagnostic-fallback.md)。

`resolve_table_relation(force_live=true)` 在四项源/目标表列明确时直接走窄实时路径，不依赖全量刷新；新增可选 `live_timeout_ms=30000`（100..30000）约束该路径共享的查询工作期限，不改变其他参数组合的全量候选流程。保留前后否决检查、完整目标唯一键、类型与全量数据阈值；不持久化，不证明全局候选唯一。连接建立和驱动退出受原有连接/网络超时控制，不将查询工作期限宣称为操作系统级硬取消。

CPM 查询刷新失败时仅在旧快照结构可用的情况下返回显式陈旧候选；缺旧快照仍报错。源码层失败只保留健康层；不得用旧索引位置说明当前源码。离线成对测量见[缓存基准](docs/diagnostic-cache-benchmark-20261027.json)，跨库验收另见 Write 的本次交付报告。

CPM 搜索和单页检查默认只读本地快照。TTL 标记候选是否陈旧。显式 `refresh_cpm_snapshot` 默认跳过 TTL，同一范围已有刷新时回传状态。要立即复核单页开发草稿，`inspect_page_snapshot(source="live_draft")` 用当前绑定项目和预先建立的 CPM 会话，先校验精确页面身份，再复用 `/api/app_info`、页面 Schema 和按需动作目录。CLI 请求有时限。草稿证据记录 `dataVersionId` 和应用、站点。验证入口为 `vendor/cpm-cli` 下 `npm test`，以及 `test_cpm_snapshot.py` 和 `test_evidence_binding.py`。

`0.5.11` 的精确页面、动作副本和记录读取可返回 `evidence_binding`。后续读取通过 `expected_binding` 核对相同作用域，动作副本绑定可直接传入 Write `0.1.77`。在两个源码仓库并列时运行 `python scripts/replay_workflow_acceptance.py`，可用固定夹具复测绑定不匹配、发布漂移、交接减量和第一轮业务场景。实际浏览器签名前阻断和数据库查询匹配需在相应运行环境验证。

在仓库根目录运行。`run_tests.py` 优先使用已安装的 Look Python 环境，否则使用当前 Python；需要已具备 [requirements.txt](requirements.txt) 依赖。它设置模块路径，默认强制关闭真实数据库测试，即使外部设置了 `GXP_LIVE_TEST=1`；只有显式 `--live` 才启用在线只读检查。

```powershell
python scripts/run_tests.py -p test_skill_contract.py -v
```

按改动选择测试文件，每条命令将 `-p` 换成对应模式即可，无需把下表全跑一遍：

| 改动范围 | 建议测试模式 |
| --- | --- |
| 技能引用或模型路由 | `test_skill_contract.py` |
| MCP 参数、注册或 HTTP 范围 | `test_server_tools.py`、`test_http_server.py` |
| 摘要、分页、版本绑定 | `test_diagnostic_output.py`、`test_accuracy_evidence.py` |
| 画布和跨动作控制流 | `test_canvas.py`、`test_control_flow.py` |
| 源码索引和文件一致性 | `test_source_file_snapshots.py`、`test_source_freshness_contracts.py`、`test_source_index.py` |
| 图谱存储、查询和预算 | `test_business_graph.py`、`test_business_graph_catalog.py`、`test_graph_query_work.py` |
| 启动或安装入口 | `test_local_entrypoints.py` |

扩大验证时运行 `python scripts/run_tests.py`。启动协议核对使用 `python scripts/verify_mcp.py --timeout 15`：只执行 `initialize`、`ping`、`tools/list`，不调用业务工具；通过只证明进程和工具注册可用。图协议改动可用 `python scripts/verify_business_graph_stdio.py`，它向临时缓存写脱敏夹具，不写业务库。

## 性能与准确性口径

- 响应减量比较完整流程总 UTF-8 字节，同时记录新增往返次数；完整证据可恢复性和语义一致性必须先通过。
- 耗时区分冷/热路径、来源扫描、子进程、SQL、序列化和服务总耗时。同机交替基线与候选，每场景至少五轮，报告中位数与范围；尾延迟结论需要更多样本。
- 合成基准入口为 `scripts/benchmark_query_work.py`，只用临时 SQLite 和内存源码索引。例：`python scripts/benchmark_query_work.py --baseline-ref 15f7e89 --rounds 5 --output docs/query-work-comparison.json`。该提交是既有第三批基线，新任务应明确选择自己的基线，附件不要覆盖已交付测量。
- 准确性分别统计误绿、误阻和未验证。歧义、超时、不支持及执行失败不得被补成正确或错误；静态分析通过不等于真实运行通过。
- 最近一轮实施与测量见 [2026-10-26 实施记录](docs/speed-accuracy-implementation-20261026.md)。合成提速倍数不能外推到真实业务、冷索引或模型端到端延迟；未测项明确标为未测。

## 安装、版本与文档维护

安装/更新/迁移先完整阅读 [AI-SETUP.md](AI-SETUP.md)，并遵循 [AGENTS.md](AGENTS.md)。Codex 使用 `scripts/install_codex_plugin.py`，Claude 使用 `scripts/install_claude.py`；不要手工重建 Look marketplace 或复制插件目录。安装后按指南验证并重新加载客户端会话，普通源码修改不自动触发这些操作。

2026-12-03 按用户要求重新安装，官方安装器以 `--skip-runtime` 复用现有依赖，将 Codex 更新为 `0.5.11+codex.local-20261203-002748`。从新缓存的实际 Node 启动入口完成 initialize、ping 和 45 个工具注册核对，确认新增 `match_cursor` 与集中赋值候选说明；从安装版模块验证超长事实恢复、过滤候选去重和闭合块子动作展开三条关键路径，全部通过。已有对话需新建线程后加载该版本。

2026-12-05 按用户重新安装要求，官方安装器以 `--skip-runtime` 更新到 `0.5.11+codex.local-20261205-055015`。新缓存包含业务规则变更先确认、异步结束不外抛及单元内隔离失败的技能指引；实际 Node 启动入口通过 initialize、ping 和 45 个工具注册检查。`codex plugin list` 显示已启用，CPM CLI 和配置版本均为 `0.3.3`。CPM 快照状态为过期且记录一次既有拉取失败；本次安装没有刷新业务快照。新建 Codex 线程后加载新版。

插件版本以 [.codex-plugin/plugin.json](.codex-plugin/plugin.json) 为准；源码索引版本、图数据格式和 CPM CLI 版本各自独立。修改公共契约时核对版本影响，不因只改文档自动提升运行版本。

只维护本页这一份开发主文档。[README.md](README.md) 负责入口与产品概览，[AI-SETUP.md](AI-SETUP.md) 负责安装，[使用手册](GXP低代码只读排查使用手册.md) 负责用户操作，技能引用负责模型规则和详细契约，[docs/README.md](docs/README.md) 只列参考及历史资料。历史报告保持日期、原结论和附件路径，不追改成当前指南；新增成果以记录链接接入，不另建平行开发总览。
