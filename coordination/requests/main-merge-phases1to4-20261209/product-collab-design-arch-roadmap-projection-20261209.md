# agent-coop

- recorded_at: 2026-12-09T15:31:51+08:00
- projection_digest: 0f7e9d9c43f83bf760bba8b406c7831564c4953697cc867cce0ed12af4533b2f
- all_pins_intact: True

## 多 Agent 协作与防挂起看门狗运行摘要

| 指标 | 值 |
| --- | --- |
| origin_families | deepseek, google-gemini, hunyuan, minimax, openai-gpt, xai-grok, zhipu-glm |
| backend_pools | antigravity-pool, codebuddy-pool, codex-chatgpt-pool, grok-pool |
| pool_concurrency | {'backend_pool_id': 'antigravity-pool', 'adaptive_limit': 3, 'ceiling': 3, 'hard_paused': False}, {'backend_pool_id': 'codebuddy-pool', 'adaptive_limit': 3, 'ceiling': 3, 'hard_paused': False}, {'backend_pool_id': 'codex-chatgpt-pool', 'adaptive_limit': 4, 'ceiling': 4, 'hard_paused': False}, {'backend_pool_id': 'grok-pool', 'adaptive_limit': 2, 'ceiling': 2, 'hard_paused': False} |
| watchdog_summary | {'total_invocations': 16, 'completed_count': 16, 'timed_out_or_stalled_count': 0, 'all_stop_proven': True} |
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
    N5["6. SSOT Doc Governance & Status Projector"]
    N6["AC-PROD-CONFORMANCE: component_accepted"]
    N7["AC-P0-REUSE: ready"]
    N8["AC-P0-REVIEW-INTAKE: pending"]
    N9["AC-ONB-INSPECT: component_accepted"]
    N10["AC-PROD-RECORD: component_accepted"]
    N11["AC-PROD-RESUME: component_accepted"]
    N12["AC-PROD-MONITOR: component_accepted"]
    N13["AC-PROD-PIPELINE: component_accepted"]
    N14["AC-PROD-MULTIPOOL-DAG: pending"]
    N7 --> N6
    N1 --> N6
    N7 --> N8
    N7 --> N9
    N0 --> N9
    N7 --> N10
    N5 --> N10
    N10 --> N11
    N2 --> N11
    N10 --> N12
    N4 --> N12
    N8 --> N13
    N11 --> N13
    N12 --> N13
    N3 --> N13
    N9 --> N14
    N12 --> N14
    N13 --> N14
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
| AC-PROD-CONFORMANCE | component_accepted | AC-P0-REUSE | complete remaining slice & main merge gates |
| AC-P0-REUSE | ready |  | ready to dispatch |
| AC-P0-REVIEW-INTAKE | pending | AC-P0-REUSE | await upstream dependencies |
| AC-ONB-INSPECT | component_accepted | AC-P0-REUSE | complete remaining slice & main merge gates |
| AC-PROD-RECORD | component_accepted | AC-P0-REUSE | complete remaining slice & main merge gates |
| AC-PROD-RESUME | component_accepted | AC-PROD-RECORD | complete remaining slice & main merge gates |
| AC-PROD-MONITOR | component_accepted | AC-PROD-RECORD | complete remaining slice & main merge gates |
| AC-PROD-PIPELINE | component_accepted | AC-P0-REVIEW-INTAKE, AC-PROD-RESUME, AC-PROD-MONITOR | complete remaining slice & main merge gates |
| AC-PROD-MULTIPOOL-DAG | pending | AC-ONB-INSPECT, AC-PROD-MONITOR, AC-PROD-PIPELINE | await upstream dependencies |

## 当前待决阻断与退出条件

| 阻断 | 负责人 | 退出条件 |
| --- | --- | --- |
| LEGACY-RUNTIME-STACK-DEFERRED-3FILES-01 | root-integrator & assigned-implementer | Decompose the 23 >500-line legacy .runtime modules below hard source_limits, then integrate store_begin.py, dispatch_block.py, and test_stage_semantics_unification.py |
