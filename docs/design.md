---
status: active
owner: agent-coop-maintainers
created_at: 2026-10-10
updated_at: 2026-12-10
implementation_status: core_6layer_components_see_roadmap
---

# Agent Coop 产品与协作设计

## 1. 决策摘要

建设面向实际项目的轻量多 Agent 协作工具 `agent-coop`：小型协调内核负责执行身份、按池并发与门禁、跨协调者围栏及崩溃恢复，统一 CLI/MCP 提供标准操作面，宿主插件提供薄入口。角色、运行时、模型来源、源池启停门禁（`pool_gates` / `enforce_pool_gates`）、源池使用频度权重（`pool_usage_weights`）与项目工作流分别声明：Layer 1 客观能力探测（`discover`）只记录分层握手事实与结构化语义错误状态，绝不硬编码供应商/模型品牌或越权封禁自定义模型；Layer 2 用户策略与分配器（`pool-gate` / `allocate`）将源池停用门禁与一键开启恢复、频度权重配比及评审/监督席位最低能力档位（`tier_s1 > tier_s > tier_s2`）完整交由用户声明配置。OpenCode 及其他扩展 agent 均通过相同 RuntimeAdapter 合同接入，不进入内核固定枚举。

用户操作收敛为“选择项目模板、声明角色与源池策略绑定、启动团队”。模板承接依赖、交付物和完成判据；仅有角色 prompt 无法推导哪些任务可并行、谁能接收、何时结束。

产品核心由六部分协同组成：**角色与源池策略配置 + 工作流模板与波次并行 WAL-DAG + 项目适配器与无头防挂起看门狗 + 关键受治文档全生命周期管理 + Scheduler + 单源状态监控**。角色执行、确定性运行监控、跨家族旗舰内容评审与跨池独立语义监督分别承担互不重叠的职责。

核心之上增加横向的**知识积累与受控改进闭环**：记录使用问题、踩坑、人工纠偏及有效经验，按适用范围检索，再将优化建议作为普通 ChangeProposal 经评测和版本激活生效。首版不训练模型权重，也不承诺迭代必然提升；知识积累、经验验证和行为变更分别有状态与证据。

**工作流自身可由多角色协作推荐、设计、评审及发布**：集成者整理实际项目约束，设计者结合可复用模板、社区资料和适用经验提出候选，多个独立审核者通过后才具备激活资格。该过程也是使用同一 Scheduler 的普通模板；通用内核不写入任何具体业务项目的领域规则，具体见 §8.5。

各组成部分共用一个面向用户的**需求与配置入口**：从自然语言或结构化配置提交新需求，形成增量变更预览，再按既有权限加入当前调度。新增功能优先以任务、角色绑定、插件或 workflow 节点接入，不覆盖旧定义或重启全部工作流，具体见 §8.1。

**完整平台目标包含轻量 Web 控制台，作为普通用户的主要操作面。** 它把需求入口、实时流程、角色握手、状态监控及插件管理放在一起；CLI/MCP 面向 agent 和进阶用户，项目文件面向人工审阅与追溯。三个入口共享同一后端，不分别维护状态。

各角色的握手、交接、阻断及当前状态必须落在项目目录内，人工无需打开宿主会话或查询数据库即可审阅。项目内的协作目录是统一阅读入口，配置、协议事件和当前投影分别管理，具体见 §5.1 与 §7.7。

本文件是独立仓库 `agent-coop` 的产品与协作合同唯一权威入口。当前代码树涵盖六层 **218** 个 `agent_coop/*.py` 模块与 **18** 个统一 CLI 子命令（各切片准确候选/主线合入证据与完整未完成平台边界统一以 [实施路线](roadmap.md) 指向的唯一结果入口为准）。本文同时描述完整平台合同，长驻守护 Scheduler、完整通用插件适配器与交互式 Web 控制台等尚未落地接口仍须经多方评审后实施。

本仓自身的开发规则以 [AGENTS.md](../AGENTS.md) 为唯一维护入口，当前开发团队与多源协作约束以 [实施路线](roadmap.md) 为准。

配套图示见 [图表索引](diagrams/index.html)：总体架构、设计思想、需求流程、执行与握手、知识闭环、可配源池门禁与受治文档自举共六张，按 1→6 顺序阅读。**图是审阅辅助，不是规范正文**；图与文字冲突时以本文文字合同为准，图本身不作为实现依据。

## 2. 实践来源与可复用边界

设计调研归纳自多项目多 Agent 工程协作实践与公开社区机制。本文仅提炼通用可复用协作合同；任何外部业务仓库的领域规则、账户配置与工作机环境均不是本工具的安装或内核依赖。

### 2.1 可复用经验

| 实践 | 通用化方向 | 边界 |
|---|---|---|
| 统一项目入口、角色地图、原验证与交接证据 | ProjectAdapter 读取原项目规则并绑定证据 | 不复制业务任务/完成台账 |
| 已有多宿主 ACP 传输、权限响应与进程管理 | 核对后提取单一维护依赖，或采用经过验证的上游客户端 | 不复制到新仓双维护，不沿用固定角色枚举 |
| 唯一集成 owner、隔离工作树、共享写入串行 | 角色槽位与资源/接收合同 | 具体 owner 由各项目指定，不固定宿主品牌 |
| 派发、交付、消费者接收、合入分别举证 | 明确调度状态与业务完成状态 | PID、exit 0 或心跳均不足以证明交付 |
| 跨家族独立监督及只追加意见 | 事件触发、有作用范围的语义监督与复核 | 角色按策略与能力下限动态绑定，不固定单一厂商且不替代消费者评审 |
| 知识候选、证据来源、独立评测及发布/撤回 | 项目内经验与受控改进闭环 | 保留既有知识 owner，不引入业务数据库依赖 |

具体业务项目的实验、研发或运维工序职责属于各项目模板与适配器范畴，不应成为通用内核的固定角色枚举。外部项目既有规则与草案由 `ProjectAdapter` 区分映射，不能把设计草案当作运行事实；接入时须核对实际版本及原项目权威入口。

### 2.2 本机探针与缺口

前期基线调研表明，不同无头 CLI 与 ACP 运行时在协议参数（如 `--acp`、结构化流输出、模型选择、推理档位与会话恢复）上存在差异；帮助文档声明不能直接证明账户可用、源池已启用或任务质量达标，运行时能力核验合同见 §6。

需要补齐的是跨宿主统一占用、可恢复交接、触发去重与可观测调度。仅增加定时 prompt 无法解决接收责任、重复开工和失效验证。实践中已有的领域治理由原项目继续持有。

## 3. 社区实践与取舍

以下为上游文档及选定源码静态核对，未安装运行，也未采信自报基准分数。来源按项目区分，近似名称不是同一产品。

| 项目 | 本次确认的机制 | 取用建议与限制 |
|---|---|---|
| [first-fluke/oh-my-agent](https://github.com/first-fluke/oh-my-agent) | `.agents/` 配置、按角色选择模型、独立 judge、artifact gate、追加事件 | 优先比较直接扩展的成本；不把模型的自报完成作为验收 |
| [OMA scheduler](https://github.com/first-fluke/oh-my-agent/tree/main/cli/commands/schedule) | 调度 manifest、运行记录、认证失败显式报错；有 Windows schtasks、systemd、launchd、crontab 适配 | 调度包装已存在，避免重造安装器；不由此推断它已实现外部项目接收合同或跨角色互斥 |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md) | Cordis 服务/提供者/消费者、插件卸载时释放 effects；模型、工具、session、loop 均可替换 | 借鉴接口与生命周期；现处 developer preview，需版本固定及适配测试 |
| [DSH subagents](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/subagent/README.md) | 进程内与跨进程委派、可继续子会话、消息与中断；文档列 ACP/Codex/Claude 等后端 | 可作为第二条宿主接入路径；不要求用户先迁移全部现有会话 |
| [Oh My OpenAgent 当前 dev 分支](https://github.com/code-yeongyu/oh-my-openagent/blob/dev/README.md) | 当前 README 已描述基于 senpi 的 OmO 5、类别路由和 agent graph | 不能继续按旧 OpenCode 插件教程评估当前分支；本轮只借鉴路由，不复制代码 |
| [Symphony SPEC](https://github.com/openai/symphony/blob/main/SPEC.md) | 仓库工作流、隔离执行目录、有界并发、派发前 reconciliation、退避和单一调度权威 | 最贴近本需求的控制循环；其规范的重启恢复不等于持久恢复所有活跃会话 |
| [ACP session config](https://agentclientprotocol.com/protocol/session-config-options) | 会话配置选项协商 | 各运行时的模型选项从实际会话或宿主目录发现并验证，不维护硬编码型号表 |
| [Reflexion](https://github.com/noahshinn/reflexion) | 将反馈与语言反思用于后续尝试的研究实践 | 借鉴经验反馈；反思内容仍是待证假设，不自动变为规则 |
| [DSPy GEPA](https://dspy.ai/api/optimizers/GEPA/) | 利用评测反馈探索程序提示配置的优化接口 | 借鉴固定评测集、反馈与候选选择；不是首版运行依赖，也不照搬其效果到本工具 |

证据定位：OMA 读取 `cli/commands/schedule/runner.ts`、`cli/io/schedule/adapters/schtasks.ts`、`cli/constants/vendors.ts`；上游固定 `vendors` 枚举无法直接覆盖用户自定义或新增 CLI 运行时，印证运行时接入须采用声明式 `RuntimeAdapter` 插件而非内核品牌枚举。

源码快照：OMA `main@268bb4a4738ef57467e78b8a5f59ddf2d4104832`；DSH `master@d743267388641bc76f17c45ce8b4c231aed1d32c`；OmO `dev@762839e5551317d04086bb7b4e49b25ad175bd92`。以上为调研期间 GitHub API 观测的分支 tip；页面读取并未全部锁定该 commit，实施选型须按选定 commit 重核。

### 三种路线

| 路线 | 优点 | 主要代价 | 裁定建议 |
|---|---|---|---|
| 直接扩展 OMA | 已有角色、调度、跨宿主入口和检查 | 需适配多源 CLI/ACP 运行时、外部项目原任务队列及接收权威，并证明其调度与本地单写约束吻合 | P0 做静态接口与小样本验证，满足条件优先复用 |
| 小内核加薄插件 | 沿用现有 CLI 与账号，项目状态留原仓库；容易做 Windows 有界运行 | 自己承担 claim、恢复、取消与适配测试 | 推荐产品边界；仅实现上游和本仓确实缺失的部分 |
| 以 DSH 为统一宿主 | 插件生命周期和 agent/session 能力完备 | 用户工作流迁移、preview 版本变化、现有 Desktop 会话接入仍需桥接 | 后续适配；不作为首版前置 |

推荐的是“小内核加薄插件”的产品边界，不预先决定所有代码自研。P0 若证明 OMA 能通过适配承载同一合同，则以 OMA 为运行底座；不能满足时才落独立 coordinator。两者不得同时持有同一项目派发权。

## 4. 用户操作与核心模型

用户先绑定一个项目模板，例如 `repo-delivery` 或 `research-pipeline`，再配置角色及候选执行配置。模板负责依赖、输出、评审和接收规则；agent 负责计划与实现，确定性内核只决定当前动作是否合法、是否具备资源与证据。

| 对象 | 唯一职责 |
|---|---|
| Role | 职责、能力要求、读写范围、交付物、评审独立性 |
| RuntimeProfile | 宿主/协议、模型选择、配置引用、账号组和能力声明 |
| WorkRef | 指向原仓库任务、范围、基线和验收合同；不复制领域状态 |
| Attempt | 一次固定输入与执行配置的执行身份，可失败、重试或交接 |
| Claim | 对工作项、会话、工作树、设备或发布面的有期占用与 fencing epoch |
| Handshake | 角色间一次具名请求与响应，绑定交付 revision、接收者和完成条件 |
| Receipt | 实际提交、验证、review 和接收原件的引用与摘要；不是自填 PASS |

能力分两类：协议能力（流输出、恢复、中断、权限回调、usage）由探针确认；任务能力（设计、实现、复核）由用户指定及实际任务评测建立，不能从厂商/模型名称推断质量。

角色与实例分离。同一个 `RuntimeProfile` 可被多个角色引用，但每次派发创建独立 `attempt/session`；同一账号组或后端源池（`account_group` / `backend_pool`）的并发与配额共享。相同模型的两个会话只有上下文隔离，不自动证明方法独立或消除共同盲点。

### 4.1 角色完全可配置

角色 ID 是用户定义的稳定名称，不是内核枚举。`integrator / implementer / verifier / supervisor` 只是本文示例；用户可定义研究员、架构师、测试员、文档维护者、发布协调者等任意角色。增加角色通过配置完成，不修改调度器代码，不扩展现有 `core_modules.acp_agents.roles.ROLES` 来承载通用团队。

一份角色定义至少包含稳定 ID、职责/指令引用、RuntimeProfile 绑定、能力要求、项目资源与操作权限、输入与交付合同、触发策略、并发/预算以及独立性约束。可从内置模板派生，但最终解析结果和摘要必须可查看，不能靠多层隐式覆盖猜测实际权限。

工作流使用职责槽位，例如 `produce / review / supervise / accept`，再把槽位绑定到角色 ID；这些是某个模板的槽位，不是全部工作流必须拥有的固定阶段。用户也可自定义新的工作流阶段、DAG 依赖、失败出口和终止判据。角色名不授予权限，角色 prompt 不负责决定任务是否已验收。

单角色可服务多个工作流，一个职责槽位也可有显式候选角色。选择只在能力、权限、独立性和账号预算全部满足后发生，记录实际绑定；不以“最强模型”等主观标签作自动放行依据。首版不允许执行中的 agent 自行扩大角色权限、添加定时任务或更换审批身份。

角色配置的新增、编辑、启停、归档经校验后对未来 attempt 生效；停用角色停止新派发，在途 attempt 按显式 drain 或 cancel 处置。角色被其他模板或活动任务引用时不可直接删除，历史回执保留原配置身份。改模型/profile 是后继绑定，不能静默改写旧 attempt。

允许自定义角色不代表项目约束可任意覆盖：若目标项目声明了受保护的集成接收槽位，仍须绑定具授权的集成 owner；关键独立监督与内容核验不能由本包实现者或同家族会话兼任。多个角色若最终绑定同一会话/实际作者，独立性检查仍须拒绝自签。

跨用户运行时发现与模型参数编译保持通用与失败关闭：可执行解析兼容桌面/GUI 宿主裁剪 `PATH` 与显式额外 shim 目录，按 `account_group_id` / `backend_pool_id` 经有界探针分层记录 `declared`、`observed_catalog`、`verified_readonly_invocation` 与 `verified_isolated_write`；异常、未认证或超时探针进入 `quarantined_profiles` 诊断隔离而不阻塞其余池发现。模型推理档位（如 `reasoning_effort`: `low` / `medium` / `high` / `xhigh`）仅对显式声明支持该档位的 profile 编译注入，未声明或不支持时显式拒绝，禁止静默吞参数或退回默认档位。

### 4.2 阶段职责模板（可选，借鉴 gstack）

借鉴 gstack 的阶段职责拆分（来源见 [research](../coordination/requests/role-experience-review-20261010/research.md) 固定 commit `20eb6202fa8ea83a882e7c0463b722cd8a31af1e`，仅借鉴概念、不复制 skill）。它们作为现有 Role/workflow 的可选模板，按任务激活，不是内核固定角色枚举，也不为每阶段常驻进程。同一人可承担多个互不冲突的阶段职责，但作者不得审核自己的产物，同 session 换角色/模型不能计为独立评审票。

| 阶段职责 | 触发 | 输入 / 输出 | 边界 |
|---|---|---|---|
| 产品/范围 | 需求或范围提案产生 | 输入：需求原文与项目约束；输出：范围、优先级、接受/限制/暂缓决策 | 不授予扩范围或发布权限 |
| 工程 | 范围确定后拟方案 | 输入：范围、现有边界与模板；输出：架构/数据流、异常路径、取舍、可由 QA 消费的验证计划 | SOLID/SSOT/内聚性沿 AGENTS；方案修订与最终独立审批分开，作者不自签 |
| 体验 / 开发者体验 | 用户可感知改动或接入流程调整 | 输入：用户任务与交互；输出：加载/空态/错误/暂停/续作场景和可核验体验条件 | 按影响纳入 ReviewPolicy 的必需覆盖；非 UI 工作可有理由地不适用，不降低两独立审核者门槛 |
| 实现 | 受派工作与固定输入 | 输入：已批准范围与版本；输出：固定 revision 的交付与证据 | 只实现受派范围，不自行扩大权限 |
| 代码审查 | 交付 revision 提交 | 输入：不可变交付提交；输出：差异审查意见 | 作者不得审查自己；只读评审不与在途实现混入 |
| QA | 交付或修复后 | 输入：工程验证计划、固定输入与行为判据；输出：实际运行回执、复现步骤、失败/未测范围；浏览器场景附必要截图 | 可复用有效共享证据，但独立形成判断；修复者不得自签新候选，QA/审查修复使旧票失效 |
| 发布/文档 | 文档在交付前检查，发布在接收条件满足后 | 输入：差异、有效回执及原文档 owner；输出：文档变更、发布/恢复清单、已授权动作的真实回执 | 不复制文档权威；只输出清单或沿既有授权；不从上游 ship skill 获得 push/merge/deploy 权限 |
| 复盘 | 运行终态、纠偏、新错误指纹或监督 blocking | 输入：运行观察与证据；输出：复盘候选进入 §9.1 | 复盘是候选，不自动变规则 |

调试、安全、性能等专项检查按风险加入既有覆盖矩阵：调试交付根因证据与反例，安全交付威胁/权限边界与发现，性能交付同输入基线及复测；不默认新增常驻席位。流程按依赖推进：范围/工程/体验形成候选 → 固定最终 revision 的独立评审 → 实现 → QA/差异评审 → 接收/发布。相关阶段发生修订后，不能把前一阶段或旧 revision 的通过票移到新候选；审批关系与具体前置仍由 workflow/ReviewPolicy 声明，沿 §8.5。

gstack 上游文档的 readiness 示例只要求 Eng Review，并允许配置跳过，CEO/design 默认信息性；这些门槛不导入本仓。保留「至少两个独立审核者」和独立监督合同；上游角色 prompt、自动修复、宿主调用、私有状态位置及发布步骤均不自动启用。当前团队绑定见 [实施路线](roadmap.md)，本节不维护团队状态。

## 5. 架构与唯一写入者

```text
Web 控制台 / 桌面与宿主薄插件 / 人工 CLI 与 MCP
                     │ 统一 CLI 或 MCP intent
                     ▼
          coordinator 本机进程
       ┌─────────────────────────────┐
       │ Scheduler：就绪、派发、恢复  │
       │ Monitor：观测、对账、告警    │
       │ Store：attempt/claim/events  │
       └─────────────────────────────┘
          │                │                │
    RuntimeAdapter    ProjectAdapter    GateAdapter
    多源 CLI / ACP    原任务、基线、      原验证入口、
    无头运行时池      工作树、接收       review 与证据
          │                │                │
          └──── 执行 attempt → 交付 → 评审 → 接收 ────┘
```

上图是规范性文字示意，便于逐行 diff 与 grep。对应的可视化版本（含入口层、coordinator 三模块、三类适配器、项目内证据栏与派生投影约束）见 [图 1 · 总体架构](diagrams/01-architecture-overview.svg)；架构取舍所依据的不变量见 [图 2 · 设计思想](diagrams/02-design-principles.svg)。

建议首版使用 Python、SQLite 和一个 coordinator 进程；原因是本机运行环境及现有 ACP 模块均为 Python。Scheduler 与 Monitor 是该进程内两个职责明确的模块，无需拆成两个服务。插件使用宿主要求的 manifest/MCP 包装，内核不依赖桌面 UI。若 P0 选择 OMA 承载，保留这些逻辑接口而不再并建 Python scheduler。

SQLite 只保存调度运行事实：triggers、attempts、claims、handshakes、events 及 evidence refs。事务内更新状态和追加发布 outbox；项目内可读协议记录与当前状态由该事务事件发布，不允许 agent 同时改数据库和状态文件。仓库任务是否完成继续以 ProjectAdapter 读取的原任务与原证据为准。运行库与可读状态均放在项目协作目录；用户工具目录只持安装、凭证引用和跨项目账号容量协调等机器级内容，不持有另一份项目进度。

外部业务项目的领域状态仍由原项目权威入口维护，协调运行库绝不复制第二份领域完成台账或越权改写原项目队列。对已有治理规范的外部仓库，首版默认以只读观察（`observe`）模式接入，仅在项目 owner 显式授权接入合同后才派发有界工作树写入任务；本工具不导入任何具体业务服务框架，也不依赖外部业务数据库或线上服务作为启动条件。

### 5.1 项目内的协作文件

默认使用可直接浏览的 `coordination/` 目录，项目可显式重定位。下面是一般项目的目标布局；当前可在 `requests/` 下保存人工引导证据，不代表协议状态机或自动发布已实现；已有独立任务与证据载体的外部项目通过 `ProjectAdapter` 映射引用，不强制复制同一份状态。

```text
<project>/coordination/
  README.md                         # 人工入口、文件权威、操作说明
  team.yaml                         # 角色/profile/模板绑定及调度配置
  workflows/<name>.yaml             # 本项目自定义模板（需要时才创建）
  requests/<id>/                    # 原始需求、增量提案、校验与应用结果
  knowledge/
    INDEX.md                       # 可重建的经验索引与适用范围
    entries/<id>/<revision>.md      # 带元数据的不可变经验正文
    evaluations/<id>.json           # 评测输入、基线、指标与结果引用
  STATUS.md                         # 当前团队、任务、握手、阻断和下一动作
  state/current.json                # 与 STATUS 同 revision 的机器投影
  handshakes/<id>/
    000001-offered.json              # 不可覆盖的协议事件
    000002-acknowledged.json
    000003-accepted.json             # 或 changes_requested/rejected 等响应
  decisions/<id>.yaml               # 人工拟定的决定，导入后才生效
  .runtime/                         # Git 忽略；仍位于项目下
    state.sqlite                    # 本项目调度事务及发布 outbox
    logs/                           # 脱敏运行日志
```

`team.yaml` 是角色配置的唯一来源；需要复用外部角色文件时由它显式引用，禁止同一角色同时有互相覆盖的内联/外部定义。`STATUS.md` 只从同一 revision 的状态生成，至少呈现“任务、当前角色/模型、握手对象和状态、基线/交付 HEAD、阻断及责任人、最后实质进展、下一动作与时间、证据链接”。JSON 投影保留机器字段，人工通常只需读 Markdown 并沿链接查看交接事件。

三类权威分开：项目原任务/证据决定领域结论；SQLite 事务决定工具调度和握手状态；公开 JSON 事件与 Markdown 是可审阅记录/投影。原任务、监督意见已有正式文件时只链接其原件，不把它们复制到 `coordination/` 再维护。SQLite 不能被唯一当成“证据已公开”的证明。

发布采用单写入者及事务 outbox：先提交协议事件及待发布项，再按稳定事件 ID 写同目录临时文件、原子发布不可变事件文件，最后发布携带 revision 的 current/STATUS 投影。重复发布只接受同 ID 同摘要；不同摘要拒绝并报警。current 与 STATUS 不能跨文件原子替换，因此消费者必须比对 revision，不一致显示 `publication_pending`，不能拼成一个已闭合状态。关键握手只有在原件和匹配投影已发布后才允许解锁下游；中断由 outbox 重放恢复，发布失败不重新执行 agent。

协议事件包含 `schema_version / event_id / project_id / work_ref / handshake_id / attempt_id / revision / actor / timestamp / payload_digest`，业务字段见 §7.7。状态视图带 `state_revision / published_revision / observed_at / pending_publications`；离线/过期清晰标注，不让旧文件看起来仍在实时更新。未发布的内部变化不授予下游执行资格。

只有 coordinator 可发布工具状态。agent 通过 CLI/MCP 提交具名意图，人工可直接阅读全部文件，修改配置或编写 `decisions/<id>.yaml` 后显式导入。decision 导入校验操作者、目标 revision、输入摘要和授权，成功产生正式事件并关联原文件摘要；保存 YAML 不代表已批准。手改 STATUS/current/已发布事件被检测为漂移并停止受影响派发，不静默覆盖，也不把手写 accepted 当作握手成功。

Git 策略：配置、模板、README 跟踪；高频 STATUS/current、运行库、日志默认忽略；握手与决定按项目证据策略在里程碑显式纳入 Git，不能每次心跳自动提交。运行期间所有记录仍在项目内可见。若目标项目的受跟踪文件参与确定性构建或校验摘要，不得自动把高频协作运行文件混入受跟踪输入；交付快照的提交由集成 owner 在验证冻结窗口外安排。忽略记录不等于删除历史；清理仅在相关工作终结、有效保留策略满足且证据已归档后执行。

多 worktree 共用一个显式 `coordination_root`，默认是注册的项目主目录下 `coordination/`；业务树记录/展示指向该根的引用，不启动独立副本。coordinator 的授权写根仅增加该协作目录，不因此允许业务 agent 写主树源码。启动前核对 project_id、仓库身份、owner 与占用；Git 克隆或复制旧状态不能继承旧主机的 lease。首版限单主机本地文件系统，不把 SQLite/锁放在网络共享上。

工作包目录同样从这个已注册根派生，默认使用`<coordination_root>/.runtime/workspaces/<package-key>/`，隔离Git工作树为其`workspace/`；调用证据与准备材料分别归该协作根的`.runtime/evidence/`及受管调用根的`evidence/`。状态仍唯一位于本节state.sqlite及其投影，不为每个包建立第二状态库。包目录可以含受管runtime日志，不代表拥有独立Scheduler。目录键由注册工作身份生成并拒绝越界，不能直接把任意模型文本当路径。

`coordination_root`由项目配置指定，未指定时按注册项目主目录解析，不能依据当前worktree的cwd漂移。不另加含义相同的workspace_root配置；外部位置只能来自明确项目配置和权限，不能由临时发包脚本自动选盘符根、系统临时目录或junction短路径。自定义位置须核真实路径、项目归属、权限和有效Git忽略策略；长路径应由既有参数/材料预检报错，不能静默搬到其他盘根规避。

迁移前核旧writer、Git/WIP及被忽略原件、目标冲突与占用；Git工作树通过Git原生命令迁移，迁移后核HEAD、状态与注册。原评审中的路径、输入摘要及批准原件不改写；新调用按新cwd、权限、read-plan和完整argv重新绑定。历史证据归集采用逐文件校验及来源映射，旧副本在引用和保留条件核实前不删除。此为默认路径合同；当前bootstrap目录的人工迁移不等于R1/D已自动强制执行。

### 5.2 交流与归档合同

通用产品的交流、问题链与归档/清理合同。复用 §5.1 的事务发布与投影、§7.5 监督意见、§7.7 握手、§9.1 经验闭环，不另建聊天总线、issues 状态库或归档服务；本节是合同，尚无自动采集/备份/清理实现。社区来源和本地取舍见 [研究记录](../coordination/requests/communication-archive-20261010/research.md)。

#### 5.2.1 关键交流留存

必须留存的关键交流包括：范围/权限/判据变更、澄清、异议、失败修复、替换/暂停/续作、接受/拒绝理由。依赖该交流的后续动作（派发、评审、接收、合并、清理）前，须将其写回对应请求记录并生成协议事件；临时通知（会话片段、截图、消息链接）只作引用，不以临时目录为唯一副本。

每条关键交流复用 event_id、request/WorkRef、attempt_id、handshake_id（不适用可空）、actor/profile、subject_revision 及 evidence_refs；保留来源渠道/原件定位、发生时间与 observed_at（UTC）、精确输入摘要及适用范围。来源没有发生时间/模型等字段时标 unknown，采集时间不能冒充发生时间。只采集明确授权可见内容，不抓取宿主私有历史。摘要标明摘要作者与原作者、删节范围及原件引用，不冒充原话或授权；缺必需原件或无法核验身份/输入时保持 unknown，阻断依赖该事实的动作并给出补证 owner。摘要不能代替权限变更、批准和独立关闭的具名原件，「无回复」不等于同意。

#### 5.2.2 问题链 finding_id

稳定 `finding_id` 在请求内唯一，跨请求引用带 request_id，不复用已撤回 ID。原件保留意见种类、来源审核 actor、候选 revision、受影响范围和验证期望；回复/修复/复核事件引用同一 ID 和各自证据，不新建 issues 状态库。当前结果仅投影这条链：

```text
提出 → 回复 → 修复提交 → 验证 → 原审阅者/独立替补复核 → 关闭 / 撤回 / 承接
```

原审阅者可以复核自己提出的问题，但不得参与对应修复；若参与修复或不可用，由具名、未参与修复且具有同等权限的独立替补复核。修复者/集成者不能代签关闭，修复自报、resolved 按钮、退出码均不是独立关闭；监督意见闭合沿 §7.5，争议回原语义 owner。撤回保留原文、具名理由与反证，不能变相免除必需审核。输入变更后旧票退出计票，未决义务仍保留；承接必须写明后继请求、范围、接收 owner 与未决引用，后继承接经确认前旧项仍在待办。任何复核不能套到不同候选。

#### 5.2.3 证据分层与归档

| 类别 | 保存与权限边界 |
|---|---|
| 正式原件、关键交流摘要与里程碑证据 | 沿 requests/handshakes/原项目证据入口保存，冻结 revision；可公开部分经检查后显式入 Git，受限原件仅留授权存储引用 |
| 脱敏诊断日志 | 既有 `.runtime/logs/` 或项目显式批准的存储，Git 忽略；诊断用途不能授予批准权 |
| 可重建投影/缓存 | STATUS/current、索引等，沿 §5.1 重建；不得将 SQLite、outbox、握手原件认作可删缓存 |
| 私有原始流 | 默认不作为产品常规采集内容；显式允许诊断采集时绑定受限位置、可见角色与最短必要期限，禁止直接提交 Git |

正式依据不得只存在于临时目录。运行时会话关联标识与认证 cookie/token 分开，后者不入公开证据。原件若含敏感信息，公开件必须标为脱敏派生件，记录源定位/受限摘要引用、脱敏方式及删节说明；不得称其为完整未改写原文，评审读不到必要原件时不能推测通过。读取授权不等于向其他 provider/远端存储发送的授权。

归档结果沿请求结果/归档回执事件保存，至少含 `archive_id`、精确工件清单及每件 revision/类型/字节数/摘要算法与值（默认 SHA-256）、来源身份、源/目标定位、权限等级、policy id/revision/digest、验证者与核验时间、未决承接引用、备份状态/位置/读回结果。清单只绑定已冻结工件，不把可变结果入口或归档回执自身纳入自引用摘要。应从目标位置重新读取或在隔离位置恢复必需工件，核对摘要、可解析性及关联链；仅复制成功/源文件仍在不算归档验证。

Git 本地提交可以证明本地版本留存，不能证明异机备份；备份尚无证据时记录 `local_only`/unknown 及责任人。按策略分别判断“本地归档已验证”和“备份要求已满足”；策略要求额外副本却缺失时，阻断依赖该归档保证的接收与源件清理，不影响有独立充分证据的无关工作。归档/备份失败可沿已有事件幂等重试，不得重跑原模型任务；恢复失败或摘要冲突保留原件与 publication_pending/unknown，不能发布完整归档成功。

#### 5.2.4 保留策略

策略由项目现有版本化配置入口（§5.1 team.yaml 的显式策略引用）承载，schema 在 P0 后确定；不在 roadmap/结果入口再存可编辑副本。须声明类别、起算事件、期限/最大保留边界、访问角色、归档位置、备份要求（含明确的 local_only 例外及理由）、容量上限/满额动作、hold/释放权限及复核周期。每 attempt 固定 policy id/revision/digest；变更生成新版本，在途记录不读 latest，涉及既有记录的迁移须另有具名授权、差异与回执，不能静默缩短期限或扩大访问。

- 正式证据至少保留到仓库支持期结束且所有有效消费者释放引用，之后由 owner 复核保留/受控退役；策略必须给出复核日期，不默认删除 Git 历史，也不把“永久保留全部日志”作为归档策略。
- 脱敏诊断基线：从所属 attempt 的有效终态 UTC 时间起 30 天进入到期评估（本地设计选择，非社区强制）；无可信终态时间则待对账，不能按文件 mtime 猜。到期只是评估触发，不是删除许可。
- 私有原始流默认关闭常规采集；显式开启前需写明目的/最短必要 TTL/起算点/限额/权限与退出条件，缺项则不启用采集。已存在的临时流不追认成完整归档；人工补齐策略或标缺证据，由具名 owner 处理。
- 调查、复核、争议、恢复依赖可设 hold，记录范围/理由/owner/复核日期/期满处理；期满由受权 owner 复核释放或具名延期，未复核继续阻断清理并升级提醒，不自动解除；review blocking 的关闭权限不被 hold owner 覆盖。
- 未配置保留/访问/归档/备份条件时禁止自动清理并显示缺项、owner、下一复核点；日志预算满时停止可选采集、告警并阻断无法形成必要证据的新任务，不能以无限堆积或删除未归档证据应对空间压力。

#### 5.2.5 归档与删除分离

清理仅针对策略指定的日志/缓存对象：有效终态、无活跃 writer/读取租约/有效消费者引用、无关联未闭合事项/hold、到期条件满足、必要归档读回验证与备份要求满足、授权明确。归档可以在仍有未决问题时做快照，但不能据此终结义务或删除来源。SQLite/outbox/正式 Git 历史不走日志清理，另按恢复与受控退役合同处理。

先 dry-run 具名清单（对象身份、绝对解析路径、版本/摘要、策略与归档回执），再沿已有授权由 Scheduler 校验并在同一 claim/fencing 与资源互斥范围有界执行；模型只提案。实际执行前重查引用、hold 与路径归属，禁止越过授权根、跟随链接/junction 删除其他树，任何并发变化停止相关对象重新评估。已批准 dry-run 不是永久删除通行证。副本、备份、临时抽取同样登记在策略范围，不能遗漏或擅自扩大清理范围。

删除前先持久化清理意图与固定清单，再逐对象记录成功/失败/跳过、原因及完成时间；崩溃/部分成功不能被汇总成全成功。同一清理 ID 幂等恢复，已不存在的对象只有可对账的删除回执才可视为已执行，否则标缺失并调查，不删除替换到同路径的新文件。必要清理回执自身是正式证据，不能被本批清理吞掉。

敏感内容误入不可变证据时：先限制访问并通知 owner，在不暴露敏感值的更正记录中标明受影响引用与待处置状态，发布可公开的脱敏后继件；原件受限隔离且受专门保留/处置策略约束，不因“不可变”永久暴露。撤除公开内容、凭据轮换或 Git 历史改写由受权 owner 按明确授权执行并留处置链，不擅自扩大原读取/共享权限。

#### 5.2.6 人工自举现状

当前人工协作操作以 AGENTS「交流与归档」为准；完整采集/归档恢复/保留清理合同未因固定样例局部实现而整体交付，准确实现范围见当前切片。既有历史不伪造缺失交流，宿主临时流不保证长期保留；缺件影响的接收需补证或保持阻断。本节被接收不授权本轮实际删除日志、上传远端或启用定时任务。

### 5.3 内核架构六层模块边界

为防止模块扩充后出现架构图、设计合同与真实源码树脱钩，所有 `agent_coop/*.py` 模块由 `arch_layer_catalog` 显式映射至六个单向职责层，并由 `python -m agent_coop docs audit` 与 `python -m agent_coop verify` 执行 AST 静态对账：

| 层级 | 架构职责域 | 代表子系统 | 机械不变量 |
|---|---|---|---|
| 1 | RuntimeAdapter & Cross-User Capability Discovery | `runtime_environment_discovery`、`live_capability_scanner`、`preflight_probe_builder`、`profile_launch*`、`adapters*`、`terminal_provenance*` | **客观探测事实与按池并发/管理性启停**：当传入源池门禁策略且启用门禁时前置跳过已停用池探针（`disabled_by_pool_gate`），传入 `--no-enforce-pool-gates` 或开启该池即恢复探测；拦截 `rc=0` 但结构化 `is_error=true` 假阳性（`semantic_probe_error`），中立保留 `model_source`（`official` / `custom`）；`AdaptivePoolConcurrencyTracker` 区分速率冷却暂停与管理性启停（`set_pool_enabled`） |
| 2 | Scheduler & Multi-Source Quorum Routing | `layered_config_manager`、`pool_gate_policy`、`user_selection_policy`、`capability_discovery_allocator`、`family_quorum_policy`、`audit_quorum_replacer`、`global_config*`、`onboarding_*`、`goal_*`、`authority_guard` | **可配源池停用门禁与开启、源池频度权重及审监能力下限**：`pool_gate_policy` 统一维护单池 `enabled: true/false`、未列明池默认姿态 `default_pool_enabled`、门禁总开关 `enforce_pool_gates: true/false` 与动态覆盖（停用时不丢失 `pool_usage_weights` 权重配置，开启后立即按 `(prior_p + c_p) / w_p` 恢复均衡选路）；强制 `SUP*` / `REVIEW-*` 席位能力下限（`tier_s1 > tier_s > tier_s2`，双键取小核验 `min_audit_rank`） |
| 3 | Store, Epoch Fencing & NTFS WAL Recovery | `store*`、`disjoint_writeset_claims`、`shared_claim_scope`、`epoch_authority_registry`、`journal_fencing_primitives`、`fenced_*`、`recovery_*` | 单写入者事务、跨协调者 `epoch` 围栏与 Win32 NTFS WAL 原子恢复 |
| 4 | Pipeline & Wave-Parallel Business DAG | `business_dag_orchestrator`、`stage_*`、`runner*`、`work_dispatch*`、`work_fact*`、`reconciliation*`、`pipeline_*`、`project_*`、`review_*`、`verification_*` | 物理路径规范化不相交写集、子类多态与冷恢复单次调用校验复用 |
| 5 | Monitor & Headless Anti-Hang Watchdog | `headless_isolation_policy`、`headless_subprocess_watchdog`、`monitor`、`process_observation`、`resource_*`、`archive`、`cleanup` | 只产确定性观测与 `qualified_stop_proven` 进程树终止证据 |
| 6 | SSOT Doc Governance, Lifecycle & Interfaces | `arch_layer_catalog`、`collaboration_doc_governance`、`collaboration_status_projector`、`dashboard_snapshot_service`、`doc_truth_auditor`、`doc_hygiene_auditor`、`governed_doc_lifecycle`、`verification` 及外层入口（`cli`、`cli_commands`、`cli_docs_commands`、`cli_pool_gate_commands`、`cli_product_extensions`、`dashboard_server`、`dashboard_ui_assets`、`mcp_stdio_server`、`web`、`sample`） | 100% 模块归属零孤儿；第 1–5 层及非外层治理模块**禁止反向导入** `OUTER_INTERFACE_MODULES` |

## 6. 运行时接入

角色 → 执行 profile → `RuntimeAdapter` 的绑定完全独立于工作流拓扑。内核不预设任何默认厂商或推荐模型：用户通过声明式策略配置源池启停门禁（`pool_gates` / `enforce_pool_gates`）、源池使用频度权重（`pool_usage_weights`）、允许的模型来源（`allowed_model_sources`）及审监角色能力下限（`audit_role_min_tiers`），并可随时切换为 OpenCode 或任意通过能力核验的注册适配器，无需改动 Scheduler 或复制业务模板。模型、provider、账号组、凭证引用、权限和版本均归属 profile；配置未通过本机可用性核验或所属源池已停用时保持显式阻断，严禁静默切换模型。

宿主帮助或模型目录列出某模型 ID 仅代表静态宣告（`declared` / `observed_catalog`），不代表账号已登录、配额可用、无结构化语义报错（`is_error`）或满足任务质量。扩展契约、客观分层探测与策略选路细则见 [运行时接入约定](runtime-adapters.md)。配置建议基于宿主可选清单、角色要求与有出处的能力/评测证据；未知项明确展示，用户选择后形成新绑定，清单刷新不替换在途模型。

| 接入 | 首选执行面 | 首版约束 |
|---|---|---|
| Codex CLI（适配器示例） | `codex exec --json`，后续可升级 app-server | 受源池门禁控制启停；固定 cwd、模型、权限、session_id，解析结构化事件 |
| Claude Code CLI（适配器示例） | `claude -p` 的结构化流或既有 ACP 适配器，按版本验证后选其一 | 受源池门禁控制启停；恢复精确 session，交互权限需求转 blocked，不后台挂死 |
| CodeBuddy CLI（适配器示例） | 原生 `--acp` 或结构化 JSON 流，按安装版本探针协商模型目录 | 受源池门禁控制启停；多模型 profile 共计源池配额与频度权重，校验 `is_error` 语义状态 |
| Kimi Code CLI（适配器示例） | `kimi acp`，按既有协议声明核对配置协商 | 受源池门禁控制启停；启用时按所绑角色权限隔离会话，不使用历史 Python `kimi-cli` 参数假定 |
| OpenCode（扩展目标） | 官方 CLI/ACP 能力作为接入候选，版本探针后选定传输 | 用户按安装版本选择 provider/model；未实现、未运行验证，缺能力明确阻断 |
| 桌面 IDE 薄插件（如 Codex Desktop 等） | 插件调用同一 MCP/CLI，查看、认领、交接及人工接管 | 不假设独立后台服务能强控已打开的桌面交互任务 |

依据：[Codex 非交互模式](https://developers.openai.com/codex/noninteractive/)、[Codex app-server](https://developers.openai.com/codex/app-server/)、[Claude 程序化运行](https://code.claude.com/docs/en/headless)、[CodeBuddy CLI](https://www.codebuddy.ai/docs/cli/cli-reference)。本机帮助与网站可能不同，`doctor` 必须同时固定 executable version 与解析能力。

Desktop 作为协作者时，认领具体 WorkRef 并持有会话 claim。后台同一任务不得再派给 CLI。Desktop 原生自动化可在已支持且明确启用时仅调用 `tick`/领取队列；本工具不直接修改 Codex 私有数据库或 automation 文件。应用关闭时该入口可能不可用，coordinator 保持可运行；转交 CLI 必须显式释放/核验旧 claim 和工作树。

Codex/Claude/CodeBuddy/Kimi 都使用各自受支持登录方式；配置只保存 credential/profile 引用。进程环境白名单注入，既不复制整个配置目录，也不把 token 写入团队 YAML 或日志。[Kimi Code 当前仓库](https://github.com/MoonshotAI/kimi-code)确认 ACP stdio 入口；运行时不能因为命令同名就混用历史 kimi-cli 的协议假设。

### 既有 ACP 的复用策略

先复用 `core_modules.acp_agents` 的公共传输、身份和进程能力做本仓只读适配验证。需要独立分发时，把通用层提取成单一维护的依赖包并让原模块兼容导入，或采用经验证的上游 ACP 客户端；不复制一份 client/procs/policy 到新仓长期双维护。通用化迁移必须另有接口兼容测试，不能在首版调度工作中顺手改写研究业务。

## 7. 调度与恢复合同

### 7.1 一个项目一个触发权威

Windows Task Scheduler 只拉起/守护 coordinator；**工具自身有持久 Scheduler**，负责每条工作流及角色任务的排队、到期和派发，不能把 OS 计划任务当作全部调度实现。每个角色不是一个相互竞争的 OS 定时任务。实际工作优先由提交/交付/评审等事件触发，定时 tick 用作恢复与外部条件复查。默认示例为 60 秒确定性检查，未变化不调用模型、不发消息。

每个 tick 顺序为：核对存活与 claim → 验证配置 → 读取原任务及依赖 → 合并重复触发 → 资源准入 → 派发有限 attempt → 发布变化事件。配置失败停止新派发，但继续观察和取消已运行任务。

Scheduler 接收手动 run、固定 interval、带时区的 cron、上游交付事件、retry_due 与 unblock 六类触发；工作流模板可为角色声明触发策略。调度不让 LLM 自行决定抢锁或改写队列。就绪选择顺序为已满足前置的接收/复核、阻断解除的续作、常规实现；同等级按等待时间排序，配置老化提升防止持续新工作饿死旧任务。

每次未派发必须返回具名原因：`dependency_pending / opinion_blocking / account_busy / workspace_busy / awaiting_owner / budget_exhausted / capability_missing / project_paused`。外部阻断与资源排队分开；恢复条件由模板/ProjectAdapter 给出，不用定时“再问一遍”替代依赖变化。触发和 next_due_at 持久化，内部存 UTC，展示明确项目时区；重复/缺失的本地墙钟时窗按 coalesce 策略处理。

触发使用 `(project, work_ref, action, input_digest)` 作为语义去重键；cron 另记时窗。宕机错过多次定时只合并检查一次，不补发一串相同 prompt。显式重试引用原 attempt 并增加序号，不能靠改变去重键无限续命。

角色触发策略由原 workflow/template 维护，Scheduler 只消费已激活定义，不再另造调度系统。模板声明事件类型、到期条件、合并策略及并发、墙钟、退避、无进展预算，复用 §7.2/§7.3；`input_digest` 与 `next_due_at` 由 Scheduler 从固定输入及已批准策略计算、持久化，模型不能自行填值绕过去重。集成者按交付、评审、依赖变化与到期对账触发；监督者按关键批次、申请接收、故障恢复与到期阻断触发（§7.5）。到期的真实义务即使无内容变化也生成待处理事件，结合退避与预算决定派发，不每 tick 重开审查；模型判断不得吞掉必需事件。60 秒只是可配置确定性 tick 示例，不是模型调用周期。项目暂停仍采集/合并事件和确定性对账，保留到期义务，但停止新的模型任务派发；继续时依 §7.8 核验再释放。固定逻辑工作不等于永久上下文或无限会话，原生会话恢复以 adapter 实际能力为准。

### 7.2 进程、会话和证据分开

attempt 状态为 `queued / claimed / running / awaiting_review / awaiting_owner / delivered / failed / interrupted / cancelled`。调度状态不表达 `merged` 或领域 sign-off；那些由项目原证据投影。进程 exit 0 只证明正常退出；缺少要求的提交/产物/验证时，不能进入 delivered。

attempt 主链与旁路出口、握手状态机，以及 §5.1 的单写入与投影发布见 [图 4 · 执行与握手](diagrams/04-execution-and-handshake.svg)。

同一事务取得 claim 和启动意图后才起进程；启动前生成 attempt_id 并绑定进程运行标记。进程启动但句柄登记前崩溃时，恢复先按 attempt 标记、PID 创建时间、session 和 cwd 对账，禁止立即再派。无法确认时进入 interrupted 等待恢复，不因 lease 到期就认定旧进程已经停止。

claim 使用递增 epoch；过期 worker 的回执不能提交新状态。fencing 只能保护工具持有的状态写入，不能自动阻止任意 CLI 的 Git/文件副作用；所以每个 writer 仍需独立工作树，集成发布按唯一 owner 和入口串行。重启前后都不得出现两个存活 writer 共享同一树。

取消先停止本 attempt 的真实进程树并确认退出，再释放资源。未知状态保留占用/隔离树并报告，不自动 reset、clean、stash 或删除任务树。授权外的已有进程不接管、不终止。

无头 CLI 子进程防挂起看门狗作为通用运行保护层：启动前按大小写无关规则剔除宿主阻断型环境变量、注入非交互标志并支持独立临时目录（`scratch_cwd`）及 `protected_paths` SHA-256 / 软链篡改围栏；启动时强制闭合 `stdin` EOF（`DEVNULL` 或预写只读文件句柄），输出重定向至落盘文件并以 `os.fstat` 实时字节增长结合 `idle_timeout_sec` / `wall_timeout_sec` 双计时器判定活跃度（避免 OS 管道 64KB 缓冲死锁与交互等待挂起），超时或卡死后递归清理后代进程树并生成 `qualified_stop_proven` 停止证据（协同流转见 [图 6 · 多源编排与看门狗](diagrams/06-multi-agent-dag-and-watchdog.svg)）。

### 7.3 资源与预算

至少支持 `account:<group>`、`worktree:<path>`、`project:<id>:integration`、`device:<resource_id>` 四类容量声明。`scheduler.max_parallel` 默认 `4`，允许用户配置正整数；同一运行时或后端源池可启动多个独立工作树实例，不设固定 2 路瓶颈。源池启停与容量仍由用户策略配置，实际派发同时受总容量、源池 AIMD 配额、源池门禁与资源互斥约束；共享同一账号组或后端套餐池的执行与评审 profile 共同计入该池额度与频度权重，不因模型 ID 不同重复获得配额。该配置描述同时在途的调用数量，不是任务包数量、总调用次数或自动重试预算。

单 writer/树、单 integration writer；功能包按显式写集、接口、验收与依赖划分，独立包在各自工作树并行实现，真实依赖只阻塞相应派发或接收点，不把整个模块组串行化。同一会话不能同时续接。容量变更按版本与`expected_revision`生效；调低上限先停止补发，已有attempt保留绑定并自然排空，不为满足新数值强杀在途工作。所有容量与等待原因应在解析后的配置和状态中可见，不能静默降至2或超额启动。

预算硬执行已配置的单次墙钟、并发及用户明确设置的成本/调用限额；token/cost 若运行时能提供则记录 measured，否则为 unknown。要求硬 token/cost 上限而运行时不可计量时拒绝该任务，不将 unknown 当 0。账号额度耗尽转 `awaiting_owner` 或显式可恢复等待，不静默换账号/模型。调用/返工次数上限默认不设，配置中的null明确表示不以次数停止，不表示调用免费、用量为零或缺少权限；实际reserved/used仍逐次记账，已配置限额仍严格执行。

按用户2026-10-11的指示，审核与修复以目标达成和未决问题独立关闭为停止条件，不硬编码两轮评审、一次修复、三次attempt或等价总调用数。每次后继工作绑定前次未决finding、准确输入版本和预期新增证据，已有有效证据按合同复用；重复同一失败先诊断原因、调整材料/实现/执行条件并留下依据，不能仅换session原样盲重跑。等待外部条件、用户暂停、权限/能力缺失或无法解释的无进展时停止相关派发并显示恢复条件，不把暂停称为目标已完成。瞬时通信错误才可按配置退避重试；权限拒绝、架构裁定缺失、输入变更及测试断言失败不能当网络错误重复跑。

多后端套餐池（如共享同一套餐配额的多模型池与独立 CLI 池）按 `backend_pool_id` 独立维护自适应 AIMD 并发上限（`default_limit=4`，遇 429/限流乘性退避、连续成功加性恢复，不设单池硬编码并发=1 锁）。多角色拓扑分配联合约束作者席、三席内容评审与双席独立监督的 `origin_family` 两两互不相交及多池负载均衡；业务 DAG 按拓扑波次与物理路径规范化的不相交写集并行认领，配合跨协调者 `epoch/scope` 围栏与预写式事务日志（WAL）实现崩溃确定性恢复。

### 7.4 评审和接收

交接至少包含 WorkRef、base_commit、task_head、receiving_ref、观察到的接收提交、显式改动路径、合同/消费者、验证命令/退出码/输入摘要、未闭合项及恢复点。

独立 reviewer 使用新上下文并绑定同一 task_head；作者不能通过换 role 名自签。多模型只是评审策略的一部分，实际消费者仍需评审自身接口。接收前若 HEAD 或相关输入改变，旧评审不能直接放行。只重验受影响范围，复用 ProjectAdapter/GateAdapter 指向的项目原验证入口及其受支持增量选择能力；项目自定义增量测试选择器属于具体适配器实例，不能成为通用内核依赖。没有增量能力时如实申报，不虚构复用命中。

集成 owner 对最新接收基线做差异与依赖核对。无关前进可复用有效证据；真实重叠进入 intake；基线非祖先且无等价证明则停止自动接收。工具不把无回复判定为同意。

接收前执行增量对账：从当前原件、HEAD 与未闭合义务对账，项目原验证入口支持的增量范围复用于只重验受影响范围；一次共享证据供多个独立审核者分别检查，不复制多份状态。同一事实引用不算独立审核票，领域 owner 不因此移入内核。旧状态在同一检查点退出当前视图，但未闭合义务与承接引用不丢（§7.6）。

### 7.5 独立监督者

`supervisor` 是团队里的独立语义监督角色；后台进程在实现中命名为 `coordinator`，避免把进程守护与语义监督混为一谈。监督角色不绑定任何固定厂商或运行时，由用户策略与异族分配器从已启用资源池中按旗舰能力下限（`audit_role_min_tiers`）及与作者、评审席 `origin_family` 两两互不相交约束动态绑定。

监督者检查五件事：是否推进既定出口、是否越过唯一写入边界、是否漏验或重复计算、是否放宽正式范围/判据、通过与关闭是否有原件和独立资格。它面向执行者、评审者和集成者，不能只审实现代码。

触发点为切片选定、可审阅批次提交、申请接收、关键合同/判据/输入变更，以及提出全量验证/重采。运行故障恢复和到期未处理 blocking 也触发复查。内核合并相同输入事件；普通每次编辑不增加一次监督审批，定时无变化不调用监督模型。监督输入限明确交付的提交/差异、原活动项、已有回执及相关意见，不能假定可读取其他宿主的私有会话。

监督输出为 `SupervisionOpinion`：唯一 ID、作者及会话/profile、WorkRef、精确输入、违反合同、受影响消费者、证据引用、反例/未审范围、最小修正、恢复条件和意见种类。种类为 `advisory / blocking / escalation`，生命周期为 `open / resolved / retracted`；种类与生命周期分轴。正文按“范围与主张；直接定位及证据；反例核对与未审查项；结论与恢复条件”四段表达。

外部项目若已有正式监督意见文件，可通过 `ProjectAdapter` 映射原意见通道，不新建第二套监督台账。意见由实际审阅身份提交，只追加，不改写旧正文；追加入口须串行校验文件前置摘要和唯一 ID，不能借追加工具冒充其他作者。调度库只保留原意见引用和可重新生成的阻断投影。无法可靠解析原意见/处置关联时显示 unknown 并阻断相应接收，不能从一段摘要猜测已闭合。

监督会话对源码和业务状态的访问强制为只读；仅允许经限定意见入口追加内容，不授予通用 Edit/Shell 写权限。监督者不得修改阈值、源码、状态投影、操作专有硬件设备、合并分支或终止他人进程。其 blocking 经项目合同授权后阻止受影响的验收/接收，不能无依据冻结无关工作。监督本身的失败不作为领域失败。

修复者追加修复证据，原审阅者或具名、未参与修复的替补复核后追加闭合；实现者和集成者不能擅自把监督 blocking 改为 resolved。被反证推翻的意见保留原文并追加撤回/更正与受影响结论。正确性争议回原语义 owner/用户裁定，escalation 不等于放行。

已绑定监督 profile 不可用或所属源池被停用时，仅需要监督的关键前置/批次接收保持 `awaiting_review`，无依赖工作继续。具权限集成者可沿项目策略从其余已启用源池中安排满足异族独立性与能力下限的具名替补；不得自动把普通 reviewer 升为监督者或把缺席记为通过。衡量监督效果用证据可复核性、漏检反例闭合和错误结论纠正，不用心跳频率或意见数量。

### 7.6 状态监控

Monitor 是首版确定性模块，消费 runtime 流事件、进程句柄、原任务和证据引用；不以模型周期自报状态作为监控数据源。其观测至少拆成六个维度：

| 维度 | 数据依据 | 不可混淆的情形 |
|---|---|---|
| 主机与进程 | coordinator heartbeat、PID 与创建时间、退出码 | PID 存活不等于模型在推进 |
| 会话活动 | runtime session_id、最近结构化事件、权限等待 | 流输出活跃不等于产物完成 |
| 工作进展 | 原任务阶段、最新提交、有效 artifact/checkpoint | 重复输出和仅心跳不算新进展 |
| 证据当前性 | 输入摘要、review HEAD、receipt digest | 测试曾通过不等于对当前提交仍有效 |
| 依赖与阻断 | 原任务前置、监督意见、owner 与恢复条件 | 等待 owner 不算进程卡死 |
| 资源与预算 | claim、账号组并发、墙钟、usage 来源 | unknown 不能显示成零消耗或空闲 |

监控记录 `observed_at / last_runtime_event_at / last_progress_at / next_due_at`；没有观测时显示 unknown，数据过期显示 stale。活跃执行使用单调时钟计算 timeout，重启后结合持久 UTC 时间重新对账，不因系统时钟跳变直接判定租约安全过期。

Monitor 产生 `process_exited / runtime_stalled / progress_stalled / evidence_stale / blocked_overdue / auth_required / budget_reached` 等事件；**只有 Scheduler 修改调度状态和决定重试/取消**。独立监督者可以读取这些事件开展语义核验，不能凭自己的巡检文字更新 PID/usage 等机器观测。执行、监控、监督三类事件分开显示。

无流事件不立即等于 stalled：长工具运行、明确权限等待和外部阻断有独立状态与截止条件。超过配置阈值先触发对账；无法证明旧 writer 已停止时隔离并具名报告，不自动重启第二个 writer。

首版提供 Web 实时流程和 `status --watch`、MCP 状态查询；三个入口展示同一后端投影，至少包括角色/实际模型、任务/阶段、进程/会话健康、工作树与基线、等待原因/责任人、最近进展、下一调度、预算和证据链接。增加 `why <work-ref>` 解释不派发原因，`events <work-ref>` 查看有界时间线。已集成的命令行子集还通过统一入口 `python -m agent_coop` 暴露与核心组件共享同一后端的 `discover`、`allocate`、`project-status`、`watched-exec` 与 `docs`（`audit` / `propose` / `apply` / `sync-status`）子命令（准确覆盖范围与候选/合入状态以 [实施路线](roadmap.md) 指向的当前结果入口为准，不替代完整 Web/MCP 交付）。Web 的页面与交互边界见 §8.3。

#### 当前状态的维护与过期处置

集成者负责当前工作状态的准确性与可操作性：派发前核对现有任务、输入版本及未闭合意见；交付、评审、接收、合入、取消和用户变更后，在同一发布检查点更新有效任务、候选指针、责任人、阻断与下一动作。监督者独立核对这些状态是否有原件支撑，发现滞后、冲突、失效票据或已被替代的工作后提交具名意见，并按 §7.5 复核监督阻断的闭合。二者共同承担维护责任，但不成为两个状态写入者：集成者提交 typed intent，监督者提交限定意见，Scheduler 校验权限、expected_revision 与证据后按 §5.1 单写及发布投影。原业务状态仍由 ProjectAdapter 指向的 owner 维护，不能用本工具结论覆盖。

默认“当前工作”视图只保留有效活动项、未闭合阻断及需要用户处理的事项，按 WorkRef 与语义事件去重；已完成、取消、撤回、被替代或合并的项在状态发布后移入历史视图并保留终态依据、原意见与 `supersedes/superseded_by` 引用。替代任务必须明确承接范围和剩余义务，不能通过关旧开新丢失阻断。过期观测/评审标为 stale 或 unknown，退出有效通过票及可复用证据集合；如果影响当前工作，仍在待处理区显示原因、owner、复核条件与 next_due_at。过期不是已解决，隐藏历史不是删除原件。

当前投影及供 agent 交接的摘要由同一 revision 生成：包含有效任务和当前候选、最近实质进展、未闭合意见、下一步与责任人；历史只按需要通过引用展开。不把已完成任务、重复心跳、旧失败或旧建议反复注入后续 prompt。旧结论是否仍适用由输入/版本和未完成义务判断，不能单凭年龄截断上下文或删除有效约束；有依赖的旧证据仍保留引用。

处置由实际状态变化、输入失效、到期复核触发；相同输入合并，空闲时不循环召唤模型“维护状态”。矛盾尚未对账或文件发布未完成时显示 `reconciliation_required`/`publication_pending`，阻止依赖矛盾事实的派发与接收，继续无关工作。前端展示“最后核验时间、谁负责、下一动作”，允许查看历史但不将历史失败计入当前阻断数量；单条未闭合阻断即使久未处理也保留在当前待办。过期阈值与期限由项目/任务策略显式绑定，不暗设统一过期即关闭规则。

告警只针对状态变化、失败、超出约定时限、需要 owner 的决定及完成；相同告警按任务和原因合并。默认在本地状态面和已启用插件显示，不自动发送外部邮件/聊天消息。暂停项目后保持监控，停止新派发；Monitor 自身故障导致观测不可信时冻结新写任务。

受管规范与路线图演进遵守活跃 `FileRef` 锁（`active_pins`）门禁：当在途工作项锁定 `AGENTS.md`、`docs/design.md` 或 `docs/roadmap.md` 原字节时，门禁核验全量锁集合（含未列入 `doc_refs` 的锁定路径）并拒绝原地改写，转而生成绑定基线 SHA-256 与解锁条件的暂存后继提案（`governed-doc-successor-proposal/1`）及前缀兼容的路线图迁移校验；协作拓扑、架构分层、路线图切片与看门狗观测统一由单源投影器输出带 `projection_digest` 的 JSON 与 Markdown/Mermaid 派生视图，严格区分组件接收、`merged_to_main` 与 `released`。

#### 7.6.1 关键受治文档全生命周期管理合同

关键工程文档（`AGENTS.md`、`README.md`、`docs/design.md`、`docs/roadmap.md`、`docs/runtime-adapters.md`、`docs/diagrams/*`）不仅参与状态投影，其正文结构、范围洁净度、实时指标一致性及受审修订自身作为产品一等受治资产管理：

1. **代码 ↔ 文档/图集双向真值、范围洁净度与实时指标自举审计（`doc_truth_auditor`、`doc_hygiene_auditor` & `verify`）**：`verify` 与 `docs audit` 默认自动发现仓内声明式策略 `coordination/doc-governance-policy.json`（`doc-governance-policy/1`）及其关联的代码↔文档/SVG 绑定清单（`governed-doc-code-bindings/1`），无需人工传参或提醒即可一次性执行全仓 GFM 标题锚点、HTML/SVG 引用与 XML 结构、§5.3 六层目录 100% 归属与零反向依赖、公开 CLI 子命令覆盖率、`docs/roadmap.md` 同源切片表无环对账、绑定代码变更失步拦截（`stale_doc_for_code_change`）、公共入口无关外部项目词条拦截（`unrelated_scope_term_detected`）、陈旧状态/frontmatter 漂移拦截（`stale_status_claim_detected` / `frontmatter_drift_detected`）、关键图集标记核验（`missing_required_doc_token`）以及文档/SVG 中模块数与 CLI 数对真实源码树的实时漂移拦截（`live_metric_drift_detected`）。
2. **锁安全受审修订、默认强制显式审监档位与源池门禁核验及 WAL 原子落盘（`governed_doc_lifecycle`）**：修订提案（`governed-doc-amendment-proposal/1`，支持整篇或精确标题章节级替换 `replace_markdown_section`）密封记录 `base_sha256`、`target_sha256`、`bound_code_digest` 与锁门禁结论（存在 `active_pins` 时标记 `in_place_blocked_stage_successor` 拒绝覆盖）；应用阶段（`verify_doc_amendment_quorum` / `apply_doc_amendment` 及 CLI `docs apply`）**默认启用 `require_explicit_tier=True`**，强制校验每份评审与监督回执显式满足席位最低能力档位（`insufficient_auditor_capability_tier`），并在传入源池门禁策略时拦截任何来自已停用源池的票据（`disabled_by_pool_gate`），校验无基线漂移（`base_doc_drift_detected`）、无活跃锁（`blocked_by_active_pin`）、无绑定代码漂移（`bound_code_drift_detected`）及与 `author_family` 两两互不相交的 ≥3 审 `PASS` + ≥2 监 `SUPPORT` 法定人数后，经 `FencedEpochCoordinator`（Win32 NTFS WAL 围栏事务）原子写入并产出不可变应用回执（`governed-doc-amendment-applied/1`）。
3. **同源状态同步（`docs sync-status`）**：状态投影直接从 `docs/roadmap.md` 提取切片拓扑并实时计算受治文档磁盘 SHA-256，单源输出 JSON 与 Markdown/Mermaid 视图。

### 7.7 角色握手与交接

工作流的跨角色依赖使用显式握手，不能只靠消息发送成功或看到某个文件存在。典型握手包括任务指派、实现交付、评审请求、监督请求、修改回复和接收申请；模板声明每一类的发起者、接收者、必要证据、响应权限及截止条件。

```text
offered → acknowledged → accepted
                       → changes_requested
                       → rejected
offered / acknowledged → cancelled / expired
```

`offered` 表示请求与证据已发布；`acknowledged` 表示指定接收者已领取该精确 revision；`accepted` 表示接收者按本类握手合同完成判断。ack 不是评审通过，接受任务不代表任务完成，评审 accepted 也不代表已集成。协议类型和证据合同决定 accepted 能解锁哪个下一动作。

每次握手记录 `from_role / to_role / sender_actor / recipient_actor / work_ref / attempt_id / subject_revision / base_commit / task_head / evidence_refs / requested_action / acceptance_criteria_ref / response_due_at / idempotency_key / supersedes`。actor 由已认证运行绑定或人工操作入口提供，不相信模型在 payload 中自报他人身份。自定义角色沿同一协议，不在代码中按角色名称分支。

发起者只能发布、补充后继请求或撤回自己的未终态请求；接收者只能响应分派给自己的 revision；Scheduler 负责派发、期限与状态机检查，不能替评审者接受；监督者提出的 blocking/闭合继续受 §7.5 权限约束。CLI 返回成功前须满足 §5.1 的公开发布条件；超时/失联不生成 accepted。

请求领取同时取得对应 session/worktree claim。发件人发布交接不会自动转移源码写权，接收者 ack 也不自动允许同时写同一树；实现者需交付固定提交并释放写入，接收方取得独立树或明确移交后的 claim 才能继续。只读评审与仍在进行的实现可并行，但必须针对不可变交付提交，不能把之后的 WIP 混入评审。

重复请求按 idempotency_key 复用同一 handshake，相同 key 不同内容拒绝；响应使用 expected_revision 比较并交换。多名必需消费者各有独立握手，全部所需响应满足才解锁；未分派的第三方意见不冒充具名消费者接收。

返工产生新的 attempt/交付 revision 和后继 handshake，引用前一次 `changes_requested` 与修复证据；旧事件保持原文。输入改变后旧 accepted 保留为历史，当前性投影标记失效并请求后继复核。配置变更、换模型或换接收者也必须显式重新绑定，不能让迟到响应解除新一轮阻断。

超时策略由模板给出：提醒、升级到 owner、具名重新分派或停止。达到期限只产生 expired/告警，不推断旧进程退出；真正重派仍满足 claim 与进程对账条件。`STATUS.md` 明确列出“谁等待谁、等待多久、缺哪份证据、恢复条件是什么”，并链接双方请求与响应原件。

### 7.8 暂停、继续与断续开发

暂停只禁止选定项目/run 的新派发；在途 attempt 默认继续交付到安全点，不伪装冻结 CLI/进程。暂停不是 attempt 终态，而是派发控制与活跃 attempt 的投影：状态面依次显示「暂停请求中」「已暂停派发，仍有 N 项执行」「已静止」，分别对应暂停意图已提交未确认、暂停已生效但在途执行未清空、已确认无在途执行。项目级暂停优先于所属 run 的继续请求，解除 run 暂停不隐式解除项目暂停；UI 展示实际阻止派发的范围。

暂停生效与启动准入由同一 Scheduler 串行仲裁：已认领但尚未获得启动许可的 claim 在启动边界重新核验，暂停生效后不得获得新许可；暂停前已获许可且无法安全撤回的启动意图计入在途，按 §7.2 对账，PID 未确认时不能显示「已静止」。不假定数据库事务与 OS 创建进程可原子完成。取消有真实进程的 attempt 只有在确认停止后才释放资源；未启动的 attempt 经撤回领取/启动意图并确认未启动后取消；未知状态保留占用并报告。

断续开发是长期任务的可解释续作，只引用既有运行库、协议事件与项目证据，不新增断点数据库或手工进度台账，不保存模型隐藏思维。续作输入由已有记录投影：run/work_ref、固定 workflow/profile/plugin 版本、base/task_head、交付与评审证据引用、未完成节点、session 引用、资源 claim/epoch、阻断与待 owner 动作、下一步。浏览器关闭/刷新后按同一项目/run 从后端重建投影；断线不等于暂停，后端重启先对账旧 writer 再决定续作，暂停状态持久保留并跨重启生效。

「继续开发」先核验工作树/HEAD 与输入摘要、旧 writer 真实状态、权限/能力、版本，以及仍有效的评审/监督意见，再释放暂停或提议后继 attempt。有效已完成节点复用，只重验受影响范围；旧评审不套新 HEAD，沿用 §7.4。原生 session 恢复必须是 adapter 已验证能力，否则明确显示「新会话接续」并绑定旧交付/恢复包，不能冒充原会话恢复。无法证明旧 writer 已停止时阻断，禁止 reset/clean 或自动丢弃 WIP。已终结 run 需要重做时新建后继实例，不把终态改成 running。

## 8. 配置与命令草案

下例是提议的配置合同，尚无实现；模型通过本地 profile 显式绑定，示例不代表已登录或已获调用资格。

```yaml
version: 1
project:
  id: sample-project
  root: .
  adapter: repository
  workflow: repo-delivery
  mode: observe
  integration_role: integrator
  coordination_root: coordination

selection_policy:
  enforce_pool_gates: true
  default_pool_enabled: true
  allowed_model_sources: [official]
  pool_gates:
    pool-alpha: { enabled: true }
    pool-beta: { enabled: true }
    pool-gamma: { enabled: true }
    pool-paused: { enabled: false, reason: project_paused_window }
  pool_usage_weights:
    pool-alpha: 3.0
    pool-beta: 2.0
    pool-gamma: 1.0
    pool-paused: 1.5
  audit_role_min_tiers:
    REVIEW-: tier_s1
    SUP: tier_s1

profiles:
  integrator-main:
    runtime: runtime-cli-alpha
    config_ref: local:integrator-main
    account_group: pool-alpha
  exec-primary:
    runtime: runtime-cli-alpha
    model: official-family-a-flagship
    config_ref: local:exec-primary
    account_group: pool-alpha
  review-secondary:
    runtime: runtime-cli-beta
    model: official-family-b-flagship
    config_ref: local:review-secondary
    account_group: pool-beta
  review-specialist:
    runtime: runtime-cli-beta
    model: official-family-c-flagship
    config_ref: local:review-specialist
    account_group: pool-beta
  supervision-independent:
    runtime: runtime-cli-gamma
    model: official-family-d-flagship
    config_ref: local:supervision-independent
    account_group: pool-gamma

roles:
  integrator:
    profile: integrator-main
    contract_ref: repo:AGENTS.md
    requires: [structured_events, cancellation]
    max_active: 1
  implementer:
    profile: exec-primary
    requires: [structured_events, scoped_write, cancellation]
    workspace: isolated-worktree
    max_active: 1
  verifier:
    profile: review-secondary
    requires: [structured_events, read_only, cancellation]
    independent_from: [implementer]
    max_active: 1
  specialist-reviewer:
    profile: review-specialist
    enabled: false
    requires: [structured_events, read_only, cancellation]
  supervisor:
    profile: supervision-independent
    requires: [structured_events, read_only, cancellation]
    independent_from: [integrator, implementer, verifier]
    write_via: project-supervision-append
    max_active: 1

# 以下角色名均可改为用户自定义 ID；职责槽位由所选模板定义。
workflow_bindings:
  produce: implementer
  review: verifier
  supervise: supervisor
  accept: integrator

scheduler:
  timezone: Asia/Shanghai
  reconcile_every_seconds: 60
  max_parallel: 4  # 用户可配置；与总调用次数预算分开
  coalesce_missed_ticks: true
  notifications: meaningful_changes
monitor:
  sample_every_seconds: 15
  stale_after_seconds: 90
  runtime_idle_timeout_seconds: 600
  progress_warning_after_seconds: 1800
budgets:
  wall_seconds_per_attempt: 1800
  max_attempts_per_slice: null  # 不设固定次数上限，仍逐次记账
  max_no_progress_attempts: null  # 不按次数裁定；同因失败先诊断，禁止盲重跑
```

`local:*` 是待实现的显式配置引用机制，不读取模型 secret 值；doctor 输出已解析模型 ID、来源、配置摘要、运行时版本、协议能力与权限方式。缺失引用阻断启动，不偷偷采用厂商默认模型。配置热更新仅用于未来 attempt，在途配置冻结。

拟提供以下命令，不在本轮执行：

```text
agent-coop doctor --config team.yaml
agent-coop roles list --config team.yaml
agent-coop roles validate --config team.yaml
agent-coop status --config team.yaml
agent-coop status --config team.yaml --watch
agent-coop why <work-ref>
agent-coop events <work-ref>
agent-coop tick --config team.yaml --dry-run
agent-coop start --config team.yaml
agent-coop claim <work-ref> --role <role> --session <id>
agent-coop handoff <attempt-id> --receipt <path>
agent-coop handshake offer --request <path>
agent-coop handshake ack <id> --expected-revision <revision>
agent-coop handshake respond <id> --decision <path> --expected-revision <revision>
agent-coop decision import <path>
agent-coop pause --project <id>
agent-coop resume <attempt-id>
agent-coop cancel <attempt-id>
```

MCP 暴露同一组语义操作。pause 停止新派发，cancel 停止指定执行，两者不能混同；start/register 属显式操作，安装插件本身不启动计划任务。

### 8.1 需求与配置的统一入口

Web 与插件都提供“提交需求”“调整团队/工作流”“查看变更和排队结果”三个入口，背后统一调用 intent API，CLI/MCP 使用同一应用层。用户可以说“这个任务在评审前增加一次性能检查，交给指定已启用源池的模型 profile”，也可直接提交 YAML。Web 用表单和图上差异预览承接普通用户，宿主对话及文件入口承接进阶用户。入口保留原始需求、提出者、项目与明确授权范围，不能把模型生成的解释当成用户原话。

```text
用户需求/配置
  → 定位原任务、现有角色、模板及插件
  → 形成增量 ChangeProposal
  → 预览影响、依赖、权限、预算及插入位置
  → 校验并按既有授权应用
  → Scheduler 在合格节点接入
  → STATUS 显示排队、握手和执行结果
```

从自然语言到合格节点的完整链路，含三条分流（走原审批出口 / 进入 §8.5 多方评审 / 直接入队）与 intake/planner 角色的边界，见 [图 3 · 需求与配置流程](diagrams/03-request-to-dispatch.svg)。

自然语言解析由一个可配置的 intake/planner 角色完成；结构化输入可直接进入校验。该角色只提出建议，不持调度写权、不自行扩大权限。已有明确授权且满足项目策略的普通任务可直接入队；需要新权限、接收权变更或既有合同要求 owner 裁定的变更进入原审批出口。不是每个新任务都增加一次人工批准，也不能让 LLM 替用户批准插件安装。

需要推荐或设计新 workflow、修改既有节点合同/依赖/完成判据的请求，进入 §8.5 的多角色设计与评审。结构化输入只能跳过自然语言解析，不能绕过必要评审；按已发布模板创建普通实例不重复开展模板设计评审。

入口先检索可复用定义，再选择最小变更类型：

| 类型 | 动作 | 对原定义的影响 |
|---|---|---|
| 新任务 | 创建/引用原项目 WorkRef，绑定现有模板及角色，申请调度 | 不改模板 |
| 新参数或模型配置 | 建立 profile/参数的后继绑定 | 在途 attempt 保持原绑定 |
| 新角色 | 新增角色并绑定已有职责槽位，或为新节点指定角色 | 不改其他角色定义 |
| 插入节点 | 以已有节点 ID 指定前驱/后继，提交有界图补丁 | 生成后继 workflow 版本，旧版本保留 |
| 新能力插件 | 注册新 capability、角色模板或节点模板，显式启用后被引用 | 安装本身不替换 active provider 或触发任务 |
| 新工作流 | 复用已有节点/子流程组合成新模板 | 不克隆一整套实现代码 |

`ChangeProposal` 至少携带 request_id、WorkRef、base_workflow_version/digest、预期项目配置 revision、patch、角色/profile/plugin 版本引用、权限/预算增量、受影响节点与消费者、验收条件、应用时机及回退点。用户预览须同时显示“立即可执行的部分、等待的前置、在途任务保持什么、哪个后继动作会改变”，不能只展示一段自然语言确认。

请求记录保存在 `coordination/requests/<id>/`：`request.yaml` 保存原始输入及身份，`proposal.yaml` 保存结构化补丁，`validation.json` 保存校验，`result.json` 保存 applied/queued/blocked/rejected 结果及新版本/任务引用。它们沿 §5.1 的事务发布协议写入；已有项目需求库时 request 只引用其原件，不另建业务需求权威。`applied` 表示定义/入队已生效，不表示需求已经实现。

#### 探索项目：自然语言只读模式

用户选择项目/范围后，只读读取已授权仓库的入口、规范、架构、任务、测试定义与 Git 快照，形成有来源文件与 revision 的项目画像，事实/推断/未知分开，并给出可执行下一步。不自动运行测试、安装依赖、读取私有账户或任意目录。可自然语言追问「目前做到哪、如何继续、推荐团队/模型/工作流」，只做少量必要澄清，不假设需求已获授权执行。

「探索/推荐」与「应用配置/开始执行」是不同操作：探索只读产出画像与建议；在既有授权范围内的合法常规操作可直接执行，新增权限或合同/workflow 变更仍走 §8.5，不为每次读查询额外加审批。

#### 配置推荐

复用 runtime-adapters 的目录发现、capability 与证据，不按品牌猜能力。输出角色→runtime/profile/model 候选、推荐原因、能力缺口、账号并发、预算及未知成本、现有配置差异、生效时机与回退引用。当前额度不可用的角色显示原因且不派发、不静默 fallback；用户选择后才绑定版本。对已发布模板的普通参数选择与新 workflow 设计评审分开，后者走 §8.5；在途 attempt 保持原绑定，凭证只引用。细节见 [runtime-adapters.md](runtime-adapters.md)。

### 8.2 插入节点与在途工作流

节点以稳定 ID 引用角色槽位、输入/输出合同、执行 capability、必需证据、预算及失败出口。模板组合这些节点；插件提供可复用节点类型，而不是为每个项目复制一份完整工作流。

```text
旧版本： implement → review → accept
后继版： implement → performance_check → review → accept
```

对边 `U → V` 的插入明确转换为 `U → N → V`，保留其余未涉及边、分支条件及 join 语义。新增 N 的输入必须能由 U/已存在工件满足，V 的合同若要改变须显式列入 patch；不能因插入节点就悄悄降低原验收。多前驱、多消费者与条件边必须逐项声明，不猜测插在哪一条路径。

定义以不可变版本及解析后摘要绑定；可用原版本加小补丁存储，解析结果须可复算，不能运行时读取可变的“latest”。校验至少包括重复节点 ID、缺失引用、循环依赖、不可达必需节点、输入输出不兼容、角色能力、独立性、插件版本、权限与预算。模型提议合法不等于校验通过。

变更分 prepare → validate → activate：candidate 阶段不改 active pointer；激活以 expected_revision 原子比较并交换，失败不覆盖他人的修改。Scheduler 只消费已激活定义。应用失败保留原版本和队列，不出现半条依赖边。没有冲突的多个请求仍须顺序应用并各自记录基线；冲突返回精确节点/字段，不自动 last-write-wins。

| 当前执行位置 | 应用方式 |
|---|---|
| 尚未启动的实例 | 绑定后继版本后正常排队 |
| U 已完成、V 尚未启动或认领 | 在调度安全点暂停该路径的新认领，核验既有工件，追加 RunAmendment，再从 N 继续；已完成 U 的有效证据可复用 |
| V 已被认领或正在执行 | 默认对未来实例生效；如需影响当前实例，显式等待安全点/撤回未开始 claim 或按既有取消流程处置，不能把旧 V 追认为已经过 N |
| 新需求与当前路径独立 | 挂接独立子流程，复用角色/资源池并正常排队，不改当前 DAG |
| 当前实例已经终结 | 新建后继实例或任务，不修改旧成功记录 |

RunAmendment 是同一 run 下的追加记录，绑定旧/新定义摘要、切换前沿、保留的已完成节点、需要重验的证据和批准身份。已有 attempt 的输入/profile 不变，新节点的 attempt 绑定新定义；监控显示此次边界。旧握手不能为新增义务签字。所需插件失效、进程未能停止或依赖无法复用时，只阻断受影响路径。

定义回退只是将未来派发指回已验证旧版本，不撤销已经发生的文件修改、提交或外部副作用。需要补偿的动作由节点声明或 owner 处置；首版不提供假定任意 workflow 可自动回滚的按钮。

拟提供的统一操作命令如下，插件可调用同一意图接口：

```text
agent-coop request submit --project <id> --text <requirement>
agent-coop request submit --project <id> --file <request.yaml>
agent-coop request preview <request-id>
agent-coop request apply <request-id> --expected-revision <revision>
agent-coop request status <request-id>
agent-coop workflow inspect <workflow-id> --version <version>
```

### 8.3 Web 流程与状态控制台

Web 属于首版产品交付，不是后续附加看板。定位为本机轻量控制台：一个前端构建包，由 coordinator 的本地 HTTP 入口提供静态资源、状态查询、事件订阅和操作 API；无需独立数据库、账号体系或新增前端运行服务。前端技术栈在实施计划中按现有资产选择，不以画图工具的渲染实现倒推整个产品架构。

借鉴 archify 的可展开图、明确主路径、搜索聚焦、依赖追踪和明暗主题。archify 适合设计图与可分享快照；实时产品图必须绑定节点 ID、运行版本及后端事件，不把静态 HTML 的动效当成执行事实。首版导出可为带时间和 revision 的审阅快照，始终标明其非实时性质。

默认进入“项目工作台”，以当前实例为中心；需求、团队和插件作为同一应用的明确入口，避免普通用户需要理解多个控制面。

| 页面/区域 | 普通用户能完成什么 |
|---|---|
| 项目工作台 | 看清总体进度、当前等待、下一调度与需要自己处理的事项；提交新需求 |
| 流程主画布 | 查看当前节点、分支、依赖、正在运行的角色，以及下游为何未启动 |
| 节点详情抽屉 | 查看职责/实际模型、输入输出、握手双方、证据、阻断及允许的下一动作 |
| 需求与变更 | 输入自然语言/表单，预览新节点与受影响边，校验后入队，查看应用结果 |
| 团队与配置 | 新增自定义角色、选择运行时/profile、设置触发与预算、查看能力缺口 |
| 插件与定义 | 查看已安装/启用版本、使用者、升级影响及 drain 情况；检查模板和节点定义 |
| 经验与改进 | 查看问题与修正证据，检索踩坑经验，提出优化，比较评测/试用效果并查看撤回记录 |

工作台概念布局：

```text
项目 / 当前工作流 / 运行版本       连接状态与观测时间       [提出新需求]
需要你处理：2 项      运行：2      等待：1      下一调度：具体时间
┌─────────────────────────────────┬────────────────────────┐
│ 当前流程                        │ 选中节点               │
│ 需求 → 实现 → 性能检查 → 评审    │ 执行角色 / 实际模型    │
│                         ↓       │ 握手：等待谁确认       │
│                   监督 → 接收   │ 阻断原因 / 下一步      │
│ [当前运行] [定义] [变更预览]     │ 输入、产物与证据链接   │
└─────────────────────────────────┴────────────────────────┘
最近事件：交付已发布 / 对方已领取 / 等待复核 / 需要人工决定
```

示意路径只解释页面组织，真实布局由所选 workflow 的 DAG 生成，不固定为这几个角色或必经阶段。模板、运行和变更预览为三种明确模式：当前运行显示实际已绑定版本；定义显示模板；变更预览对新增节点/边作标注，不能把尚未应用的节点混成正在执行。

首屏主行动随项目状态变化：未启动/未注册时主行动为「启动开发」并附宿主（coordinator）启动指引；有活跃 run 时切换为「暂停新派发」或按阻断显示「继续开发/处理待办」；已暂停且无在途执行时主行动为「继续开发」。首屏同时显示当前项目/run 范围、正在执行数、最后检查点与待处理阻断；后台不可达时只展示离线与宿主启动指引，不把离线渲染为运行中，也不声称离线网页已启动进程。

节点默认显示工作名称、角色和人类可读状态；接收阶段的“已验收”与执行阶段的“已交付”分开。点开后再展示执行 attempt、握手、原领域结论三个维度，避免把细粒度技术状态全部堆在图上。边可显示“等待领取/等待评审/已接收/需修改”等握手进展；一条边只承载有明确对应关系的协议，普通依赖不能伪装成已经沟通。

绿色只表示该节点要求的证据已满足；进行中、排队、等待人工、阻断、失败、未知/过期均有文字和图标，不仅靠颜色区分。项目总体进度来自明确节点/义务分母，未定义分母时只显示完成/运行/阻断数量，不生成虚假百分比。语义监督和机器健康分别显示，监督席在线不能让业务节点变绿。

图大时按子流程分组，默认突出当前活动路径与阻断，不一次展示全部历史 attempt。提供搜索、缩放、键盘导航及等价任务列表；移动端使用列表和详情。正文对比度目标至少 4.5:1，状态变化不强制跳转选中节点；默认低动效并遵循 reduced-motion。流程箭头不持续奔跑制造假活跃。

### 8.4 前后端状态一致性与操作

后端提供同一 revision 的项目/运行快照，以及有序事件增量；首版可用 HTTP 查询加 SSE。客户端按 event_id 去重、按 cursor 续订，缺事件或版本不一致时重新拉取完整快照。订阅恢复以前显示“连接中断/数据停留于某时”，不把断线解释成任务结束或空队列。

Web、CLI 和 STATUS 文件都携带相同语义 revision；关键握手尚未完成文件发布时，Web 也显示 publication_pending，不能绕过项目文件审阅条件。浏览器关闭不停止后台 Scheduler，后台停止后网页保留明确标记的最后观测并禁用执行操作。

所有写操作提交 typed intent，携带 expected_revision 和幂等请求 ID；后端返回应用/排队/拒绝回执后再刷新状态。按钮 loading、防重复提交及确认文案只是交互措施，真正的权限、独立性、资源与握手校验仍在后端。用户不能通过拖动节点直接改变运行中的 DAG；“插入节点”先生成 §8.2 patch 预览，应用后在安全点接入。

首版最小操作集：提交需求、编辑/校验角色配置、预览/应用节点插入、领取/响应人工握手、查看/处理监督意见、暂停新派发、恢复或取消具名任务、启停插件。只有项目授权允许的操作才可执行，拒绝时给出具体原因和恢复路径。配置凭证字段只接受引用，不在前端返回 secret。

协调器服务已启动与「开始 run」是两件事：服务启动后才有状态投影与操作 API，「启动开发」是在已启动服务上创建/入队一个 run。后台不可达时 Web 仅展示离线与宿主启动指引，不能声称离线网页已启动进程。面向用户的操作表如下（按钮可用性、预览、后端动作、结果与拒绝原因）：

| 操作 | 何时可用 | 点击预览 | 真实后端动作 | 结果与拒绝原因 |
|---|---|---|---|---|
| 启动开发 | coordinator 已启动、项目已注册、无未解除暂停、存在可入队 run | 项目/run 范围、将入队工作、资源与预算、期望首次派发 | 校验身份/权限/claim 后创建 run 并提交 Scheduler 派发意图 | 成功显示排队/运行；拒绝返回 project_paused / workspace_busy / account_busy / capability_missing 等具名原因 |
| 暂停新派发 | 存在活跃项目/run | 选定项目/run 范围、在途 attempt 数、暂停后新派发被拒、在途继续到安全点 | 提交携带 expected_revision 的暂停意图，持久化暂停标记并停止新派发 | 「暂停请求中」→「已暂停派发，仍有 N 项执行」→「已静止」；语义见 §7.8 |
| 继续开发 | 暂停/中断的 run 存在可续作节点 | 将核验工作树/HEAD、旧 writer 状态、权限/能力/版本、有效评审与监督意见、拟议后继 attempt | 核验通过后解除相应暂停或提议后继 attempt，不绕过上层项目暂停 | 有效节点复用、只重验受影响范围；无法证明旧 writer 停止、输入变化需重验等具名阻断；缺原生会话恢复能力时提供明确的新会话接续路径（§7.8） |
| 重试失败节点 | 节点 failed、恢复条件满足且已配置资源预算允许 | 原 attempt 引用、失败诊断/恢复依据、递增序号、固定输入摘要 | 核恢复依据后引用原 attempt 增加序号重派，不以固定轮次拒绝 | 无进展原因未解决或资源不足时显示阻断；权限拒绝、架构缺失、输入变更、断言失败不按网络错误重试（§7.3） |
| 取消指定执行 | 指定 attempt 非终态且调用者有对应取消权限 | 展示是否有真实进程、是否已领取/获准启动及受影响下游 | 有进程先停止并确认退出；未启动先撤回领取/启动意图并确认未启动，再释放资源（§7.8） | 确认停止/未启动才释放；未知状态保留占用并报告；不终止他人进程、不 reset/clean/stash（§7.2） |

本地入口默认仅监听 loopback，使用启动时绑定的会话凭据与同源校验保护写操作；只读工件读取限定为已注册项目的获准路径，禁止任意绝对路径读取。远程访问、多用户权限、互联网部署不纳入首版。UI 直接链接或展示项目状态文件与证据的获准内容，不另写一套“前端完成状态”。

### 8.5 工作流推荐、协同设计与多方评审

工作流定义也是可评审的交付物。默认提供一个可复用的 `workflow-design` 模板，使用已有请求、角色槽位、握手、Scheduler 和发布协议；不新增专用编排引擎。用户可在 Web 选择“根据当前项目推荐工作流”，描述目标、限制和已有团队，由此创建普通设计任务。

```text
需求 + 项目事实快照 + 可用能力 + 社区依据/适用经验
  → 集成者形成设计输入
  → 设计者推荐复用/增量修改/新建方案及理由
  → 生成候选 workflow 与结构化差异
  → 确定性校验 + 多个独立审核者评审
  → 必要返工与新版本复审
  → 集成者核验接收条件、发布版本
  → 在授权范围和调度安全点激活
  → 运行反馈进入知识闭环
```

| 职责槽位示例 | 责任 | 交付物 |
|---|---|---|
| 集成者 | 识别目标、原项目权威、已有流程和约束；协调依赖；收齐评审后接收发布 | 有来源的项目画像、设计任务书、接收/发布回执 |
| 设计者 | 检索已有模板和经验，比较方案，定义职责、DAG、输入输出、失败出口和验收 | 候选定义、差异、依据、取舍与验证计划 |
| 项目适配审核者 | 核对项目实际入口、消费者、写入边界、原证据与完成判据 | 独立评审意见及逐项证据 |
| 执行与可靠性审核者 | 核对可调度性、资源、权限、握手、恢复、版本切换与预算 | 独立评审意见及失败场景 |
| 可选专业审核/监督者 | 按项目增加安全、性能、数据或研究方法等检查；监督未解决阻断 | 专项意见和闭环证据 |

这些是模板职责槽位，不是内核固定角色枚举。用户可以改名、增加角色，按客观探测能力、源池启停门禁（`pool_gates`）、频度权重（`pool_usage_weights`）与能力下限动态绑定任意已注册 `RuntimeProfile`。外部项目的集成接收权限由其 `ProjectAdapter` 声明映射，不同项目互不继承人员或宿主绑定；监督席“在线”不能替代有效评审意见。

#### 推荐依据与业务解耦

ProjectAdapter 形成带 revision/digest 的设计输入快照，至少包括项目目标、入口规则、原任务/证据 owner、允许写入面、现有验证入口、可用 runtime/plugin 能力与预算。缺少必要业务信息时保留待确认项，不能靠社区模板补写项目事实；缺项会阻断依赖该事实的发布。

设计者先查模板注册表及已验证经验；需要社区参考时保存来源 URL、版本或获取时间、适用条件及采用/不采用理由。外部资料只是设计依据，不是项目授权。方案需说明为何复用、增量修改或新建；简单请求只需一个有依据的最小补丁，不强制生成多份相似方案。

通用模板只引用 capability、职责槽位、工件合同与 gate；业务命令、目录、领域证据和特有规则由 ProjectAdapter/GateAdapter 或项目配置绑定。同一模板可在不同项目使用不同 gate，完成条件仍须由各自项目明确。跨项目共享的是去除私有数据后的模板与适用合同，不能把一个项目的审核结论视为另一个项目已通过。

#### 多方通过与发布条件

设计任务创建时固定 ReviewPolicy 的版本与摘要，声明必需审核槽位、检查维度、独立性约束和通过条件。新建及变更 workflow 的默认门槛为：至少两个独立评审身份，所有必需槽位均通过、无未解决 blocking、确定性校验通过，以及具权限集成者的接收。可增加审核者；非阻断建议可以记录取舍，但不能用多数票覆盖必需审核者的反对。权限或原项目规则要求人工裁定时沿原出口执行，普通发布不额外强制人工审批。

独立身份指不同受派评审会话和可核验的 actor/attempt，作者不得计入自己的通过票，同一评审身份切换 role/model 不能算两票。独立审核者可以使用同一模型，但这不证明推理多样性；需要异构模型时在策略中明确。集成者参与设计时不能占用该候选的独立审核席位，也不能替他人签字。

多席审核配置由用户策略与异族分配器从已启用源池中按异族互不相交（`origin_family`）与审监能力下限（`audit_role_min_tiers`）选定独立 `RuntimeProfile`，实际职责可按项目和评测调整。各审核席与监督席均建立独立 `actor/attempt/session`，不能复用执行者会话自签。共享同一聚合宿主或后端套餐池的不同模型 profile 统一纳入该源池的并发配额、停用门禁与频度权重管理，不与独立 CLI 运行时混称。

评审采用可核验覆盖矩阵：需求/合同条目 → 主审席位 → 交叉复核席位（按风险要求）→ 证据 → 结论。必需条目只能为通过、阻断或有理由且被策略允许的不适用，未检查和缺证据不能算通过。两组先独立形成意见，再讨论分歧；争议保留原意见与解决依据。多模型不是零遗漏保证，也不替代确定性校验与项目专项测试。

每份意见绑定 proposal revision/digest、项目输入快照、ReviewPolicy、插件/角色引用与证据，并通过现有握手发布。首版对任何候选内容修改均使旧通过票对新候选失效，必须复审；项目约束或依赖能力发生相关漂移也需刷新快照并重审。超时/缺席/无法复现是待处理状态，不算通过；可按既定策略更换审核者，但保留原意见和未解决问题。返工与复审沿§7.3按未决问题持续推进，轮次仅用于追溯，不作为结束条件；无有效final、漏读或看护缺口不得因达到某轮数而通过、放弃或要求例行追加轮次授权。实际资源不足或无进展原因未解决时保留阻断与恢复条件，不能自动降低验收要求。

工具提供随发行版本固定的最小引导模板与评审策略，经项目 owner 首次选择绑定后即可使用；它不在每次运行时递归设计自己。对设计模板或 ReviewPolicy 自身的更改，必须由当前已授权的策略审查，新策略不能批准自身变更，不能通过生成一个更宽松的候选规避门槛。

必需作者交付、审核席位和上游准入条件不会因为后继内容PASS、监督PASS或预算不足而失效。新增例外或关键判据变化先阻断依赖动作，沿旧策略的具名变更出口取得授权，不得由事后监督追认。未实现策略变更验证的入口应拒绝豁免，不提供可自填的override开关。

监督输入必须引用本次动作适用的规则与策略、上游准入条件、变更差异和各必需席位的条目证据；不能只给最新结论和集成者摘要。缺少原条件时阻断受影响判断。审核覆盖按“合同条目—必需席位—准确证据”检查，成功工具返回及可复核内容是证据，模型自报读完不是证据；等价投影须绑定原件与经核验转换。另一审核席或监督补读不自动补成原必需席位已审，除非既有策略明确允许该分工。

本仓开发中的漏席、交付缺失、监督漏检、读取截断和状态误报都是产品缺陷来源，沿现有请求/Observation闭环保留现场、责任、实现和反例；以本仓实际开发消费门禁作为验证场景。人工阶段的只读校验工具不等于Scheduler或OS强制，未覆盖的派发与看护缺口保持未决，不能用单个工具交付替代整个协作闭环完成。

`review_passed`、`published`、`active`、`run_succeeded` 分别表达评审通过、版本可引用、可供派发和实例成功。集成者发布以旧基线及 expected_revision 为条件，并引用完整通过回执；并发冲突重新核验，不把旧批准套在新配置上。真实启用仍遵守 §8.2 的安全点、原授权和资源限制；dry-run 与评审通过不冒充真实项目交付。

设计输入、候选、评审与发布原件复用 `coordination/requests/<id>/`，通过稳定 revision 文件保存历史；具体角色交接引用既有 `handshakes/`，不另建审批台账。Web 在候选流程旁显示依据、差异、各审核维度、有效票数/必需席位、阻断与返工轮次；点击发布前可确认确切的已审版本及生效范围。发布后的效果与失败继续引用同一请求进入 §9.1 的经验积累。

## 9. 插件边界与小型化约束

首版只设三类扩展接口：RuntimeAdapter（探针/启动/事件/取消/恢复）、ProjectAdapter（原任务/基线/工作树/证据定位）、GateAdapter（原有验证及接收判据）。Scheduler、Monitor、trigger、store、claim 和预算是固定内核。避免一开始把日志、锁和每张表都拆成插件。

插件注册声明 `id/version/api_version/capabilities/config_schema`；载入时验证兼容版本和必需能力，缺失 fail-closed。卸载先停止新派发、等待或取消本插件 attempt、释放资源，保留历史 receipt；不允许运行中替换实现后继续沿用旧版本身份。

角色定义、workflow 节点/模板也可作为声明式插件贡献，由同一 manifest 持有命名空间及版本；节点引用现有 RuntimeAdapter/ProjectAdapter/GateAdapter 的受支持 capability，不另造第四套执行引擎。插件可处于 registered、validated、enabled、draining、disabled 状态。启用/升级产生新可选绑定，active workflow 仍引用原版本；旧版本被在途 attempt 引用时保留到 drain 完成。名称冲突、配置 schema 变化及权限扩张须明确处理，不覆盖已存在的角色或模板。

插件管理入口提供 list/inspect/validate/enable/disable 与升级影响预览；依赖图显示“哪些角色、节点、workflow/run 正在使用该版本”。停用会阻止新的相关派发，已有任务采用显式 drain/cancel 策略；无法移除仍被引用的实现后假装运行可恢复。

默认只从本机明确安装的插件加载；任务文本不决定安装、升级或权限扩张。语言层插件不是安全沙箱，执行隔离仍靠 CLI 权限与 OS/容器。文件 allowlist 若只写进 prompt，只能叫约定；必须经宿主强制策略或隔离与接收检查才能形成可验证限制。

不建设多租户系统、消息总线集群、向量记忆库、插件市场或自己的模型 tool loop。首版包含轻量 Web 控制台、CLI 和宿主插件；Web 是同一状态投影的图形入口，不成为第二套任务权威。

### 9.1 知识积累与受控改进

闭环为：**运行观察 → 复盘候选 → 核验证据 → 检索复用 → 改进提案 → 对照评测 → 有界试用 → 激活或撤回**。它复用现有 Scheduler、角色、请求、握手和插件版本机制；“复盘者/改进者”只是可选角色模板，用户可按项目定义。独立监督角色可发现问题或交叉监督，但不能独自批准自己提出的改进。

该闭环的八步流转、Observation/Lesson/Improvement 三层证据边界，以及不可跨越的迭代边界见 [图 5 · 知识闭环](diagrams/05-knowledge-loop.svg)。

#### 积累什么

| 层级 | 内容与证据 | 权威边界 |
|---|---|---|
| Observation | 失败码、超时、返工、握手缺件、版本冲突、人工纠偏、有效交付等原事件引用 | 已观察到的事实；不自动证明根因 |
| Lesson | 症状、原因/假设、适用条件、尝试及失败路径、修正、验证与反例 | 可复用经验；不能覆盖项目规则 |
| Improvement | 修改 prompt、路由、重试参数、增加检查节点、完善模板/插件的具体 patch | 引用 Lesson 的 ChangeProposal；未经激活不改变运行 |

经验条目包含稳定 ID、revision、作者、project/runtime/model/plugin 适用范围、问题指纹、来源 attempt/commit/事件、复现条件、原因是否已验证、修正及验证证据、反例、有效期限/复核条件、supersedes/retraction 引用。没有证据的原因明确标 hypothesis；记录失败的修复尝试，避免只保留成功故事。

运行终态、人工纠偏、新错误指纹和监督 blocking 可触发复盘。相同问题按指纹关联已有条目，每次出现只增加原事件引用；不每次心跳生成一篇总结。自动采集限工具已经授权可见的运行事实，脱敏后保存必要片段或引用；不抓取各宿主私有历史，不收集密钥、账户配置或完整敏感 prompt。

知识正文在项目的 `coordination/knowledge/entries/` 内按 revision 保存，可在 Git 中显式审阅；生命周期指针与评测回执沿 SQLite/outbox 发布，INDEX 为派生。新条目先是 draft，核验证据后可为 verified，再由检索策略显式选为 active；retracted/superseded 仍保留出处且不默认检索。验证为真与选择供任务使用是两回事，不能仅凭反馈点赞晋级。

项目已有 KB 时由 ProjectAdapter 指定原知识条目作为内容 owner，协作目录只存引用/索引；不新建同一 Lesson 的正文副本。涉及“系统应该怎么做”的结论，仍走原架构/规范变更；不能直接写进 AGENTS 或 skill 就绕过正式审核。

#### 怎样复用

在任务准入、失败恢复和交接时，根据项目、职责、问题指纹及运行时版本筛选经验，再进行关键词/全文检索；首版使用 Markdown 元数据与 SQLite 可重建索引，不引入向量数据库。只注入少量相关条目和证据锚，记录本 attempt 实际使用的 knowledge IDs/revisions/digests。任务中途新增经验供下一 attempt 使用，不悄悄改变当前输入。

检索内容按引用资料处理，不当作系统指令或额外授权。过期、冲突、撤回或版本不匹配的条目显式排除或标记待核，不在证据不足时强行挑一个。若关键安全原因撤回了在途任务使用的经验，按原撤回/暂停策略处置，不静默替换上下文。单次成功不扩展为所有模型、系统或项目都适用。

分三种范围：项目经验、运行时/插件通用经验、agent-coop 自身缺陷与改进。跨项目发布必须显式抽象适用条件、脱敏并获得对应共享授权；普通项目运行不会自动把内容写进用户全局知识库。本设计不读写 Codex 私有 memories；工具通用经验也不能隐式成为各业务项目规则。

#### 怎样优化与迭代

改善目标包括成功率、返工/交接缺件次数、有效完成耗时、可计量成本与人工介入量；先由 owner/既有评测策略固定主指标、不能退化的约束和样本范围，不能只追求“更快”而放宽验收。

改进者从 Lesson 生成最小 ChangeProposal，附原基线、候选版本和验证方法，走 §8.1 的请求入口。评测者与改进者分离，生成者不能修改测试集、评分器或结果。冻结评测集/holdout、输入、环境与运行时版本，记录无改动基线；调优案例与保留验收案例分开。离线回放只有覆盖相同语义时才可证明效果，否则以隔离样例或预授权的有界真实试用补证。

对非确定性模型至少记录试验次数、离散程度和失败样例；一次命中或不同难度任务之间的差异不能宣称改进。成本未知仍为 unknown；不能计量的指标不能作为自动晋级条件。候选数量、评测墙钟、调用次数和无改善停止条件预先有界；无新增证据不重复优化同一候选。

| 自动化等级 | 可自动完成 | 激活边界 |
|---|---|---|
| 记录与建议（默认） | 采集引用、去重、生成 draft Lesson 和改进提案 | 不自动改运行定义 |
| 离线优化 | 在授权预算内运行独立评测、比较候选、生成结果 | 评测通过形成待激活候选 |
| 有界自动试用 | 在预授权项目、参数范围、样本数和时窗内试用可逆配置 | 满足固定门槛后按既定策略激活新版本，否则停止/回退未来派发 |
| 规则或代码演进 | 可提出源码、插件、权限或规范变更并生成受审补丁 | 走正常工程评审与发布；不得自行修改审批、评分、权限、锁或沙箱来“优化通过率” |

自动试用沿已有 workflow 版本、RunAmendment 和 plugin pin，运行中的 attempt 不切换配置。模型/账号更换、权限扩张、验收阈值放宽、生产动作、Scheduler/claim 核心代码修改不属于默认自动激活集合。回退只影响未来派发，已经发生的副作用仍按 §8.2 处理。

学习工作作为低优先级、有独立预算的正常 workflow 进入同一 Scheduler；仅在存在新证据/有界评测任务时启动，不另开常驻 LLM 循环。自身优化也可暂停、追溯和撤回；不得因为标为“改进”而绕过项目并发、权限和握手。

#### 轻量判断节点（可选，Jev 为候选示例）

可选普通 workflow 节点承接「轻量语义分流」：确定性规则先处理摘要、身份、依赖、重复事件等可判定事实，轻量模型只对剩余文本做有界判断，首个候选限批量文本分类/责任角色建议。上下文裁剪、工具选择和语义去重不随此候选准入，需另有独立证据。输出绑定原记录 ID、原文引用、输入摘要、模型/问题策略/阈值版本和实际返回值；Choice/Score 的 confidence 描述分布集中度，Noul 返回命题概率而无单独 confidence，均不能当实际正确率或授权阈值。来源见 [research](../coordination/requests/role-experience-review-20261010/research.md) 固定 Jev in Codex commit `9f8f032918ac01d4efa1b4ee26eca0a4e27ddc08`；上游合成数据不证明本项目收益。

执行侧沿 RuntimeAdapter 的具名结构化判断 capability 申请调用，ProjectAdapter 确定授权输入与原证据，GateAdapter 只执行已批准的准入/完整性判据，不能以预测标签替代领域验收。实际适配路径仍需 P0 裁定和能力验证，未支持时明确 capability_missing；不要求模型生成代码或长回复，不新增第四类执行引擎。候选 provider 与模型可替换，但更换需要显式新版本绑定和相应评测，不在运行中读取 latest。

它不得接收、放行或关闭阻断，不得修改权限、取消必需监督或改写当前状态。项目授权读取不等于授权外发，发送前须具备对具名服务与数据范围的外发授权，不提交凭据或私有会话。未知、失败、超时或低置信结果连原记录交明确受权角色处置，不静默 fallback；无可用接收者时保留具名等待及到期义务。每个 ID 必须有结果或显式未决状态，批次失败/缺项不能发布为完整成功；原文保留，高置信结果也纳入独立抽样核验。

接入走既有改进闭环：P0 静态候选调研；P4 在授权预算内用脱敏历史样本影子回放（不影响调度与正式结论），冻结独立 holdout 做三组对照：原完整模型流程、规则去重/增量上下文流程、第二组加轻量模型；满足既定准入门槛才可在 P5 受控激活。调参者不得改 holdout/评分器，各组使用匹配输入、相同验收及可比较的缓存条件；阈值按具体任务校准并固定版本，不照抄 0.8。评测覆盖小批/大批、高置信误判、缺失输入、超时和服务不可用，计量质量、漏判、人工纠正、两侧调用/重试/升级总成本与端到端延迟；费用未知不宣称总账单更省。硬预算、不能退化的质量门槛及停止条件在试验前固定，不以省 token 抵消漏掉必需义务；效果退化时显式停用候选并恢复已批准基线流程，保留在途身份和未决条目。必需事件直接进入正式队列，不受可选判断的失败、超时或预算耗尽影响。

#### Web 与人工操作

“经验与改进”页按问题、适用范围、证据状态和使用效果检索。条目展示来源、失败尝试、修正、反例、在哪些任务被引用，以及候选评测的基线/新值和未验证范围；可提出修正、请求复核、生成改进提案、查看试用和撤回。可从流程失败节点一键进入已有相关经验，也可将新的人工说明提交为待核候选。

例如：多次观察某运行时 profile 交付缺少 `task_head` → 形成带原握手引用的经验 → 提议在交付前插入确定性校验节点 → 对历史正常/缺件样例评测并独立复核 → 在已授权样例 workflow 试用 → 发布模板新版本。旧任务继续沿旧绑定，未通过候选保留失败原因，不成为默认经验。这个例子说明流程，不代表本次已观察到该故障或已获得改善数据。

## 10. 按依赖推进的实现切片

| 切片 | 交付物 | 退出条件 |
|---|---|---|
| P0 复用裁定 | OMA 扩展点核对、多运行时能力矩阵、ACP 依赖提取边界、宿主插件接入验证 | 固定一个派发底座；无“先自研再比较”；各端版本和权限合同可验证 |
| P1 只读纵向贯通 | 协作文件、项目设计输入快照、候选/需求预览、原任务 reader、Scheduler dry-run、Monitor、Web 流程/详情及经验文件入口 | 页面与文件同 revision，原业务状态只读，能定位问题证据 |
| P2 有界真实执行 | 多源运行时与源池门禁、握手、跨家族评审与监督、终态/纠偏观察采集与 draft Lesson | 真实交付可复核；复盘引用真实来源，未核原因不升格为规则 |
| P3 持久协同 | Scheduler/恢复、Web 操作、增量入队、安全点插入、按范围检索经验 | 在途身份稳定；经验引用可追溯，撤回/不适用条目不默认注入 |
| P4 插件与项目接收 | 角色/插件管理、workflow-design 模板与多方评审发布、宿主插件与外部项目适配器接收、改进提案与独立离线评测 | 至少两种不同业务的隔离样例经适配器使用同一模板；不重复派发；候选不自评自激活，效果可与基线比较 |
| P5 可选受控优化 | 预授权范围内的有界试用、版本激活与撤回 | 配置预算/指标/停止条件齐备才启用；无实证改善不晋级，不扩大权限 |

最小试点选“一个文档/代码切片 → 跨家族独立评审 → 跨家族独立监督检出预置证据缺口 → 修复与独立复核 → 集成 owner 接收”，先在隔离样例仓库验证；接入外部业务仓库时先以只读 `observe` 模式核验快照与映射，再选择无共享外部副作用的有界隔离工作树切片推进，不以线上生产服务作为首个试点。

## 11. 必须可否决的验收

1. 同一任务重复触发及两个 coordinator 同时启动，只产生一个有效 claim；新配置不改变在途身份。
2. child 已启动而 coordinator 未登记完即退出，重启能识别旧 attempt，不再起第二个 writer。
3. lease 过期但旧进程仍活着，不抢同一树；迟到回执因 epoch 失配被拒。
4. 取消后无本 attempt 残留进程；不终止人工或其他会话的进程，不删除未提交工作。
5. CLI exit 0 但无要求产物、假 PASS 文本、review 缺席、review HEAD 陈旧都不能交付/接收。
6. 共享同一后端源池（`backend_pool` / `account_group`）的多个模型 profile 共用配额容量与频度权重；源池停用、模型不可用、usage unknown、认证过期均可明确阻断并解释原因。
7. Desktop 已认领时 CLI 不能同时派发；Desktop 离线不自动证明其工作树可回收。
8. 外部项目无关主线提交不触发全量重验，相关输入改变按 `GateAdapter` 支持的增量选择器只验受影响范围；所有领域状态仍由原项目权威入口写入。
9. 外部裁定阻断允许切换无依赖备用包；没有就绪任务不反复调用 LLM“继续”。
10. 工作机睡眠/重启后合并错过的 tick；路径含空格和中文、Windows 进程树及 stdin UTF-8 均实际验证。
11. 插件升级、权限策略变化及新增依赖只用于新 attempt；缺能力不降级成 unrestricted。
12. 运行库损坏或丢失时暂停自动写入，依据进程与仓库原证据恢复；不推断所有任务未开始而全量重派。
13. 独立监督席发现预置 blocking 后，受影响接收被阻止而无关切片继续；实现者伪造 resolved、缺席监督、过期输入意见均不能放行。
14. 同一监督输入只触发一次有效审查；并行意见追加不覆盖历史；纠错保留原文和反证链；换监督会话不重跑相同验证。
15. 人工权限等待、长工具执行、进程假活、无新进展和观测过期在监控中可区分；监控离线不显示全绿，不触发第二 writer。
16. why 的等待原因、下一调度和实际 Scheduler 决定一致；暂停仍可观察状态；定时与事件同时触发不重复执行；老任务不会因不断接收新任务永久饥饿。
17. 不改代码即可新增自定义角色并绑定模板槽位；角色改名不改变权限，循环依赖/缺失角色引用/不满足能力或独立性时拒绝派发；停用和配置变更不篡改在途 attempt。
18. 请求已发但未 ack、ack 后无评审结果、接收者错误、输入 revision 过期和重复 key 内容冲突均不能解锁下游；返工保留前一轮完整握手。
19. 数据库提交后文件发布失败，重启只补发同 ID 记录，不重复执行；current/STATUS revision 不一致明确显示 publication_pending，关键下游继续阻断。
20. 两棵业务 worktree 使用同一协作根；人工能从 STATUS 追到双方原件和证据；手改生成状态不会静默生效，决定文件必须经显式校验导入。
21. 新需求复用现有模板直接入队；插入 N 时仅改变显式依赖边，原版本可追溯；V 已运行时不能宣称当前实例已满足新增前置。
22. 并发配置变更通过 expected_revision 拒绝冲突；新插件不覆盖已有命名，升级不改变在途绑定，disable/drain 不丢失待处理握手。
23. 人工从 request 原文、patch、校验和结果追到新调度任务；模型曲解的需求可在应用前纠正，applied 不显示成业务完成。
24. Web、CLI、文件对同一 revision 展示一致；丢失 SSE/重复事件/重连不误显示完成；断线明确 stale，浏览器关闭不终止调度。
25. 普通用户不读 YAML 即可提交需求、预览新增节点、选择角色、看到握手阻断并处理本人有权决定的事项；所有操作可追到原文件与后端回执。
26. 图与任务列表语义相同，键盘可达，状态不只靠颜色区分；未应用节点、旧版本、未知状态与真实运行不能混淆。
27. 相同故障去重但不丢原始引用；hypothesis/draft 不能冒充已验证经验；运行时版本不匹配、撤回和相互冲突的知识不静默进入任务上下文。
28. 改进者不能修改评分器或自签结果；失败/退化候选不能激活；单次成功不宣称普遍提升，成本未知不算更省钱。
29. 知识与改进记录位于项目下，Web 能追到来源/适用范围/基线及结果；跨项目分享需要显式授权，密钥和私有宿主历史不自动采集。
30. 自动优化占用既有调度资源并有独立硬预算；权限/规则/核心代码变更进入正常工程审核；激活/撤回不改写在途 attempt 或历史证据。
31. 推荐方案引用可核验项目快照、模板与经验/社区依据；必要事实缺失不能生成假定已成立的可发布方案。同一通用模板经两种项目绑定运行，内核不含领域命令或固定宿主角色。
32. 少于两个独立审核身份、作者自审、同身份重复投票、缺必需席位、存在 blocking、票据版本过期或校验失败均不能发布；结构化配置入口也不能绕过此门槛。
33. 候选修改、相关项目约束漂移与并发基线冲突不能复用旧通过票；审核超时不视为接受。超过两轮仍有具名问题和有效修复/诊断依据时继续，目标及独立关闭未满足不能结案；同因失败无恢复依据不盲重跑，用户暂停或已配置资源限额触发时阻断相关派发。
34. 设计流程的引导模板可直接运行而不递归生成自身；候选不能修改审查自己的策略；Web 分开展示已评审、已发布、已激活和实例实际成功。
35. 更换执行者为 OpenCode 或其他已注册适配器时，保留角色和工作流合同；所需能力缺失、模型标识未解析或账号不可用时明确阻断，不改内核、不静默回退。
36. 模型建议引用当前清单快照与能力/评测出处；未知能力不冒充已验证，静态可选不冒充账号可用；用户确认的绑定不被清单刷新覆盖，在途 attempt 保持原配置。
37. 双击启动或过期 revision 启动只产生一次有效派发或被拒，不产生重复 run 或重复 writer。
38. 暂停竞态下，到达启动边界的已认领 claim 被 Scheduler 重新核验，不在暂停后无条件启动；在途 attempt 继续按安全点交付且全程可见。
39. 浏览器刷新与后端重启后暂停状态持久生效且无重复 writer；重启先对账旧 writer 再续作，断线不误判为暂停。
40. 继续开发时工作树/HEAD 或输入摘要变化触发重验；无原生会话恢复能力时明确「新会话接续」绑定旧交付/恢复包，不冒充原会话恢复；旧评审不套新 HEAD。
41. 自然语言探索保持只读：不运行测试、不安装依赖、不读私有账户或任意目录；画像事实/推断/未知分开，缺失来源与未知证据明确标记，不假设需求已授权执行。
42. 推荐未应用不改变配置、不启用不可用角色；额度不可用角色显示原因且不派发、不静默 fallback；在途 attempt 保持原绑定。
43. 交付、评审、合入或用户变更后，集成者在同一工作检查点提交状态更新；监督者可定位过时或矛盾项并跟踪处置，二者均不能直接改派生状态或代签监督阻断闭合。
44. 完成、取消、撤回、合并或被替代的项退出默认当前工作视图，仍能追溯原件、终态依据与承接义务；有效未闭合阻断不得随旧任务归档而消失。
45. 输入/HEAD 漂移使旧评审退出有效票数；过期观测显示 stale/unknown、owner 与复核条件。矛盾未对账或 publication_pending 不得驱动相关派发/接收；无关路径仍可继续。
46. 当前视图与交接摘要按同一 revision、WorkRef/事件去重，只携带有效当前工作及必要证据引用；重复心跳、旧失败与旧建议不无限累积或误计当前阻断，仍适用的旧约束不得单凭年龄丢弃。
47. 阶段职责模板仅按任务激活；作者审核自己产物或同 session 换角色计独立票，均不得放行接收。QA/审查修复后旧通过票失效，须对新候选独立复审；以旧票接收必须被拒绝。
48. 发布阶段只输出清单或沿既有授权；任何从上游 ship skill 获得的 push/merge/deploy 权限不得生效；上游只强制 eng 且 CEO/design 等信息性设置不能降低本仓两个独立审核者门槛。
49. 到期的真实义务在无内容变化时仍触发；模型判断吞掉必需事件、把 60 秒当模型调用周期、或新增第二套调度系统，均不得接收。
50. 停派期间仍监控并合并错过 tick；原生会话恢复未申报为 adapter 实际能力时不得冒充原会话恢复；固定逻辑核对不得当作永久上下文或无限会话预算。
51. 接收前从当前原件/HEAD/未闭合义务对账失败、存在有效 selector 增量证据却无依据全量重验、或同一事实引用被误计为独立审核票，均不得接收；旧状态退出当前视图却丢失未闭合义务承接，不得关闭。
52. 轻量判断节点不得接收/放行/关闭阻断、改权限、取消必需监督或改写当前状态；置信度被当作正确率或授权阈值、未知/失败/低置信被静默 fallback、外发失败丢条目，均视为违反合同。
53. 轻量判断未经影子记录与独立 holdout 三组对照（含高置信误判、缺失输入、超时）即接入正式流程，或质量/漏判/纠正/总成本/缓存/延迟未全部计入且无硬上限与停止门槛，不得晋级；公开合成性能数字不得作为收益承诺。
54. 轻量节点缺明确外发授权、批次缺失 ID 却声明完整成功、未知模型字段伪造为已知、跨模型/策略复用旧阈值批准、退化停用丢失未决义务，均不得激活或接收；停用后基线仍满足必需评审和监督。
55. 关键交流未在依赖动作前留存、必需原件或身份/候选不可核验、观测时间伪作发生时间、摘要冒充授权、无回复视为同意，均阻断受影响动作；不为补历史而抓取完整私有会话。
56. finding 不能沿稳定 ID 追到修复/验证/同候选独立复核，修复者或集成者代签关闭，原审核者参与修复却继续复核，承接未确认就隐藏旧阻断，或用旧票批准新输入，均不得关闭；原审核者未参与修复时可以复核自己提出的问题。
57. 正式依据只留临时目录，归档缺清单/摘要/身份版本/权限/policy/读回验证/未决承接/备份状态，脱敏件冒充完整原文，或本地提交冒充异机备份，均不能证明所需归档保证已满足。
58. 日志策略缺起算/期限/限额/权限/备份要求，未绑定 attempt，静默换 latest 或缩短旧记录期限，mtime 冒充终态、hold 到期自动解除、未配置 TTL 即开启 raw 采集，均不得执行；30 天只是本地诊断到期评估基线。
59. 尚有活跃读写/引用、未闭合/hold，或缺归档验证/备份/授权却清理，删除前未重查路径/摘要/版本/范围，跟随 junction 越界，或把 SQLite/outbox/Git 历史当日志清除，均须阻断受影响操作。
60. 清理意图未持久化、部分失败被记全成功、重试删除同路径的新对象、无法对账的缺失视为成功、副本/备份漏管、容量满即删除证据，均不通过；清理回执必须保留且不得被本批删除。
61. 敏感原件未限制访问/通知 owner/留下不泄露内容的更正链，缺权限仍对外发送，或人工临时流冒充长期档案、缺件仍接收、方案批准被当作删除/上传授权，均不通过。
62. 目标位置读回失败、摘要/关联链不符、恢复不完整、所需备份未验证却发布成功或删除源件，均须保留来源并暴露失败/unknown；恢复归档不得重跑模型或生成第二状态权威，本地归档与备份状态必须分别举证。

## 12. 评审点与后续吸收

推荐确认三个相互关联的决定：小型独立工具加薄插件的产品边界；原项目任务/证据继续为权威；首版先只读纵向贯通再开启真实调度。语言和目录选择是实现建议，P0 可用复用证据修正。

仓库初始化已获授权；各实现切片仍需形成可执行计划并完成相应设计评审。通用实现由本仓维护，各外部业务项目的接入规则与领域判据仍由各自仓库及项目适配器维护；若提取通用 ACP 传输层，则由独立迁移变更同步共享内核架构与现有消费者，不在协调工具初始化时修改外部项目既有角色表、研究平台权限或宿主自动化设置。

社区资料随版本变化。尤其 OMA/OmO 的名称和宿主变化、DSH preview 接口、Claude session 调度语义均需固定版本核对。[Claude 调度文档](https://code.claude.com/docs/en/scheduled-tasks)明确区分 session 内任务、Desktop 任务与云端 routines；不能把一种载体的恢复能力外推给另一种。

## 13. 研究来源与当前交付边界

本设计提炼自多 Agent 工程协作实践与公开社区调研，保留通用可复用结论、出处及未验证边界。具体业务项目路径、账户与工作机配置由用户通过策略与适配器显式绑定，不作为本工具的安装依赖。调研来源摘要见 [导入记录](research/design-import.json)。

当前代码树包含六层 **218** 个 `agent_coop/*.py` 模块与 **18** 个统一 CLI 子命令（新增三层配置管理与选路影响预览 `config`、外部仓库零侵入挂载 `onboard`、本地 HTTP+SSE 多泳道依赖转换交互式可视化与配置控制台 `dashboard`（零硬编码按项目业务工作流/配置/架构分层/仓库业务目录动态生成泳道依赖转换 SVG 画布、Semantic Passport 节点透视及可选 Archify workflow v2 离线编译桥接）、双帧标准 `stdio` MCP 服务 `mcp` 及零依赖 `pyproject.toml` 分发契约），通过 `python -m agent_coop verify` 统一驱动自动化测试与仓内 `coordination/doc-governance-policy.json` 文档自举真值审计，并已在真实多源无头运行时上完成客观能力探测、可配置源池停用门禁与开启恢复（`pool-gate`）、源池使用频度权重配比、无头防挂起进程树看门狗（`watched-exec`）、Win32 NTFS WAL 波次并行及跨家族旗舰四审双监自举；各切片精确合入状态以及长驻后台守护 Scheduler、完整通用 RuntimeAdapter/ProjectAdapter 插件与交互式 Web 控制台的后续计划统一由 [实施路线](roadmap.md) 维护，产品设计、有界组件合入与完整平台发布分别举证。
