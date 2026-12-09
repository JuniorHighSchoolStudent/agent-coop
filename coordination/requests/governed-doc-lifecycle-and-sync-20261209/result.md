# 关键受治文档全生命周期管理、能力探测与用户选择策略解耦候选结果

- **范围**：
  1. **关键受治文档全生命周期管理产品能力（`AC-PROD-DOC-LIFECYCLE`）**：对全仓关键文档（`AGENTS.md`、`README.md`、`docs/design.md`、`docs/roadmap.md`、`docs/runtime-adapters.md`、`docs/diagrams/*`）实施六层 **201** 个 `agent_coop/*.py` 模块架构目录与 AST 依赖倒置门禁（`agent_coop/arch_layer_catalog.py`）、代码/CLI/标题锚点/同源切片表/代码绑定摘要双向真值审计引擎（`agent_coop/doc_truth_auditor.py`）、锁安全且带审监能力下限门禁的三审双监 WAL 文档修订生命周期（`agent_coop/governed_doc_lifecycle.py`），统一通过 `python -m agent_coop docs audit / propose / apply / sync-status` 暴露并收口进 `python -m agent_coop verify`。
  2. **客观能力探测与用户可配置选择及审监能力下限解耦（纠偏 `FINDING-SUP-WEAK-MODEL-AND-DISCOVERY-SEPARATION-20261209`）**：将首轮监督拟派轻量弱模型 `hy4flash` 及探测/选择边界现场纠偏转化为通用产品能力——① **Layer 1 事实探测层**（`preflight_probe_builder.py`、`runtime_environment_discovery.py`）校验 `rc == 0` 且结构化流无 `is_error: true`（`semantic_probe_error`），中立保留 `model_source`（`official` / `custom`）等事实属性，绝不在内核硬编码封禁用户自配模型；② **Layer 2 用户可配置选择与角色能力下限层**（`user_selection_policy.py`、`capability_discovery_allocator.py`、`audit_quorum_replacer.py`、`family_quorum_policy.py`、`cli_commands.py` `--selection-policy`）由用户声明 `allowed_model_sources`、池/家族/模型过滤、能力优先排序（`capability_first`）及 `tier_s1 > tier_s > tier_s2` 审监能力下限，机械阻断 `tier_s2` / `tier_e3` 等轻量 `flash` 弱模型进入 `SUP*` 与 `REVIEW-*` 席位。
  3. **四大核心文档与架构图集全面追平**：经 `FencedEpochCoordinator` WAL 围栏全面同步 `README.md`、`docs/roadmap.md`、`docs/design.md`、`docs/runtime-adapters.md` 与 `docs/diagrams/01-architecture-overview.svg` / `index.html`。
- **维护责任 / 权威**：协调者编写 **0 字节** `.py` 产品或测试代码（全部 14 份无交集写集回执存留于 `deliveries/`）；由与作者家族（`openai-gpt`、`deepseek`）完全两两互不相交的**四席旗舰跨家族内容评审**（`google-gemini`、`zhipu-glm`、`minimax`、`stepfun-step`）与**双席旗舰跨池独立监督**（`xai-grok`、`moonshot-kimi`，零 `hy4flash` 弱模型、零 `custom` 配置模型）执行落盘审查。
- **状态**：`candidate_verified_awaiting_flagship_quorum_and_merge_approval`（基线本地 `main` `1bad8aa6a5b33ad18c870e4b00527758b3c30232`，候选分支 `codex/governed-doc-lifecycle-and-sync-20261209`，`merged_to_main: false`、`pushed_to_origin: false`、`released: false`；首轮候选 `e63baa33c3db8c91c94604b14e555f501b852e63` 的旧票随 Round-2 代码升级按规则自动退役，待本轮旗舰四审 `PASS` + 旗舰双监 `SUPPORT` 并获用户确认后快进合入本地 `main`）。
- **来源**：
  - [统一 CLI 与遗留栈 196 模块主线合入基线](../unified-cli-and-legacy-merge-20261209/result.md)
  - [开发治理与恢复前置结果](../governance-enforcement-20261011/result.md)
  - [受治文档 ↔ 上游代码绑定摘要清单](governed-doc-code-bindings-20261209.json)
  - [同源状态投影模板](docs-sync-status-template-20261209.json) · [单源派生状态投影（Markdown）](product-collab-design-arch-roadmap-projection-20261209.md) · [状态投影（JSON）](product-collab-design-arch-roadmap-projection-20261209.json)
  - [两轮失步检出基线、CLI WAL 自举与全量门禁验证报告](governed-doc-lifecycle-verification-20261209.json)

## 1. 责任归属、受影响消费者、可复用实现与内聚复杂度核对（SOLID / SSOT）

| 新增/更新组件 | 唯一维护入口（Owner） | 受影响消费者 | 复用的既有实现与规模/内聚说明 |
|---|---|---|---|
| 客观能力探针语义校验与事实属性保留 | `agent_coop/preflight_probe_builder.py`、`agent_coop/runtime_environment_discovery.py` | `discover`、`user_selection_policy.py`、`tests/test_preflight_probe_builder.py`、`tests/test_generic_user_capability_discovery.py` | 保留闭包私有 `_SealedView` 防伪机制；新增 `semantic_error` 拦截 `rc=0` 假阳性探针，中立保留 `model_source` / `observed_model_id` / `invocation_mode`，不替用户封禁 `custom` 来源 |
| 用户可配置选择与审监能力下限策略 | `agent_coop/user_selection_policy.py`、`agent_coop/capability_discovery_allocator.py`、`agent_coop/audit_quorum_replacer.py`、`agent_coop/family_quorum_policy.py` | `cli_commands.py`（`--selection-policy`）、`governed_doc_lifecycle.py`、`tests/test_selection_and_supervisor_floor.py` | 单一职责解耦“环境能跑什么”与“用户选什么”；引入 `tier_s1 (3) > tier_s (2) > tier_s2 (1)`，强制阻断 `< 2` 的轻量 `flash` 模型进入 `SUP*` 与 `REVIEW-*` 席位，默认能力档位优先于低成本 |
| 六层架构目录与 AST 依赖倒置门禁 | `agent_coop/arch_layer_catalog.py` | `verification.py`、`docs audit`、`tests/test_arch_layer_catalog.py` | 零品牌字面量覆盖全仓 201 个 `agent_coop/*.py` 模块（`0` 孤儿模块、`0` 反向导入 `OUTER_INTERFACE_MODULES`） |
| 文档双向真值审计引擎 | `agent_coop/doc_truth_auditor.py` (310L, max_fn=27L) | `verification.py`、`cli_docs_commands.py`、`tests/test_doc_truth_auditor.py` | 复用 `collaboration_doc_governance.validate_roadmap_items`；单文件 310 行（最大函数 27 行），内聚承载单遍文档树的 GFM 标题/代码块解析、同源切片表提取、链接锚点/SVG 校验、CLI 覆盖与代码绑定摘要核验 |
| 锁安全受审文档修订生命周期与统一 CLI | `agent_coop/governed_doc_lifecycle.py`、`agent_coop/cli_docs_commands.py`、`agent_coop/cli_commands.py`、`agent_coop/verification.py` | `python -m agent_coop docs`、`discover`、`allocate`、`verify` | 复用 `evaluate_doc_update_gate`、`FencedEpochCoordinator` WAL 围栏事务与审监票据能力档位校验；新增单测动态锁定 `KNOWN_CLI_SUBCOMMANDS` 与 `cli.py` 实时子命令一致 |

## 2. 现场纠偏与问题链闭环（`FINDING-SUP-WEAK-MODEL-AND-DISCOVERY-SEPARATION-20261209`）

- **现场触发**：首轮候选 `e63baa33c3db8c91c94604b14e555f501b852e63` 送监督时将轻量 `hy4flash` 放入 `SUP-CROSS`（已当场终止该任务、未采信其票据），且此前对多源套餐池（Antigravity 的 Gemini+Claude 双家族、CodeBuddy 官方原生 21 模型目录与 `rc=0, is_error=true` 假阳性、本机原生 `kimi 0.43.0`）盘点不完整。
- **产品机制修复与双向审计自举实证**：
  1. Round-2 代码落盘后、文档刷新前运行 `python -B -m agent_coop docs audit --bindings ...`，门禁自动返回退出码 `1`，精确检出 `5` 处 `stale_doc_for_code_change`（覆盖 `agents_rules, architecture_diagrams, design_contract, readme_navigation, runtime_adapters`），实证代码演进驱动文档同步的自动围栏生效！
  2. 随后通过 `FencedEpochCoordinator` WAL 围栏刷新 `README.md`（intent `jseq-1`）、`docs/roadmap.md`（intent `jseq-2`）、`docs/design.md`（intent `jseq-3`）与 `docs/runtime-adapters.md`（intent `jseq-4`），并通过 `docs sync-status` 重新生成单源投影。

## 3. 无交集写集执行回执汇总（共 14 份回执，协调者 0 字节代码）

| 工作包 ID | 后端资源池 | 运行时 | 模型 ID | 模型家族 | 原生会话 ID | 耗时 | 产出文件与规模 |
|---|---|---|---|---|---|---|---|
| `W1-ARCH-CATALOG` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b03-9079-7ef0-9ee9-1f8699d180f2` | `81.166s` | `agent_coop/arch_layer_catalog.py` (204L, max_fn=28L), `tests/test_arch_layer_catalog.py` (83L, max_fn=15L) |
| `W1C-DOC-TRUTH-AUDITOR` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b0e-0c9d-7a41-9d7e-983412e662c7` | `139.601s` | `agent_coop/doc_truth_auditor.py` (310L, max_fn=27L), `tests/test_doc_truth_auditor.py` (254L, max_fn=17L) |
| `W1-DOC-LIFECYCLE` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-sol` | `openai-gpt` | `01a25b03-9079-7ae0-a879-ac2f33f1c09a` | `148.64s` | `agent_coop/governed_doc_lifecycle.py` (242L, max_fn=31L), `tests/test_governed_doc_lifecycle.py` (184L, max_fn=17L) |
| `W2-LIFECYCLE-E2E-TESTS` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25b10-fd7e-7fc3-8cfb-5e486776986c` | `103.125s` | `tests/test_doc_governance_e2e.py` (173L, max_fn=17L) |
| `W2B-CLI-AND-VERIFY-PROD` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b14-88b7-7b02-be3d-13396ffb7cdf` | `146.049s` | `agent_coop/cli_docs_commands.py` (187L, max_fn=13L), `agent_coop/cli_commands.py` (206L, max_fn=19L), `agent_coop/verification.py` (91L, max_fn=22L) |
| `W2C-CLI-DOCS-TEST-FIX` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b17-b237-71e0-933a-71ef18c63c2b` | `60.86s` | `tests/test_cli_docs_and_verify.py` (146L, max_fn=26L) |
| `W2D-SOLID-DIP-FIX` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b19-aaec-7112-be81-977478d13e03` | `68.569s` | `agent_coop/verification.py` (138L, max_fn=20L), `agent_coop/cli_docs_commands.py` (143L, max_fn=13L) |
| `R2A-FACTUAL-PROBE-DISCOVERY` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b43-5c82-72a1-86b4-74931679d4a4` | `147.109s` | `agent_coop/preflight_probe_builder.py` (259L, max_fn=31L), `agent_coop/runtime_environment_discovery.py` (298L, max_fn=30L) |
| `R2B-USER-SELECTION-AND-ALLOCATOR-FLOOR` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-sol` | `openai-gpt` | `01a25b43-5c71-76e0-b7d6-1d049cef007b` | `184.359s` | `agent_coop/user_selection_policy.py` (159L, max_fn=30L), `agent_coop/capability_discovery_allocator.py` (281L, max_fn=33L), `agent_coop/arch_layer_catalog.py` (204L, max_fn=28L) |
| `R2C-QUORUM-REPLACER-AND-DOC-LIFECYCLE-FLOOR` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6-luna` | `openai-gpt` | `01a25b43-5c71-7e50-8ec9-e6b503725782` | `194.484s` | `agent_coop/audit_quorum_replacer.py` (237L, max_fn=27L), `agent_coop/family_quorum_policy.py` (242L, max_fn=25L), `agent_coop/governed_doc_lifecycle.py` (242L, max_fn=30L) |
| `R2D-CLI-SELECTION-POLICY-WIRING` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b46-618a-7721-9e69-8f5217536c6f` | `123.922s` | `agent_coop/cli_commands.py` (244L, max_fn=30L), `tests/test_cli_commands.py` (221L, max_fn=27L) |
| `R2E1-PROBE-AND-CLI-DOC-TESTS` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-sol` | `openai-gpt` | `01a25b46-618b-7e01-9ba1-76d1a3d3a4c6` | `160.0s` | `tests/test_preflight_probe_builder.py` (222L, max_fn=16L), `tests/test_cli_docs_and_verify.py` (156L, max_fn=26L) |
| `R2E3-DISCOVERY-HOLD-TEST` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b54-4a81-7e51-ba26-daf089759b72` | `91.063s` | `tests/test_generic_user_capability_discovery.py` (275L, max_fn=23L) |
| `R2F2-SELECTION-POLICY-AND-SUPERVISOR-FLOOR-TESTS` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-sol` | `openai-gpt` | `01a25b54-4aa4-7243-8a9e-6b40758add4c` | `83.156s` | `tests/test_selection_and_supervisor_floor.py` (213L, max_fn=24L) |

## 4. 验证覆盖与未完成边界

- **官方门禁 `python -B -m agent_coop verify` 与 `docs audit --bindings`**：均在候选工作树实跑返回退出码 `0`（全量单元测试通过、全仓 199 个非 dunder 模块独立子进程导入 `0` 失败、六层 201 模块架构 `0` 孤儿模块与 `0` 反向依赖、13 个 CLI 子命令 `100%` 文档覆盖且与实时 `argparse` 动态对齐、全仓 Markdown/HTML/SVG 链接锚点 `0` 失效、6 份受治文档与上游代码树摘要 `100%` 绑定对齐、`git diff --check` `0` 告警）。
- **未完成边界**：① 当前分支 `merged_to_main: false`，待本轮**四席旗舰内容评审 `PASS` + 双席旗舰跨池独立监督 `SUPPORT`** 并获用户确认后快进合入本地 `main`；② 未推送远端 `origin`（`pushed_to_origin: false`、`released: false`）；③ 长驻守护 Scheduler、完整通用 RuntimeAdapter 与 Web 控制台继续按 [实施路线](../../../docs/roadmap.md) 推进。
