# 统一 CLI 参数、Onboard 显式网页绑定与多项目切换控制台交付结果

- **范围**：
  1. **产品 Finding 承接（用户现场检出三项体验与验证缺口）**：① CLI 参数不统一（`onboard` 仅支持位置路径而 `dashboard`/`config`/`mcp` 仅支持 `--project`，`config` 仅支持 `--patch-json` 不兼容 `--set-json`）；② 执行 `onboard` 后仅落盘即退出，未输出绑定的网页地址、未提供 `--serve` 一键起服，且未能把新项目注册到本机已运行的 Dashboard；③ 此前缺少“真实命令行 `onboard` → 常驻 `dashboard` → 真实浏览器可视化交互点选”的端到端验证。
  2. **本机接入项目白名单注册表与显式网页 URL 绑定（`agent_coop/onboarded_project_registry.py` · `project_external_onboarder.py`）**：`onboard` 自动将项目登记至用户本机 `~/.agent-coop/onboarded-projects.json`（不触碰目标 Git 仓库工作树），探测本地端口监听状态，并在回执 `dashboard_binding` 中显式返回 `dashboard_url`（`http://127.0.0.1:<port>/?project=<project_id>`）、`archify_workflow_url`、`server_running` 与 `start_server_command`；仅允许通过已注册 `project_id` 白名单切换，阻断任意路径穿越（`unknown_registered_project`）。
  3. **全命令参数统一与单控制台多接入项目实时切换（`cli_product_extensions.py` · `dashboard_server.py` · `dashboard_ui_assets.py` · `dashboard_swimlane_client.py`）**：`config`、`onboard`、`dashboard`、`mcp` 全部同时支持位置参数 `<path>` 与 `--project <path>`，`config preview/set` 同时支持 `--patch-json` 与 `--set-json`，`onboard` 新增 `--port` 与 `--serve`；Dashboard 顶栏新增 `#project-switcher` 已挂载项目下拉切换器与 `#bound-root` 当前绑定物理目录徽标，切换项目时同步刷新实时业务泳道 SVG 与内嵌 `Archify` 原生视图。
- **维护责任 / 权威**：按本仓本地未跟踪开发配置（`.git/agent-coop/project-config.json` 中 `grok-pool` 权重 `8.0`，停用 `kimi-code-pool` / `claude-code-pool`），全部 **3** 个无交集工作包（**3/3 = 100%**）均由 `grok-pool`（`grok-4.7-build-fast`）完成，协调者编写 **0 字节**产品或测试代码；`xai-grok` 严格退出审监，由四席官方旗舰评审（`google-gemini`、`glm-5.4`、`minimax-m4`、`step-5`）与双席官方旗舰独立监督（`deepseek-v4-pro`、`mimo-v2.6-pro`）审查。
- **状态**：`merged_to_main_and_pushed_to_origin`（候选 `0dbb18abe06b8fae82c4cb0d254d29bab281f67c` 已通过 7 家族跨池四审 `4/4 PASS` + 双监 `2/2 SUPPORT` 无冲突快进合入主线 `main` 并推送 `origin/main`；`merged_to_main: true`、`released: false`）。
- **来源**：
  - [前序 215 模块基线主线合入结果](../project-driven-swimlanes-20261210/result.md)
  - [受治文档/图集/打包契约 ↔ 上游代码绑定摘要清单](governed-doc-code-bindings-20261210.json)
  - [同源状态投影模板](docs-sync-status-template-20261210.json) · [单源派生状态投影（Markdown）](product-collab-design-arch-roadmap-projection-20261210.md) · [状态投影（JSON）](product-collab-design-arch-roadmap-projection-20261210.json)
  - [四席跨家族旗舰评审 `PASS` 归档：`REVIEW-ARCH`](reviews/review_receipt_REVIEW-ARCH_google-gemini.json) · [`REVIEW-SPEC`](reviews/review_receipt_REVIEW-SPEC_zhipu-glm.json) · [`REVIEW-QUALITY`](reviews/review_receipt_REVIEW-QUALITY_minimax.json) · [`REVIEW-SELECTION`](reviews/review_receipt_REVIEW-SELECTION_stepfun-step.json) · [双席跨家族独立监督 `SUPPORT`：`SUP-GLOBAL`](supervision/supervision_receipt_SUP-GLOBAL_deepseek.json) · [`SUP-CROSS`](supervision/supervision_receipt_SUP-CROSS_xiaomi-mimo.json) · [总接收凭据](unified-onboard-web-binding-ready-reception-20261210.json)
  - [真实命令行 `onboard` + 常驻 `dashboard` + 内置浏览器跨项目泳道与 Archify 可视化交互实测回执](live-cli-and-browser-verification-20261210.json)

## 1. 责任归属、受影响消费者、可复用实现与内聚复杂度核对（SOLID / SSOT）

| 新增/更新组件 | 唯一维护入口（Owner） | 受影响消费者 | 复用的既有实现与规模/内聚说明 |
|---|---|---|---|
| 本机接入项目白名单注册表与网页绑定元数据 | `agent_coop/onboarded_project_registry.py` (192L, max_fn=14L) | `project_external_onboarder.py`、`dashboard_server.py` | 原子写落于用户主目录 `~/.agent-coop/`（支持 `AGENT_COOP_REGISTRY_PATH` 测试隔离），`resolve_registered_project` 严格按白名单 `project_id` 解析，阻断查询参数任意路径访问 |
| 统一 CLI 双语法与 `onboard --serve` | `agent_coop/cli_product_extensions.py` (211L, max_fn=15L)、`agent_coop/project_external_onboarder.py` (253L) | `python -m agent_coop` CLI 用户 | 位置参数与 `--project` 统一经单一解析入口收敛；未显式指定 `--port` 时自动消费生效配置中的 `dashboard_port` |
| 单看板多项目白名单切换与绑定路径展示 | `agent_coop/dashboard_server.py` (254L, max_fn=27L)、`agent_coop/dashboard_ui_assets.py` (128L)、`agent_coop/dashboard_swimlane_client.py` (292L) | 浏览器 Dashboard 与内嵌 `/archify/workflow` | 切换 `?project=<id>` 时自动重连 SSE、更新顶栏 `#bound-root` 物理路径并同步刷新动态业务泳道 SVG 与 Archify 视图 |

## 2. 无交集写集执行回执汇总（Grok 承担 3/3 工作包，协调者 0 字节代码）

| 工作包 ID | 后端资源池 | 运行时 | 模型 ID | 模型家族 | 原生会话 ID | 产出文件与规模 |
|---|---|---|---|---|---|---|
| `U1-PROJECT-REGISTRY-AND-ONBOARD-WEB-BINDING` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25ed6-c77e-7ca1-9eb0-402c801e1c46` | `agent_coop/onboarded_project_registry.py` (192L, max_fn=14L), `agent_coop/project_external_onboarder.py` (253L, max_fn=23L), `tests/test_project_external_onboarder.py` (275L, max_fn=28L) |
| `U2-UNIFIED-CLI-AND-MULTI-PROJECT-DASHBOARD-SWITCHER` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25edb-9acc-7363-adb3-56a6d5e815d2` | `agent_coop/cli_product_extensions.py` (211L, max_fn=15L), `agent_coop/dashboard_server.py` (254L, max_fn=27L), `agent_coop/dashboard_ui_assets.py` (128L, max_fn=10L), `agent_coop/dashboard_swimlane_client.py` (292L, max_fn=4L) |
| `U3-CATALOG-AND-CLI-WEB-BINDING-TESTS` | `grok-pool` | `grok-cli-1.0.50` | `grok-4.7-build-fast` | `xai-grok` | `01a25ee3-3845-78c3-a316-1494b1362e03` | `agent_coop/arch_layer_catalog.py` (211L, max_fn=28L), `tests/test_cli_product_extensions.py` (182L, max_fn=27L), `tests/test_dashboard_server.py` (201L, max_fn=30L) |

## 3. 验证覆盖与未完成边界

- **真实命令行 `onboard` → 常驻 `dashboard` → 内置浏览器 UI 可视化交互核查 + `node --check` + 裸 `docs audit` + 全量 `python -B -m agent_coop verify`**：全部以退出码 `0` 通过（宿主核实的浏览器会话访问 `http://127.0.0.1:8769`，验证顶栏物理路径徽标、`#project-switcher` 多项目切换、点击节点 Semantic Passport 透视、`demo-commerce-repo` 6 条业务泳道 SVG 与 `/archify/workflow?project=demo-commerce-repo` 原生泳道渲染，`0` 控制台错误、`0` 个 HTTP 4xx/5xx；六层 216 模块 AST 依赖倒置、11 份代码绑定、15 份活文档范围洁净度及全量单测全部 `0` 失败）。
- **未完成边界**：① 候选 `0dbb18abe06b8fae82c4cb0d254d29bab281f67c` 已快进合入主线 `main` 并推送远端 `origin/main`（`merged_to_main: true`）；② 长驻后台轮询守护进程（Daemon Coordinator）与可选受控改进离线评测按 [实施路线](../../../docs/roadmap.md) 后续切片推进。
