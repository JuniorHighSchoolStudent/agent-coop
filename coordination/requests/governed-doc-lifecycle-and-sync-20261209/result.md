# 关键受治文档全生命周期管理能力建设与四大核心文档全面追平候选结果

- **范围**：① **关键受治文档全生命周期管理产品能力（`AC-PROD-DOC-LIFECYCLE`）**：从此前仅做被动哈希校验与状态投影（Status Coordination），升级为对仓库关键文档（`AGENTS.md`、`README.md`、`docs/design.md`、`docs/roadmap.md`、`docs/runtime-adapters.md`、`docs/diagrams/*`）的全生命周期受治管理——包含六层 **200** 个 `agent_coop/*.py` 模块架构目录与 AST 依赖倒置门禁（`agent_coop/arch_layer_catalog.py`）、代码/CLI/标题锚点/同源切片表/代码绑定摘要双向真值审计引擎（`agent_coop/doc_truth_auditor.py`）、锁安全章节级/整篇受审修订提案与 3 审 `PASS` + 2 监 `SUPPORT` 法定人数校验及 Win32 NTFS WAL 围栏原子落盘（`agent_coop/governed_doc_lifecycle.py`），并统一通过 `python -m agent_coop docs audit / propose / apply / sync-status`（`agent_coop/cli_docs_commands.py`）暴露且收口进官方 `python -m agent_coop verify`（`agent_coop/verification.py`）；② **四大核心文档与架构图集全面追平**：使用上述新能力消除 `README.md`、`docs/roadmap.md`、`docs/design.md`、`docs/runtime-adapters.md` 与 `docs/diagrams/01-architecture-overview.svg` / `index.html` 中残留的 2026-10 陈旧表述与双轨手填问题。
- **维护责任 / 权威**：协调者编写 **0 字节** `.py` 产品或测试代码（全部 7 份双池执行回执存留于 `deliveries/`）；由与作者家族（`openai-gpt`、`deepseek`）完全两两互不相交的三席跨家族内容评审（`google-gemini`、`zhipu-glm`、`minimax`）与双席跨家族独立监督（`xai-grok`、`hunyuan`）执行落盘审查。
- **状态**：`candidate_verified_awaiting_review_and_merge_approval`（基线本地 `main` `1bad8aa6a5b33ad18c870e4b00527758b3c30232`，候选分支 `codex/governed-doc-lifecycle-and-sync-20261209`，`merged_to_main: false`、`pushed_to_origin: false`、`released: false`；待三席评审 `PASS`、双席独立监督 `SUPPORT` 并获用户确认后快进合入本地 `main`）。
- **来源**：
  - [统一 CLI 与遗留栈 196 模块主线合入基线](../unified-cli-and-legacy-merge-20261209/result.md)
  - [开发治理与恢复前置结果](../governance-enforcement-20261011/result.md)
  - [受治文档 ↔ 上游代码绑定摘要清单](governed-doc-code-bindings-20261209.json)
  - [同源状态投影模板](docs-sync-status-template-20261209.json) · [单源派生状态投影（Markdown）](product-collab-design-arch-roadmap-projection-20261209.md) · [状态投影（JSON）](product-collab-design-arch-roadmap-projection-20261209.json)
  - [追平前失步检出基线、CLI WAL 自举与全量门禁验证报告](governed-doc-lifecycle-verification-20261209.json)

## 1. 责任归属、受影响消费者、可复用实现与内聚复杂度核对（SOLID / SSOT）

| 新增/更新组件 | 唯一维护入口（Owner） | 受影响消费者 | 复用的既有实现与规模/内聚说明 |
|---|---|---|---|
| 六层架构目录与 AST 依赖倒置门禁 | `agent_coop/arch_layer_catalog.py` (204L, max_fn=28L) | `verification.py`、`docs audit`、`tests/test_arch_layer_catalog.py` | 零品牌字面量覆盖全仓 200 个 `agent_coop/*.py` 模块（`0` 孤儿模块）；静态禁止非外层模块反向导入 `OUTER_INTERFACE_MODULES`，并在本次 Wave 2 联调中**现场拦截并修正**了 `verification.py -> cli_docs_commands.py` 的反向导入 |
| 文档双向真值审计引擎 | `agent_coop/doc_truth_auditor.py` (310L, max_fn=27L) | `verification.py`、`cli_docs_commands.py`、`tests/test_doc_truth_auditor.py` | 复用 `collaboration_doc_governance.validate_roadmap_items`；单文件 310 行（略超 300 行软目标、远低于 500 行硬上限，最大函数仅 27 行），因内聚承载同一次文档树扫描中的 GFM 标题/代码块解析、同源切片表提取、Markdown/HTML/SVG 锚点校验、CLI 子命令覆盖与代码绑定摘要核验，按 `AGENTS.md` 不作凑行数的机械切割 |
| 锁安全受审文档修订生命周期 | `agent_coop/governed_doc_lifecycle.py` (242L, max_fn=31L) | `cli_docs_commands.py`、`tests/test_governed_doc_lifecycle.py`、`tests/test_doc_governance_e2e.py` | 直接复用 `evaluate_doc_update_gate`、`normalize_identity_set` 与 `FencedEpochCoordinator`（Win32 NTFS WAL 围栏写入 + token 撤销），不复制第二套锁或原子文件事务 |
| 统一 `docs` CLI 与 `verify` 门禁收口 | `agent_coop/cli_docs_commands.py` (154L)、`agent_coop/cli_commands.py` (205L)、`agent_coop/verification.py` (128L) | `python -m agent_coop docs`、`python -m agent_coop verify`、`tests/test_cli_docs_and_verify.py` | 外层 `cli_docs_commands.py` 单向依赖核心 `verification.py` / `doc_truth_auditor.py` / `governed_doc_lifecycle.py`；保留既有 `source_limits` 与 `documentation` 接口向后兼容 |

## 2. 自举实证：追平前失步检出 → WAL 围栏追平 → 同源投影闭环

1. **追平前 `python -B -m agent_coop docs audit` 失败关闭检出实证**：对未刷新前的基线文档运行 `docs audit`，准确返回退出码 `1`（`aligned: false`），自动揪出 `README.md` 未登记的 `13` 个 CLI 子命令、`docs/roadmap.md` 缺失同源切片表（`missing_roadmap_slice_table`）以及 `docs/design.md` 缺失六层架构与文档生命周期合同锚点。
2. **四大核心文档与图集经 `FencedEpochCoordinator` WAL 围栏全面追平**：
   - `README.md`（WAL intent `jseq-1`）：升级为跨用户动态能力发现与多池异族协作说明，新增完整 **13 个 CLI 子命令速览表**；
   - `docs/roadmap.md`（WAL intent `jseq-2`）：将 2026-10 静态团队表更新为多池动态异族协作约束，内嵌人类与 `docs sync-status` 共用的**唯一同源 `受管产品切片矩阵`（10 项 `AC-*` 切片）**；
   - `docs/design.md`（WAL intent `jseq-3`）：通过 `replace_markdown_section` 精确增补 **§5.3 内核架构六层模块边界** 与 **§7.6.1 关键受治文档全生命周期管理合同**，其余章节零扰动；
   - `docs/runtime-adapters.md`（WAL intent `jseq-4`）与 `docs/diagrams/01-architecture-overview.svg` / `index.html`（WAL intents `jseq-5` / `jseq-6`）：同步 `docs` 子命令说明，消除图 1 中过期的「SQLite 为建议（P0 未定）」表述。
3. **子进程实跑 `docs propose -> docs apply` 与 `docs sync-status`**：实测活跃锁阻断返回退出码 `1`（`blocked_by_active_pin`），解锁后经异族 3 审 + 2 监票据通过 WAL 提交（intent `jseq-1`，退出码 `0`）；本目录状态投影 100% 由 `python -B -m agent_coop docs sync-status` 直接解析 `docs/roadmap.md` 原生生成、零二次编辑。

## 3. 双后端池无交集写集执行回执汇总（共 7 份回执，协调者 0 字节代码）

| 工作包 ID | 后端资源池 | 运行时 | 模型 ID | 模型家族 | 原生会话 ID | 耗时 | 产出文件与规模 |
|---|---|---|---|---|---|---|---|
| `W1-ARCH-CATALOG` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b03-9079-7ef0-9ee9-1f8699d180f2` | `81.166s` | `agent_coop/arch_layer_catalog.py` (204L, max_fn=28L), `tests/test_arch_layer_catalog.py` (83L, max_fn=15L) |
| `W1C-DOC-TRUTH-AUDITOR` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b0e-0c9d-7a41-9d7e-983412e662c7` | `139.601s` | `agent_coop/doc_truth_auditor.py` (310L, max_fn=27L), `tests/test_doc_truth_auditor.py` (254L, max_fn=17L) |
| `W1-DOC-LIFECYCLE` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-sol` | `openai-gpt` | `01a25b03-9079-7ae0-a879-ac2f33f1c09a` | `148.64s` | `agent_coop/governed_doc_lifecycle.py` (242L, max_fn=31L), `tests/test_governed_doc_lifecycle.py` (184L, max_fn=17L) |
| `W2-LIFECYCLE-E2E-TESTS` | `codebuddy-pool` | `codebuddy-2.179.3` | `deepseek-v4.1-flash` | `deepseek` | `01a25b10-fd7e-7fc3-8cfb-5e486776986c` | `103.125s` | `tests/test_doc_governance_e2e.py` (173L, max_fn=17L) |
| `W2B-CLI-AND-VERIFY-PROD` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b14-88b7-7b02-be3d-13396ffb7cdf` | `146.049s` | `agent_coop/cli_docs_commands.py` (187L, max_fn=13L), `agent_coop/cli_commands.py` (206L, max_fn=19L), `agent_coop/verification.py` (91L, max_fn=22L) |
| `W2C-CLI-DOCS-TEST-FIX` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b17-b237-71e0-933a-71ef18c63c2b` | `60.86s` | `tests/test_cli_docs_and_verify.py` (146L, max_fn=26L) |
| `W2D-SOLID-DIP-FIX` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25b19-aaec-7112-be81-977478d13e03` | `68.569s` | `agent_coop/verification.py` (138L, max_fn=20L), `agent_coop/cli_docs_commands.py` (143L, max_fn=13L) |

## 4. 验证覆盖与未完成边界

- **官方门禁 `python -B -m agent_coop verify` 与 `docs audit --bindings`**：均在候选工作树实跑返回退出码 `0`（全量单元测试通过、全仓 200 个模块独立子进程导入 `0` 失败、六层架构 `0` 孤儿模块与 `0` 反向依赖、13 个 CLI 子命令 `100%` 文档覆盖、全仓 Markdown/HTML/SVG 链接锚点 `0` 失效、6 份受治文档与上游代码树摘要 `100%` 绑定对齐、`git diff --check` `0` 告警）。
- **未完成边界**：① 当前分支 `merged_to_main: false`，待三席跨家族内容评审 `PASS`、双席跨家族独立监督 `SUPPORT` 并获用户确认后快进合入本地 `main`；② 未推送远端 `origin`（`pushed_to_origin: false`、`released: false`）；③ 长驻守护 Scheduler、完整通用 RuntimeAdapter 与 Web 控制台继续按 [实施路线](../../../docs/roadmap.md) 推进。
