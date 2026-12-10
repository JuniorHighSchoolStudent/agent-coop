# 实施路线

这是产品切片路线，不是已批准的逐步实施计划。完整验收条件见 [产品设计](design.md)。

## 当前交付

- 2026-10-10：用户授权新建独立仓库；通用设计从交易系统草案提取。
- 2026-12-09：本地 `main`（`1bad8aa6a5b33ad18c870e4b00527758b3c30232`，共 196 个 `agent_coop/*.py` 模块）已完成 `stage_contracts`、Phases 1–4 多源能力发现/按池 AIMD 并发/波次并行 WAL-DAG/无头防挂起看门狗、统一产品 CLI（`discover` / `allocate` / `project-status` / `watched-exec`）、遗留 `.runtime` 全栈合流及 23 个超限模块拆分、冷恢复单次调用校验复用的主线集成。
- 2026-12-10：本地 `main`（快进合入候选 `68e0c1c1323a9ffd6cb65ce269837ffac7ed3aea`，共 203 个 `agent_coop/*.py` 模块、14 个统一 CLI 子命令）正式集成关键受治文档全生命周期管理能力（`AC-PROD-DOC-LIFECYCLE`）、客观能力探测与用户选择/源池使用频度权重/旗舰审监能力下限解耦及全链路可配置源池停用门禁与开启恢复能力（`pool_gate_policy.py`、`cli_pool_gate_commands.py`、`user_selection_policy.py`），并完成四大核心文档与架构图集主线同步。

## 当前开发团队与多源动态协作约束

以下为本仓在持久守护 Scheduler 完整投产前的**项目级开发协作策略**（通过产品通用选择、源池门禁与权重策略文件消费，不硬编码为通用内核品牌路由）；产品完整实现后由 [design §5.1](design.md#51-项目内的协作文件) 的 `team.yaml` 承接，本节届时只引用它，不形成双权威。

| 职责槽位 | 本项目已启用资源池与官方模型选择范围（零 `custom` 配置模型） | 职责、能力下限与独立性约束 |
|---|---|---|
| 协调 / 拆包 / 受审集成 | 当前协调会话（调用 `BusinessDagOrchestrator`、`DisjointWriteSetClaimManager`、`FencedEpochCoordinator`、`pool-gate` 与 `docs` 门禁） | 负责拆包、不相交写集认领、无头看门狗派发、门禁验证与受审集成；**编写 `.py` 产品/测试代码字节数强制为 `0`，评审/监督投票数为 `0`** |
| 波次并行实现 / 返修 | 按有效探测证据、可配源池门禁（`pool_gates`）、项目选择策略（`allowed_model_sources: ["official"]`）及源池频度权重（`pool_usage_weights`）动态分配（如 `codex-chatgpt-pool` `gpt-6.1-terra` / `gpt-6.1-sol` / `gpt-6-luna`、`codebuddy-pool` 官方 `deepseek-v4-pro` / `deepseek-v4.1-flash` 等） | 按无交集写集波次并行承担方案实现、测试与返修；作者所属 `origin_family` 自动进入污染集，不得参与本候选任何评审或监督席位 |
| 旗舰跨家族内容评审 | ≥3 个与全部作者家族两两互不相交的独立旗舰 `tier_s1` 家族会话（覆盖已启用池 `antigravity-pool` Google Gemini Pro / Anthropic Claude、`codebuddy-pool` 官方 `glm-5.4`、`minimax-m4`、`step-5`、`mimo-v2.6-pro` 等） | 落盘读取冻结候选提交独立审计架构/SOLID/SSOT、契约符合性与测试边界；**强制 `tier_s1` 旗舰下限，禁止 `flash` / `tier_s2` / `tier_e3` 弱模型担任评审席** |
| 旗舰跨家族独立监督 | ≥2 个与全部作者及评审席家族均两两互不相交的独立旗舰 `tier_s1` 家族会话（仅限已启用资源池，如 `grok-pool` `grok-4.7`、`codebuddy-pool` 官方 `mimo-v2.6-pro` / `kimi-k3.1-pro` 等） | 独立核对唯一写入与锁边界、漏验、提前宣称合入/发布或缺失原件；**强制 `tier_s1` 旗舰能力下限，严禁 `hy4flash` 等轻量弱模型担任监督席** |

- **探测事实、可配源池停用/开启门禁与额度频度权重分离**：无状态探针只能核实“当前能否握手调用”，无法感知各订阅池剩余配额或团队当前启停计划；因此产品将 `pool_gates`（单池 `enabled: true/false`）、`enforce_pool_gates`（门禁检查总开关 `true/false`）、`default_pool_enabled`、`pool_usage_weights`（停用单池时保留其正权重配置，一键开启即可恢复按原权重参与频度轮转）、`allowed_model_sources` 与 `audit_role_min_tiers` 统一置于用户可配策略层，并贯穿探测、分配、并发追踪、子进程执行与仲裁收票五道边界。
- **按池自适应并发与项目当前源池启停配置**：各已启用 `backend_pool_id`（`antigravity-pool`、`codebuddy-pool`、`codex-chatgpt-pool`、`grok-pool`）独立维护 AIMD 并发配额（`default_limit=4`）；`kimi-code-pool` 与 `claude-code-pool` 在本项目开发策略中当前配置为 `enabled: false`（`hard_paused: true`，由 `pool-gate` / `allocate` / `watched-exec` / `docs apply` 机械执行停用门禁拦截），后续如需恢复只需在策略配置或 CLI（`pool-gate --enable-pool ... --write-policy`）中将其切换为 `enabled: true` 即可无代码改动开启；Antigravity（`antigravity-pool`）原生同时承载官方 Gemini 与 Anthropic Claude 家族模型。

## 当前产品切片：隔离纵向样例与核心治理组件

当前本地主线最新合入基线为 [关键受治文档全生命周期管理、可配置源池停用门禁与开启及选择/源池权重解耦主线合入结果](../coordination/requests/governed-doc-lifecycle-and-sync-20261209/result.md)（单源派生视图见 [文档生命周期与路线状态投影](../coordination/requests/governed-doc-lifecycle-and-sync-20261209/product-collab-design-arch-roadmap-projection-20261209.md)，代码与文档上游绑定摘要清单见 [受治文档代码绑定清单](../coordination/requests/governed-doc-lifecycle-and-sync-20261209/governed-doc-code-bindings-20261209.json)）：在本地 `main`（`1bad8aa6a5b33ad18c870e4b00527758b3c30232`）基础上，新增六层 203 模块架构目录与 AST 依赖倒置门禁（`arch_layer_catalog.py`）、文档双向真值审计引擎（`doc_truth_auditor.py`）、默认强制显式核验审监能力档位与源池门禁的锁安全三审双监 WAL 文档修订生命周期（`governed_doc_lifecycle.py`）、`python -m agent_coop docs` 与 `python -m agent_coop pool-gate` 子命令，以及客观探测假阳性拦截（`semantic_probe_error`）、可配源池停用门禁与开启模块（`pool_gate_policy.py`、`cli_pool_gate_commands.py`）和用户可配置选择/源池使用频度权重/审监能力下限模块（`user_selection_policy.py`、`--selection-policy`、`--pool-weights`、`--prior-pool-usage`），并全面刷新 `README.md`、`docs/design.md`、`docs/roadmap.md`、`docs/runtime-adapters.md` 与 `docs/diagrams/`（当前状态：`merged_to_local_main`，`merged_to_main: true`、`pushed_to_origin: false`、`released: false`）。前期恢复前置依据保留于 [开发治理与监督失效修复](../coordination/requests/governance-enforcement-20261011/result.md)。

### 受管产品切片矩阵

下表为人类审阅与 `python -m agent_coop docs audit / sync-status` 共同消费的**唯一同源切片定义**（消除 Markdown 与外部 JSON 双轨维护）：

| `roadmap_item_id` | `work_ref` | `coverage` | `depends_on` | `requirement` |
|---|---|---|---|---|
| `AC-P0-REUSE` | `slice-ac-p0-reuse` | `full_item` | `—` | 固定上游复用、许可证、Windows 与调用语义及 Store/runner/monitor/adapter owner 边界 |
| `AC-PROD-CONFORMANCE` | `slice-ac-prod-conformance` | `full_item` | `AC-P0-REUSE` | 通用项目设定承接、可配源池停用门禁与开启、用户可配置模型选择与源池频度权重及审监能力下限、多源异族角色分配、独立语义审核与动作阻断恢复前置 |
| `AC-P0-REVIEW-INTAKE` | `slice-ac-p0-review-intake` | `full_item` | `AC-P0-REUSE` | 严格收票与无效票回归基线 |
| `AC-ONB-INSPECT` | `slice-ac-onb-inspect` | `full_item` | `AC-P0-REUSE` | 跨用户客观运行时环境发现、前置源池门禁跳过、结构化语义错误探针拦截、隔离 PATH/shim 解析与 ProjectSnapshot 诊断 |
| `AC-PROD-RECORD` | `slice-ac-prod-record` | `full_item` | `AC-P0-REUSE` | Roadmap binding、文档锁保护、暂存后继提案及多 Agent / Design / Arch / Roadmap 单源派生投影 |
| `AC-PROD-DOC-LIFECYCLE` | `slice-ac-prod-doc-lifecycle` | `full_item` | `AC-PROD-RECORD` | 六层架构目录 AST 依赖倒置门禁、代码/CLI/锚点/切片表双向真值审计与默认强制审监档位及源池门禁核验的锁安全三审双监 WAL 文档修订生命周期 |
| `AC-PROD-RESUME` | `slice-ac-prod-resume` | `full_item` | `AC-PROD-RECORD` | 跨协调者 epoch/scope 隔离、NTFS WAL 崩溃事务围栏、断点续航 reconciliation 与冷恢复单次调用校验复用 |
| `AC-PROD-MONITOR` | `slice-ac-prod-monitor` | `full_item` | `AC-PROD-RECORD` | 无头子进程派发前源池门禁硬拦截、stdin EOF/环境隔离、双计时器活跃检测与进程树清理防挂起看门狗 |
| `AC-PROD-PIPELINE` | `slice-ac-prod-pipeline` | `full_item` | `AC-P0-REVIEW-INTAKE, AC-PROD-RESUME, AC-PROD-MONITOR` | 不相交写集并发认领、按后端资源池管理性启停与 AIMD 并发控制及波次并行 BusinessDagOrchestrator 编排 |
| `AC-PROD-MULTIPOOL-DAG` | `slice-ac-prod-multipool-dag` | `full_item` | `AC-ONB-INSPECT, AC-PROD-MONITOR, AC-PROD-PIPELINE, AC-PROD-DOC-LIFECYCLE` | 多后端套餐池可配启停门禁、AIMD 并发与频度权重均衡、旗舰多源异族三审双监仲裁、关键文档受治闭环与波次并行 DAG 主线验收 |

## 历史交付入口

- 关键受治文档全生命周期管理、可配置源池停用门禁与开启恢复及客观能力探测与用户选择/源池频度权重解耦（`governed-doc-lifecycle-and-sync-20261209`）：候选 `68e0c1c1323a9ffd6cb65ce269837ffac7ed3aea` 经 8 家族 × 4 启用资源池四审 `PASS` + 双监 `SUPPORT` 通过并获用户确认快进合入本地 `main`，24 份无交集写集回执与仲裁原件见 [结果](../coordination/requests/governed-doc-lifecycle-and-sync-20261209/result.md)。
- 统一产品 CLI 入口、遗留 `.runtime` 全栈首次合流与 23 个超限模块拆分及冷恢复校验复用（`unified-cli-and-legacy-merge-20261209`）：候选 `e50a2e2bd55d0af42506658865fcdb14b31da946` 经 7 家族 × 4 资源池三审双监通过并获用户确认合入本地 `main`（收口提交 `1bad8aa6a5b33ad18c870e4b00527758b3c30232`），249 文件溯源清单与证据见 [结果](../coordination/requests/unified-cli-and-legacy-merge-20261209/result.md)。
- `stage_contracts` 与 Phases 1–4 多源能力发现、按池 AIMD 并发、波次并行 WAL-DAG、无头防挂起看门狗与状态投影器主线集成（`main-merge-phases1to4-20261209`）：已在本地 `main` `9d2ceba330cd19fad08423a7a6ba7874f2874581` 合入，见 [结果](../coordination/requests/main-merge-phases1to4-20261209/result.md)。
- 隔离纵向样例初始批次（`isolated-workflow-20261010`）：[复用裁定](../coordination/requests/isolated-workflow-20261010/reuse-decision.md)、[具体计划](../coordination/requests/isolated-workflow-20261010/implementation-plan.md)、[G0 接收](../coordination/requests/isolated-workflow-20261010/result-g0.md)、[角色纠偏](../coordination/requests/isolated-workflow-20261010/role-correction.md) 及 [交付记录](../coordination/requests/isolated-workflow-20261010/result.md)。
- 开发交流与归档（`communication-archive-20261010`）：候选 `8e8f6f054c972e27dd234adf31a29ffbf12471bd` 已接收，见 [结果](../coordination/requests/communication-archive-20261010/result.md)。
- 文档组织规范（`docs-organization-20261010`）：候选 `25690df055a09ea71c7edb4dba163e191b5e9857` 已接收，见 [结果](../coordination/requests/docs-organization-20261010/result.md)。
- 图集修订（`diagrams-review-20261010`）：首轮 B1–B3 已闭合，见 [结果](../coordination/requests/diagrams-review-20261010/result.md)。
- 阶段角色、触发与经验吸收（`role-experience-review-20261010`）：已在 `main` `cb0793d` 合入，见 [结果](../coordination/requests/role-experience-review-20261010/result.md)。
- 工程规范与团队自举（`bootstrap-engineering-20261010`）及前端续作与状态维护（`frontend-state-contract-20261010`）：见 [自举请求](../coordination/requests/bootstrap-engineering-20261010/request.md) 与 [前端状态合同请求](../coordination/requests/frontend-state-contract-20261010/request.md)。

## 按依赖推进（平台宏观阶段 P0–P5）

| 阶段 | 范围 | 关联受管切片 | 退出证据 |
|---|---|---|---|
| P0 复用裁定 | 核对候选底座、既有 ACP 提取边界、运行时扩展面、配置目录发现与收票基线 | `AC-P0-REUSE`、`AC-P0-REVIEW-INTAKE`、`AC-PROD-CONFORMANCE` | 固定底座与边界；严格收票与治理前置生效 |
| P1 只读纵向贯通 | 项目快照、跨用户环境发现、锁安全状态投影、关键文档真值审计、轻量只读 Web | `AC-ONB-INSPECT`、`AC-PROD-RECORD`、`AC-PROD-DOC-LIFECYCLE` | 同 revision 状态投影、代码↔文档双向真值对账与证据导航；未实现动作明确禁用 |
| P2 有界执行 | 可配源池停用门禁与开启、用户模型选择与频度权重、审监能力下限与异族分配、防挂起看门狗、异族三审双监 | `AC-PROD-MONITOR`、`AC-PROD-PIPELINE` | 隔离工作树实际交付、停用源池零进程误调、防挂起进程树回收、弱模型禁入审监与缺证据阻断 |
| P3 持久协作 | 跨协调者 epoch 围栏、Win32 NTFS WAL 恢复、冷恢复单次校验复用、多池并行 DAG | `AC-PROD-RESUME`、`AC-PROD-MULTIPOOL-DAG` | 崩溃不重复派发；不相交写集并行零越界；暂停与断续开发跨重启恢复 |
| P4 插件与通用流程设计 | 多角色推荐与多方评审、完整通用 RuntimeAdapter/ProjectAdapter 插件、离线评测 | 待后续切片 | 两类不同项目使用同一通用模板；评审与发布版本可追溯 |
| P5 可选受控优化 | 有预算的试用、效果对照、激活与撤回 | 待后续切片 | 无实证改善不晋级；不扩大权限 |
