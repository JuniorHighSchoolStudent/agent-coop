# 实施路线

这是产品切片路线，不是已批准的逐步实施计划。完整验收条件见 [产品设计](design.md)。

## 当前交付

- 2026-10-10：新建独立仓库并初始化通用多 Agent 协作产品设计与隔离样例边界。
- 2026-12-09：本地 `main`（`1bad8aa6a5b33ad18c870e4b00527758b3c30232`，196 模块基线）已完成 `stage_contracts`、Phases 1–4 多源能力发现/按池 AIMD 并发/波次并行 WAL-DAG/无头防挂起看门狗、统一产品 CLI、遗留 `.runtime` 全栈合流及 23 个超限模块拆分、冷恢复单次调用校验复用的主线集成。
- 2026-12-10：主线 `main`（快进合入候选 `68e0c1c1323a9ffd6cb65ce269837ffac7ed3aea`、`45c1fbd63eb0bc806b9fc7be609466906eb91810` 与 `4bcc57ab4f2d17dfd30d32bf6754ca9a630adc17`，前序主线基线 `03ae015040258e461acdc0ecc237e1bb8935d1d8`）正式集成关键受治文档全生命周期自举管理（`AC-PROD-DOC-LIFECYCLE`，含 `doc_truth_auditor.py`、`doc_hygiene_auditor.py` 与仓内 `coordination/doc-governance-policy.json` 范围洁净度及实时指标自举门禁）、客观能力探测与用户选择/源池频度权重/旗舰审监能力下限解耦及全链路可配置源池停用门禁与开启恢复能力（`pool_gate_policy.py`、`cli_pool_gate_commands.py`），并完成全仓 14 份活文档与配置草案去品牌硬编码清理；同日完成 `AC-PROD-DASHBOARD-ONBOARD-MCP` 主线快进合入（候选 `b7d3d9012600924da32b91c06b0ceedef1ad756d`，新增三层用户/项目配置中心 `config`、任意外部仓库零侵入挂载 `onboard`、本地 HTTP+SSE 实时状态与交互式配置控制台 `dashboard`、标准 `stdio` MCP 服务 `mcp` 与标准零依赖 `pyproject.toml` 分发，主线基线 `cb3d2be7e6f2d15a021464b69ea851b846113797` 达 211 个模块与 18 个子命令）；同日完成多泳道依赖转换可视化基线（`21c1ca47989eb352c2e6383046d8dcb09883d34f`，214 模块）主线合入，完成项目业务驱动动态泳道基线（`bf790d2d7fc537e9bf053f743c59ded6ab019cd3`，215 模块）主线合入，完成统一网页绑定基线（`b13401b248b78685f2d557730282b24d7c6183f8`，216 模块）主线合入，并完成已存在项目配置仓库的 `onboard` 无损幂等复用、`onboard --serve` / `dashboard` 在运行看板端口智能复用及自动拉起浏览器 Web 前端修复主线快进合入（候选 `9318f861b3c279373dff7f059c939488b5f92519`，主线保持六层 216 个 `agent_coop/*.py` 模块与 18 个统一 CLI 子命令）。

## 当前开发团队与多源动态协作约束

以下为本仓在持久守护 Scheduler 完整投产前的**项目级开发协作策略**——产品内核仅提供默认空权重（等权 `1.0x`）、完全可配置的 `default → global → project` 三层配置能力；本仓自身开发活动的源池启停与频度权重设定仅通过本地未跟踪开发配置槽（`.git/agent-coop/project-config.json`）或当次请求证据输入产品通用 CLI/API 消费，绝不固化为产品内置设定或品牌路由；产品完整实现后由 [design §5.1](design.md#51-项目内的协作文件) 的 `team.yaml` 承接，本节届时只引用它，不形成双权威。

| 职责槽位 | 声明式源池与模型选择机制（零品牌硬编码、零未授权 `custom` 模型） | 职责、能力下限与独立性约束 |
|---|---|---|
| 协调 / 拆包 / 受审集成 | 当前协调会话（调用 `BusinessDagOrchestrator`、`DisjointWriteSetClaimManager`、`FencedEpochCoordinator`、`pool-gate` 与 `docs` 门禁） | 负责拆包、不相交写集认领、无头看门狗派发、门禁验证与受审集成；**编写 `.py` 产品/测试代码字节数强制为 `0`，评审/监督投票数为 `0`** |
| 波次并行实现 / 返修 | 由 `discover` 客观分层证据结合版本化策略的 `pool_gates`（仅限 `enabled: true` 源池）、`allowed_model_sources` 与 `pool_usage_weights` 动态均衡选路 | 按无交集写集波次并行承担方案实现、测试与返修；作者所属 `origin_family` 自动进入污染集，不得参与本候选任何评审或监督席位 |
| 旗舰跨家族内容评审 | ≥3 个与全部作者家族两两互不相交的独立已启用池旗舰 `tier_s1` 家族会话（由 `allocate` / `select_audit_quorum` 机械校验） | 落盘读取冻结候选提交独立审计架构/SOLID/SSOT、契约符合性与测试边界；**通过 `audit_role_min_tiers` 强制 `tier_s1` 旗舰下限，禁止 `flash` / `tier_s2` / `tier_e3` 弱模型担任评审席** |
| 旗舰跨家族独立监督 | ≥2 个与全部作者及评审席家族均两两互不相交的独立已启用池旗舰 `tier_s1` 家族会话（严禁调用任何 `enabled: false` 停用池） | 独立核对唯一写入与锁边界、漏验、提前宣称合入/发布或缺失原件；**通过 `audit_role_min_tiers` 强制 `tier_s1` 旗舰下限，严禁轻量弱模型担任监督席** |

- **探测事实、可配源池停用/开启门禁与额度频度权重分离**：无状态探针只能核实“当前能否握手调用”，无法感知各订阅池剩余配额或团队当前启停计划；因此产品将 `pool_gates`（单池 `enabled: true/false`）、`enforce_pool_gates`（门禁检查总开关 `true/false`）、`default_pool_enabled`、`pool_usage_weights`（停用单池时保留其正权重配置，一键开启即可恢复按原权重参与频度轮转）、`allowed_model_sources` 与 `audit_role_min_tiers` 统一置于用户可配策略层，并贯穿探测、分配、并发追踪、子进程执行与仲裁收票五道边界。
- **按池自适应并发与可逆启停切换**：各已启用 `backend_pool_id` 独立维护 AIMD 并发配额（`default_limit=4`）；任一源池在项目策略中设为 `enabled: false` 时由 `discover` / `pool-gate` / `allocate` / `watched-exec` / `docs apply` 全链路机械拦截，后续如需恢复只需在策略文件或 CLI（`pool-gate --enable-pool <pool_id> --write-policy`）中切换为 `enabled: true` 即可零代码改动即时开启。

## 当前产品切片：隔离纵向样例与核心治理组件

当前活跃交付入口为 [无损幂等 Onboard、端口智能复用与自动拉起 Web 前端结果](../coordination/requests/idempotent-onboard-serve-20261210/result.md)（单源派生视图见 [幂等接入与起服状态投影](../coordination/requests/idempotent-onboard-serve-20261210/product-collab-design-arch-roadmap-projection-20261210.md)，代码绑定摘要清单见 [受治文档代码绑定清单](../coordination/requests/idempotent-onboard-serve-20261210/governed-doc-code-bindings-20261210.json)）：在已合入主线基线 `b13401b248b78685f2d557730282b24d7c6183f8`（见 [前序 216 模块统一网页绑定结果](../coordination/requests/unified-onboard-web-binding-20261210/result.md)）之上，代码树涵盖六层 216 个 `agent_coop/*.py` 模块与 18 个统一 CLI 子命令——修复在已含 `.git/agent-coop/project-config.json` 或 `coordination/project-config.json` 的仓库上重复执行 `onboard` / `onboard --serve` 抛出 `already_onboarded` 的阻断缺陷，默认无损保留用户既有 `pool_gates` / `pool_usage_weights` / `swimlanes` 配置并刷新快照与本机注册表（显式 `--strict-new` 保留严格新建语义），同时让 `onboard --serve` 与 `dashboard` 自动复用同端口已运行看板或避让外部占用端口并自动打开绑定的 Web 前端 URL（支持 `--no-open` 与 `AGENT_COOP_NO_BROWSER=1` 无头抑制；精确候选/合入状态以 `result.md` 为唯一权威）。前期恢复前置依据保留于 [开发治理与监督失效修复](../coordination/requests/governance-enforcement-20261011/result.md)。

### 受管产品切片矩阵

下表为人类审阅与 `python -m agent_coop docs audit / sync-status` 共同消费的**唯一同源切片定义**（消除 Markdown 与外部 JSON 双轨维护）：

| `roadmap_item_id` | `work_ref` | `coverage` | `depends_on` | `requirement` |
|---|---|---|---|---|
| `AC-P0-REUSE` | `slice-ac-p0-reuse` | `full_item` | `—` | 固定上游复用、许可证、Windows 与调用语义及 Store/runner/monitor/adapter owner 边界 |
| `AC-PROD-CONFORMANCE` | `slice-ac-prod-conformance` | `full_item` | `AC-P0-REUSE` | 通用项目设定承接、可配源池停用门禁与开启、用户可配置模型选择与源池频度权重及审监能力下限、多源异族角色分配、独立语义审核与动作阻断恢复前置 |
| `AC-P0-REVIEW-INTAKE` | `slice-ac-p0-review-intake` | `full_item` | `AC-P0-REUSE` | 严格收票与无效票回归基线 |
| `AC-ONB-INSPECT` | `slice-ac-onb-inspect` | `full_item` | `AC-P0-REUSE` | 跨用户客观运行时环境发现、前置源池门禁跳过、结构化语义错误探针拦截、隔离 PATH/shim 解析与 ProjectSnapshot 诊断 |
| `AC-PROD-RECORD` | `slice-ac-prod-record` | `full_item` | `AC-P0-REUSE` | Roadmap binding、文档锁保护、暂存后继提案及多 Agent / Design / Arch / Roadmap 单源派生投影 |
| `AC-PROD-DOC-LIFECYCLE` | `slice-ac-prod-doc-lifecycle` | `full_item` | `AC-PROD-RECORD` | 六层架构目录 AST 依赖倒置门禁、代码/CLI/锚点/切片表/范围洁净度/实时指标双向自举真值审计与默认强制审监档位及源池门禁核验的锁安全三审双监 WAL 文档修订生命周期 |
| `AC-PROD-RESUME` | `slice-ac-prod-resume` | `full_item` | `AC-PROD-RECORD` | 跨协调者 epoch/scope 隔离、NTFS WAL 崩溃事务围栏、断点续航 reconciliation 与冷恢复单次调用校验复用 |
| `AC-PROD-MONITOR` | `slice-ac-prod-monitor` | `full_item` | `AC-PROD-RECORD` | 无头子进程派发前源池门禁硬拦截、stdin EOF/环境隔离、双计时器活跃检测与进程树清理防挂起看门狗 |
| `AC-PROD-PIPELINE` | `slice-ac-prod-pipeline` | `full_item` | `AC-P0-REVIEW-INTAKE, AC-PROD-RESUME, AC-PROD-MONITOR` | 不相交写集并发认领、按后端资源池管理性启停与 AIMD 并发控制及波次并行 BusinessDagOrchestrator 编排 |
| `AC-PROD-MULTIPOOL-DAG` | `slice-ac-prod-multipool-dag` | `full_item` | `AC-ONB-INSPECT, AC-PROD-MONITOR, AC-PROD-PIPELINE, AC-PROD-DOC-LIFECYCLE` | 多后端套餐池可配启停门禁、AIMD 并发与频度权重均衡、旗舰多源异族三审双监仲裁、关键文档受治闭环与波次并行 DAG 主线验收 |
| `AC-PROD-DASHBOARD-ONBOARD-MCP` | `slice-ac-prod-dashboard-onboard-mcp` | `full_item` | `AC-PROD-CONFORMANCE, AC-PROD-DOC-LIFECYCLE` | 标准 `pyproject.toml` 零依赖分发、三层用户/项目配置中心与选路影响预览（`config`）、任意外部仓库零侵入挂载（`onboard`）、本地 HTTP+SSE 实时状态与交互式配置控制台（`dashboard`）及双帧标准 `stdio` MCP 服务（`mcp`） |

## 历史交付入口

- 关键受治文档全生命周期管理、可配置源池停用门禁与开启恢复及客观能力探测与用户选择/源池频度权重解耦（`governed-doc-lifecycle-and-sync-20261209`）：候选 `68e0c1c1323a9ffd6cb65ce269837ffac7ed3aea`、`45c1fbd63eb0bc806b9fc7be609466906eb91810` 与 `4bcc57ab4f2d17dfd30d32bf6754ca9a630adc17` 均经 8 家族 × 4 启用资源池四审 `PASS` + 双监 `SUPPORT` 通过并快进合入 `main`（共 27 份无交集写集回执，收口提交 `03ae015040258e461acdc0ecc237e1bb8935d1d8`），完整仲裁原件见 [结果](../coordination/requests/governed-doc-lifecycle-and-sync-20261209/result.md)。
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
| P1 只读纵向贯通 | 项目快照、跨用户环境发现、锁安全状态投影、关键文档自举真值审计、轻量只读 Web | `AC-ONB-INSPECT`、`AC-PROD-RECORD`、`AC-PROD-DOC-LIFECYCLE` | 同 revision 状态投影、代码↔文档/图集双向自举对账与证据导航；未实现动作明确禁用 |
| P2 有界执行 | 可配源池停用门禁与开启、用户模型选择与频度权重、审监能力下限与异族分配、防挂起看门狗、异族三审双监 | `AC-PROD-MONITOR`、`AC-PROD-PIPELINE` | 隔离工作树实际交付、停用源池零进程误调、防挂起进程树回收、弱模型禁入审监与缺证据阻断 |
| P3 持久协作 | 跨协调者 epoch 围栏、Win32 NTFS WAL 恢复、冷恢复单次校验复用、多池并行 DAG | `AC-PROD-RESUME`、`AC-PROD-MULTIPOOL-DAG` | 崩溃不重复派发；不相交写集并行零越界；暂停与断续开发跨重启恢复 |
| P4 插件与通用流程设计 | 多角色推荐与多方评审、完整通用 RuntimeAdapter/ProjectAdapter 插件、离线评测 | 待后续切片 | 两类不同项目使用同一通用模板；评审与发布版本可追溯 |
| P5 可选受控优化 | 有预算的试用、效果对照、激活与撤回 | 待后续切片 | 无实证改善不晋级；不扩大权限 |
