# Agent Coop

面向实际项目的轻量多 Agent 协作工具，通过可配置角色、可评审工作流和插件适配器，统一调度、监控、交接、关键文档治理与经验积累。

> 下文描述完整产品目标。隔离样例与核心有界组件已有实现；准确候选、接收、主线与 live 阻断以 [实施路线](docs/roadmap.md) 指向的当前结果为准，不等于完整平台或 Web 控制台整体交付。

用户描述需求，集成者与设计者结合项目事实、已有模板、社区实践和经验推荐 workflow；多个独立审核者通过后发布，由 Scheduler 按依赖、预算与资源约束派发。Web 展示流程、握手、阻断和知识改进，项目目录保存可人工审阅的证据。

## 产品组成

- **角色配置与跨用户能力发现**：按职责、能力与独立性分别绑定 agent、模型、推理档位和权限，支持跨用户环境动态探测（`discover`）与多源异族均衡分配（`allocate`）。
- **工作流模板与波次并行 DAG**：推荐、设计、评审、发布与执行都有版本；支持不相交写集波次并行、跨协调者 `epoch` 围栏与 Win32 NTFS WAL 事务恢复。
- **项目适配器与防挂起保护**：引用项目已有任务、规则、验证和证据，保持原项目权威；无头子进程双计时器看门狗（`watched-exec`）消除 CLI 挂起。
- **关键受治文档生命周期**：对 `README`、`design`、`arch`、`roadmap` 执行代码双向真值审计、锁安全受审修订提案与 WAL 原子落盘（`docs`）及单源状态投影（`project-status`）。
- **Scheduler 与状态监控**：持久派发、资源互斥、取消恢复；Web、CLI/MCP 与项目文件共享同一状态来源。
- **知识与改进**：积累踩坑和有效经验，检索复用，经过独立评测再激活改进。

## 跨用户能力发现与多源异族协作配置

2026-10 初始化阶段曾将 **CodeBuddy + DeepSeek V4-Pro**（`deepseek-v4-pro`）及 `glm-5.3` / `kimi-k3-2` / Kimi Code 作为初始人工预设；当前产品内核已升级为**零品牌硬编码的跨用户通用能力发现与多套餐池动态异族选路**：

- 从用户本机实际安装与授权的运行时（Codex CLI、CodeBuddy CLI、Grok CLI、Kimi Code、Claude Code 或通过 RuntimeAdapter 扩展的 OpenCode 等）分层探测 `declared`、`observed_catalog`、`verified_readonly_invocation` 与 `verified_isolated_write` 证据，异常探针自动进入 `quarantined_profiles` 诊断隔离。
- 按后端套餐/账号池（`backend_pool_id`）独立维护自适应 AIMD 并发配额（`default_limit=4`），联合约束执行作者、三席内容评审、双席独立监督的 `origin_family` 两两互不相交，减少同源盲区。

| 接入目标 | 当前证据 | 本仓实现 |
|---|---|---|
| CodeBuddy / Kimi Code | 按池 AIMD 并发、无头防挂起看门狗、结构化输出与多家族评审/监督实测证据 | 隔离样例、Phases 1–4 组件及统一 CLI / 遗留栈 200 模块全量拆分已合入主线，关键文档生命周期管理见 [当前候选结果](coordination/requests/governed-doc-lifecycle-and-sync-20261209/result.md)，完整通用 RuntimeAdapter 仍待实现 |
| Codex CLI / Grok CLI / Claude Code | 多档位推理（`reasoning_effort`）、跨用户发现与多源看门狗隔离调用实测证据 | 跨用户发现、异族选路、WAL-DAG 与看门狗组件已合入主线，文档真值审计与受审修订见 [当前候选结果](coordination/requests/governed-doc-lifecycle-and-sync-20261209/result.md)，完整通用适配器仍待实现 |
| Codex Desktop | 设计为薄插件与人工协作入口 | 未实现 |
| OpenCode / 用户扩展 agent | 扩展合同及官方 CLI 资料 | 未实现、未做本机验证 |

具体见 [运行时接入约定](docs/runtime-adapters.md) 和 [拟议配置草案](examples/executor-profile.proposed.yaml)（`examples/*.yaml` 仍为非权威 YAML 示例草案，不会自动启动 agent）。

## 统一 CLI 命令速览

通过 `python -m agent_coop <subcommand>` 调用已集成的命令行入口（代码覆盖由 `docs audit` 与 `verify` 自动对账）：

| 命令类别 | 子命令 | 作用说明 |
|---|---|---|
| 跨用户发现与多源选路 | `discover` · `allocate` | 探测可用运行时/模型分层能力与池配额（未就绪失败关闭）；按实时墙钟 TTL 与跨家族互不相交约束分配执行、评审与监督席位 |
| 关键文档治理与状态投影 | `docs` · `project-status` | `docs audit`（代码/CLI/架构层/锚点/切片表/代码绑定双向真值审计）、`docs propose` / `docs apply`（锁安全三审双监 WAL 文档修订）、`docs sync-status`（从 `docs/roadmap.md` 同源提取切片生成投影）；`project-status` 按显式 JSON 输入渲染单源投影 |
| 无头执行与全仓门禁 | `watched-exec` · `verify` | 无头环境隔离、双计时器活跃检测与进程树清理执行；`verify` 统一运行全量单测、代码规模、六层架构依赖倒置、全仓链接/锚点/SVG 与 CLI/路线图真值门禁 |
| 隔离协作样例运行库 | `init` · `run` · `status` · `pause` · `resume` · `serve` · `resources` | 面向隔离纵向样例 Store 的初始化、有界步进执行、多视图状态查询（`current` / `history` / `recovery` / `roadmap`）、暂停/恢复、本地只读 Web 预览与资源清点 |

## 工程规范与按任务导航

工程开发规则（SSOT、SOLID 审查项、代码/函数规模、质量门禁、文档组织）以 [AGENTS.md](AGENTS.md) 为唯一维护入口，本文件不复制阈值。

| 我想…… | 入口 |
|---|---|
| 了解产品目标、六层内核边界与合同 | 上文「产品组成」与 [完整设计](docs/design.md)（含 [§5.3 六层模块边界](docs/design.md#53-内核架构六层模块边界) 与 [§7.6.1 关键文档生命周期](docs/design.md#761-关键受治文档全生命周期管理合同)） |
| 看当前进度、受管切片矩阵与下一步 | [实施路线](docs/roadmap.md) · [关键文档生命周期管理候选结果](coordination/requests/governed-doc-lifecycle-and-sync-20261209/result.md) · [单源状态投影](coordination/requests/governed-doc-lifecycle-and-sync-20261209/product-collab-design-arch-roadmap-projection-20261209.md) · [统一 CLI 与遗留栈主线基线](coordination/requests/unified-cli-and-legacy-merge-20261209/result.md) |
| 按工程规则参与开发或维护文档 | [AGENTS.md](AGENTS.md)（[文档组织规范](AGENTS.md#文档组织)）；Claude 会话见 [CLAUDE.md](CLAUDE.md) |
| 接入或核对运行时、模型与 CLI 子命令 | [运行时接入约定](docs/runtime-adapters.md) |
| 看图辅助理解（架构总览与多源编排图 1–6） | [图表索引](docs/diagrams/index.html)（[图 1：总体架构](docs/diagrams/index.html#d1) · [图 6：多源编排与看门狗](docs/diagrams/index.html#d6)） |
| 溯源历史决策、评审与调研来源 | [历史交付入口](docs/roadmap.md#历史交付入口) · [调研导入记录](docs/research/design-import.json) · [拟议配置草案](examples/executor-profile.proposed.yaml) |

本仓独立于 ABM 和 trading_system；它们是实践来源与未来项目适配对象。项目仓库为 [JuniorHighSchoolStudent/agent-coop](https://github.com/JuniorHighSchoolStudent/agent-coop)。尚未发布包或选择开源许可证。

> A lightweight, project-aware multi-agent collaboration tool with configurable roles, reviewed workflows, pluggable runtimes, scheduling, governed documentation lifecycle, observability, and reusable knowledge.
