# 独立后台监控服务 Dashboard 与正常开发任务及看门狗旁路遥测解耦交付结果

- **范围**：
  1. **产品 Finding 承接（用户现场指出监控服务与开发任务耦合缺陷）**：此前 `dashboard` 与 `onboard --serve` 默认在前台阻塞 `serve_forever()`（或在 Agent 会话中以会话子任务形式持续挂起 1 小时），导致监控服务的长生命周期被误认为“开发任务运行 1 小时无进展且看门狗失效”，违背“Dashboard 只是旁路监控服务，必须与正常开发任务彻底解耦”的架构边界。
  2. **独立非阻塞监控服务生命周期管理（`agent_coop/dashboard_service_manager.py` · `dashboard_server.py` · `cli_product_extensions.py`）**：将 `dashboard` 重构为本机独立后台监控服务（支持 `dashboard [start|status|stop]` 与显式 `--foreground`）——执行 `onboard --serve` 或 `dashboard`（默认 `start`）时，若本机服务未启动则以脱离当前终端的独立后台进程拉起并校验 `/api/v1/projects` 就绪，写入 `~/.agent-coop/dashboard-service.json` 后**立即以退出码 `0` 返回**（绝不阻塞后续开发命令或挂载会话任务）；`dashboard stop` 通过独立 `X-Coop-Service-Control-Token` 认证 `/api/v1/service/shutdown` 安全关闭自有监控服务，绝不误杀无关进程。
  3. **零侵入旁路看门狗运行态遥测与前端双态分离（`agent_coop/watchdog_runtime_telemetry.py` · `headless_subprocess_watchdog.py` · `dashboard_snapshot_service.py` · `dashboard_ui_assets.py`）**：Layer 5 看门狗在运行受控开发子进程时旁路无锁写入在途进程与超时强杀遥测（不依赖监控服务是否在线）；监控服务纯只读结合操作系统 PID 存活探测聚合 `dev_execution_telemetry`，在顶栏将监控连接徽标（`Monitor: Connected`）与开发执行徽标（`Dev Tasks: Idle (0 running)` / `running (Watchdog armed)` / `watchdog timeout kills`）直观分离。
- **维护责任 / 权威**：按本仓本地未跟踪开发配置（`.git/agent-coop/project-config.json` 中 `grok-pool` 权重 `8.0`，停用 `kimi-code-pool` / `claude-code-pool`），全部 **5** 个无交集工作包（**5/5 = 100%**）均由 `grok-pool`（`grok-4.7-build-fast`）完成，协调者编写 **0 字节**产品或测试代码；`xai-grok` 严格退出审监，由四席官方旗舰评审（`google-gemini`、`glm-5.4`、`minimax-m4`、`step-5`）与双席官方旗舰独立监督（`deepseek-v4-pro`、`mimo-v2.6-pro`）审查。
- **状态**：`merged_to_main_and_pushed_to_origin`（候选 `9975e54342b76a96dad04643c379a65894843880` 已通过 7 家族跨池四审 `4/4 PASS` + 双监 `2/2 SUPPORT` 无冲突快进合入主线 `main` 并推送 `origin/main`；`merged_to_main: true`、`released: false`）。
- **来源**：
  - [前序 216 模块无损幂等接入主线结果](../idempotent-onboard-serve-20261210/result.md)
  - [受治文档/图集/打包契约 ↔ 上游代码绑定摘要清单](governed-doc-code-bindings-20261210.json)
  - [同源状态投影模板](docs-sync-status-template-20261210.json) · [单源派生状态投影（Markdown）](product-collab-design-arch-roadmap-projection-20261210.md) · [状态投影（JSON）](product-collab-design-arch-roadmap-projection-20261210.json)
  - [四席跨家族旗舰评审 `PASS` 归档：`REVIEW-ARCH`](reviews/review_receipt_REVIEW-ARCH_google-gemini.json) · [`REVIEW-SPEC`](reviews/review_receipt_REVIEW-SPEC_zhipu-glm.json) · [`REVIEW-QUALITY`](reviews/review_receipt_REVIEW-QUALITY_minimax.json) · [`REVIEW-SELECTION`](reviews/review_receipt_REVIEW-SELECTION_stepfun-step.json) · [双席跨家族独立监督 `SUPPORT`：`SUP-GLOBAL`](supervision/supervision_receipt_SUP-GLOBAL_deepseek.json) · [`SUP-CROSS`](supervision/supervision_receipt_SUP-CROSS_xiaomi-mimo.json) · [总接收凭据](decoupled-monitor-service-ready-reception-20261210.json)
  - [非阻塞独立监控服务 `onboard --serve` / `dashboard status/stop` 与看门狗超时强杀旁路遥测端到端验证回执](decoupled-monitor-and-watchdog-e2e-20261210.json)
  - **首轮评审 Finding 处置（`REVIEW-SPEC-B1` 已闭合）**：首轮 `REVIEW-SPEC`（`glm-5.4`，已归档失效原件 [review_r1_superseded_FAIL_REVIEW-SPEC_zhipu-glm.json](reviews/review_r1_superseded_FAIL_REVIEW-SPEC_zhipu-glm.json)）检出 `stop_dashboard_service` 在 `/api/v1/service/shutdown` 令牌校验未通过（如 `403` 非自有服务）时回退对陈旧状态文件中的 `stored_pid` 发送信号，在 PID 复用场景下可能误杀无关进程；已由 `grok-pool` 工作包 `D4-FIX-UNOWNED-PID-STOP-SAFETY` 修复为仅在控制令牌获 `HTTP 200` 确认后才允许超时信号兜底（令牌被拒直接返回 `stop_unowned_server_refused` 绝不触碰 `stored_pid`，且跨端口离线查询不误删活跃状态文件，超时异常收敛为 `DashboardServiceError`），并新增真实子进程 PID 复用安全回归反例单测验证通过。

## 1. 责任归属、受影响消费者、可复用实现与内聚复杂度核对（SOLID / SSOT）

| 新增/更新组件 | 唯一维护入口（Owner） | 受影响消费者 | 复用的既有实现与规模/内聚说明 |
|---|---|---|---|
| 独立后台监控服务启停与状态管理 | `agent_coop/dashboard_service_manager.py` (253L, max_fn=23L) | `cli_product_extensions.py`（`onboard --serve`、`dashboard start/status/stop`） | 复用 `probe_coop_dashboard_api` 与 `onboarded_project_registry`，独立守护进程拉起后立即返回，零终端阻塞且禁止无令牌误杀复用 PID |
| 零侵入旁路看门狗运行态遥测 | `agent_coop/watchdog_runtime_telemetry.py` (221L, max_fn=19L) | `headless_subprocess_watchdog.py`（写入）、`dashboard_snapshot_service.py`（只读观测） | 严格遵循依赖倒置（Layer 5 零依赖外层 Dashboard/CLI），跨平台 PID 存活核验自动剔除孤儿记录 |
| CLI 非阻塞默认策略与双态监控 UI | `agent_coop/cli_product_extensions.py` (274L, max_fn=20L)、`dashboard_ui_assets.py`、`dashboard_swimlane_client.py` | 命令行与浏览器监控用户 | 保留 `--foreground` 与 `--dump-snapshot` 兼容，界面显式区分监控服务在线与开发任务空闲/运行 |

## 2. 无交集写集执行回执汇总（Grok 承担 5/5 工作包，协调者 0 字节代码）

| 工作包 ID | 后端资源池 | 运行时 | 模型 ID | 模型家族 | 原生会话 ID | 产出文件与规模 |
|---|---|---|---|---|---|---|
| `D1-PASSIVE-WATCHDOG-TELEMETRY` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25f55-b51c-7182-94c1-bc88d3d85b67` | `agent_coop/watchdog_runtime_telemetry.py` (220L, max_fn=19L), `agent_coop/headless_subprocess_watchdog.py` (268L, max_fn=26L) |
| `D1B-SSOT-WATCHDOG-TIMEOUT-STATUSES` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25f6a-af72-7f82-9a44-7a4f4bac1f51` | `agent_coop/watchdog_runtime_telemetry.py` (221L, max_fn=19L), `agent_coop/dashboard_snapshot_service.py` (131L, max_fn=24L) |
| `D2-INDEPENDENT-DASHBOARD-SERVICE-LIFECYCLE` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25f5b-125e-7900-9ed7-bcffc27aa11f` | `agent_coop/dashboard_service_manager.py` (242L, max_fn=19L), `agent_coop/dashboard_server.py` (296L, max_fn=34L), `agent_coop/cli_product_extensions.py` (274L, max_fn=20L) |
| `D3-DECOUPLED-UI-STATUS-CATALOG-AND-TESTS` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25f63-4220-7483-8d11-c7afee57a526` | `agent_coop/dashboard_snapshot_service.py` (152L, max_fn=24L), `agent_coop/dashboard_ui_assets.py` (128L, max_fn=10L), `agent_coop/dashboard_swimlane_client.py` (294L, max_fn=4L), `agent_coop/arch_layer_catalog.py` (211L, max_fn=28L), `tests/test_cli_product_extensions.py` (268L, max_fn=35L), `tests/test_dashboard_server.py` (284L, max_fn=35L) |
| `D4-FIX-UNOWNED-PID-STOP-SAFETY` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25f71-4c08-7f43-964e-954c20114d67` | `agent_coop/dashboard_service_manager.py` (253L, max_fn=23L), `tests/test_dashboard_server.py` (298L, max_fn=35L) |

## 3. 验证覆盖与未完成边界

- **非阻塞独立监控服务 + 看门狗超时强杀旁路遥测端到端实测 + 裸 `docs audit` + 全量 `python -B -m agent_coop verify`**：全部以退出码 `0` 通过（`onboard . --serve` 非阻塞秒级返回，看门狗 `0.25s` 空闲超时精确强杀挂起子进程并由独立监控服务实时观测到 `recent_timeout_kills >= 1` 且 `active_count == 0`，`dashboard stop` 安全退出；六层 218 模块 AST 依赖倒置、11 份代码绑定、15 份活文档范围洁净度及全量单测全部 `0` 失败）。
- **未完成边界**：① 候选 `9975e54342b76a96dad04643c379a65894843880` 已快进合入主线 `main` 并推送远端 `origin/main`（`merged_to_main: true`）；② 长驻后台轮询任务调度器（Daemon Scheduler）与可选受控改进离线评测按 [实施路线](../../../docs/roadmap.md) 后续切片推进。
