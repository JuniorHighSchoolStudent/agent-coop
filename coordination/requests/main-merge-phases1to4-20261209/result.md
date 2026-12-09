# Phases 1–4 多源能力发现、波次并行 DAG、无头看门狗与状态投影本地主线合入结果

- **范围**：将已通过多族独立交叉评审与双席跨家族独立监督接收的 `stage_contracts` 及 Phases 1–4 无冲突产品模块（21 个 `agent_coop/*.py` 模块 + 19 套 `tests/test_*.py` 单元测试 + 1 个夹具模块 `tests/fixtures_quorum_tiers.py`，共 41 个新增 `.py` 文件）与受管文档快进合入本地 `main`。
- **维护责任 / 权威**：集成者负责归集对账与 `python -B -m agent_coop verify` 机械验证；非作者三族交叉评审席（`google-gemini`、`deepseek`、`zhipu-glm`）与双席跨家族独立监督席（`xai-grok`、`minimax`）已完成合入前复核（见 [main-merge-phases1to4-ready-reception-20261209.json](main-merge-phases1to4-ready-reception-20261209.json)）；用户已于 2026-12-09 确认授权合入本地 `main`。
- **状态**：`merged_to_local_main_not_released`（已将经审核候选提交 `e9b4cf889995a2b436c3d50f11d39703ae42539e` 通过 `git merge --ff-only` 快进合入本地 `main` 并在此检查点同步 `merged_to_main: true`，全部 41 个新增 `.py` 源码/测试字节与 `e9b4cf889995a2b436c3d50f11d39703ae42539e` 完全一致；严格保持 `released: false` 且未推送远端 `origin`）。
- **来源**：
  - [Phase-1 多源异族仲裁与容错接收](multi-tier-failover-bounded-overlay-reception-20261208.json)
  - [Phase-2 跨用户发现与波次并行 WAL-DAG 接收](capability-dag-orchestration-bounded-overlay-reception-20261208.json)
  - [Phase-3 无头防挂起看门狗接收](headless-cli-anti-hang-watchdog-bounded-overlay-reception-20261209.json)
  - [Phase-4 文档锁治理与单源状态投影接收](collab-design-arch-roadmap-sync-bounded-overlay-reception-20261209.json)
  - [第二项目 SUP315 原监督席闭合回执](second-project-sup315-grok-closure-disposition-20261209.json)
  - [六族互不相交三审双监合入就绪回执](main-merge-phases1to4-ready-reception-20261209.json)
  - [暂缓旧栈测试可选跳过守卫交付记录](delivery_wt_test_fenced_optional_legacy_guard.json)
  - [产品自举单源状态投影（Markdown）](product-collab-design-arch-roadmap-projection-20261209.md) · [状态投影（JSON）](product-collab-design-arch-roadmap-projection-20261209.json)

## 1. 架构责任方、消费者与可复用边界（SOLID / SSOT）

| 能力域 | 唯一维护入口（Owner 模块） | 主要消费者 | 既有可复用与暂缓边界 |
|---|---|---|---|
| 阶段合同校验 | `agent_coop/stage_contracts.py` | `business_dag_orchestrator.py`、工作流配置校验 | 复用 `31ad1f53` 已审阶段合同，不新建第二套阶段定义 |
| 跨用户通用能力发现与推理参数 | `runtime_environment_discovery.py`、`live_capability_scanner.py`、`preflight_probe_builder.py` | 能力快照采集、按后端套餐池 AIMD 限流器 | 坏运行时隔离至 `quarantined_profiles`，不写死宿主路径或模型品牌 |
| 多源异族选路与仲裁替换 | `capability_discovery_allocator.py`、`family_quorum_policy.py`、`audit_quorum_replacer.py` | 多角色拓扑分配、评审/监督独立性校验 | 强制执行作者、三席评审、双席监督 `origin_family` 两两互不相交 |
| 不相交写集、跨协调者 Epoch 与 NTFS WAL 围栏 | `disjoint_writeset_claims.py`、`shared_claim_scope.py`、`epoch_authority_registry.py`、`journal_fencing_primitives.py`、`fenced_target_transaction.py`、`fenced_workspace_commit.py`、`intent_journal_recovery.py`、`recovery_wal_journal.py`、`recovery_recreate_fencing.py` | `BusinessDagOrchestrator`、崩溃重放恢复 | 9 个零旧栈耦合模块全部纳入；`store_begin.py`、`dispatch_block.py` 及 `test_stage_semantics_unification.py` 因依赖 `.runtime` 旧栈（含 23 个 `>500` 行未拆分模块）显式暂缓并登记待办，`StoreBeginWriterTest` 由 `gpt-6.1-terra` 以 `@unittest.skipIf` 显式守卫 |
| 波次并行编排与无头防挂起看门狗 | `business_dag_orchestrator.py`、`headless_isolation_policy.py`、`headless_subprocess_watchdog.py` | 并行工作包调度、无头 CLI 探针与评审/监督子进程执行 | 闭合 `stdin` EOF + 文件句柄 `os.fstat` 双计时器 + 进程树清理（`qualified_stop_proven`） |
| 锁安全文档治理与单源派生投影 | `collaboration_doc_governance.py`、`collaboration_status_projector.py` | 受管文档门禁、JSON/Markdown/Mermaid 状态投影 | 单一事实源生成投影，不创建平行 SQLite 或手工状态台账 |

## 2. 前置阻断闭合与受管文档同步

1. **`SUP315` 引用与措辞阻断依法闭合**：在保持冻结原件与历史 Store 零改写的前提下，由原 `A3` 作者模型 `deepseek-v4-pro` 产出 `v4` 补正后继件，经 `glm-5.4`（11 次落盘 `Read`）与 `minimax-m4`（6 次落盘 `Read`）双席独立审查 `PASS`，并由原监督角色/模型 `supervisor-Grok`（`grok-4.7`）落盘核验签发 [闭合回执](second-project-sup315-grok-closure-disposition-20261209.json)，正式关闭 `SUP-A3-152-CITATION-01` 与 `SUP-A3-BINDING-RETAINED-PHRASE-01`。
2. **受管文档同步落地**：在基于 `main` 的隔离候选分支同步更新 [AGENTS.md](../../../AGENTS.md)（闭合 `GOV-AGENTS-DEBRAND-RULE-SYNC-01`）、[docs/design.md](../../../docs/design.md)（§4.1 / §7.2 / §7.3 / §7.6）、[docs/roadmap.md](../../../docs/roadmap.md)、[docs/runtime-adapters.md](../../../docs/runtime-adapters.md)、[README.md](../../../README.md) 及 [架构图集图 6](../../../docs/diagrams/index.html#d6)。

## 3. 集成源码与测试清单（41 个新增 `.py` 文件）

| 相对路径 | 物理行数 | SHA-256 |
|---|---:|---|
| `agent_coop/audit_quorum_replacer.py` | 260 | `df7e42b2fadb35dc536d1f6a74c7ef7ad7b647ad1d769c3987a17dcfd433c5fa` |
| `agent_coop/business_dag_orchestrator.py` | 294 | `9cfe0d5ecf338ddc939c2957fdb5e95b16380f45ac79f9c40d675ff4487c7a92` |
| `agent_coop/capability_discovery_allocator.py` | 268 | `b086bfeb1b7dae28d80b6ab74330f303816e0c298e13e67aee9055c827cd217d` |
| `agent_coop/collaboration_doc_governance.py` | 268 | `981af18db2855f875be1c6ee6e402a6e0882b085d63356c79280d7702d5a91bb` |
| `agent_coop/collaboration_status_projector.py` | 244 | `a52b89a24f37f8b273640a22f744124f0d7443e7a12f86819b16bf1e15db1c0c` |
| `agent_coop/disjoint_writeset_claims.py` | 288 | `9d390b2bfcfeb64a303e5242cc83d3d446fbb6727770b6a6671351485584a3bc` |
| `agent_coop/epoch_authority_registry.py` | 298 | `8ee71580aa4ae915f427ca10b28c26aa2d88a7e792fc8d979d26787b44fee3ed` |
| `agent_coop/family_quorum_policy.py` | 291 | `cd7c693500d1a099679e2b57962102475941dce19fa08fcc07f0981a86347bd8` |
| `agent_coop/fenced_target_transaction.py` | 224 | `616f9073624b474e5393bccbce53c39f9389c0172a7fcf67fb5d3e3b0af6cf1f` |
| `agent_coop/fenced_workspace_commit.py` | 216 | `e0ba11bb85f551050005e9b1eb955da3feda90469f4e68d664ad26ef9a4876e7` |
| `agent_coop/headless_isolation_policy.py` | 151 | `997592c5c5aa4ba192cf054e7e514a8c7ee79671e38d082204fd74845cf7cce7` |
| `agent_coop/headless_subprocess_watchdog.py` | 221 | `5ff20de8e9caa0d05cb9cd576a025b860e87ac0f8ec921280649ea349c144716` |
| `agent_coop/intent_journal_recovery.py` | 275 | `01ccf5821696cbcdea0fb1e52c0c7b60e07c14fd3b1c383351f65d720e64e894` |
| `agent_coop/journal_fencing_primitives.py` | 262 | `15a8a703064a6e2d39446a307aecd5da3466a611f9f000497a4d8668429280b2` |
| `agent_coop/live_capability_scanner.py` | 281 | `eeb87242e67c84be5af41929a7fc3848114e4f1a65951f9e56c4bfd7e17d0499` |
| `agent_coop/preflight_probe_builder.py` | 250 | `cd74d441171f4124531ab277b116a192bc71682278f45818f4678c54e336c336` |
| `agent_coop/recovery_recreate_fencing.py` | 259 | `174c476e0856836cc0f55f46e5eb1296200a576448ef067c8d6bcb501cbfc804` |
| `agent_coop/recovery_wal_journal.py` | 229 | `8c57909c31434284d2ffc783a0fa773aec2b696f0325784ce1cb490f20283806` |
| `agent_coop/runtime_environment_discovery.py` | 280 | `6c3dafa87a653d3770def51fa9de915d4238da0a93ca5c401964aa0cd063f424` |
| `agent_coop/shared_claim_scope.py` | 200 | `fe39011d544557ca1ba4706421f9c16bdbcc7e3ce958e9c71862d9a62de2fc75` |
| `agent_coop/stage_contracts.py` | 289 | `c3a288154283f27d4072ccb795b2cc5bc8c4d5547c5809c45060efe63992033d` |
| `tests/fixtures_quorum_tiers.py` | 99 | `5c251b213bf33988894c7c1a4fce2f5ae862d00eb414a3d408cadb74fcff398a` |
| `tests/test_all_role_failover_and_fencing.py` | 268 | `e2ce8c9b10654049c17a35c6b49bf7fface3c0d0e7a32616688f9ce1f4739b96` |
| `tests/test_business_dag_and_parallel_claims.py` | 298 | `ab4b633598e3748aaf1374287d3f12aa089a30fb60bee88ab0f3163bd42dbec0` |
| `tests/test_capability_discovery_allocator.py` | 171 | `064f70b7fc6987e8fc460c9c478e5ce49f4bc0f04c9f02af78c7392cad32110e` |
| `tests/test_collaboration_doc_and_status_projector.py` | 270 | `70ff386802bbe2ae85bf6293ba0f3db0db1ea532728c3245ed731477b518a55a` |
| `tests/test_cross_coordinator_epoch_fencing.py` | 298 | `330de85fa036a21f7bd8830d180404382a19af5b1e686a2533de28a254e2d0c6` |
| `tests/test_disjoint_writeset_claims.py` | 101 | `233e255fbb7986d52e3fe38de926329f004d4212f67cfbc6084cc311700c4dd9` |
| `tests/test_epoch_and_replacer_hardening.py` | 255 | `dbc50abf803d71e2efa8fc50947b0fddfd8596798a990f2818fb1ec48a123f2f` |
| `tests/test_fenced_and_quorum_regressions.py` | 293 | `113fa0baf7893248d7f57bb4988e6321adeb6aa8d1ae566e2e241bf2603b173b` |
| `tests/test_fenced_target_transaction.py` | 290 | `78a1559ef81c18af105874cd7a6b501311aa1e91d19a43d3dbf1e194bee336e7` |
| `tests/test_generic_user_capability_discovery.py` | 274 | `563b74d8e863033a0949623772c9df327bc2f5e15595e07dd16bc3260d0eb57b` |
| `tests/test_headless_subprocess_watchdog.py` | 273 | `b3957129ee344d1e12ab350143c99a79b61f843474ae65f5073ae7a7a6bcb593` |
| `tests/test_intent_journal_recovery.py` | 278 | `3794b4f66ba143e91dd66efeb9cf5e19ba222a37d153a70d2537c4d928ae1c7f` |
| `tests/test_journal_concurrency_and_vote_profile.py` | 293 | `f2dc1f2a1b24968a8bac19d5c45ccef41f21f89e3f13e82b69f19449f5291bbd` |
| `tests/test_preflight_probe_builder.py` | 217 | `5c882c613f8226d397a61282b17ee1b365c391121a1f295a3d833b222383448d` |
| `tests/test_recovery_recreate_fencing.py` | 276 | `371bb96be0a903ae3d68ff66fff6d975349dd14501891750e4c874d05c11e3fa` |
| `tests/test_scanner_and_per_pool_allocator.py` | 172 | `77458a8b8f5219afd633d7a60cf443a7641f7da35cdaa8275396fc3384d18332` |
| `tests/test_seal_snapshot_whitespace_regressions.py` | 274 | `8f43319383d723d99c86f978928dc170c05ea9f6fb1f73d9aa64b5670627f276` |
| `tests/test_shared_scope_and_getter_lock_order.py` | 287 | `a635ccb786a3ed1d95bd7a3c9311de466130058613deaa839081771c4622fa54` |
| `tests/test_stage_contracts.py` | 384 | `134ba2b99a32470c865934a24783685c2f0f8b5099d0c6f1eefff7889f9a6428` |

## 4. 验证覆盖、软目标内聚性说明与未完成边界

- **本地官方 CI 门禁**：在本地 `main` 工作树执行 `python -B -m agent_coop verify`（退出码 `0`：`Ran 370 tests — OK (skipped=3)`、`source_limits` `0` 硬超限、全仓 Markdown 相对链接检查及 `git diff --check` 全绿），并附加标题锚点、HTML/SVG XML 解析与状态投影一致性核验，详细机器报告见 [main-merge-ci-and-docs-verification-20261209.json](main-merge-ci-and-docs-verification-20261209.json)。
- **3 项跳过单测逐项归因（`RQ-MERGE-SKIP-ATTRIBUTION-01`）**：① `tests.test_archive.ArchiveTests.test_create_archive_rejects_symlink_entry` 与 ② `tests.test_paths.PathsTests.test_checked_rejects_symlink` 因当前 Windows 非提权环境无符号链接创建特权（`WinError 1314`）按原设计跳过；③ `tests.test_fenced_and_quorum_regressions.StoreBeginWriterTest.test_writer_allows_missing_not_held_or_sole_claim` 因 `store_begin`/`reconciliation` 暂缓合入按 `@unittest.skipIf` 显式跳过（同文件其余 13 项围栏与法定人数回归单测均实际运行通过）。
- **软规模目标内聚性审核说明（`RQ-MERGE-OVER-TARGET-JUSTIFICATION-01`）**：新增 41 个 `.py` 文件全部满足硬上限（`<= 500` 行 / 函数 `<= 80` 行），其中 40 个文件全部 `<= 298` 行、函数 `<= 38` 行；唯一超过软目标的 `tests/test_stage_contracts.py`（`384` 行 > 目标 `300` 行，其中 `test_workflow_schema_rejections` `44` 行 > 目标 `40` 行）经 `REVIEW-ARCH` 独立复核确认为单一职责的表驱动 schema 负例矩阵夹具，符合 `AGENTS.md` 表驱动测试内聚性要求，不作无语义拆分。
- **未完成与暂缓边界**：① 云端 GitHub Actions CI 尚未触发（按用户指令不推送远端 `origin`）；② `.runtime` 历史 71 模块栈中的 23 个超 500 行模块及与之耦合的 `store_begin.py`、`dispatch_block.py`、`test_stage_semantics_unification.py` 留待独立拆分重构包处理；③ 完整通用 Scheduler 服务、全端 RuntimeAdapter 与 Web 控制台仍按 [实施路线](../../../docs/roadmap.md) 分切片推进。
