# 实施路线

这是产品切片路线，不是已批准的逐步实施计划。完整验收条件见 [产品设计](design.md)。

## 当前交付

- 2026-10-10：用户授权新建独立仓库；通用设计从交易系统草案提取。
- 仓库初始化包含 README、统一 agent 入口、设计、扩展约定和拟议配置示例。
- 初始化为设计仓；后继隔离样例的实现、接收与未完成范围统一见下方当前切片入口，不将样例等同完整平台。

## 当前开发团队与调用约束（2026-10-10）

以下为本仓当前唯一绑定位置；属 Scheduler 未实现前的临时人工协作安排，不是已实现的 Scheduler。产品实现后由 design §5.1 的 `team.yaml` 承接角色绑定，roadmap 届时只引用它，禁止形成双权威。

| 角色 | 绑定 | 职责与独立性约束 |
|---|---|---|
| 集成者 / 派发者 | Codex | 负责拆分、排序、工作树分配、派发 CodeBuddy、收集交付、组织评审、运行验证与受审集成；维护计划、证据和当前状态；不直接编写产品逻辑、测试实现或代码修复 |
| 实现 / 执行 | CodeBuddy + `deepseek-v4-pro` | 负责全部受派产品实现、测试实现和代码修复；不能占用独立评审席位 |
| 项目适配 / SSOT / SOLID 主审 | CodeBuddy + `glm-5.3` | 独立 actor/session，不得是作者 |
| 执行可靠性 / 边界 / 验证主审 | CodeBuddy + `kimi-k3-2` | 独立 actor/session，不得是作者 |
| 独立监督者 | Kimi Code CLI | 监督派发、实现、评审、集成的边界及证据；核对当前状态并推动过时/矛盾项处置；使用独立会话，不兼任本轮作者或必需评审席位 |

- 当前由 Codex 人工派发不冒充产品 Scheduler；产品实现后，Codex 通过 Scheduler 入口提交请求，由 Scheduler 执行身份、资源与状态校验。
- 两组评审须为独立 actor/session，且都不能是作者本人。
- Kimi Code 已由用户明确要求加入本仓开发：Codex 在规范/计划接收前及关键实现批次交付时，派发有界只读监督。检查是否推进既定出口、越过唯一写入边界、漏验或重复计算、放宽范围/判据、通过及关闭是否有原件。意见保存在同一请求目录；有 blocking 时阻断对应接收，修正后由该监督会话或具名独立替补复核。它不替代两组 CodeBuddy 必需评审，也不以监督在线代替有效意见。所需监督缺席时保持待监督，不自动降级或冒充通过。
- Claude Code：用户声明额度耗尽，暂停所有新派发；不自动恢复，恢复需经显式配置变更与可用性核验。
- 用户已明确CodeBuddy实现按多实例并行，默认容量与配置语义统一见[design §7.3](design.md#73-资源与预算)；本次人工派发按该默认值执行，替代原临时2路限制。用户2026-10-11明确取消固定评审/返工轮次上限，以目标验收、必需证据完整及独立关闭为完成条件；不以两轮、唯一修复或换算后的固定总调用数阻断仍需推进的工作。每次max-turns20及单次看护仍保留，实际用量逐次记账；用户显式配置的成本/资源预算仍生效，未配置不自行补一个次数上限。后继派发须引用未决finding及修复、材料或诊断依据；重复同一失败先调查和调整，不原样盲重跑。轮次规则权威见[design §7.3](design.md#73-资源与预算)，工作包与准确状态见当前请求。
- Kimi Code 与 CodeBuddy 的 `kimi-k3-2` 是不同 runtime/session，分别核验能力和实际模型身份；当前 Kimi Code 使用宿主已配置的默认 profile，调用时记录可观测的模型信息，未知保持 unknown，不静默替换。监督并发 1、单次最长 10 分钟，由 Codex 手工看护和在超时后停止本次调用；CLI 未提供 turns/token 硬限时明确记为未实施，不宣称产品预算门禁已实现。
- 当前分配仅适用于本仓，不继承 ABM owner。

## 当前产品切片：隔离纵向样例

当前本地 `main` 主线最新集成交付为 [统一产品 CLI 入口、遗留 `.runtime` 全栈首次合流与 23 个超限模块拆分及冷恢复校验复用主线结果](../coordination/requests/unified-cli-and-legacy-merge-20261209/result.md)（单源派生视图见 [统一 CLI 与遗留栈合流状态投影](../coordination/requests/unified-cli-and-legacy-merge-20261209/product-collab-design-arch-roadmap-projection-20261209.md)，全量 249 个 `.py` 文件逐项来源与 SHA-256 见 [逐文件溯源清单](../coordination/requests/unified-cli-and-legacy-merge-20261209/legacy-runtime-import-and-split-manifest-20261209.json)）：在本地 `main` 已合入 [Phases 1–4 主线集成结果](../coordination/requests/main-merge-phases1to4-20261209/result.md)（`9d2ceba330cd19fad08423a7a6ba7874f2874581`，36 个 `agent_coop/*.py` 与 34 个 `tests/*.py`）基础上，首次将 `.runtime` 遗留栈完整归集入仓并将全部 23 个 `>500` 行模块内聚拆分至硬上限以内（`agent_coop/*.py` 扩展至 196 个、`tests/*.py` 扩展至 53 个，闭合 `LEGACY-RUNTIME-STACK-DEFERRED-3FILES-01` 并激活 `StoreBeginWriterTest`），同时落地 `python -m agent_coop discover / allocate / project-status / watched-exec` 统一命令行入口、`COLD-RECOVERY-REPEAT-VALIDATION-COST-01` 单次冷恢复校验复用及 `WIN-WATCHDOG-TEMPDIR-WINERROR32-01` 看门狗句柄清理加固（当前状态：`merged_to_local_main`，已通过 7 家族 × 4 资源池跨源三席内容评审 `PASS`、双席独立监督 `SUPPORT` 并经用户确认快进合入本地 `main` `e50a2e2bd55d0af42506658865fcdb14b31da946`；`merged_to_main: true`、`pushed_to_origin: false`、`released: false`）。前期治理背景保留于 [开发治理与监督失效修复](../coordination/requests/governance-enforcement-20261011/result.md)；完整平台与 Web 控制台仍未宣称整体交付。

用户于2026-10-10选定仅隔离样例跑通多agent、归档、本机副本与清理。Codex集成和专门发包，实际CodeBuddy + deepseek-v4-pro实现、双独立CodeBuddy评审席与原生Kimi监督；角色纠偏及草稿接管见[交接记录](../coordination/requests/isolated-workflow-20261010/role-correction.md)。[复用裁定](../coordination/requests/isolated-workflow-20261010/reuse-decision.md)、[具体计划](../coordination/requests/isolated-workflow-20261010/implementation-plan.md)及[G0接收](../coordination/requests/isolated-workflow-20261010/result-g0.md)保留为阶段依据。

上一隔离批次的准确候选、静态范围接收、实际验证、历史根因unknown及live权限限制见[隔离样例交付记录](../coordination/requests/isolated-workflow-20261010/result.md)；新的治理修复仅在上方活动入口维护。静态接收不自动开放live，不宣称完整P1/P2/P3已交付，不启用OS定时任务。后继合同与实现继续经专门发包、独立审核和监督。

最近交付的接收与 Git 集成证据见下方历史入口；本节只维护有效下一步，不复制回执或另建状态台账。

## 历史交付入口

- 开发交流与归档（communication-archive-20261010）：候选 `8e8f6f054c972e27dd234adf31a29ffbf12471bd` 已接收，社区依据、两席评审、原生监督与本人澄清、集成状态见 [结果](../coordination/requests/communication-archive-20261010/result.md)。AGENTS 维护人工操作，design §5.2 维护技术合同；该次为人工规约交付；后继自动能力以当前切片结果为准。

- 文档组织规范（docs-organization-20261010）：候选 `25690df055a09ea71c7edb4dba163e191b5e9857` 已接收，规则归 AGENTS、导航归 README；社区取舍、两席独立评审、Kimi Code 监督与 Git 集成状态见 [结果](../coordination/requests/docs-organization-20261010/result.md)。该次未实现自动门禁；后继实现及验证以当前切片结果为准。

- 图集修订（diagrams-review-20261010）：新候选已接收，首轮 B1–B3 已闭合，候选、实现、两席复审、独立监督与合入状态统一见 [结果](../coordination/requests/diagrams-review-20261010/result.md)；未实现产品功能。

- 阶段角色、触发与经验吸收（role-experience-review-20261010）：已接收并在 main cb0793d 合入，证据见 [结果](../coordination/requests/role-experience-review-20261010/result.md)；design §4.2/§7.1/§7.4/§7.5/§7.6/§9.1 及验收47–54继续有效。Jev 仍沿 P0 调研→P4 离线评测→P5 受控激活，未启用。

- 工程规范与团队自举（bootstrap-engineering-20261010）：已接收，规范与团队约束继续有效，候选及评审链见 [请求](../coordination/requests/bootstrap-engineering-20261010/request.md)；已完成步骤退出当前视图。
- 前端续作与状态维护（frontend-state-contract-20261010）：已接收，其合同继续有效，证据见 [请求](../coordination/requests/frontend-state-contract-20261010/request.md)；当前合同补充入口已由 role-experience-review-20261010 取代。

## 按依赖推进

| 阶段 | 范围 | 退出证据 |
|---|---|---|
| P0 复用裁定 | 核对 oh-my-agent 与其他候选底座、既有 ACP 提取边界、四运行时和 OpenCode 扩展面、配置目录发现 | 固定一个底座；许可证/依赖边界、能力矩阵和选择理由明确；没有先重复自研再比较 |
| P1 只读纵向贯通 | 项目快照、状态文件、候选流程、dry-run、轻量 Web；探索项目与配置推荐仅提供只读表单/dry-run（无真实模型驱动，见 design §8.1） | 同 revision 的状态投影与证据导航；不执行真实模型任务；前端首版可见但未实现动作明确禁用/演示，不假活跃 |
| P2 有界执行 | 推荐执行者、其他初始运行时、交付握手、独立评审、Kimi 监督、观察采集；实际模型驱动自然语言探索/推荐与真实启动/暂停/恢复（受控样例，见 design §7.8/§8.1） | 隔离样例实际交付、取消与缺证据阻断；真实启动/暂停/恢复可复核，不冒充生产接入 |
| P3 持久协作 | 调度恢复、资源与权限、动态入队/节点变更、适用经验检索；崩溃后持久恢复（暂停持久、断续开发续作，见 design §7.8） | 崩溃不重复派发；在途身份稳定；状态可解释；暂停与断续开发跨重启持久恢复 |
| P4 插件与通用流程设计 | 多角色推荐与多方评审、插件管理、Desktop/项目接收、离线改进评测 | 两类不同项目使用同一通用模板；评审与发布版本可追溯 |
| P5 可选受控优化 | 有预算的试用、效果对照、激活与撤回 | 无实证改善不晋级；不扩大权限 |

P0复用裁定、能力证据、具体计划及后继交付统一见上方当前切片。各阶段按准确候选审核；静态验收与隔离样例live准入分开举证，不因一项通过自动越过另一项门禁。

2026-10-10 用户授权的隔离纵向样例在限定范围内承接 runner、执行适配与只读 Web；它不代表上述完整产品切片均已完成。先选型/计划审核、再离线验证、再受审实跑的依赖顺序保持有效。

“最终执行者推荐 CodeBuddy + DeepSeek V4-Pro”不意味着设计、集成和审核全部交给它。团队角色按用户配置，各项身份独立性及项目原 owner 合同保持有效。
