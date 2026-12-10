# 无损幂等 Onboard、在运行看板智能复用与自动拉起 Web 前端交付结果

- **范围**：
  1. **产品 Finding 承接（用户实机命令行复现阻断）**：用户在已配置本地 `.git/agent-coop/project-config.json` 的仓库执行 `python -m agent_coop onboard . --serve` 与 `python -m agent_coop onboard . --mode observe` 时，旧实现直接抛出 `{"ok": false, "code": "already_onboarded"}` 退出码 `2`，导致 `--serve` 根本无法抵达 Web 服务启动阶段；同时 `serve_dashboard` 此前未探测同端口在运行看板且未自动打开浏览器，导致终端用户看不到前端页面弹出。
  2. **无损幂等 `onboard` 与配置保护（`agent_coop/project_external_onboarder.py` · `cli_product_extensions.py`）**：`onboard_external_project` 默认启用 `reuse_existing=True`——当项目配置文件已存在且未传 `--force` 时，**逐字节原样保留**既有 `project-config.json`（不覆盖用户自定义的 `pool_gates`、`pool_usage_weights`、`swimlanes` 与 `dashboard_port`），刷新 `project-snapshot.json` 并同步登记 `~/.agent-coop/onboarded-projects.json`，返回 `"onboarding_status": "reused_existing"`、`"config_preserved": true` 与精确 `dashboard_binding`；CLI 新增 `--strict-new` 显式保留严格仅新建校验。
  3. **在运行看板智能复用、外部端口避让与自动拉起浏览器（`agent_coop/dashboard_server.py` · `cli_product_extensions.py`）**：`serve_dashboard`（供 `onboard --serve` 与 `dashboard` 共用）自动将项目写入本机白名单注册表；若目标端口已有本机 Dashboard 实例响应 `/api/v1/projects`，直接零冲突复用并打开 `http://127.0.0.1:<port>/?project=<project_id>`；若目标端口被非本工具外部进程占用且未设 `--strict-port`，自动回退绑定空闲回环端口；默认自动调用浏览器打开绑定 URL（支持 `--no-open` 与 `AGENT_COOP_NO_BROWSER=1` 抑制），并在 `/api/v1/events` 发送响应头前前置校验项目白名单选择器。
- **维护责任 / 权威**：按本仓本地未跟踪开发配置（`.git/agent-coop/project-config.json` 中 `grok-pool` 权重 `8.0`，停用 `kimi-code-pool` / `claude-code-pool`），全部 **2** 个无交集工作包（**2/2 = 100%**）均由 `grok-pool`（`grok-4.7-build-fast`）完成，协调者编写 **0 字节**产品或测试代码；`xai-grok` 严格退出审监，由四席官方旗舰评审（`google-gemini`、`glm-5.4`、`minimax-m4`、`step-5`）与双席官方旗舰独立监督（`deepseek-v4-pro`、`mimo-v2.6-pro`）审查。
- **状态**：`merged_to_main_and_pushed_to_origin`（候选 `9318f861b3c279373dff7f059c939488b5f92519` 已通过 7 家族跨池四审 `4/4 PASS` + 双监 `2/2 SUPPORT` 无冲突快进合入主线 `main` 并推送 `origin/main`；`merged_to_main: true`、`released: false`）。
- **来源**：
  - [前序 216 模块统一网页绑定主线结果](../unified-onboard-web-binding-20261210/result.md)
  - [受治文档/图集/打包契约 ↔ 上游代码绑定摘要清单](governed-doc-code-bindings-20261210.json)
  - [同源状态投影模板](docs-sync-status-template-20261210.json) · [单源派生状态投影（Markdown）](product-collab-design-arch-roadmap-projection-20261210.md) · [状态投影（JSON）](product-collab-design-arch-roadmap-projection-20261210.json)
  - [四席跨家族旗舰评审 `PASS` 归档：`REVIEW-ARCH`](reviews/review_receipt_REVIEW-ARCH_google-gemini.json) · [`REVIEW-SPEC`](reviews/review_receipt_REVIEW-SPEC_zhipu-glm.json) · [`REVIEW-QUALITY`](reviews/review_receipt_REVIEW-QUALITY_minimax.json) · [`REVIEW-SELECTION`](reviews/review_receipt_REVIEW-SELECTION_stepfun-step.json) · [双席跨家族独立监督 `SUPPORT`：`SUP-GLOBAL`](supervision/supervision_receipt_SUP-GLOBAL_deepseek.json) · [`SUP-CROSS`](supervision/supervision_receipt_SUP-CROSS_xiaomi-mimo.json) · [总接收凭据](idempotent-onboard-serve-ready-reception-20261210.json)
  - [候选工作树已存在配置仓库重复 `onboard` 与 `onboard --serve` 实测回执](candidate-cli-idempotent-serve-verification-20261210.json)

## 1. 责任归属、受影响消费者、可复用实现与内聚复杂度核对（SOLID / SSOT）

| 更新组件 | 唯一维护入口（Owner） | 受影响消费者 | 复用的既有实现与规模/内聚说明 |
|---|---|---|---|
| 无损幂等外部项目接入与配置保护 | `agent_coop/project_external_onboarder.py` (278L, max_fn=24L) | `cli_product_extensions.py`、`mcp_stdio_server.py` | 复用 `onboarded_project_registry` 与 `FencedEpochCoordinator`，默认保留既有 `project-config.json` 全部用户自定义字段并仅刷新快照 |
| 看板端口探活复用、回退与自动打开前端 | `agent_coop/dashboard_server.py` (294L, max_fn=34L) | `onboard --serve`、`dashboard`、浏览器客户端 | 复用 `build_dashboard_binding`、`register_onboarded_project` 与 `default_project_config_path`，新增 `/api/v1/projects` 探活复用与 SSE 前置选择器校验 |
| CLI `--strict-new` / `--no-open` / `--strict-port` 与生效端口联动 | `agent_coop/cli_product_extensions.py` (218L, max_fn=15L) | `python -m agent_coop onboard / dashboard` 用户 | 未传 `--port` 时自动继承既有项目配置的 `dashboard_port`，避免重复 `onboard` 覆盖端口 |

## 2. 无交集写集执行回执汇总（Grok 承担 2/2 工作包，协调者 0 字节代码）

| 工作包 ID | 后端资源池 | 运行时 | 模型 ID | 模型家族 | 原生会话 ID | 产出文件与规模 |
|---|---|---|---|---|---|---|
| `I1-IDEMPOTENT-ONBOARD-AND-SMART-DASHBOARD-SERVE` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25efe-dc3d-71f2-8356-ee804a256e21` | `agent_coop/project_external_onboarder.py` (278L, max_fn=24L), `agent_coop/dashboard_server.py` (294L, max_fn=34L), `agent_coop/cli_product_extensions.py` (218L, max_fn=15L) |
| `I2-IDEMPOTENT-ONBOARD-AND-SERVE-REGRESSION-TESTS` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25f03-bcfa-7811-9b31-5f2883e06698` | `tests/test_project_external_onboarder.py` (294L, max_fn=30L), `tests/test_cli_product_extensions.py` (230L, max_fn=35L), `tests/test_dashboard_server.py` (253L, max_fn=35L) |

## 3. 验证覆盖与未完成边界

- **候选工作树复现回归实测 + 裸 `docs audit` + 全量 `python -B -m agent_coop verify`**：全部以退出码 `0` 通过（已存在 `.git/agent-coop/project-config.json` 仓库执行 `onboard . --mode observe` 与 `onboard . --serve` 均 `exit 0` 且配置文件 SHA-256 逐字节不变；六层 216 模块 AST 依赖倒置、11 份代码绑定、15 份活文档范围洁净度及全量单测全部 `0` 失败）。
- **未完成边界**：① 候选 `9318f861b3c279373dff7f059c939488b5f92519` 已快进合入主线 `main` 并推送远端 `origin/main`（`merged_to_main: true`）；② 长驻后台轮询守护进程（Daemon Coordinator）与可选受控改进离线评测按 [实施路线](../../../docs/roadmap.md) 后续切片推进。
