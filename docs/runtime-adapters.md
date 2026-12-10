# 运行时与模型扩展约定

状态：完整接入设计合同；固定隔离样例的实现、接收与未知项由[实施路线](roadmap.md)的当前结果入口维护，不等同完整接口已交付。产品总体合同以 [design.md](design.md) 为准。

## 分离的配置维度

| 维度 | 职责 |
|---|---|
| Role | 目标、输入输出、允许职责与独立性要求 |
| ExecutionProfile | 绑定 runtime、provider/model、预算、权限及账号组 |
| RuntimeAdapter | 某类 agent 的启动、协议、事件、取消、恢复与能力探针 |
| ProjectAdapter | 项目事实、任务引用、工作目录及原证据位置 |
| GateAdapter | 项目原验证命令、验收条件与接收入口 |

原生模型网关由宿主 agent 管理时，profile 可以不单列 provider；需要显式 provider 的宿主则保留完整命名空间。适配器负责映射，不强行把所有模型 ID 变为一种格式。新增 profile 不新增角色类型，新增 runtime 不改工作流拓扑。

## 推荐执行者

用户指定的推荐为 CodeBuddy + DeepSeek V4-Pro，model ID 为 `deepseek-v4-pro`。2026-10-10 的本机 `codebuddy --help` 列出这个 ID，并支持 `--acp`、`--model`、`--settings`、结构化输出和会话恢复；[DeepSeek 官方文档](https://api-docs.deepseek.com/)也列出该模型 ID。

这只证明名称及宣告能力，未验证实际登录、配额、质量或使用成本。执行前 doctor 必须核对本机版本、所需能力及配置可用性；需真实模型调用的可用性检查应单独列明预算。不可用时返回明确阻断，不自动换用其他模型。不同任务的推荐可以由后续评测证据更新。

## 异构模型评审

推荐支持两组 CodeBuddy reviewer profile：GLM 负责项目适配主审，Kimi K3 负责执行/恢复合同主审，必要条目交叉复核。职责分工可由用户改变；模型名称本身不证明具备所需质量。

用户已确认逻辑名称 `glm3`、`kimi-k3` 对应本机提供的 `glm-5.3`、`kimi-k3-2`。这仅确认模型映射，不证明实际调用可用或评审质量。它们共享宿主也必须有独立会话身份；共享同一账号的并发与配额由一个账号组约束。Kimi Code CLI 监督者作为另一个 runtime/profile 配置，不与 CodeBuddy 的 Kimi profile 混称。

评审覆盖矩阵及版本门禁见 [design.md](design.md) §8.5。完整性以必需检查项均有有效证据衡量，不能按通过票数量或“没有发现问题”的自然语言结论判断。

## 根据配置清单与能力推荐

RuntimeAdapter 从宿主正式支持的模型目录、配置 schema 或 ACP configOptions 发现可选配置；缺少发现接口时允许用户显式登记，并标为手工来源。不扫描私有账户文件，不猜测 model ID，也不因名称相似合并不同 provider 的条目。

目录快照记录 runtime/version、provider/model ID、可选参数、来源、观测时间和有效期；区分宿主列出、账号可用及实际调用已验证。账号或网络不可访问时标为 unknown，目录过期时刷新或请求用户确认，不能显示仍然有效的绿色状态。

推荐过程先过滤角色必需能力、权限、预算、运行平台和输出合同，再比较适用的实测证据与用户偏好。编码、项目理解、审查、上下文容量、结构化交付、延迟与成本分别记录；能力宣告、官方说明、当前项目评测和用户经验保留不同来源等级，未知数值不填零，不生成没有证据的精确排名。缺少质量数据时只给出可行候选和待验证项；有预算后再开展有界评测。

建议输出候选 profile、适配理由、不满足/未知项、能力出处、目录快照、评测版本以及切换影响。推荐器作为可配置设计/intake 角色或确定性过滤流程，复用现有请求入口；用户选择后产生版本化绑定。多人评审的独立身份、异构模型要求及账号配额继续受 ReviewPolicy 和 Scheduler 管理。

目录刷新、模型下线或新模型出现只生成状态变化与替换建议；不能静默改变 active profile 或在途 attempt。自动选择只限用户预授权的候选集合和既定评测策略；用户这次确认三种推荐模型，不等于授权以后自动换模型。

## 适配器接口与准入

以下固定通用接口语义；现有隔离样例只承接限定子集，不能将局部command/invoke实现视为全部通用API已交付：

- `probe`：获取版本和能力，区分 supported、unsupported、unknown。
- `start`：接收已经授权的 attempt、工作目录、profile、输入与预算，返回精确进程/会话身份。
- `events`：输出规范化进展、权限等待、工件、usage 和终态事件；不能将原始 token 输出当作有效进展。
- `cancel`：停止本 attempt 的工作并举证，不终止用户已有无关进程。
- `recover`：核对原会话与进程；原生恢复不可用时不得假装续接，改为受控的新 attempt 或人工接管。

manifest 声明 ID、版本、API 版本、配置 schema、能力和受支持平台。已有适配器支持的模型只需新增/切换 profile；新增 agent 通过本机明确安装的适配器注册。声明式配置不得注入任意 shell 命令，启动参数结构化传递。

接入前必须验证：正常结束与缺工件、结构化事件、取消及进程树清理、权限等待、恢复或明确不支持、错误/额度/认证状态、实际模型标识、未知成本、Windows 路径及 UTF-8。共享一套适配器合同测试，按能力选择场景，不为每家复制一份调度器。

### 跨用户通用环境发现、模型推理档位与后端池 AIMD 并发（已合入主线的有界组件）

[Phase-1 多源异族仲裁与容错接收](../coordination/requests/main-merge-phases1to4-20261209/multi-tier-failover-bounded-overlay-reception-20261208.json)与[Phase-2 能力发现与波次并行编排接收](../coordination/requests/main-merge-phases1to4-20261209/capability-dag-orchestration-bounded-overlay-reception-20261208.json)的无冲突核心模块已快进合入本地 `main`（准确清单与暂缓边界见[主线合入结果](../coordination/requests/main-merge-phases1to4-20261209/result.md)）。

- **跨用户通用环境发现**：`resolve_runtime_executable` 支持桌面/GUI 宿主裁剪 `PATH` 与显式额外 shim 目录解析；`discover_user_environment` 通过可注入 `probe_driver` 按 `account_group_id` / `backend_pool_id` 采集目录与分层证据（`declared`、`observed_catalog`、`verified_readonly_invocation`、`verified_isolated_write`），异常或未认证配置进入 `quarantined_profiles` 诊断而不中断其余池发现，`should_refresh_capability_snapshot` 检测环境与配置漂移。
- **推理档位与按池 AIMD 并发**：`compile_model_invocation_params` 对 `supported_efforts`（`low` / `medium` / `high` / `xhigh`）执行失败关闭校验与多档位 profile 展开，禁止静默吞参数或未声明回退。`AdaptivePoolConcurrencyTracker`（`default_limit=4`）按 `backend_pool_id` 独立维护并发上限、429 乘性退避与成功加性恢复，配合 `allocate_diverse_topology` 联合满足作者、三席内容评审、双席独立监督的跨家族互不相交与多池均衡。

### 无头子进程隔离、双计时器防挂起看门狗与锁安全状态投影（已合入主线的有界组件）

[Phase-3 无头防挂起看门狗接收](../coordination/requests/main-merge-phases1to4-20261209/headless-cli-anti-hang-watchdog-bounded-overlay-reception-20261209.json)与[Phase-4 文档锁治理及状态投影接收](../coordination/requests/main-merge-phases1to4-20261209/collab-design-arch-roadmap-sync-bounded-overlay-reception-20261209.json)已快进合入本地 `main` 并完成跨家族 CLI 自举实测（单源派生视图见[产品自举状态投影](../coordination/requests/main-merge-phases1to4-20261209/product-collab-design-arch-roadmap-projection-20261209.md)）。

- **无头启动与工作区防篡改隔离**：`headless_isolation_policy` 强制大小写无关剔除阻断环境变量、注入非交互环境变量、结构化拼接隔离参数，并支持独立临时工作目录（`scratch_cwd`）及运行前后 `protected_paths` SHA-256 与根目录软链/联接点篡改围栏（`WatchdogTamperError`）。
- **防挂起双计时器与进程树终止**：`run_watched_headless_subprocess` 强制闭合 `stdin` EOF，以落盘文件 `os.fstat` 实时字节增长结合 `idle_timeout_sec` / `wall_timeout_sec` 判定活跃度，支持经校验的完成工件提前回收，并在超时或卡死时递归终止后代进程树、产出 `qualified_stop_proven` 证据；`make_watched_probe_driver` 直接接入 `discover_user_environment` 自动隔离挂起探针。

### 统一产品 CLI 入口与遗留 `.runtime` 全栈拆分合流（已合入主线的有界组件）

以下增强已通过 7 家族 × 4 资源池三审双监仲裁并经用户确认快进合入本地 `main`（`e50a2e2bd55d0af42506658865fcdb14b31da946`，`merged_to_main: true`、`released: false`，逐文件溯源清单、三审双监回执、覆盖披露与验证证据见[统一 CLI 与遗留栈全量合流主线结果](../coordination/requests/unified-cli-and-legacy-merge-20261209/result.md)）：

- **统一产品 CLI 子命令**：`agent_coop/cli.py` 与 `agent_coop/cli_commands.py` 暴露零品牌硬编码的 `discover`（跨用户运行时探测与按池容量评估，未就绪失败关闭）、`allocate`（默认绑定实时墙钟 TTL 门禁的多源异族与套餐池均衡分配）、`project-status`（单源 JSON / Markdown / Mermaid 状态投影）与 `watched-exec`（无头防挂起执行，含 Windows 临时 IO 目录短暂句柄占用的有界重试回收），并保留既有隔离样例与遗留 `resources` / `status --view` 命令入口。
- **遗留 `.runtime` 全栈首次入仓与 23 个超限模块内聚拆分**：将 `.runtime` 已验证遗留栈模块首次完整归集入仓（`agent_coop/*.py` 由主线 36 个扩展至 196 个），将其中全部 23 个 `>500` 行模块内聚拆分至硬上限以内，正式纳入 `store_begin.py`、`dispatch_block.py` 与冷恢复单次调用校验复用 `review_prepared_cold_resume.py`。

### 关键文档真值审计、受审修订生命周期与单源路线投影（已合入本地主线）

以下能力已快进合入本地 `main`（候选提交 `68e0c1c1323a9ffd6cb65ce269837ffac7ed3aea`，`merged_to_main: true`、`pushed_to_origin: false`、`released: false`，完整审计与自举证据见 [关键文档生命周期与可配源池门禁主线合入结果](../coordination/requests/governed-doc-lifecycle-and-sync-20261209/result.md)）：

- **客观探测、可配置源池停用门禁与开启及源池使用频度权重解耦（`pool-gate` · `--selection-policy` · `--enable-pool` · `--disable-pool` · `--enforce-pool-gates` / `--no-enforce-pool-gates` · `--pool-weights` · `--prior-pool-usage`）**：Layer 1（`preflight_probe_builder.py`、`runtime_environment_discovery.py`、`live_capability_scanner.py`）负责客观探测事实与运行时并发追踪——校验 `rc == 0` 且无结构化 `is_error: true`（`semantic_probe_error`），中立保留 `model_source`（`official` / `custom`）、`observed_model_id` 与 `invocation_mode`；Layer 2（`pool_gate_policy.py`、`user_selection_policy.py`、`capability_discovery_allocator.py`、`audit_quorum_replacer.py`、`family_quorum_policy.py`）与 CLI（`cli_pool_gate_commands.py`、`cli_commands.py`、`cli_docs_commands.py`）将**源池停用门禁与重新开启**做成全链路可配置能力：支持逐池 `pool_gates.<pool_id>.enabled: true | false`、未列明源池默认姿态 `default_pool_enabled: true | false`（开放默认或零信任白名单模式）以及门禁检查总开关 `enforce_pool_gates: true | false`，贯穿探针前置跳过（`discover`）、选择与频度权重分配（`allocate`，停用单池时保留其 `pool_usage_weights` 权重配置，开启后立即恢复按 `(prior_p + c_p) / w_p` 均衡分摊）、AIMD 并发追踪器管理性启停（`set_pool_enabled`）、无头子进程派发前硬拦截（`watched-exec --backend-pool`，已停用池直接返回退出码 `2` `blocked_by_pool_gate`，零子进程拉起）与仲裁收票校验（`select_audit_quorum` / `docs apply`），并支持 `python -m agent_coop pool-gate --enable-pool / --disable-pool --write-policy` 持久化切换及 `audit_role_min_tiers`（`tier_s1 > tier_s > tier_s2`）审监能力下限。
- **`python -m agent_coop docs` 子命令族**：零品牌耦合暴露 `docs audit`（对六层 203 模块架构目录与 AST 依赖倒置、全仓 Markdown/HTML/SVG 链接锚点、14 个 CLI 子命令在 `README.md` 的覆盖率、`docs/roadmap.md` 同源切片矩阵及可选 `--bindings` 代码绑定摘要执行一键失败关闭审计）、`docs propose`（生成绑定 `base_sha256` 与锁门禁状态的整篇或章节级修订提案）、`docs apply`（**默认强制 `require_explicit_tier=True`** 核验每份评审/监督票据显式能力档位达标且支持源池门禁核验，校验无锁冲突、无基线漂移及异族 3 审 `PASS` + 2 监 `SUPPORT` 后经 Win32 NTFS WAL 围栏原子写入）与 `docs sync-status`（直接从 `docs/roadmap.md` 解析切片表生成单源 JSON/Markdown 投影）。

## OpenCode 扩展

[OpenCode 官方 CLI 文档](https://opencode.ai/docs/cli/)提供程序化运行、会话及模型选择入口，也列出 ACP 命令。接入时必须根据安装版本探针选择 ACP 或结构化 CLI 传输，不能把网站示例等同本机验证。`provider/model` 应从用户实际配置与可用目录选择，不猜测供应商命名空间。

用户更换执行者时，先选择已注册适配器及模型，再核验原节点所需能力与权限。满足原合同的 profile 变更生成后继绑定；需要改变输入输出、权限、预算或流程时进入变更评审。已有 attempt 保持旧 profile；Web 显示“目标支持/已安装/能力已验证/实际调用已验证”的不同状态。

本机尚未验证 OpenCode，不安装软件、不自动导入其账号，也不宣称已经接通。其他 agent 依同一合同扩展。

## 固定样例权限细化候选

当前GLM B18/Kimi B11后继权限修复拟采用[版本化权限合同](../coordination/requests/isolated-workflow-20261010/product-permission-contract-20261011.md)：sample派生冻结范围、adapter序列化、runtime白名单环境。该合同送审状态与实际实现/验证仅以当前请求结果为准，不因文档出现而获得live权限。
