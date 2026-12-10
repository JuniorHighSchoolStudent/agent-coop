# 实时状态与交互式配置控制台、三层配置中心、跨项目零侵入挂载及标准 MCP 服务交付结果

- **范围**：
  1. **三层配置中心与 Dashboard 双向单一事实来源闭环（`agent_coop/layered_config_manager.py` · `config` CLI）**：建立 `default → global (~/.agent-coop/user-config.json) → project (project-config.json)` 三层配置合并与字段级 `provenance` 溯源，复用 `user_selection_policy.py`、`pool_gate_policy.py` 与 `capability_discovery_allocator.py` 提供落盘前字段差异与多源选路影响干跑预览（`preview_config_patch`），并通过 `expected_sha256` CAS 乐观锁与 Win32 NTFS WAL（`FencedEpochCoordinator`）原子写入，确保在途任务保持原版本绑定不被静默篡改。
  2. **本地 `127.0.0.1` HTTP + SSE 实时状态与交互式配置控制台（`dashboard_snapshot_service.py` · `dashboard_server.py` · `dashboard_ui_assets.py` · `dashboard` CLI）**：聚合源池启停门禁与使用频度权重雷达、三层配置差异与选路影响预览及 CAS 原子提交面板、波次并行 DAG 与看门狗状态、异族审监正交矩阵与受治文档健康度，强制 `127.0.0.1` 回环监听与 `X-Coop-Session-Token`（`hmac.compare_digest`）CSRF 校验，配置更新后通过 `/api/v1/events` SSE 实时推送至浏览器。
  3. **任意外部仓库零侵入探测与挂载及标准零依赖打包分发（`project_external_onboarder.py` · `onboard` CLI · `pyproject.toml`）**：支持对任意外部 Python/Node/Rust/Go Git 仓库执行零写入探测（`--inspect-only`）、零工作树污染的 `observe` 模式挂载（配置落于 `.git/agent-coop/`，`git status --porcelain` 保持完全空白）与受控 WAL `active` 模式挂载；根目录新增零第三方运行时依赖的 PEP 621 `pyproject.toml`（暴露 `agent-coop = "agent_coop.cli:main"`），支持外部用户通过 `pipx` / `uvx` 即装即用。
  4. **纯标准库双帧 `stdio` MCP Server（`mcp_stdio_server.py` · `mcp` CLI）**：原生同时兼容行分隔与 `Content-Length` 头分帧 JSON-RPC 2.0 MCP 协议（`2024-11-05`），暴露 `coop_status_snapshot`、`coop_pool_gate`、`coop_config_get`、`coop_config_preview`、`coop_config_apply`、`coop_onboard_project`、`coop_docs_audit` 7 项工具及 `coop://project/dashboard-summary` 状态资源。
- **维护责任 / 权威**：按用户指令将 `grok-pool` 使用频度权重配置为最高（`8.0`），经产品 `python -m agent_coop allocate` 完成自举分配；全部 **6** 个逻辑工作包（共 **11** 份无交集写集执行回执，存留于 `deliveries/`）中 **5 个逻辑工作包（10/11 份回执）由 `grok-pool`（`grok-4.7` / `grok-4.7-build-fast`）承担**，1 个包由 `codex-chatgpt-pool`（`gpt-6.1-terra`）并行承担，协调者编写 **0 字节**产品或测试代码；`xai-grok` 与 `openai-gpt` 自动进入作者污染集，由完全无交集的**四席官方旗舰评审**（`google-gemini` @ `antigravity-pool`、`zhipu-glm` / `minimax` / `stepfun-step` @ `codebuddy-pool`）与**双席官方旗舰独立监督**（`deepseek` `deepseek-v4-pro`、`xiaomi-mimo` `mimo-v2.6-pro` @ `codebuddy-pool`）执行落盘审查。
- **状态**：`merged_to_main_and_pushed_to_origin`（候选 `b7d3d9012600924da32b91c06b0ceedef1ad756d` 已通过 8 家族 × 4 启用资源池四审 `4/4 PASS` + 双监 `2/2 SUPPORT` 无冲突快进合入主线 `main` 并推送 `origin/main`；`merged_to_main: true`、`released: false`）。
- **来源**：
  - [前序 204 模块基线主线合入结果](../governed-doc-lifecycle-and-sync-20261209/result.md)
  - [本切片 Grok 高权重（`8.0`）源池门禁与选择策略](project-selection-policy-grok-first-20261210.json)
  - [受治文档/图集/打包契约 ↔ 上游代码绑定摘要清单](governed-doc-code-bindings-20261210.json)
  - [同源状态投影模板](docs-sync-status-template-20261210.json) · [单源派生状态投影（Markdown）](product-collab-design-arch-roadmap-projection-20261210.md) · [状态投影（JSON）](product-collab-design-arch-roadmap-projection-20261210.json)
  - [首轮跨家族评审原件保留（已退出计票）：`REVIEW-ARCH`](reviews/r1_review_receipt_REVIEW-ARCH_google-gemini.json) · [`REVIEW-SPEC`](reviews/r1_review_receipt_REVIEW-SPEC_zhipu-glm.json) · [`REVIEW-QUALITY`](reviews/r1_review_receipt_REVIEW-QUALITY_minimax.json) · [`REVIEW-SELECTION`](reviews/r1_review_receipt_REVIEW-SELECTION_stepfun-step.json)
  - [四席跨家族旗舰评审 `PASS` 归档：`REVIEW-ARCH`](reviews/review_receipt_REVIEW-ARCH_google-gemini.json) · [`REVIEW-SPEC`](reviews/review_receipt_REVIEW-SPEC_zhipu-glm.json) · [`REVIEW-QUALITY`](reviews/review_receipt_REVIEW-QUALITY_minimax.json) · [`REVIEW-SELECTION`](reviews/review_receipt_REVIEW-SELECTION_stepfun-step.json) · [双席跨家族独立监督 `SUPPORT`：`SUP-GLOBAL`](supervision/supervision_receipt_SUP-GLOBAL_deepseek.json) · [`SUP-CROSS`](supervision/supervision_receipt_SUP-CROSS_xiaomi-mimo.json) · [总接收凭据](dashboard-config-onboard-mcp-ready-reception-20261210.json)
  - [跨项目挂载 + 实时 HTTP/SSE Dashboard 配置预览/CAS 应用 + 标准 MCP 端到端实测回执](live-dogfood-dashboard-config-onboard-mcp-20261210.json)

## 1. 责任归属、受影响消费者、可复用实现与内聚复杂度核对（SOLID / SSOT）

| 新增/更新组件 | 唯一维护入口（Owner） | 受影响消费者 | 复用的既有实现与规模/内聚说明 |
|---|---|---|---|
| 三层配置中心、选路影响预览与 CAS/WAL 持久化 | `agent_coop/layered_config_manager.py` (473L, max_fn=24L) | `dashboard_snapshot_service.py`、`mcp_stdio_server.py`、`cli_product_extensions.py` (`config`) | 100% 复用 `user_selection_policy.py`、`pool_gate_policy.py`、`capability_discovery_allocator.py` 与 `FencedEpochCoordinator`；473L 超过 300L 软目标但低于 500L 硬上限，且**所有函数均 ≤ 24L**（远低于 40L 函数目标），单一内聚承载 17 项分层配置字段的强类型校验、字典键合并溯源、选路干跑预览与 CAS/WAL 原子落盘 |
| 任意外部仓库零侵入探测与挂载 | `agent_coop/project_external_onboarder.py` (236L, max_fn=20L) | `mcp_stdio_server.py`、`cli_product_extensions.py` (`onboard`) | 复用 `FencedEpochCoordinator`；`observe` 模式落于 `.git/agent-coop/` 实现外部业务仓库 `0` 工作树污染 |
| 实时状态与交互式配置控制台（Snapshot / HTTP+SSE / UI） | `agent_coop/dashboard_snapshot_service.py` (125L, max_fn=20L)、`agent_coop/dashboard_server.py` (179L, max_fn=27L)、`agent_coop/dashboard_ui_assets.py` (237L, max_fn=7L) | `cli_product_extensions.py` (`dashboard`)、`mcp_stdio_server.py` | 领域聚合层 `dashboard_snapshot_service` 不反向导入任何外层入口模块（`0` DIP 违规），Web/CLI/MCP 共享同一配置与状态快照来源 |
| 纯标准库双帧 `stdio` MCP Server | `agent_coop/mcp_stdio_server.py` (359L, max_fn=25L) | `cli_product_extensions.py` (`mcp`)、外部 MCP 宿主 IDE/CLI | 359L 略超 300L 软目标、远低于 500L 硬上限，**所有函数均 ≤ 25L**，内聚承载双帧 JSON-RPC 2.0 读写、7 项工具 Schema/处理器与状态资源 |
| 零依赖标准打包与统一 18 子命令接线 | `pyproject.toml` (63L)、`agent_coop/cli_product_extensions.py` (190L, max_fn=14L)、`agent_coop/arch_layer_catalog.py` (208L)、`agent_coop/verification.py` (175L) | `pipx` / `uvx`、`python -m agent_coop`、`verify`、`docs audit` | 零第三方运行时依赖，六层 211 模块 `100%` 归属、`0` 孤儿、`0` 反向依赖，18 个 CLI 子命令 `100%` 文档覆盖 |

## 2. 无交集写集执行回执汇总（Grok 高权重承担主体工作包，协调者 0 字节代码）

| 工作包 ID | 后端资源池 | 运行时 | 模型 ID | 模型家族 | 原生会话 ID | 产出文件与规模 |
|---|---|---|---|---|---|---|
| `P1-LAYERED-CONFIG-MANAGER` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7` | `xai-grok` | `01a25e12-3473-7473-b769-b2e1a831a006` | `agent_coop/layered_config_manager.py` (461L, max_fn=24L), `tests/test_layered_config_manager.py` (220L, max_fn=22L) |
| `P1B-OBSERVE-WAL-ZERO-POLLUTION-FIX` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25e30-d6c4-7f12-a309-761df81dbf17` | `agent_coop/layered_config_manager.py` (473L, max_fn=24L), `tests/test_layered_config_manager.py` (258L, max_fn=22L) |
| `P2-EXTERNAL-PROJECT-ONBOARDER` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25e12-3457-7790-8ac8-47d1e0dbb911` | `agent_coop/project_external_onboarder.py` (236L, max_fn=20L), `tests/test_project_external_onboarder.py` (227L, max_fn=26L) |
| `P3-MCP-STDIO-SERVER` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7` | `xai-grok` | `01a25e12-3471-7a21-94d1-b4e87d337458` | `agent_coop/mcp_stdio_server.py` (344L, max_fn=25L), `tests/test_mcp_stdio_server.py` (180L, max_fn=24L) |
| `P3B-MCP-SUMMARY-KEY-ALIGNMENT` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25e36-6b24-7d82-b592-1621470d6e7a` | `agent_coop/mcp_stdio_server.py` (359L, max_fn=25L) |
| `P4-DASHBOARD-SNAPSHOT-AND-HTTP-SSE-SERVER` | `codex-chatgpt-pool` | `codex-cli-0.163.0` | `gpt-6.1-terra` | `openai-gpt` | `01a25e24-5c08-77d3-b28a-8c937094e95e` | `agent_coop/dashboard_snapshot_service.py` (124L, max_fn=19L), `agent_coop/dashboard_ui_assets.py` (49L, max_fn=45L), `agent_coop/dashboard_server.py` (163L, max_fn=27L), `tests/test_dashboard_server.py` (93L, max_fn=22L) |
| `P4B-DASHBOARD-UI-READABLE-LAYOUT` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25e2a-e455-7b93-880f-2703341cbfa2` | `agent_coop/dashboard_ui_assets.py` (237L, max_fn=7L) |
| `P4C-WINDOWS-HTTP-POST-DRAIN-FIX` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25e38-47eb-7842-81f2-53d13d791e79` | `agent_coop/dashboard_server.py` (179L, max_fn=27L) |
| `P4D-DASHBOARD-DOC-AUDIT-AND-POLISH` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25e43-5dcb-74e0-aec2-d21a4b87a055` | `agent_coop/dashboard_snapshot_service.py` (125L, max_fn=20L), `pyproject.toml` (63L, max_fn=0L), `tests/test_dashboard_server.py` (127L, max_fn=28L) |
| `P5-PACKAGING-PYPROJECT` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25e26-4f2e-7952-8571-287fc040e877` | `pyproject.toml` (63L, max_fn=0L), `tests/test_packaging_and_onboard_e2e.py` (193L, max_fn=29L) |
| `P6-CLI-AND-ARCH-CATALOG-WIRING` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25e26-4fb2-7263-b0fe-fb6535697331` | `agent_coop/arch_layer_catalog.py` (208L, max_fn=28L), `agent_coop/verification.py` (175L, max_fn=26L), `agent_coop/cli_product_extensions.py` (190L, max_fn=14L), `agent_coop/cli_commands.py` (294L, max_fn=29L), `tests/test_cli_product_extensions.py` (130L, max_fn=27L) |

### 2.1 跨家族首轮评审发现与修复闭环（Finding 处置追踪）

| Finding ID | 提出席位与原件 | 问题与根因 | 修复工作包与回归验证 | 当前状态 |
|---|---|---|---|---|
| `ARCH-R1-DASHBOARD-DOC-AUDIT-TYPO` / `REVIEW-SPEC-B1` / `REVIEW-SELECTION-001` | `REVIEW-ARCH` (`google-gemini`), `REVIEW-SPEC` (`glm-5.4`), `REVIEW-SELECTION` (`step-5`) 首轮冻结候选 `1a6ca6218b6720de56388011b3a99baa5101fe25` 评审原件 | `P4` 产出的 `agent_coop/dashboard_snapshot_service.py:103` 将 `run_repository_doc_audit` 误拼为 `run_repository_docudit`，且原单测未覆盖含 `docs/roadmap.md` 时的 `run_doc_audit=True` 分支 | 已派发 `grok-pool` 工作包 [`P4D-DASHBOARD-DOC-AUDIT-AND-POLISH`](deliveries/delivery_P4D-DASHBOARD-DOC-AUDIT-AND-POLISH.json)（`grok-4.7-build-fast`）修正导入调用、补齐 `project_id` 顶层字段与 `pool_concurrency_limits` 池枚举、对齐 `pyproject.toml` 仓库 URL，并在 `tests/test_dashboard_server.py` 新增 `test_doc_audit_snapshot_http_cli_and_mcp` 覆盖 Snapshot / HTTP `GET /api/v1/snapshot?doc_audit=1` / CLI `dashboard --doc-audit` / MCP `coop_status_snapshot` 四条路径及实仓 CLI 实测通过 | 已由第二轮四席独立评审 `4/4 PASS` 与双席独立监督 `2/2 SUPPORT` 复核关闭 |

## 3. 验证覆盖与未完成边界

- **跨项目端到端自举实测 + 实仓 `dashboard --dump-snapshot --doc-audit` + 裸 `docs audit` + 全量 `python -B -m agent_coop verify`**：全部以退出码 `0` 通过（外部临时 Git 仓库 `observe` 挂载零污染、本地随机端口 HTTP+SSE Dashboard 配置预览/CSRF 拦截/CAS 原子应用与 SSE 广播、标准 `stdio` MCP JSON-RPC 2.0 三轮交互、全量单元测试、六层 211 模块 AST 依赖倒置、11 份代码绑定摘要、15 份活文档与打包清单范围洁净度及 `git diff --check` 全部 `0` 失败）。
- **未完成边界**：① 候选 `b7d3d9012600924da32b91c06b0ceedef1ad756d` 已快进合入主线 `main` 并推送远端 `origin/main`（`merged_to_main: true`）；② 长驻后台轮询守护进程（Daemon Coordinator）与可选受控改进离线评测按 [实施路线](../../../docs/roadmap.md) 后续切片推进。
