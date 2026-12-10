# agent-coop

- recorded_at: 2026-12-10T12:32:38+08:00
- projection_digest: 1b49064c5432b4b345d8a6b873f6fbf48c09c14f3d0e3a4f7bd91f7257910b14
- all_pins_intact: True

## 多 Agent 协作与防挂起看门狗运行摘要

| 指标 | 值 |
| --- | --- |
| origin_families | deepseek, google-gemini, hunyuan, minimax, openai-gpt, stepfun-step, xai-grok, xiaomi-mimo, zhipu-glm |
| backend_pools | antigravity-pool, claude-code-pool, codebuddy-pool, codex-chatgpt-pool, grok-pool, kimi-code-pool |
| pool_concurrency | {'backend_pool_id': 'antigravity-pool', 'adaptive_limit': 3, 'ceiling': 3, 'hard_paused': False}, {'backend_pool_id': 'claude-code-pool', 'adaptive_limit': 0, 'ceiling': 1, 'hard_paused': True}, {'backend_pool_id': 'codebuddy-pool', 'adaptive_limit': 4, 'ceiling': 4, 'hard_paused': False}, {'backend_pool_id': 'codex-chatgpt-pool', 'adaptive_limit': 4, 'ceiling': 4, 'hard_paused': False}, {'backend_pool_id': 'grok-pool', 'adaptive_limit': 2, 'ceiling': 2, 'hard_paused': False}, {'backend_pool_id': 'kimi-code-pool', 'adaptive_limit': 0, 'ceiling': 1, 'hard_paused': True} |
| watchdog_summary | {'total_invocations': 27, 'completed_count': 27, 'timed_out_or_stalled_count': 0, 'all_stop_proven': True} |
| zero_coordinator_code_bytes | True |
| zero_author_reviewer_overlap | True |

## 架构分层与 Roadmap 依赖拓扑

```mermaid
flowchart LR
    N0["1. RuntimeAdapter & Cross-User Capability Discovery"]
    N1["2. Scheduler & Multi-Source Quorum Routing"]
    N2["3. Store, Epoch Fencing & NTFS WAL Recovery"]
    N3["4. Pipeline & Wave-Parallel Business DAG"]
    N4["5. Monitor & Headless Anti-Hang Watchdog"]
    N5["6. SSOT Doc Governance, Lifecycle & Interfaces"]
    N6["AC-P0-REUSE: ready"]
    N7["AC-PROD-CONFORMANCE: component_accepted"]
    N8["AC-P0-REVIEW-INTAKE: pending"]
    N9["AC-ONB-INSPECT: component_accepted"]
    N10["AC-PROD-RECORD: component_accepted"]
    N11["AC-PROD-DOC-LIFECYCLE: component_accepted"]
    N12["AC-PROD-RESUME: component_accepted"]
    N13["AC-PROD-MONITOR: component_accepted"]
    N14["AC-PROD-PIPELINE: component_accepted"]
    N15["AC-PROD-MULTIPOOL-DAG: component_accepted"]
    N16["AC-PROD-DASHBOARD-ONBOARD-MCP: component_accepted"]
    N6 --> N7
    N1 --> N7
    N6 --> N8
    N6 --> N9
    N0 --> N9
    N6 --> N10
    N5 --> N10
    N10 --> N11
    N5 --> N11
    N10 --> N12
    N2 --> N12
    N10 --> N13
    N4 --> N13
    N8 --> N14
    N12 --> N14
    N13 --> N14
    N3 --> N14
    N9 --> N15
    N13 --> N15
    N14 --> N15
    N11 --> N15
    N3 --> N15
    N7 --> N16
    N11 --> N16
    N5 --> N16
```

## Design / Architecture / Roadmap 文档治理状态

| 文档 | 决策 | 引用漂移 | 固定漂移 |
| --- | --- | --- | --- |
| agents_rules | direct_fenced_update_allowed | False | False |
| architecture_diagrams | direct_fenced_update_allowed | False | False |
| current_status_entry | direct_fenced_update_allowed | False | False |
| design_contract | direct_fenced_update_allowed | False | False |
| readme_navigation | direct_fenced_update_allowed | False | False |
| roadmap_plan | direct_fenced_update_allowed | False | False |
| runtime_adapters | direct_fenced_update_allowed | False | False |

## Roadmap 切片状态投影

| 条目 | 状态 | 依赖 | 下一步 |
| --- | --- | --- | --- |
| AC-P0-REUSE | ready |  | ready to dispatch |
| AC-PROD-CONFORMANCE | component_accepted | AC-P0-REUSE | complete remaining slice & main merge gates |
| AC-P0-REVIEW-INTAKE | pending | AC-P0-REUSE | await upstream dependencies |
| AC-ONB-INSPECT | component_accepted | AC-P0-REUSE | complete remaining slice & main merge gates |
| AC-PROD-RECORD | component_accepted | AC-P0-REUSE | complete remaining slice & main merge gates |
| AC-PROD-DOC-LIFECYCLE | component_accepted | AC-PROD-RECORD | complete remaining slice & main merge gates |
| AC-PROD-RESUME | component_accepted | AC-PROD-RECORD | complete remaining slice & main merge gates |
| AC-PROD-MONITOR | component_accepted | AC-PROD-RECORD | complete remaining slice & main merge gates |
| AC-PROD-PIPELINE | component_accepted | AC-P0-REVIEW-INTAKE, AC-PROD-RESUME, AC-PROD-MONITOR | complete remaining slice & main merge gates |
| AC-PROD-MULTIPOOL-DAG | component_accepted | AC-ONB-INSPECT, AC-PROD-MONITOR, AC-PROD-PIPELINE, AC-PROD-DOC-LIFECYCLE | complete remaining slice & main merge gates |
| AC-PROD-DASHBOARD-ONBOARD-MCP | component_accepted | AC-PROD-CONFORMANCE, AC-PROD-DOC-LIFECYCLE | complete remaining slice & main merge gates |

## 当前待决阻断与退出条件

| 阻断 | 负责人 | 退出条件 |
| --- | --- | --- |
| CANDIDATE-DASHBOARD-CONFIG-ONBOARD-MCP-AWAITING-FLAGSHIP-QUORUM-01 | flagship-reviewers-and-supervisors | Complete 8-family x 4-active-pool flagship 4-review PASS + 2-supervision SUPPORT on frozen 211-module / 18-CLI candidate before fast-forward merging to main and pushing to origin |
