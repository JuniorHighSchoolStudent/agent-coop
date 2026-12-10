# Agent Coop

面向实际项目的轻量多 Agent 协作工具，通过可配置角色、可评审工作流和插件适配器，统一调度、监控、交接、关键文档治理与经验积累。

> 下文描述完整产品目标。隔离样例与核心有界组件已有实现；准确候选、接收、主线与 live 阻断以 [实施路线](docs/roadmap.md) 指向的当前结果为准，不等于完整平台或 Web 控制台整体交付。

用户描述需求，集成者与设计者结合项目事实、已有模板、社区实践和经验推荐 workflow；多个独立审核者通过后发布，由 Scheduler 按依赖、预算与资源约束派发。Web 展示流程、握手、阻断和知识改进，项目目录保存可人工审阅的证据。

## 产品组成

- **客观能力发现、可配源池停用/开启门禁与源池频度权重解耦**：① **事实探测层**（`discover`）如实采集环境分层证据与结构化 `is_error` 语义状态，中立保留 `model_source`（`official` / `custom`）而不越权封禁；② **用户可配置源池停用门禁与开启、频度权重及能力下限层**（`pool-gate` / `--selection-policy` / `--enable-pool` / `--disable-pool` / `--enforce-pool-gates` / `--no-enforce-pool-gates` / `--pool-weights` / `--prior-pool-usage` / `allocate`）支持声明式开关任意源池（`pool_gates.<pool_id>.enabled: true | false`）、未列明源池默认策略（`default_pool_enabled`）与停用门禁总开关（`enforce_pool_gates: true | false`），在停用某源池时保留其 `pool_usage_weights` 频度权重配置，重新开启即可按原权重恢复参与探测、分配、执行与仲裁收票，同时强制审监席位最低能力档位（`tier_s1 > tier_s > tier_s2`）。
- **工作流模板与波次并行 DAG**：推荐、设计、评审、发布与执行都有版本；支持不相交写集波次并行、跨协调者 `epoch` 围栏与 Win32 NTFS WAL 事务恢复。
- **项目适配器与防挂起保护**：引用项目已有任务、规则、验证和证据，保持原项目权威；无头子进程双计时器看门狗（`watched-exec`，支持 `--backend-pool` 派发前源池停用门禁硬拦截）消除 CLI 挂起与误调停用池。
- **关键受治文档自举生命周期**：对 `README`、`design`、`arch`、`roadmap` 自动发现仓内声明式策略，执行代码绑定、范围洁净度与实时指标双向真值审计，配合默认强制显式审监能力档位与源池门禁核验的锁安全受审修订及 WAL 原子落盘（`docs`）与单源状态投影（`project-status`）。
- **Scheduler 与状态监控**：持久派发、资源互斥、取消恢复；Web、CLI/MCP 与项目文件共享同一状态来源。
- **知识与改进**：积累踩坑和有效经验，检索复用，经过独立评测再激活改进。

## 跨用户能力发现与多源异族协作配置

产品采用**零品牌硬编码的跨用户客观能力探测 + 可配置源池停用门禁与开启 + 源池频度权重 + 多套餐池动态异族选路**：

- **探测层只报客观事实**：从用户实际安装与授权的运行时分层探测 `declared`、`observed_catalog`、`verified_readonly_invocation` 与 `verified_isolated_write`（当启用源池停用门禁时前置跳过已停用池探针，零额外进程/额度消耗；传入 `--no-enforce-pool-gates` 或 `--enable-pool` 即可即时开启探测），拦截进程退出码为 `0` 但结构化负载标记错误的假阳性（`semantic_probe_error`），中立保留 `model_source`、`observed_model_id` 与 `invocation_mode`。
- **源池停用门禁与开启、额度频度权重全部可配**：用户通过 `--selection-policy`、`pool-gate` 或 CLI 覆盖标志自主配置各源池启停状态（`pool_gates`）、门禁总开关（`enforce_pool_gates`）、模型来源（`allowed_model_sources`）、各源池使用频度权重 `pool_usage_weights`（配合 `--prior-pool-usage` 按归一化压力 `(prior_p + c_p) / w_p` 实现单波次比例分配与跨批次频度轮转）以及 `SUP*` / `REVIEW-*` 席位能力下限；按 `backend_pool_id` 独立维护自适应 AIMD 并发上限（`default_limit=4`）与管理性启停状态（`set_pool_enabled`），联合约束作者、内容评审与独立监督的 `origin_family` 两两互不相交。

| 接入目标 | 当前证据 | 本仓实现 |
|---|---|---|
| CodeBuddy / Kimi Code | 多家族官方目录探测、`is_error` 语义门禁、可配源池停用门禁与开启、源池频度权重、按池 AIMD 并发、看门狗与多家族评审/监督实测证据 | 六层 218 个 `agent_coop/*.py` 模块与 18 个统一 CLI 子命令（含与开发任务彻底解耦的独立后台监控服务 `dashboard start/status/stop`、零侵入旁路看门狗运行态遥测、统一参数三层配置中心、`onboard` 无损幂等网页绑定与动态业务泳道 SVG / Archify 桥接、标准 `stdio` MCP 服务及零依赖 `pyproject.toml` 分发，已合入主线 `main`，见 [主线合入结果](coordination/requests/swimlane-idle-state-and-arrow-layout-20261210/result.md)），完整通用 RuntimeAdapter 仍待实现 |
| Codex CLI / Grok CLI / Antigravity (Gemini + Claude) / Claude Code | 多档位推理（`reasoning_effort`）、多源套餐池发现、可配源池门禁与频度权重及看门狗隔离调用实测证据 | 跨用户发现、异族选路、WAL-DAG、看门狗与可配源池门禁已合入本地主线；三层配置、跨项目挂载与标准 MCP 服务已合入主线；泳道空闲静止态（零虚假 running 动画）、紧凑多行泳道栏与宽距 Stage 箭头走廊优化已合入主线，见 [主线合入结果](coordination/requests/swimlane-idle-state-and-arrow-layout-20261210/result.md)，完整通用适配器仍待实现 |
| Codex Desktop | 设计为薄插件与人工协作入口 | 未实现 |
| OpenCode / 用户扩展 agent | 扩展合同及官方 CLI 资料 | 未实现、未做本机验证 |

具体见 [运行时接入约定](docs/runtime-adapters.md) 和 [拟议配置草案](examples/executor-profile.proposed.yaml)（`examples/*.yaml` 仍为非权威 YAML 示例草案，不会自动启动 agent）。

## 统一 CLI 命令速览

通过 `python -m agent_coop <subcommand>` 调用已集成的命令行入口（代码覆盖与实时子命令注册由 `docs audit`、`verify` 及单测自动对账）：

| 命令类别 | 子命令 | 作用说明 |
|---|---|---|
| 客观能力探测、可配源池门禁与权重选路 | `discover` · `allocate` · `pool-gate` | `discover` 输出客观环境探测快照（支持前置跳过已停用源池及 `--enable-pool` / `--disable-pool` / `--no-enforce-pool-gates` 动态开关）；`allocate` 按实时墙钟 TTL、用户选择与源池门禁策略、频度权重（`--pool-weights` / `--prior-pool-usage`）、审监能力下限与异族约束分配席位；`pool-gate` 查询、校验单池准入或持久化写回（`--write-policy`）源池启停与门禁开关 |
| 关键文档治理与状态投影 | `docs` · `project-status` | `docs audit`（默认自动发现 `coordination/doc-governance-policy.json`，执行六层架构依赖倒置、链接锚点、CLI 覆盖、同源切片表、代码绑定、范围洁净度与实时指标自举审计）、`docs propose` / `docs apply`（默认强制显式核验票据能力档位且支持源池门禁校验的锁安全 WAL 文档修订）、`docs sync-status`（从 `docs/roadmap.md` 同源提取切片生成投影）；`project-status` 按显式 JSON 输入渲染单源投影 |
| 无头执行与全仓门禁 | `watched-exec` · `verify` | `watched-exec` 提供无头环境隔离、派发前源池停用门禁硬拦截（`--backend-pool` + `--selection-policy`）、双计时器活跃检测与进程树清理执行；`verify` 统一运行全量单测、代码规模、六层架构依赖倒置、全仓链接/锚点/SVG 及仓内文档治理策略真值门禁 |
| 分层配置、跨项目挂载、实时看板与 MCP | `config` · `onboard` · `dashboard` · `mcp` | `config`（`show` / `preview` / `set`）管理 `default → global → project` 三层配置溯源、选路影响预览与 CAS/WAL 原子持久化；`onboard` 零侵入只读探测或挂载任意外部 Git 仓库（`observe` / `active`）；`dashboard` 启动本地 `127.0.0.1` HTTP + SSE 实时状态与交互式配置控制台；`mcp` 启动纯标准库双帧 `stdio` MCP Server |
| 隔离协作样例运行库 | `init` · `run` · `status` · `pause` · `resume` · `serve` · `resources` | 面向隔离纵向样例 Store 的初始化、有界步进执行、多视图状态查询（`current` / `history` / `recovery` / `roadmap`）、暂停/恢复、本地只读 Web 预览与资源清点 |

## 工程规范与按任务导航

工程开发规则（SSOT、SOLID 审查项、代码/函数规模、质量门禁、文档组织）以 [AGENTS.md](AGENTS.md) 为唯一维护入口，本文件不复制阈值。

| 我想…… | 入口 |
|---|---|
| 了解产品目标、六层内核边界与合同 | 上文「产品组成」与 [完整设计](docs/design.md)（含 [§5.3 六层模块边界](docs/design.md#53-内核架构六层模块边界) 与 [§7.6.1 关键文档生命周期](docs/design.md#761-关键受治文档全生命周期管理合同)） |
| 看当前进度、受管切片矩阵与下一步 | [实施路线](docs/roadmap.md) · [泳道空闲态与 Stage 箭头走廊优化当前结果](coordination/requests/swimlane-idle-state-and-arrow-layout-20261210/result.md) · [单源状态投影](coordination/requests/swimlane-idle-state-and-arrow-layout-20261210/product-collab-design-arch-roadmap-projection-20261210.md) · [前序独立监控服务解耦基线](coordination/requests/decoupled-monitor-service-20261210/result.md) · [前序无损幂等接入基线](coordination/requests/idempotent-onboard-serve-20261210/result.md) · [前序统一网页绑定基线](coordination/requests/unified-onboard-web-binding-20261210/result.md) · [前序动态业务泳道基线](coordination/requests/project-driven-swimlanes-20261210/result.md) · [前序多泳道看板基线](coordination/requests/dashboard-archify-swimlanes-20261210/result.md) · [前序配置控制台与跨项目接入基线](coordination/requests/dashboard-config-onboard-mcp-20261210/result.md) · [关键文档自举生命周期基线](coordination/requests/governed-doc-lifecycle-and-sync-20261209/result.md) · [统一 CLI 与遗留栈主线基线](coordination/requests/unified-cli-and-legacy-merge-20261209/result.md) |
| 按工程规则参与开发或维护文档 | [AGENTS.md](AGENTS.md)（[文档组织规范](AGENTS.md#文档组织)）；Claude 会话见 [CLAUDE.md](CLAUDE.md) |
| 接入或核对运行时、模型与 CLI 子命令 | [运行时接入约定](docs/runtime-adapters.md) |
| 看图辅助理解（架构总览与多源编排图 1–6） | [图表索引](docs/diagrams/index.html)（[图 1：总体架构](docs/diagrams/index.html#d1) · [图 6：可配源池门禁与受治文档自举](docs/diagrams/index.html#d6)） |
| 溯源历史决策、评审与调研来源 | [历史交付入口](docs/roadmap.md#历史交付入口) · [调研导入记录](docs/research/design-import.json) · [拟议配置草案](examples/executor-profile.proposed.yaml) |

项目仓库为 [JuniorHighSchoolStudent/agent-coop](https://github.com/JuniorHighSchoolStudent/agent-coop)。尚未发布包或选择开源许可证。

> A lightweight, project-aware multi-agent collaboration tool with configurable roles, reviewed workflows, pluggable runtimes, scheduling, governed documentation lifecycle, observability, and reusable knowledge.
