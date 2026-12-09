# 统一产品 CLI 入口、遗留栈 23 个超限模块内聚拆分与冷恢复单次校验复用候选结果

- **范围**：① 新增零品牌耦合统一命令行模块 `agent_coop/cli_commands.py` 并接入 `agent_coop/cli.py`（暴露 `discover`、`allocate`、`project-status`、`watched-exec` 四项产品子命令）；② 将 `.runtime` 遗留栈全部 23 个 `>500` 物理行模块内聚拆分至硬上限以内（`agent_coop/*.py` 共 195 个模块、最大 `500` 行，`tests/*.py` 共 52 个文件、最大 `496` 行，`0` 硬超限），正式合流此前暂缓的 `store_begin.py`、`dispatch_block.py` 与 `test_stage_semantics_unification.py`（闭合 `LEGACY-RUNTIME-STACK-DEFERRED-3FILES-01` 并自动解除 `StoreBeginWriterTest` 跳过守卫）；③ 实现单次冷恢复调用局部校验复用 `agent_coop/review_prepared_cold_resume.py`（闭合 `COLD-RECOVERY-REPEAT-VALIDATION-COST-01`）；④ 闭环现场自举发现的 Windows 看门狗临时目录句柄短暂占用缺陷（闭合 `WIN-WATCHDOG-TEMPDIR-WINERROR32-01`）。
- **维护责任 / 权威**：协调者/集成者编写 **0 字节** `.py` 产品或测试代码（全部新增与拆分代码均由 `codex-chatgpt-pool` 与 `codebuddy-pool` 受控执行模型产出，完整会话回执存留于 `deliveries/`）；候选完成后由与作者家族（`openai`、`deepseek`）完全互不相交的三席内容评审（`google-gemini`、`zhipu-glm`、`minimax`）与双席跨家族独立监督（`xai-grok`、`tencent-hunyuan`）执行落盘审查。
- **状态**：`candidate_verified_awaiting_review_and_merge_approval`（分支 `codex/unified-cli-and-legacy-merge-20261209`，`merged_to_main: false`、`released: false`；待三席独立评审、双席独立监督全部通过并获用户确认后再快进合入本地 `main`）。
- **来源**：
  - [Phases 1–4 本地主线基线结果](../main-merge-phases1to4-20261209/result.md)
  - [开发治理与恢复前置结果](../governance-enforcement-20261011/result.md)
  - [单源派生状态投影（Markdown）](product-collab-design-arch-roadmap-projection-20261209.md) · [状态投影（JSON）](product-collab-design-arch-roadmap-projection-20261209.json)
  - [机械门禁、CLI 自举与冷恢复基准验证报告](unified-cli-and-legacy-merge-verification-20261209.json)

## 1. 责任归属、受影响消费者与可复用实现核对（SOLID / SSOT）

| 变更域 | 唯一维护入口（Owner） | 受影响消费者 | 已检索复用的既有实现与设计约束 |
|---|---|---|---|
| 统一产品 CLI 子命令 | `agent_coop/cli_commands.py`、`agent_coop/cli.py` | `python -m agent_coop discover / allocate / project-status / watched-exec`、`tests/test_cli_commands.py`、`tests/test_cli.py` | 直接复用 `runtime_environment_discovery`、`live_capability_scanner`、`capability_discovery_allocator`、`collaboration_status_projector`、`headless_subprocess_watchdog`，不新增第二套状态或配置解析器，核心与 CLI 零品牌硬编码 |
| 遗留 `.runtime` 23 个 `>500` 行模块内聚拆分及 3 个暂缓文件合流 | 23 个原模块入口及其按职责拆分的同域子模块、`store_begin.py`、`dispatch_block.py` | `Store`、`Runner`、`ProjectExecutionGate`、`PreparedReviewContinuationHandler`、`StoreBeginWriterTest`、`test_stage_semantics_unification.py` | 100% 保持 `resource_policy.controller_binding` 物理路径与字节码身份绑定（`Runner._run_locked`、`ReviewControlHandler.__call__`、`ProjectExecutionGate.__call__`、`record_original_probe`、`PreparedReviewContinuationHandler._prepare_children` 均保留在原模块物理定义），所有 `unittest.mock.patch` 桩点通过原模块属性动态分派 |
| 冷恢复单次调用校验复用（`COLD-RECOVERY-REPEAT-VALIDATION-COST-01`） | `agent_coop/review_prepared_cold_resume.py`、`agent_coop/review_prepared_recovery.py` | `resume_context`、`_attach_running`、`tests/test_cold_recovery_single_call_reuse.py` | 采用严格单次同步调用生命周期内的 `_SingleCallVerificationMemo`（不挂 `Store`、不建模块全局缓存、不跨调用留存），在完全保留首次 SHA-256 与 Root `composition` 校验语义及错误码的前提下消除同一调用内重复全包哈希 |
| Windows 无头看门狗临时 IO 目录清理加固（`WIN-WATCHDOG-TEMPDIR-WINERROR32-01`） | `agent_coop/headless_subprocess_watchdog.py` | `run_watched_headless_subprocess`、`watched-exec`、Wave 1/2 并发编排器、`tests/test_headless_subprocess_watchdog.py` | 现场自举捕获 Windows 子进程树强杀后短暂内核句柄锁导致的 `[WinError 32]`，通过提前关闭读取句柄与 `_managed_tempdir` 有界重试清理闭环，不丢失超时/完成收据与篡改检测异常 |

## 2. 冷恢复单次校验复用实测基准（`COLD-RECOVERY-REPEAT-VALIDATION-COST-01`）

在 260 个源文件的合成 `source_refs` 包上对单次冷恢复 `resume_context` 执行前后实测对比：

- **`_load_authority` 调用次数**：`5x -> 1x`
- **`validate_composition` 调用次数**：`3x -> 1x`
- **单次调用源文件 SHA-256 磁盘读取校验次数**：`2600 -> 1560`
- **实测单次调用耗时**：未复用 `179.0 ms` → 单次调用局部复用 `115.12 ms`（加速比 **`1.55x`**），且跨调用篡改回归测试证明第二次调用立即重新读盘校验并抛出 `ConfigError`（零跨调用陈旧缓存）。

## 3. 多后端池无交集写集执行回执汇总（协调者 0 字节代码）

| 工作包 ID | 后端资源池 | 运行时 | 模型 ID | 模型家族 | 原生会话 ID | 产出文件与物理行数 |
|---|---|---|---|---|---|---|
| `W1-WATCHDOG-FIX` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a259fe-2dee-7b92-b31c-e14680b7bfb1` | `agent_coop/headless_subprocess_watchdog.py` (245L), `tests/test_headless_subprocess_watchdog.py` (291L) |
| `W1-CLI` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a25a0a-f16f-74f0-a10e-a8838b892b90` | `agent_coop/cli_commands.py` (202L), `tests/test_cli_commands.py` (153L) |
| `W1B-ADAPTERS-CORE` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a25a15-fb2a-7a93-bf02-7f26396ef26a` | `agent_coop/adapters.py` (311L), `agent_coop/adapters_read_proofs.py` (195L) |
| `W1B-CODEBUDDY-ADAPTER` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25a16-0083-759f-ac0f-940dca2e4d9d` | `agent_coop/codebuddy_adapter.py` (282L), `agent_coop/codebuddy_read_proof.py` (278L) |
| `W1B-RUNTIME-TESTS` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6-luna` | `openai` | `01a25a15-fb2a-7b53-be4a-33444b4a9fdd` | `tests/test_runtime.py` (431L), `tests/test_runtime_invoke.py` (284L) |
| `W2C-RUNTIME-TEST-WS` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a25a31-1c0f-7622-ac2d-5fb8f5a0df5f` | `tests/test_runtime.py` (431L) |
| `W1B-GROK-EVIDENCE` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-sol` | `openai` | `01a25a15-fb11-7823-968e-f46f70f536f8` | `agent_coop/grok_read_evidence.py` (317L), `agent_coop/grok_read_proof_verify.py` (269L) |
| `W1B-TERM-PROV` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25a16-0083-7095-8c31-ee5f92f98eac` | `agent_coop/terminal_provenance.py` (288L), `agent_coop/terminal_provenance_seals.py` (287L) |
| `W1-STORE-A` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25a01-5e06-74ff-b42e-7c3656d8c1e5` | `agent_coop/store_documents.py` (265L), `agent_coop/store_documents_release.py` (276L), `agent_coop/store_lifecycle.py` (289L), `agent_coop/store_lifecycle_requests.py` (286L) |
| `W1-STORE-B` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25a01-5e02-7b8c-a72f-f6de9bad17b0` | `agent_coop/store_opinion.py` (292L), `agent_coop/store_opinion_v2.py` (311L), `agent_coop/store_probe.py` (274L), `agent_coop/store_probe_validation.py` (218L), `agent_coop/store_terminal.py` (261L), `agent_coop/store_terminal_v2.py` (275L), `tests/test_legacy_store_split_contracts.py` (111L) |
| `W1B-PIPE-ACCEPT` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a25a15-fb28-7101-a8d2-36e68f6b073b` | `agent_coop/pipeline_acceptance.py` (269L), `agent_coop/pipeline_acceptance_checks.py` (312L) |
| `W1B-PIPE-LIFECYCLE` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25a16-007f-73bc-8e4e-54083ec96c83` | `agent_coop/pipeline_acceptance_lifecycle.py` (263L), `agent_coop/pipeline_acceptance_state.py` (257L) |
| `W1B-PIPE-RUNTIME` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-sol` | `openai` | `01a25a17-9bcb-7471-8189-90dc7d7e6b61` | `agent_coop/pipeline_runtime.py` (266L), `agent_coop/pipeline_runtime_custody.py` (247L), `tests/test_legacy_pipeline_split_contracts.py` (99L) |
| `W1-EXEC-PIN-DELIV` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6-luna` | `openai` | `01a25a0b-5e0e-7113-98b7-7d941e63f78c` | `agent_coop/project_pin.py` (170L), `agent_coop/project_pin_validation.py` (253L), `agent_coop/project_delivery_recovery.py` (208L), `agent_coop/project_delivery_guards.py` (194L) |
| `W1B-EXEC-MOD` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a25a18-13c4-77d2-b741-7496cf96b83b` | `agent_coop/project_execution.py` (149L), `agent_coop/project_execution_ops.py` (294L), `agent_coop/project_execution_readers.py` (289L) |
| `W2-EXEC-CONTRACTS` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-sol` | `openai` | `01a25a1f-9e75-7d40-ad60-899c48d9366f` | `agent_coop/project_execution_contracts.py` (258L), `agent_coop/project_execution_validators.py` (216L), `agent_coop/project_execution_schemas.py` (166L), `tests/test_legacy_execution_split_contracts.py` (111L) |
| `W1-EXEC-PRESTART` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25a0b-10a5-7a03-98a8-a6b00fe3b8b1` | `agent_coop/project_prestart_evidence.py` (276L), `agent_coop/project_prestart_partial.py` (283L), `agent_coop/project_prestart_composition.py` (270L) |
| `W1B-RECON` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25a17-a19b-73f7-abbc-18c8d84ab246` | `agent_coop/reconciliation.py` (233L), `agent_coop/reconciliation_checks.py` (256L), `agent_coop/reconciliation_records.py` (266L) |
| `W2-WORK-FACT` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25a1f-a3c4-754b-bb52-f2c22dcd0a53` | `agent_coop/work_fact.py` (290L), `agent_coop/work_fact_derivation.py` (291L), `agent_coop/work_fact_reconcile.py` (260L) |
| `W2B-RUNNER-FIX` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a25a25-bbc5-7250-af9d-6ed72928c55d` | `agent_coop/runner.py` (255L), `agent_coop/runner_review_control.py` (284L), `agent_coop/runner_registered_exec.py` (263L), `agent_coop/runner_proposals.py` (287L), `tests/test_legacy_dispatch_runner_split.py` (36L) |
| `W1-WORK-DISPATCH` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a25a0e-f2ea-75d1-ac84-5c1e438b795c` | `agent_coop/work_dispatch.py` (235L), `agent_coop/work_dispatch_authority.py` (270L), `agent_coop/work_dispatch_proofs.py` (279L), `agent_coop/work_dispatch_registration.py` (243L), `tests/test_legacy_dispatch_runner_split.py` (36L) |
| `W1-EXEC-RECOVERY` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-sol` | `openai` | `01a25a03-21a5-7532-8ffa-156ef8f1b576` | `agent_coop/project_execution_recovery.py` (276L), `agent_coop/project_execution_recovery_partial.py` (262L), `agent_coop/project_execution_recovery_consume.py` (276L) |
| `W2B-COLD-RECOVERY-PERF` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a25a29-f971-7801-9920-0fafb6da0971` | `agent_coop/review_prepared_recovery.py` (302L), `agent_coop/review_prepared_cold_resume.py` (278L), `tests/test_cold_recovery_single_call_reuse.py` (143L) |
| `W2-CLI-JOIN` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai` | `01a25a1f-9e5c-7882-8a13-7be296ca7072` | `agent_coop/cli.py` (113L), `tests/test_cli.py` (240L) |

## 4. 验证覆盖、软目标内聚性说明与未完成边界

- **官方门禁 `python -B -m agent_coop verify`**：在隔离候选工作树实跑通过（退出码 `0`：全量单元测试通过、`source_limits` **0** 硬超限、全仓 Markdown 相对链接与标题锚点检查 **0** 失效、SVG XML 解析通过、`git diff --check` **0** 告警）；原先因暂缓合流而跳过的 `StoreBeginWriterTest` 已自动激活并运行通过，仅剩 2 项 Windows 非提权环境符号链接特权测试（`WinError 1314`）按设计跳过。
- **统一 CLI 四项子命令实测自举**：通过子进程实跑 `python -B -m agent_coop discover`、`allocate`（退出码 `0`，`status=allocated`）、`watched-exec`（退出码 `0`，`status=completed`）以及生成本目录状态投影的 `project-status`，机器核验明细见 [unified-cli-and-legacy-merge-verification-20261209.json](unified-cli-and-legacy-merge-verification-20261209.json)。
- **软规模目标（300～500 行 / 40～80 行）内聚性说明**：本次由执行模型新编与拆分的模块目标均控制在 `<= 300` 行附近（个别紧邻软目标的模块如 `adapters.py` 311 行、`grok_read_evidence.py` 317 行、`pipeline_acceptance_checks.py` 312 行、`store_opinion_v2.py` 311 行、`review_prepared_recovery.py` 302 行均为保持 `controller_binding` 原模块符号完整性与单一校验协议闭集所致）；随遗留栈原样纳入的既有 `301～500` 行模块与测试夹具均保持单一领域职责且严格满足 `<= 500` 行 / 函数 `<= 80` 行硬上限，不做破坏语义的机械二次切碎。
- **未完成边界**：① 当前分支处于候选待审状态（`merged_to_main: false`），须完成跨家族三席内容评审、双席独立监督并获用户确认后方可合入本地 `main`；② 按用户约束未推送远端 `origin`，云端 CI 尚未触发；③ 完整长驻 Scheduler 守护服务、全端通用 RuntimeAdapter 与 Web 控制台仍按 [实施路线](../../../docs/roadmap.md) 后续切片推进。
