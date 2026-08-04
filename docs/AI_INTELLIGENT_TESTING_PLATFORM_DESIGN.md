# TestHub AI 智能测试平台完整设计方案（单一事实源）

> 文档性质：产品需求、总体设计、详细设计、实施计划、验收标准和 AI 开发上下文协议的单一事实源（SSOT）  
> 文档版本：1.11.7
> 基线日期：2026-07-17  
> 适用仓库：TestHub（Django 4.2 + Vue 3 + Playwright）  
> 当前状态：M0 与平台底座、WP-103、WP-201 已完成；现有 Route 已安全激活但 production facade、Browser production caller 与全部平台 flags 继续关闭。WP-202 action 1～9 已完成；action 9 已交付默认关闭的独立read/write二级门闩、显式gated projection wiring、strict safe search API、单stage零LLM/tool AIRun与RetrievalTrace、WP-303最多80个text-free授权候选seam，以及默认dry-run的backfill/shadow/cutover/rollback/retire控制面和命令。定向15/15、受影响矩阵115/115、Qdrant/projection相关117通过/1个既有条件跳过，默认/本地check与migration drift通过。真实Qdrant/Ollama/reranker/socket/network调用、alias mutation、rollout/retention apply和credential读取均为0，无migration或`knowledge.0003`。参数探测仍未开始；下一动作是action 10完整专项、真实MySQL、受控synthetic capability、容量/回填/rollback与受影响回归验收，验收不授权生产flag activation
> 维护规则：任何实现若与本文冲突，必须先修改本文并记录决策，再修改代码；聊天记录、临时提示词和口头约定不能覆盖本文。

---

## 0. 如何使用本文

本文不是概念性建议，而是后续开发的执行基线。第一次参与本项目的人或 AI 必须完整阅读全文；后续会话在已有实施记录基础上至少重读核心治理章节和本工作包相关章节。每个开发会话都必须先执行以下启动协议：

本项目同时维护一个短小的可变检查点文件 `docs/AI_IMPLEMENTATION_STATE.md`。本文仍是唯一规范性设计 SSOT；状态文件只记录 active WP、已验证事实、blocker、测试和下一步，不能覆盖本文。电脑关机、进程退出、对话过长发生上下文压缩或开启新对话时，必须先读取状态文件，再按其 `design_version` 读取本文。

1. 完整读取 `docs/AI_IMPLEMENTATION_STATE.md`；重读本文的第 0、1、2、3、14、18、19、20 节及当前工作包引用章节；首次参与者必须读本文全文。
2. 在“第 20 节实施台账”中找到唯一一个 `IN_PROGRESS` 工作包；若没有，则按依赖顺序选择下一个 `READY` 工作包。
3. 阅读工作包涉及的接口契约、数据模型、测试和验收标准，不得只根据工作包标题猜测实现。
4. 开发前记录本次变更的工作包 ID、目标、输入、影响文件和验证命令。
5. 开发完成、准备关机、长任务暂停或上下文可能压缩前，先更新状态文件，再同步本文第 20.5 节的工作包状态、验证证据、设计偏差和未决问题。没有测试证据不得标记 `DONE`。
6. 新需求先进入“第 21 节变更控制”，完成影响分析和架构决策记录（ADR），再进入代码。

为了避免上下文丢失，运行时 AI 同样不得依赖聊天历史作为唯一记忆。每次分析、生成、编译、执行和探索都必须持久化 `Run`、`ContextBundle`、`RetrievalTrace`、输入/输出版本、模型/提示词/Schema 版本和证据引用；任何阶段均可从持久化检查点恢复。

### 0.1 规范词

- “必须”：功能正确性、安全性或可恢复性的硬约束。
- “应该”：默认执行，只有记录 ADR 后才能偏离。
- “可以”：可选增强，不影响基线验收。
- “来源证据”：可以回溯到原文版本、段落/表格/评论、URL 和时间的内容。
- “有界全路径”：在明确的环境、账户、入口、操作白名单、深度、数据和时间预算内，对已发现状态的可执行动作完成遍历；不声称覆盖无限动态系统的所有理论路径。

### 0.2 文档内关键标识

- `DEC-*`：已经确定的架构决策。
- `FR-*`：功能需求。
- `NFR-*`：非功能需求。
- `WP-*`：实施工作包。
- `AC-*`：验收标准。
- `OPEN-*`：需要用户确认但已有默认值、不会阻塞本文设计的参数。

---

## 1. 目标、范围与成功标准

### 1.1 产品目标

在现有 TestHub 中建设一个可追溯、可恢复、可评估的 AI 智能测试闭环：

```text
多源需求/用例/Bug
        ↓
版本化知识库 + 领域知识图谱
        ↓
需求理解、关联功能检索、覆盖分析
        ↓
可追溯测试用例
        ↓
被测系统状态/路径图谱
        ↓
结构化执行计划 → Playwright 确定性执行
        ↓
结果、证据、缺陷、覆盖反馈
        ↓
风险驱动探索测试与知识回流
```

### 1.2 对原始五项需求的正式化

| ID | 正式需求 | 交付结果 |
|---|---|---|
| FR-1 | 支持手动上传、Confluence、Jira 等来源的增量采集，构建带版本、权限和证据的知识库/知识图谱 | 数据源管理、同步任务、文档解析、混合向量索引、Neo4j 领域图谱、搜索与证据页 |
| FR-2 | AI 分析当前需求，从知识库与图谱检索关联功能、历史需求、用例、Bug、规则和流程，生成并评审测试用例 | 需求工作台、GraphRAG 检索、覆盖矩阵、结构化用例、隔离审查、人工采纳 |
| FR-3 | 用 Playwright 探索被测 Web 系统，形成节点—边状态逻辑图，执行有界全路径遍历并存入 Neo4j | 爬取配置、登录会话、安全策略、状态指纹、前沿队列、图谱可视化、覆盖与恢复 |
| FR-4 | 根据测试用例，联合语义/向量/图谱/UI 路径检索，把业务步骤编译成可校验的浏览器操作并自动执行 | 测试意图 IR、元素绑定、路径规划、执行计划、Playwright Worker、自愈建议、证据报告 |
| FR-5 | 根据知识、风险和未覆盖图谱开展探索测试，形成可重放发现 | 探索任务书、覆盖引导策略、自动预言机、缺陷去重、最小复现、Jira 草稿/回流 |

### 1.3 明确不做或不承诺的内容

1. 不承诺对任意动态 Web 系统进行数学意义上的“所有路径”遍历。循环、无限数据、时间相关状态、权限组合和第三方页面使其不可判定。系统交付的是可配置、可度量、可恢复的“有界全路径”。
2. 不让 LLM 在生产环境中直接执行任意代码、任意 Cypher、任意网络请求或无审批的破坏性操作。
3. 不把向量相似度当作事实正确性；任何生成结论必须有证据、规则校验或明确标为假设。
4. 不自动修改失败用例的预期结果来让执行通过。
5. 第一阶段只覆盖 Web UI。APP 自动化和 API 自动化可复用知识与编排层，但不在本期自动探索主链路中。
6. 不一次性重写现有 `requirement_analysis` 和 `ui_automation`。采用兼容接口、适配器和可回滚迁移。

### 1.4 产品级成功标准

- 任一生成用例都能追溯到需求/规则/Bug/页面路径的具体版本和证据片段。
- 同一输入、知识快照、模型/提示词版本和随机参数能够重放；模型非确定性差异有记录。
- 需求变更后，能计算受影响功能、用例、UI 路径和历史缺陷，不做全库盲目重生成。
- 浏览器执行失败时，能区分产品缺陷、定位失效、环境故障、测试数据问题和模型规划问题。
- 探索发现只有经过确定性重放和证据校验后才成为正式缺陷候选。
- 任何长任务都能暂停、取消、超时、重试、续跑，且不会因重复投递产生重复数据。

---

## 2. 仓库现状与演进策略

### 2.1 已有能力

当前仓库已经包含：

- Django 4.2、DRF、Celery、Redis、Channels；主业务数据库为 MySQL。
- Vue 3、Vite、Element Plus、Pinia。
- `apps.requirement_analysis`：文档上传/解析、需求分析、AI 用例生成、多模型配置。
- `apps.ui_automation`：Playwright/Selenium 执行、元素库、用例/套件/记录、Browser Use AI 模式。
- `UIPageGraph`、`UIPageNode`、`UIPageElement`、`UIPageEdge` 及约 6000 行的页面图谱爬取服务，已有状态去重、队列、覆盖度、暂停/恢复、路径规划和 AI 用例上下文。
- AI 用例生成 Skill、模块路由、外部 MCP 上下文和用例 JSON 修复/校验逻辑。

现有能力是本方案的迁移起点，但目前主要缺口是：

- 缺少 Confluence/Jira 增量同步、来源 ACL、内容版本、删除传播和统一知识生命周期。
- 页面/需求检索主要依赖关键词和大段 prompt 拼接，缺少标准化混合检索、重排与检索评估。
- 缺少 Neo4j 领域图谱和 UI 图谱主存储，关系库承担了不适合的图遍历职责。
- 缺少贯通“来源→事实→需求→用例→执行→缺陷”的稳定 ID、证据链和变更影响分析。
- LLM 调用、上下文、提示词、输出 Schema、成本和可恢复状态尚未统一治理。
- 现有 `apps/ui_automation/views.py` 和 `page_graph_service.py` 体积过大，新增逻辑必须模块化，不能继续集中堆叠。

### 2.2 演进原则

- `DEC-001`：保留 MySQL 为业务事务与控制面的事实源；不把用户、权限、任务状态和审批迁到 Neo4j。
- `DEC-002`：Neo4j 成为领域关系图和 UI 状态路径图的主查询存储；通过事务 Outbox 同步，不做请求内 MySQL + Neo4j 双写。
- `DEC-003`：Qdrant 成为知识片段的密集 + 稀疏混合向量存储；MySQL 仅保存片段元数据/状态，Neo4j 保存实体关系，不把三类负载强塞进同一数据库。
- `DEC-004`：沿用 Python Playwright 异步库作为主执行引擎。Playwright CLI 只用于安装浏览器、诊断和人工 codegen，不作为服务端编排协议。
- `DEC-005`：LLM 负责理解、候选生成、审查和受限修复；图算法、权限、去重、Schema 校验、路径执行、断言和安全策略由确定性代码完成。
- `DEC-006`：所有新外部 ID 使用 UUIDv7；兼容现有自增 ID，并通过 `legacy_ref`/`external_ref` 映射。
- `DEC-007`：先建立离线评测集再决定模型路由。当前基线所有生成、审查、规划和探索角色都使用公司内部 GPT-5.6；审查必须使用独立上下文/提示词/Run，Claude Opus 4.6 仅作为以后可选的异构 challenger/A-B，不是交付依赖。
- `DEC-008`：GraphRAG 采用“显式领域本体 + 本地子图检索 + 可选社区摘要”，不直接用 LLM 对全量文本自由生成不可治理的图。
- `DEC-009`：dense embedding 默认复用本机 Ollama `qwen3-embedding:0.6b`（已验证 1024 维）；精确词项使用独立 `lexical-v1` sparse encoder，相关性精排使用独立 reranker，三者不能混为一个模型能力。
- `DEC-010`：容量按大型知识库设计，初始支持至少 1 万条测试用例并为 10 万～100 万 chunk 留出分片、磁盘向量、批处理和重建能力，不以内存一次加载全库。
- `DEC-011`：被测环境是用户独占、允许全量测试写操作，但模型仍不能绕过动作策略；对外邮件、短信、Webhook、支付等环境外副作用必须单独 allowlist。
- `DEC-012`：首批知识源严格限定 Jira `PIMC` 与 Confluence `P331` 根页面 `66978175`；默认空白名单，禁止因 PAT 可访问 385 个项目而全量采集。
- `DEC-013`：Jira PIMC 使用有效许可的 SynapseRT/Go2Group Synapse 测试管理插件，新增独立只读 `SynapseRTAdapter` 采集套件、步骤、计划、周期、运行、需求/缺陷关系；不得调用插件的写入、执行或 AI 生成 endpoint。
- `DEC-014`（已被 DEC-015 取代）：原约定为仅使用 SVN，不双重提交同一工作包。
- `DEC-015`：SVN 是权威主线，Git 是同步镜像；`.env` 必须同时由 `svn:ignore` 和 `.gitignore` 排除。每个工作包先进行路径级 SVN 提交，再以相同 WP ID 进行路径级 Git 提交并记录 revision/hash；禁止全工作树暂存或夹带用户已有改动，任一侧失败必须记录 divergence 并恢复同步。
- `DEC-016`：`WP-102` 采用一个返回 Python 标准库 `uuid.UUID` 的 UUIDv7 项目包装函数；保留通用 `Project` 的整数主键并增加兼容 `uid`。二进制产物使用不可变 `ArtifactManifest v1` 与 Django Storage adapter，不新增 manifest 表；`SecretRef` 只保存引用元数据，禁止保存原值或密文；派生存储使用事务内 enqueue、聚合内严格顺序、租约、dead letter 和 reconciliation 的 Projection Outbox。该基础设施默认 inert，`WP-102` 不注册真实 Qdrant/Neo4j/Vault handler、不访问外部服务，也不自动调度投影。
- `DEC-017`：`WP-103` 采用统一、持久化且默认 inert 的 AIRun/Stage/Transition、ContextBundle/RetrievalTrace、immutable PromptVersion、LLMModelRoute 与 LLMInvocation 治理核心；供应商只通过受信 endpoint registry、SecretRef 和 provider-neutral Gateway 访问。旧调用通过双门闩及闭集 caller allowlist 渐进接入，不做按请求明文 fallback；migration 不读取、复制、记录或输出旧 secret。内部 GPT 是基线 adapter，Claude 仅显式批准后的可选扩展，Dify 保持 external workflow 而不是 LLM provider。精确 Schema、状态机、错误/恢复、迁移与 rollout 以第 4.7、18.10 节为准。
- `DEC-018`：`WP-201` 采用不可变 KnowledgeArtifact/ArtifactRevision、确定性 KnowledgeChunk、安全隔离 quarantine 与 CAS/lease/checkpoint 可恢复 IngestionJob；Revision 身份由原始内容哈希和 processing profile 哈希共同决定，current revision 仅在完整 chunk 集提交的短事务中切换。`SourceSyncCursor` 随 WP-201 建立通用 inert Schema，远端 writer 留给连接器；上传必须流式限界、服务端 MIME/容器/病毒检查 fail closed，解析器只接收已验证 ArtifactManifest/stream。精确字段、闭集、事务、API、migration、rollout/rollback 以第 4.8、18.11 节为准。
- `DEC-019`：`WP-202` 使用 Qdrant named dense+sparse collection、稳定 alias、由完整 Chunk SHA-256 确定性派生且逐点防碰撞的 UUIDv8 point identity、冻结兼容性/IDF snapshot 和 application-side RRF；所有召回强制 Project/ACL/current/status filter，并在返回正文前用 MySQL 再授权。Qdrant projection 复用有序 Outbox，以 staged→ready、幂等 batch、可推导 resume、reconciliation 与独立 read/write 二级门闩恢复；模型/编码器不兼容变更必须建新 physical collection、回填、黄金/影子验证和 alias 切换。`WP-202` 只交付安全 vector retrieval seam；query planning、MySQL/Neo4j 多路召回、图扩展和最终 ContextBundle 属于 `WP-303`。精确契约以第 4.9、18.12 节为准。

### 2.3 与现有模型的兼容

| 现有能力 | 处理方式 |
|---|---|
| `RequirementDocument` | 保留 API；上传后创建/关联新的 `KnowledgeArtifact` 和 `ArtifactRevision` |
| `BusinessRequirement` | 作为业务展示模型保留；增加稳定 `uid`、版本、证据、图谱同步字段或建立一对一映射 |
| `GeneratedTestCase` / `TestCase` | 保留采纳流程；新增不可变 `TestCaseVersion` 和证据/覆盖关联 |
| `AIModelConfig` | 迁移为统一 LLM Gateway 配置的兼容视图；API Key 改为外部 `SecretRef`，不是数据库加密值 |
| SQL 页面图四表 | 迁移期双读校验；控制面继续保留 `UIPageGraph`，节点/边通过 Outbox 写 Neo4j，切换后 SQL 明细只读或归档 |
| 现有页面图爬取 | 拆为 `crawl/` 子包并复用成熟逻辑，补充 Neo4j、状态指纹 v2、隔离回放、安全和可观测性 |
| 现有 AI 用例 Skill/MCP | 作为检索源之一，不再把大段内容无差别塞入 prompt；统一进入 `ContextBundle` |
| Selenium | 作为遗留执行器保留，但新智能编译、自愈和探索只保证 Playwright |

---

## 3. 总体架构与技术栈

### 3.1 逻辑架构

```mermaid
flowchart LR
    U[Vue 3 工作台] --> API[Django DRF / Channels]
    API --> MYSQL[(MySQL<br/>事务/权限/版本/任务)]
    API --> REDIS[(Redis<br/>队列/锁/短期缓存)]
    API --> OBJ[(MinIO/S3 或 media<br/>原文/截图/Trace/视频)]
    subgraph Workers[异步 Worker]
      ING[采集与解析 Worker]
      KG[实体抽取/图同步 Worker]
      AI[AI 编排 Worker]
      BW[隔离 Browser Worker]
    end
    API --> Workers
    ING --> CONF[Confluence]
    ING --> JIRA[Jira]
    ING --> OBJ
    ING --> VDB[(Qdrant<br/>Dense + Sparse)]
    KG --> NEO[(Neo4j<br/>领域图 + UI 状态图)]
    AI --> GW[LLM Gateway]
    GW --> GPT[GPT-5.6]
    GW --> CLAUDE[Claude Opus 4.6]
    AI --> VDB
    AI --> NEO
    BW --> SUT[被测系统]
    BW --> NEO
    BW --> OBJ
    Workers --> MYSQL
```

### 3.2 运行时闭环

```mermaid
sequenceDiagram
    participant User as 用户/触发器
    participant Orchestrator as AI Orchestrator
    participant Retrieval as Hybrid Retrieval
    participant KG as Neo4j
    participant LLM as GPT/Claude
    participant Compiler as Plan Compiler
    participant Runner as Playwright Worker
    User->>Orchestrator: 当前需求/用例/探索目标
    Orchestrator->>Retrieval: 查询计划 + 项目/ACL/版本过滤
    Retrieval->>KG: 实体、影响关系、UI 路径子图
    Retrieval-->>Orchestrator: 有引用的 ContextBundle
    Orchestrator->>LLM: 结构化任务 + 证据 + JSON Schema
    LLM-->>Orchestrator: 分析/用例/候选操作
    Orchestrator->>Compiler: 业务步骤 + UI 图 + 元素候选
    Compiler-->>Orchestrator: 可校验执行计划或阻塞问题
    Orchestrator->>Runner: 已审批计划 + 安全策略
    Runner->>Runner: 确定性执行与有限自愈
    Runner-->>Orchestrator: 结果、Trace、截图、网络/控制台证据
    Orchestrator->>KG: 覆盖/执行/缺陷关系回流
```

### 3.3 推荐技术栈

| 层 | 默认技术 | 选择原因 | 备选/限制 |
|---|---|---|---|
| Web/API | 现有 Django 4.2 + DRF + Channels | 最大化复用权限、项目、用例和前端接口 | 后期可升级 Django，但不作为本项目先决条件 |
| 异步任务 | Celery + Redis，按 `ingestion/ai/graph/browser` 分队列 | 已有依赖；支持重试、隔离并发和任务路由 | Browser 长任务必须独立 Worker，不能占用 API 进程 |
| 事务数据 | MySQL 8 | 现有主库，适合审批、状态、配置 | 不承担向量相似检索和深图遍历 |
| 对象存储 | 开发期现有 `media`；生产 MinIO/S3 | 原文、附件、DOM、截图、视频、Trace 体积大 | 数据库只保存 URI、hash、类型、大小 |
| 向量/稀疏检索 | Qdrant（named dense + sparse vectors） | 与 MySQL 解耦，payload ACL 过滤，适合混合检索 | 小规模 PoC 可用 Neo4j vector index，但不是生产基线 |
| 知识/UI 图谱 | 用户已部署的 Neo4j 5.x | 属性图、路径规划、影响分析、图可视化成熟 | 所有查询必须参数化并经过项目/ACL 约束 |
| 文档解析 | Docling 为主；`pypdf`、`python-docx`、BeautifulSoup/lxml 为兜底 | 保留标题、表格、列表和页码等结构 | 扫描件增加 PaddleOCR；失败原文进入人工处理队列 |
| Confluence/Jira | Atlassian REST API v2/v3 适配器；OAuth/PAT/Basic 由部署类型决定 | 支持版本、评论、附件、JQL/CQL 和增量游标 | Cloud 与 Data Center 差异由连接器封装 |
| Embedding | 默认复用本机 Ollama `qwen3-embedding:0.6b`，实际验证输出 dense 1024；lexical sparse 由独立确定性编码器生成 | 已部署、中文/英文可用、595.78M Q8_0，避免新增 dense 推理服务 | 用黄金集与本机 `qwen3-embedding:latest`/BGE-M3 A/B；切换模型必须新 collection |
| Reranker | `BAAI/bge-reranker-v2-m3` 独立服务 | 用较小成本提高 top-k 精度 | 超时降级到 RRF，不阻塞主流程 |
| LLM | 默认公司内部 GPT-5.6，经统一 Gateway；Claude Opus 4.6 可选 | 同一 GPT 按角色隔离上下文/提示词/Run，结构化输出并可替换 | 实际 API 型号/上下文上限从配置读取；不依赖 Claude 才能验收 |
| 浏览器 | Playwright Python async API + Chromium 为基线 | 与现有 Python服务兼容；自动等待、Trace、网络/控制台事件完善 | Firefox/WebKit 用于兼容性矩阵；Browser Use 仅用于隔离探索候选 |
| Schema | Pydantic 2 + JSON Schema | LLM 输出与 API/持久化共用契约 | Schema 版本必须随 Run 保存 |
| 观测 | OpenTelemetry + Prometheus/Grafana + 结构化日志 | 贯通 API、Celery、LLM、检索和浏览器执行 | 初期至少实现 trace_id、run_id、指标导出 |
| 密钥 | `SecretRef`；开发期解析进程环境引用，生产接 Vault/KMS provider | `SecretRef` 不保存原值或密文；禁止 API Key、Jira Token、密码和 storage state 进入普通数据库字段/日志 | 既有明文字段渐进迁移；若未来需要应用内 Fernet/AES-GCM provider，必须另立 ADR 和外部 master key 契约 |

### 3.4 为什么不能只用 GPT/Claude 组建知识库

GPT-5.6 和 Claude Opus 4.6 是推理/生成模型，不应承担每个片段的长期向量索引工作。正确分工是：

- 专用 embedding 模型完成高吞吐、稳定、可重建的向量化；本项目默认使用已验证的 Ollama `qwen3-embedding:0.6b`。
- 确定性解析器保留原文结构和版本。
- GPT-5.6 从证据中抽取标准化实体、规则和关系，生成测试设计。
- GPT-5.6 reviewer 以隔离的审查提示词和只读候选上下文检查遗漏、矛盾、不可执行步骤和探索风险；可选 Claude challenger 用于评测多样性，不改变硬校验优先级。
- Qwen3 Embedding 只产生 dense vector；Jira key、字段名、精确错误文本和中文词项仍由版本化 lexical sparse encoder 召回，相关性精排仍由独立 reranker 完成。
- 只有低置信度的实体合并、矛盾裁决和复杂跨文档关系才调用强 LLM；普通更新走 hash、规则和 embedding。

### 3.5 模型角色默认路由

| 角色 | 默认模型 | 温度建议 | 输出方式 | 降级 |
|---|---|---:|---|---|
| query_planner | GPT-5.6 | 0.0 | JSON Schema | 规则分词 + 原查询 |
| knowledge_extractor | GPT-5.6 | 0.0 | JSON Schema，分片执行 | 保存片段并标记待抽取 |
| requirement_analyst | GPT-5.6 | 0.1 | JSON Schema + 引用 | 阻塞生成，不输出无证据事实 |
| testcase_designer | GPT-5.6 | 0.2 | `TestCaseSet v1` | 可切换 Claude 进行 A/B |
| testcase_reviewer | GPT-5.6（独立 reviewer Run） | 0.0 | `ReviewReport v1` | 可选 Claude challenger；确定性 validator 始终执行 |
| execution_planner | GPT-5.6 | 0.0 | `TestIntentIR v1` | 规则编译可明确映射的步骤 |
| runtime_repair | GPT-5.6（按需视觉） | 0.0 | 候选列表，不能直接操作 | 确定性定位器降级后阻塞 |
| exploration_charter | GPT-5.6 | 0.2 | `ExplorationCharter v1` | 规则模板生成最小 Charter |
| finding_triage | GPT-5.6 | 0.0 | 分类/解释，最终由规则和重放确认 | 规则签名去重 |

模型路由必须由评测结果驱动。任一型号升级先在黄金集影子运行，比较检索引用正确率、Schema 合法率、用例覆盖、执行成功和成本，达到第 17 节门槛后才能切换默认别名。

当前仓库实测状态：`writer` 和 `reviewer` 都配置为公司内部 `gpt-5.6-sol`。该配置即为正式基线，不再把 Claude 作为 M2 验收前置。为了减少同模型自我认同，reviewer 不读取 generator 的思考过程，只读取同一固化证据、候选用例和审查 rubric；使用独立 PromptVersion、低温度、独立 AIRun，并由引用/Schema/覆盖/安全 validator 作最终硬门槛。未来增加 Claude 只能作为 challenger 提升多样性，不能替代这些约束。

---

## 4. 统一领域模型与标识体系

### 4.1 三类存储的职责边界

| 数据 | MySQL | Qdrant | Neo4j | 对象存储 |
|---|---:|---:|---:|---:|
| 用户、项目、权限、审批 | 主存 | 否 | 仅投影 `project_id` | 否 |
| 数据源配置、同步游标、任务状态 | 主存 | 否 | 否 | 否 |
| 原始文件、附件、截图、Trace | 元数据 | 否 | URI/摘要 | 主存 |
| 文档版本、片段元数据 | 主存 | 检索副本 | 文档/段落实体投影 | 正文快照 |
| dense/sparse vector | 否 | 主存，可重建 | 否 | 否 |
| 需求、规则、功能、流程关系 | 业务映射/版本 | 文本检索 | 图查询主存 | 证据快照 |
| UI 页面状态、元素、动作边 | 爬取控制/摘要 | 语义文本索引 | 图查询主存 | DOM/截图 |
| 用例/执行/发现 | 主业务记录 | 可检索摘要 | 可追溯投影 | 执行证据 |

Qdrant 和 Neo4j 都是可由 MySQL 元数据 + 对象存储原文重建的派生存储；MySQL 业务记录和原始证据不可因重建而改变。

### 4.2 稳定 ID 与版本规则

- UUIDv7 的稳定代码入口是 `apps.core.identifiers.generate_uuid7`，内部只调用 `uuid_extensions.uuid7`，返回 Python 标准库 `uuid.UUID`；业务代码和 migration 不得直接依赖第三方模块名，也不得在依赖缺失/异常时回退 UUIDv4。
- 新聚合根 ID：Django 使用 `UUIDField(primary_key=True, default=generate_uuid7, editable=False)`，API 使用小写、带连字符的 36 字符 canonical UUIDv7，字段统一命名为 `uid`。任何允许客户端提交 UID 的边界必须解析并验证 `version == 7`；UUIDv4 或非 canonical 表示拒绝。
- 通用 `Project` 是兼容例外：保留现有整数 `id` 主键、旧 URL 和外键，新增唯一、不可变、服务端生成的 `uid`，具体扩展/backfill/收紧顺序见第 4.6.2、4.6.7 节。`WP-102` 不为其他遗留模型批量补 UID。
- UUIDv7 的时间位只用于分布和近似排序，不是可信时间、权限或完整性证据；跨进程业务排序和审计仍使用 UTC `created_at` 与显式 sequence。
- 来源对象业务键：`source_uid + external_id`，例如 Confluence page ID、Jira issue key。
- 每个处理身份创建不可变 `revision_uid`；同一 artifact 内只有 `raw_content_hash + processing_profile_hash` 均相同才幂等复用，安全/解析/规范化/切片/DLP/tokenizer profile 改变时允许同一原文产生新 revision，精确公式见第 4.8.5 节。
- 片段 ID 不使用字符串拼接；按第 4.8.6 节对含 `revision_uid/chunk_kind/structural_path/search_text_sha256` 的 exact canonical JSON 计算 SHA-256，同一版本可逐字节幂等重建。
- 图节点 `uid` 不因标题变化而变化；无法确定同一实体时新建候选，不做破坏性合并。
- 所有引用使用 `uid + version`，禁止仅以可变名称关联。
- 时间使用 UTC 存储，API 按 `Asia/Shanghai` 展示。

### 4.3 MySQL 新增核心模型

以下是逻辑模型；实现时按仓库规范拆分 migration，不要求单个 migration 一次创建全部表。

| 模型 | 核心字段 | 说明 |
|---|---|---|
| `KnowledgeSource` | `uid, project, source_type, source_key, display_name, status, base_url, auth_ref, scope_config, sync_policy, config_hash/version` | `upload/confluence/jira/mcp`；项目内稳定业务键与 CAS 配置 |
| `SourceSyncCursor` | `uid, project, source, cursor_schema_version, cursor/hash, etag_hash, last_remote_updated_at, last_success_at, version` | WP-201 建通用 inert Schema；连接器才实现 writer |
| `KnowledgeArtifact` | `uid, project, source, external_id/hash, artifact_kind, title, canonical_url, status, acl_mode/snapshot/hash, current_revision, next_revision_number` | 文档、页面、Issue、用例、Bug 的逻辑对象 |
| `ArtifactRevision` | `uid, project, artifact, revision_number, raw_content_hash, processing_profile_hash, identity_hash, raw/parsed manifest, processing versions, chunk_set_hash, status` | 不可变处理版本；current 指针只在 chunks 完整提交后切换 |
| `KnowledgeChunk` | `uid, project, revision, ordinal, parent_uid, chunk_kind, structural_path/hash, DLP-processed text/hash, token_count, locator, attributes, derived` | 确定性可回溯片段；不在 WP-201 保存 Qdrant point ID |
| `IngestionJob` | `uid, project/source, artifact/revision, requested_by, job_type/status/stage, version, fingerprint/idempotency digest, retry/lease, checkpoint/stats, quarantine manifest, safe error` | 可重试、可暂停/取消、可续跑的 ingestion 控制面 |
| `ExtractionReviewItem` | `uid, revision_uid, candidate_type, candidate_json, confidence, status, reviewer_id` | 低置信度实体/冲突人工队列 |
| `ProjectionAggregateCursor` / `ProjectionOutboxEvent` | cursor 保存 `project, target, aggregate_type, aggregate_uid, next_sequence, last_completed_sequence`；event 保存 `uid, cursor, causation_uid, event_type, schema_version, payload/hash, idempotency_key, sequence, status, retry/lease/dead-letter` | MySQL 提交后异步写 Neo4j/Qdrant/对象派生索引；一个目标一条事件，完整 Schema/状态机见第 4.6.5 节 |
| `AIRun` / `AIRunStage` / `AIRunTransition` | Run 保存 immutable input/workflow identity、CAS version、current stage 和安全 checkpoint；Stage 保存幂等键、attempt/lease/output；Transition 是 append-only 状态证据 | 所有 AI 工作流的统一恢复、并发和审计记录；精确字段见第 4.7.3～4.7.5 节 |
| `ContextBundle` | `uid, run/stage, retrieval_trace, schema/bundle type, snapshot/content/DLP hashes, content artifact, token_count, truncation_report` | 固化实际提供给模型的最小上下文；正文只在受控 artifact |
| `RetrievalTrace` | `uid, run/stage, schema_version, query/filter/trace hashes, query/trace artifacts, counts, latency, degraded_reason` | 可解释、可离线评估的检索轨迹；大候选列表不进普通 JSON/log |
| `PromptVersion` | `uid, scope/project, role/name/semantic_version, template/schema/tool-policy hashes, lifecycle/active slot, evaluation artifact` | 模板内容不可变；激活需评测且每 scope/role/name 只有一个 active |
| `LLMModelRoute` | `uid, scope/project, role/provider/endpoint/model, SecretRef, capability/price/parameter snapshot, fallback, route hash, lifecycle/active slot` | 只引用受信 endpoint alias 与 SecretRef，不保存 URL/API Key 原值 |
| `LLMInvocation` | `uid, run/stage, request group/kind/attempt, PromptVersion/route/context, request/response/output hashes/artifacts, usage/cost/request ID, safe error` | 每个供应商尝试的可恢复 result record；不把 provider error body 写数据库/日志 |
| `TestCaseVersion` | `uid, testcase_id, version, structured_body, evidence_refs, coverage_refs, status` | 采纳后不可变版本 |
| `ExecutionPlan` | `uid, testcase_version_uid, plan_version, graph_snapshot_uid, body, binding_score, approval_status` | 编译后的确定性计划 |
| `BrowserRun` | `uid, plan_uid/crawl_uid, worker_id, status, environment_snapshot, artifact_manifest` | 浏览器运行与证据清单 |
| `ExplorationCampaign` | `uid, project_id, charter, budget, safety_profile, status, checkpoint` | 探索任务 |
| `Finding` | `uid, campaign_uid, signature, severity, title, evidence, replay_status, jira_key` | 探索发现/缺陷候选 |

上述知识六模型的实现以第 4.8 节为精确契约；本表只是全局索引，若字段摘要与第 4.8 节不一致，以第 4.8 节为准。

### 4.4 项目映射

仓库中通用 `Project` 与 UI 自动化 `UiProject` 是两个边界。第一阶段新增 `ProjectResourceBinding`：

```text
ProjectResourceBinding
- uid
- project_id                 # 通用项目
- resource_type              # ui_project / api_project / app_project
- resource_id
- environment                # test/staging/preprod
- is_default
- created_at / updated_at
UNIQUE(project_id, resource_type, resource_id, environment)
```

所有知识、图谱和 AI Run 以通用 `project_id` 做租户边界；需要操作 UI 时通过 binding 找到 `UiProject`。在完成迁移前，不直接合并两个已有项目表。

### 4.5 证据引用格式

所有分析、用例、图关系和缺陷使用统一引用对象：

```json
{
  "artifact_uid": "uuidv7",
  "revision_uid": "uuidv7",
  "chunk_uid": "sha256-id",
  "source_type": "confluence",
  "external_id": "123456",
  "title": "订单退款需求",
  "canonical_url": "https://...",
  "structural_path": "3.2/验收标准/表格[2]/行[4]",
  "quote": "退款金额不得大于可退金额",
  "remote_updated_at": "2026-07-15T03:20:10Z"
}
```

`quote` 只存必要短句；完整上下文通过 `chunk_uid` 获取。页面显示引用时必须校验用户仍有来源权限。

### 4.6 WP-102 平台底座精确契约

本节是 `WP-102` 的规范性实现边界；第 4.2、4.3、14.3、14.7 节中的摘要均以本节为准。任何字段、状态、幂等语义或 migration 顺序变更都必须先修改本节并登记 ADR。

#### 4.6.1 代码与模型归属

| 能力 | 稳定入口/模型归属 | `WP-102` 边界 |
|---|---|---|
| UUIDv7 | `apps.core.identifiers` | 提供生成、解析和版本校验；第三方 UUID 包不得泄漏到业务模块 |
| 通用项目 UID | `apps.projects.models.Project.uid` | 保留整数主键和旧 API，只增加兼容 UID |
| Artifact manifest/storage | `apps.knowledge.artifacts.manifest`、`apps.knowledge.artifacts.storage` | immutable Pydantic/JSON Schema + Django Storage adapter；不建 manifest 表 |
| Secret 引用 | `apps.core.models.SecretRef`、`apps.core.secrets.*` | 只存引用元数据；environment provider 可用，Vault 只提供 interface |
| Projection Outbox | `apps.knowledge.models.ProjectionAggregateCursor`、`ProjectionOutboxEvent` 与 `apps.knowledge.projections.*` | 提供事务 enqueue、dispatcher、dead-letter/requeue、registry 和 reconciliation 协议 |

`apps.ai_orchestration` 在本工作包不创建业务表。ArtifactManifest 是由所属聚合以 JSON/对象 sidecar 等方式持久化的值对象，不是新的聚合根；具体业务模型在后续 WP 引用它。

#### 4.6.2 UUIDv7 与 `Project.uid`

`apps.core.identifiers.generate_uuid7()` 必须调用已锁定 distribution `uuid7==0.1.0` 暴露的 `uuid_extensions.uuid7()`，并验证返回值是标准库 `uuid.UUID` 且 `version == 7`。依赖缺失、返回类型/版本异常时立即失败，不允许静默使用 UUIDv4、时间戳字符串或 `uuid_utils.UUID` 替代。

同一模块提供严格解析/校验函数：只接受标准库 UUID 或小写、带连字符的 canonical 字符串；重新序列化后必须与输入完全相同且版本为 7。数据库表示由 Django backend 决定，业务代码不得依赖 MySQL 中 UUID 文本的物理格式或仅凭 UID 排序判定先后。

新聚合根的默认字段为：

```python
uid = models.UUIDField(
    primary_key=True,
    default=generate_uuid7,
    editable=False,
)
```

通用 `Project` 的兼容字段为 `UUIDField(default=generate_uuid7, unique=True, editable=False)`，但 `id` 继续作为主键。既有整数外键、URL、serializer 和 API 在迁移期保持可用；新 API 可增加只读 `uid`，不得把客户端提交的值写回。model/service 更新路径必须拒绝修改已经持久化的 UID，`editable=False` 不能替代该不可变测试。

UUIDv7 的时间位不构成授权、可信创建时间或防篡改证据；所有审计仍以 UTC `created_at`、事务 sequence 和数据库记录为准。单进程生成顺序可作为实现 smoke，不对跨主机严格单调作承诺。

#### 4.6.3 `ArtifactManifest v1` 与安全对象 key

`ArtifactManifest` 使用 Pydantic 2 frozen model，`extra="forbid"`，JSON Schema 固定为 `artifact-manifest/1.0`：

| 字段 | 精确类型/约束 |
|---|---|
| `schema_version` | 常量 `artifact-manifest/1.0` |
| `artifact_uid` | 服务端生成的 canonical UUIDv7；表示一个二进制产物身份，不等同于逻辑 `KnowledgeArtifact.uid` |
| `project_uid` | 已持久化通用 Project 的 canonical UUIDv7 |
| `artifact_type` | 下列闭集枚举之一 |
| `storage_alias` | Django storage alias，匹配 `^[a-z][a-z0-9_-]{0,63}$` |
| `storage_key` | 必须与下面的派生 key 逐字节相同 |
| `sha256` | 64 个小写十六进制字符 |
| `size_bytes` | `0..ARTIFACT_HARD_MAX_BYTES` 的整数，禁止 bool/负数 |
| `content_type` | 小写规范化 MIME `type/subtype`，不含参数、空白或控制字符，最长 127 字符 |
| `created_at` | 服务端生成的 timezone-aware UTC 时间，JSON 统一输出 `Z` |

`artifact_type` 闭集为：

```text
source_raw, source_parsed, attachment, dom_snapshot, screenshot,
trace, video, report, context_bundle, model_response, other
```

唯一合法 key 为：

```text
projects/{project_uid}/artifacts/{artifact_type}/{artifact_uid}/{sha256}
```

所有 path segment 均由已验证的服务端值生成，UUID 使用小写带连字符形式；key 不包含原文件名、用户路径、标题、URL 或 MIME。Manifest validator 必须重新派生并逐字节比较 key，因此含 `..`、反斜杠、绝对路径、重复分隔符、控制字符、URL 编码穿越或额外前后缀的输入都会失败。原文件名如业务确需展示，只能作为所属聚合中的独立、清洗后元数据保存。

storage adapter 的最小接口是 `put/open/verify/delete`，并遵守：

1. 上层 service 在首次调用前生成 `artifact_uid + created_at`，`put` 以 keyword-only 参数接收并验证；同一上传操作的进程/任务重试必须复用这两个值，不能因重试制造不同 manifest。`put` 同时接收 file-like stream、项目 UID、类型、MIME、storage alias 和调用方上限；以固定大小 chunk 写入有界临时 spool，同时计算 SHA-256/实际大小，绝不一次把文件读入内存，也不信任客户端 `Content-Length`。
2. 实际大小同时受调用方上限和平台 `ARTIFACT_HARD_MAX_BYTES` 限制；超限立即停止、清理临时文件，不创建 manifest/目标对象。
3. hash 完成后才构造 immutable manifest 和 canonical key；通过 Django `storages[storage_alias]` 解析 backend。基线 alias 为 `default`，在当前配置下即 filesystem storage；业务代码不得直接拼 `MEDIA_ROOT`。
4. canonical key 已存在时必须流式重算其大小/hash；完全一致则幂等返回同一 manifest，不一致则抛出完整性冲突，绝不覆盖。
5. `storage.save()` 若因并发/自动改名返回非 canonical 名称，adapter 必须删除本次产生的意外名称，再验证 canonical 对象；canonical 一致则视为并发幂等成功，否则失败。任何路径都不得删除或覆盖不一致的 canonical 对象。
6. `open/verify/delete` 只接受通过校验的 manifest；新业务代码不得调用 storage `.path`。`verify` 流式核对大小/hash；`delete` 是显式、可审计操作，不由普通读取或校验隐式触发。
7. manifest 不保存签名 URL、临时本地路径、原始文件名、凭证、HTTP header 或 storage session。签名 URL 必须按请求短期生成。

相同 `artifact_uid + hash` 的操作幂等；相同内容但不同 artifact UID 是两个有意独立的业务产物，不做跨项目/跨聚合全局去重。原始 artifact 写入是证据主存储动作，不通过 Projection Outbox 传输文件字节。调用方应先完成并验证对象，再在业务事务中持久化 manifest；数据库提交失败产生的孤儿对象由后续保留/对账流程清理。Outbox 的 `object_storage` target 仅允许无秘密的小型 sidecar/生命周期投影事件。

#### 4.6.4 `SecretRef` 模型与解析器

`SecretRef` 只引用外部秘密，不保存秘密本身。模型字段固定为：

| 字段 | 约束 |
|---|---|
| `uid` | UUIDv7 主键 |
| `project` | nullable `Project` FK，`PROTECT`；仅 platform scope 可空 |
| `scope` | `platform/project` |
| `name` | 最长 128 的非秘密显示名 |
| `purpose` | `llm/source/object_storage/browser/mcp/webhook/other` |
| `provider` | `environment/vault`；新增 provider 必须先 ADR |
| `locator` | 最长 512 的 provider 定位元数据，不是值 |
| `version` | 最长 128；environment 必须为空，Vault 为空或十进制版本号 |
| `status` | `active/revoked` |
| `identity_hash` | 64 位小写 SHA-256，唯一、不可由客户端提交 |
| `last_rotated_at` | nullable UTC 时间 |
| `created_by` | nullable User FK，`SET_NULL`；授权仍由 service 校验 |
| `created_at/updated_at` | UTC 审计时间 |

数据库 check constraint 强制 `scope=project` 时 `project IS NOT NULL`、`scope=platform` 时 `project IS NULL`。environment locator 只允许 `^[A-Z][A-Z0-9_]{0,127}$`。Vault locator 使用 `mount/path#field` 形式：不得含 scheme、authority、query、空 segment、`.`/`..`、反斜杠或控制字符；`#field` 必填且只表示 KV 字段选择器，版本只能放在独立 `version` 字段。`identity_hash` 是以下 canonical JSON UTF-8 字节的 SHA-256，`name/status/timestamps` 不参与：

```json
{
  "scope": "project",
  "project_uid": "canonical-uuidv7-or-null",
  "purpose": "llm",
  "provider": "environment",
  "locator": "VALID_ENVIRONMENT_VARIABLE_NAME",
  "version": ""
}
```

以上仅展示定位元数据格式，不是 secret 值。canonical JSON 采用排序 key、无多余空白、UTF-8、禁止 NaN/Infinity；同一 identity 重试返回已有引用。禁止在模型中增加 `raw_value/secret_value/encrypted_value` 或可装入任意秘密的 JSON metadata。locator、version、解析值和 provider 原始异常均不得出现在普通 API、日志、Outbox、manifest、审计摘要或错误响应中。

resolver 必须接收预期 `project_scope + purpose`，加载引用后依次校验项目/平台权限、purpose、`active` 状态和 provider。missing、revoked、scope mismatch、purpose mismatch、unsupported/unavailable provider 一律 fail closed。environment provider 只在解析瞬间读取指定进程环境变量；Vault 在 `WP-102` 仅定义 protocol，未配置实现时明确返回 provider unavailable，禁止发起网络请求。

解析结果封装为不可 JSON 序列化的 redacted value；`str/repr` 只能返回固定遮罩，只有显式消费方法能在当前调用栈取得值。不得跨调用缓存、持久化或附加到 exception。`WP-102` 不暴露 SecretRef CRUD API，不读取/搬迁任何既有明文字段；`AIModelConfig`、`AIServiceConfig`、`DifyConfig` 的 nullable compatibility link 由 `WP-103` 按第 4.7.12～4.7.14 节实施，其他 legacy 字段由所属 WP 渐进迁移。若以后确需 Fernet/AES-GCM inline provider，必须独立 ADR、密钥轮换和兼容/回滚设计，不能向本模型临时加密文字段。

#### 4.6.5 Projection Outbox Schema、幂等与状态机

`ProjectionAggregateCursor` 是内部顺序游标，不作为外部资源：

```text
id                     BigAutoField
project                Project FK, PROTECT
target                 qdrant / neo4j / object_storage
aggregate_type         lowercase bounded identifier
aggregate_uid          UUIDv7
next_sequence          PositiveBigInteger, default 1
last_completed_sequence PositiveBigInteger, default 0
created_at / updated_at
UNIQUE(project, target, aggregate_type, aggregate_uid)
CHECK(next_sequence > last_completed_sequence)
```

`ProjectionOutboxEvent` 固定字段：

```text
uid                     UUIDv7 primary key
cursor                  ProjectionAggregateCursor FK, PROTECT
causation_uid           UUIDv7 supplied once per source business operation/repair
event_type              lowercase bounded identifier
schema_version          bounded version string
payload                 JSON, canonical encoded size <= 256 KiB
payload_hash            64 lowercase hex
idempotency_key         64 lowercase hex, UNIQUE
sequence                PositiveBigInteger
status                  pending / processing / retry / succeeded / dead_letter
attempts                non-negative integer, default 0
max_attempts            1..32, default 8
next_retry_at           UTC timestamp
lease_owner             nullable opaque worker id
lease_token             nullable random UUIDv4 concurrency token
lease_expires_at        nullable UTC timestamp
last_error_code         nullable bounded non-secret code
last_error_digest       nullable 64 lowercase hex
dead_letter_at          nullable UTC timestamp of the most recent dead-letter transition
requeue_count           non-negative integer, default 0
last_requeued_at        nullable UTC timestamp
last_requeued_by        nullable User FK, SET_NULL
last_requeue_reason_code nullable bounded non-secret code
created_at / updated_at / completed_at
UNIQUE(cursor, sequence)
```

`aggregate_type`、`event_type` 匹配 `^[a-z][a-z0-9_.-]{0,63}$`；`schema_version` 最长 64 且匹配 `^[a-z][a-z0-9_.-]*/[0-9]+\.[0-9]+$`。`lease_owner` 最长 128，error/requeue reason code 最长 64；这些 code 只能来自服务端枚举/registry，不能装入外部原始错误。

`causation_uid` 由 producer 在源业务事务中创建并在该业务操作的所有 enqueue 重试中复用；ArtifactRevision/TestCaseVersion 等已有稳定版本 UID 可直接作为 causation。reconciliation repair 必须创建新的 causation UID。这样，同一业务操作的重复投递会去重，而外部投影在曾经成功后丢失时仍能产生新的修复事件。

payload canonicalization 固定为 UTF-8、key 排序、`separators=(",", ":")`、`ensure_ascii=False`、`allow_nan=False`；只允许 JSON 原生 null/bool/整数/有限浮点/字符串/数组/对象。编码后超过 262144 bytes 拒绝。递归把 key 做 Unicode NFKC、小写并将连字符/空白归一为下划线后，以下**完整 key** 禁止：

```text
authorization, proxy_authorization, cookie, set_cookie,
password, passwd, token, access_token, refresh_token, api_key,
secret, client_secret, private_key, credential, credentials, storage_state
```

使用完整 key 匹配，因此 `token_count`、`secret_ref_uid` 等非秘密引用/统计字段不因子串误拒绝。字符串值若符合 Authorization scheme、Cookie header 或 PEM private-key marker 的明显模式也 fail closed；校验错误不得回显命中的值。payload 可以保存 `SecretRef.uid`，不得保存 locator/version/解析值。

```text
payload_hash = sha256(canonical_payload_bytes)

idempotency_key = sha256(canonical_json({
  project_uid, target, aggregate_type, aggregate_uid,
  causation_uid, event_type, schema_version, payload_hash
}))
```

enqueue 必须与业务写处于同一个 `transaction.atomic()`：先按 idempotency key 查找；不存在时以 `select_for_update` 锁定/创建 cursor，锁内再次检查幂等键，分配 `next_sequence` 后递增并创建事件。数据库唯一约束是竞态下最终裁决；同一幂等键必须返回既有 event，不能消耗新 sequence。`transaction.on_commit` 只可唤醒 Worker，绝不能负责创建事件。

状态机固定为：

```text
PENDING -> PROCESSING -> SUCCEEDED
PROCESSING -> RETRY -> PROCESSING
PROCESSING/RETRY -> DEAD_LETTER
PROCESSING --lease expired--> RETRY
DEAD_LETTER --explicit requeue--> RETRY
```

Dispatcher 只领取满足以下全部条件的事件：它是该 cursor 的 `last_completed_sequence + 1`、状态为 pending/retry、`next_retry_at <= now`，且 target/event/schema 有已注册 handler。生产 MySQL 使用短事务 `select_for_update(skip_locked)`；claim 只写 `processing`、增加 attempts、写入 owner/随机 lease token/过期时间后提交。SQLite 测试允许不带 `skip_locked` 的串行 fallback，但不得把该结果报告为 MySQL 并发验收。

外部 handler 必须在 claim transaction 外运行并以 event `idempotency_key` 实现 already-applied；“外部成功、数据库 ack 前进程崩溃”由同键重试安全恢复。ack/retry/dead-letter 在新事务锁定 event + cursor，并要求 event UID、`processing` 状态、未过期 lease 和 token 全部匹配；过期 Worker 的结果必须拒绝。成功 ack 将事件置 succeeded、写 completed_at，并且只把 cursor 从 `sequence-1` 推进到 `sequence`。

同一聚合的 dead-letter 不推进 cursor，因此后续序列必须阻塞，不能静默跳过。显式 requeue 只允许当前 head dead-letter，要求 actor + 非秘密 reason code，重置 attempts、清 lease、设置 retry/立即可领并增加 `requeue_count`；dead-letter 时间和错误摘要作为历史证据保留。默认不提供普通业务 API，由受审计 service/management path 调用。

可重试异常和永久异常使用显式类型。原始 exception 文本、响应 body/header、payload 内容不得写模型或普通日志；只保存稳定 `last_error_code` 与在内存计算的 SHA-256 digest。默认参数：

```text
batch_size = 50
lease_seconds = 60
max_attempts = 8
retry_base_seconds = 5
retry_max_seconds = 300
jitter = event UID 派生的确定性 0..20%
delay = min(300, ceil(5 * 2^(attempts-1) * (1+jitter)))
```

lease reaper 只能把已过期 processing 转为 retry 并保留 attempts；达到 max attempts 后进入 dead-letter。真实 handler、Celery beat/周期任务和自动调度均不属于 `WP-102`，未注册 target 的事件保持 pending 并可观测，不能假装成功。

#### 4.6.6 Reconciliation 契约

`ProjectionReconciler` registry 以 `(target, aggregate_type)` 为键。`check(project_scope, aggregate_uid)` 必须只读，返回 frozen `ProjectionDrift`：

```text
project_uid, target, aggregate_type, aggregate_uid,
drift_type              missing / unexpected / hash_mismatch / offset_mismatch / stale / none
expected_hash/offset, actual_hash/offset,
checked_at, repair_event_uid (initially null)
```

报告不得包含正文、payload、secret 或外部原始错误。`repair` 不直接写外部系统，只以新的 causation UID 通过正常 enqueue 创建 head-ordered 投影事件，并把新 event UID 返回给调用方；重复提交同一 repair causation 仍幂等。`WP-102` 只实现 fake handler/reconciler 的成功、漂移、故障测试，不连接真实 Qdrant、Neo4j、Vault 或生产对象存储，也不注册周期任务。后续业务 WP 必须在所属全局根开关和二级迁移开关下注册真实实现。

#### 4.6.7 Migration、rollout 与 rollback

不得改写既有 migration。精确顺序为：

```text
projects.0003_project_uid_nullable
  -> projects.0004_backfill_project_uid
  -> projects.0005_project_uid_constraints

core.0004_secret_ref          depends on core.0003 + projects.0005
knowledge.0001_initial        depends on projects.0005 + AUTH_USER_MODEL
```

`projects.0003` 只增加 nullable + unique、无 default 的 `uid`；`0004` 逐行生成独立 UUIDv7 并可在 reverse 时清空；`0005` 在确认无 null/重复/非 v7 后收紧 non-null 并加入 `generate_uuid7` default。应用三步期间必须短暂阻止创建/修改 Project，防旧进程插入 null；既有整数主键读写继续可用。migration 测试必须覆盖 forward/reverse、每行唯一 backfill 和整数主键/关联不变。

`core.0004` 只创建 SecretRef；不迁移、清空或读取现有 AI/MCP/Webhook/Celery 敏感字段。`knowledge.0001` 只创建 cursor/outbox 基础表；ArtifactManifest 没有表，`ai_orchestration` 保留未来 `0001_initial` 给 `WP-103`。

基础设施部署后默认 inert：无业务 API、无周期调度、无真实 provider/projection handler、无外部连接，不新增第 13 个全局能力根开关。后续 producer/handler 必须由第 15.5 节所属根开关和读写二级开关控制。

在任何下游表/FK 尚未引用时，新增数据库 migration 可按反向顺序回滚；一旦下游开始引用，只能关闭 producer/dispatcher/读路径，不得通过 rollback 删除 Project UID、SecretRef、Outbox 事件或未处理证据。回滚不得删除对象存储证据、迁移/删除 legacy 明文字段、修改旧 `.file.path` 调用或安装/移除 S3 依赖。S3/MinIO backend 与真实 Vault/Qdrant/Neo4j 集成分别由后续 WP 启用。

#### 4.6.8 `WP-102` 非范围

本工作包不建立 KnowledgeSource/ArtifactRevision/AIRun 等业务模型，不暴露 SecretRef/Outbox API，不迁移现有凭证，不重写遗留文件路径，不创建真实向量/图投影，不启动外部服务，也不把已有本地执行调度误报为 Outbox。完整测试门槛见第 18.9 节；每个子动作只在对应测试通过后进入下一项。

### 4.7 WP-103 AIRun、Context、Prompt 与 LLM Gateway 精确契约

本节是 `WP-103` 的规范性实现入口，落实 `DEC-017`。第 3.5、4.3、12、13.1、14.3、15.2、15.5 节只提供摘要；字段、闭集、哈希、状态转移、错误、migration、rollout 或 rollback 与本节冲突时，以本节为准。任何放宽 provider、role、caller、tool、secret fallback 或状态恢复边界的变更都必须先新增 ADR。

#### 4.7.1 代码归属与硬边界

| 能力 | 稳定归属 | `WP-103` 约束 |
|---|---|---|
| 闭集与纯值契约 | `apps.ai_orchestration.contracts` | `TextChoices`/frozen Pydantic 2、strict validator、canonical JSON/hash；不得导入 Django request、provider SDK 或网络 client |
| 持久模型 | `apps.ai_orchestration.models` | `AIRun`、`AIRunStage`、`AIRunTransition`、`ContextBundle`、`RetrievalTrace`、`PromptVersion`、`LLMModelRoute`、`LLMInvocation` |
| Run 状态机 | `apps.ai_orchestration.state_machine` | 显式 workflow registry、CAS、短事务 claim、UUIDv4 lease、checkpoint、pause/cancel/watchdog；不在 import 时注册业务 workflow |
| Gateway | `apps.ai_orchestration.gateway` | provider-neutral request/result/error/router；唯一允许接触 LLM provider transport 的边界 |
| 内部 GPT | `gateway.internal_gpt` | 基线 adapter；只访问受信 endpoint registry，凭证仅由 `SecretRef` 在调用栈内解析 |
| Claude | `gateway.anthropic` | 可选 adapter；默认不注册、不探测、不作为验收依赖，只有显式批准 endpoint/route 后可用 |
| Prompt/Schema registry | `apps.ai_orchestration.prompts`、`schemas` | 模板与 Pydantic Schema 在仓库版本化；数据库只保存不可变 identity/hash/lifecycle |
| Workflow definitions | `apps.ai_orchestration.workflows` | 显式注入 registry，固定 run type、stage DAG、input/output Schema 和版本 hash |
| Legacy facade | 各旧 app 的小型 `ai_gateway_compat` service | view/model 不直接导入 SDK；每个 caller 必须经过双门闩和闭集 allowlist |

以下入口必须保持零网络：module import、migration、`makemigrations`、Django system check、health endpoint、普通模型 `clean/save`、纯 contract 测试。provider client 必须按 invocation 临时构造并关闭，不能把已解析 secret 保存在模块全局、Django cache、Celery 参数、model field 或可 pickle 对象中。

#### 4.7.2 Run、role、provider 与 legacy 闭集

`AIRun.run_type` 固定为：

```text
query_planning, knowledge_extraction, requirement_analysis,
testcase_generation, testcase_review, execution_planning,
runtime_repair, exploration_charter, finding_triage,
legacy_compatibility
```

Gateway `role`/`PromptVersion.role`/`LLMModelRoute.role` 共用同一闭集：

```text
query_planner, knowledge_extractor, requirement_analyst,
testcase_designer, testcase_reviewer, execution_planner,
runtime_repair, browser_agent_text, exploration_charter,
finding_triage, schema_repair,
api_document_extractor, api_naming, api_mock_data, api_description
```

legacy 映射是代码拥有的精确表，不允许按字符串猜测或让请求指定任意 role：

| 现有配置/调用 | canonical role | `WP-103` 处理 |
|---|---|---|
| requirement `writer` / writer Prompt | `testcase_designer` | requirement generation 首个完整 AIRun/Gateway 迁移 |
| requirement `reviewer` / reviewer Prompt | `testcase_reviewer` | 必须是独立 child Run、独立 PromptVersion，不读取 generator 隐式思考 |
| requirement `browser_use_text` | `browser_agent_text` | 只建立受治理兼容 seam；完整 Browser Use workflow/工具执行留给 `WP-602` |
| API testing `doc_extractor` | `api_document_extractor` | compatibility AIRun + Gateway |
| API testing `naming` | `api_naming` | compatibility AIRun + Gateway |
| API testing `mock_data` | `api_mock_data` | compatibility AIRun + Gateway |
| API testing `description` | `api_description` | compatibility AIRun + Gateway |
| assistant `DifyConfig` | 无 | Dify 是 external workflow；只迁移 SecretRef 与安全错误，不注册为 LLM provider/role |

provider 闭集只有 `internal_gpt` 和 `anthropic`。`openai/azure/deepseek/qwen/siliconflow/other` 等 legacy 标签只能由管理员在显式绑定时映射到一个已批准 route，不能直接成为 endpoint 或自动推断 provider。未知 run type、role、provider、caller、stage definition 或 mapping 必须 fail closed。

#### 4.7.3 `AIRun` 精确 Schema

| 字段 | 精确约束 |
|---|---|
| `uid` | UUIDv7 主键，使用 `apps.core.identifiers.generate_uuid7` |
| `project` | `Project(PROTECT)`，必填；所有关联对象必须属于同一 project UID |
| `actor` | nullable `AUTH_USER_MODEL(SET_NULL)`；权限在 use case 创建时验证 |
| `run_type` | 第 4.7.2 节闭集，最长 32 |
| `objective` | 项目受保护业务文本，UTF-8、1～4096 字符；不得写普通日志或 error；secret/DLP 由入口策略拒绝或引用化 |
| `workflow_name` | `^[a-z][a-z0-9_.-]{0,63}$` |
| `workflow_version` | `name/major.minor` 形式的最长 64 版本串 |
| `workflow_hash` | workflow DAG、stage contract 与版本的 64 位小写 SHA-256 |
| `status` | `created/queued/running/waiting_for_user/waiting_for_provider/paused/succeeded/failed/cancelled/budget_exceeded/dead_letter/superseded` |
| `current_stage_key` | nullable stage identifier，匹配 `^[a-z][a-z0-9_.-]{0,63}$` |
| `input_artifact` | 一个通过 `ArtifactManifest v1` 校验且 project 匹配的 JSON；类型为 `context_bundle` 或 `report`，保存不可变完整输入快照 |
| `input_hash` | canonical input bytes 的 64 位小写 SHA-256，必须与 input artifact/Schema 再校验 |
| `idempotency_key` | 服务端按第 4.7.5 节计算的 64 位小写 SHA-256；`UNIQUE(project, idempotency_key)` |
| `client_idempotency_key_digest` | 客户端 Idempotency-Key 原文的 64 位小写 SHA-256；原文永不落库，首次保存后不可变，`UNIQUE(project, client_idempotency_key_digest)` 用于持久拒绝同一 client key 的不同 canonical identity |
| `parent_run` | nullable self FK `PROTECT`；输入/配置/用户回答变化时创建 child，不改写 parent input |
| `version` | CAS 正整数，初始 1；每次状态/checkpoint/request 变更加 1 |
| `next_transition_sequence` | 正整数，初始 1；与 append-only transition 同事务分配 |
| `checkpoint_schema_version` | 常量 `airun-checkpoint/1.0` |
| `checkpoint` | 最多 65536 canonical bytes 的 reference-only JSON，严格 Schema 见第 4.7.5 节 |
| `checkpoint_hash` | checkpoint canonical bytes 的 SHA-256；空 checkpoint 也有确定值 |
| `pause_requested_at/cancel_requested_at` | nullable UTC；请求只表示“下一个安全 checkpoint 处理” |
| `heartbeat_at` | nullable UTC；只由持有当前 stage lease 的 worker 推进 |
| `last_error_code/last_error_digest/last_error_retryable` | bounded server code、nullable SHA-256 与 bool；不得保存原始 exception/body/header/input |
| `requeue_count/last_requeued_at/last_requeued_by/reason_code` | dead-letter 显式恢复审计；reason 是最长 64 的服务端闭集 code |
| `created_at/started_at/completed_at/updated_at` | UTC；terminal 状态必须有 `completed_at`，非 terminal 不得伪造完成时间 |

`uid/project/run_type/objective/workflow identity/input artifact+hash/idempotency_key/parent_run/created_at` 在首次保存后不可变；code-owned custom QuerySet/Manager 必须拒绝对 identity 字段的 `update/bulk_update`，DB constraint 保护可表达的 shape/unique，业务数据库账户不得使用 raw SQL 绕过 service。普通 serializer 不返回 objective、checkpoint、artifact manifest、错误 digest 或内部 hash；后续 domain API 通过授权的 view model 返回必要摘要。

#### 4.7.4 `AIRunStage`、`AIRunTransition` 与状态机

`AIRunStage` 每个逻辑 stage 一行：

```text
uid                     UUIDv7 primary key
run                     AIRun FK, PROTECT
stage_key               bounded identifier
ordinal                 positive integer
definition_hash         64 lowercase SHA-256
status                  pending / ready / processing / retry_wait /
                        waiting_input / succeeded / failed / cancelled / dead_letter
input_hash              64 lowercase SHA-256
contract_hash           prompt/schema/route/tool/parameter contract hash
idempotency_key         64 lowercase SHA-256, UNIQUE
version                 CAS positive integer, initial 1
attempts/max_attempts   0..32 / 1..32
next_retry_at           nullable UTC
lease_owner             nullable opaque ASCII, max 128
lease_token             nullable random UUIDv4
lease_expires_at        nullable UTC
heartbeat_at            nullable UTC
checkpoint_schema_version / checkpoint / checkpoint_hash
output_schema_version / output_artifact / output_hash
last_error_code / last_error_digest / last_error_retryable
created_at / started_at / completed_at / updated_at
UNIQUE(run, stage_key), UNIQUE(run, ordinal)
```

lease 三元组必须全空或全非空，且仅 `processing` 可持有 lease；成功 stage 必须有已验证 output artifact/hash，非成功 stage 不得伪造 `completed_at`。attempt 在 claim 时增加，不在 enqueue 时增加。`max_attempts` 耗尽后进入 `dead_letter`，不能自动跳过并推进 Run。

`AIRunTransition` 是 append-only 证据：`uid, run, sequence, target_kind(run/stage), stage(nullable), from_status, to_status, run_version_before/after, stage_version_before/after, reason_code, checkpoint_hash, actor(nullable), created_at`。`UNIQUE(run, sequence)`；不提供普通 update/delete service，不包含 objective、prompt、provider response 或任意 metadata。Run 行在事务内分配 `next_transition_sequence`，所以跨 Worker 仍有稳定顺序。

Run 合法转换：

```text
created -> queued | cancelled
queued -> running | paused | cancelled
running -> waiting_for_user | waiting_for_provider | paused |
           succeeded | failed | cancelled | budget_exceeded | dead_letter
waiting_for_user -> cancelled | superseded       # 用户答案/输入变化创建 child Run
waiting_for_provider -> queued | failed | cancelled | superseded
paused -> queued | cancelled | superseded
dead_letter -> queued | cancelled            # 仅显式 actor/reason requeue
succeeded/failed/cancelled/budget_exceeded/superseded -> 无原地恢复
```

Stage 合法转换：

```text
pending -> ready | cancelled
ready -> processing | cancelled
processing -> succeeded | retry_wait | waiting_input | failed | cancelled | dead_letter
processing --expired lease--> retry_wait | dead_letter
retry_wait -> ready | cancelled | dead_letter
waiting_input -> cancelled                       # 新输入由 child Run 继续
dead_letter -> ready | cancelled              # 仅显式 actor/reason requeue
succeeded/failed/cancelled -> 无原地恢复
```

workflow definition 明确 required/optional stage；所有 required stage 成功后 Run 才能成功。输入、workflow、Prompt、Schema、route 或用户答案变化时创建 child Run；不得把 terminal Run 改回 running。用户澄清创建 child 后 parent 进入 `superseded` 并保留全部输出引用。

#### 4.7.5 CAS、lease、checkpoint 与幂等公式

所有状态改变都通过 service 完成：调用者提交 `expected_run_version`（有 stage 时还提交 `expected_stage_version`），短事务按 Run→Stage 顺序 `select_for_update`，验证 expected version/状态/lease，写 checkpoint、增加 version、追加 transition 后提交。版本冲突返回固定 `run_version_conflict`/`stage_version_conflict`，不覆盖新状态。网络、对象写入、模型调用和长 Pydantic 处理均不得位于该事务内。

claim 只选 `ready` 且到期的 stage，在自有短事务写 `processing`、增加 attempts、生成随机 UUIDv4 token/expiry 后提交。heartbeat/ack/retry/fail 需同时匹配 stage UID、`processing`、未过期 lease、owner 和 token；过期/复用 token 无权写结果。watchdog 只回收已过期 lease，保留 attempts；它不根据 Redis 锁或 Celery task 状态猜测成功。

canonical JSON 统一使用 sorted keys、compact separators、UTF-8、`ensure_ascii=False`、`allow_nan=False`；只接受 JSON 原生类型、canonical UUID 和闭集 code。哈希公式：

```text
run_idempotency_key = sha256(canonical_json({
  project_uid, run_type, workflow_hash, actor_uid_or_null,
  parent_run_uid_or_null, input_hash, client_idempotency_key_digest
}))

stage_idempotency_key = sha256(canonical_json({
  run_uid, stage_key, definition_hash, input_hash, contract_hash
}))

invocation_idempotency_key = sha256(canonical_json({
  stage_idempotency_key, request_group_uid, invocation_kind, attempt,
  role, prompt_version_uid, model_route_uid, context_bundle_uid_or_null,
  messages_hash, output_schema_version, output_schema_hash,
  tool_policy_hash, parameter_hash
}))
```

`attempt` 是正整数，属于 Invocation canonical identity：同一逻辑 generate 的 primary、retry、fallback、schema repair 仍复用 `request_group_uid`，但每个独立 provider 尝试必须以自己的 kind/attempt 产生不同的全局 `idempotency_key`。这与 `UNIQUE(stage, request_group_uid, invocation_kind, attempt)` 一致，避免同 kind 的第二次安全 retry 在全局唯一键上碰撞；同一 kind/attempt 的重复持久化仍复用同一 identity。

客户端 Idempotency-Key 原文不落库；`AIRun.client_idempotency_key_digest` 只保存其 SHA-256，保留 `idempotency_key` 作为完整 canonical Run identity hash。创建服务先按 `(project, client_idempotency_key_digest)` 查询：canonical identity 相同返回既有 Run，不同返回固定 conflict；`(project, idempotency_key)` 仍是独立的 fail-closed 唯一裁决。缺失时 producer 必须生成并在任务/API 重试中复用 causation token，不能每次随机生成后声称幂等。

`airun-checkpoint/1.0` 只能包含：`run_uid, workflow_hash, current_stage_key, completed_stage_keys, stage_input_hashes, stage_output_refs, context_bundle_uids, retrieval_trace_uids, prompt_version_uids, invocation_uids, safe_decision_codes, open_question_refs, updated_at`。所有 ref 都是 canonical UID/version/hash；不得包含正文、rendered prompt、模型 raw、provider body/header、SecretRef locator/version/解析值、Cookie、storage state 或任意扩展 key。

stage 成功提交顺序固定为：先把完整输出写入并验证对象 artifact → 在事务中写/完成 invocation result record → 锁定 Run/Stage 并复核 lease/CAS → 写 stage output reference/checkpoint → 追加 transition/提交。对象写失败不能调用 provider；provider 成功但数据库 ack 前崩溃按第 4.7.11 节处理，不能仅凭 task 重投再次调用。

#### 4.7.6 `ContextBundle` 与 `RetrievalTrace`

两个模型都只保存受控 artifact 引用、hash 和有界摘要；完整 query、候选、正文、prompt 或分数数组不得进入普通数据库 JSON、日志或 error。

`ContextBundle` 字段：

| 字段 | 约束 |
|---|---|
| `uid` | UUIDv7 主键 |
| `run/stage` | `AIRun/AIRunStage(PROTECT)`，stage 必须属于 run |
| `retrieval_trace` | nullable `RetrievalTrace(PROTECT)`；direct-input/review bundle 可空，非空时必须同 run/project |
| `schema_version` | 常量 `context-bundle/1.0` |
| `bundle_type` | `direct_input/retrieval/generation/review/repair/legacy` |
| `objective_hash/snapshot_hash` | 64 位小写 SHA-256；snapshot hash 覆盖全部知识/图/配置引用 |
| `content_artifact` | 通过 ArtifactManifest v1 校验、project 匹配且类型为 `context_bundle` |
| `content_hash` | 与 artifact SHA-256 逐字节一致 |
| `token_count` | 非负整数；估算器/模型版本写在 artifact Schema 中 |
| `truncation_report` | 严格 `context-truncation/1.0`，只含 omitted ref/count/reason code/budget，不含被省略正文 |
| `data_classification` | `internal/confidential/restricted`；route 必须明确允许该等级 |
| `dlp_policy_version/dlp_report_hash` | bounded version + SHA-256；不保存命中的敏感原文 |
| `identity_hash` | run/stage/schema/type/snapshot/content/DLP identity 的 server-computed SHA-256，唯一 |
| `created_at` | UTC；整行创建后不可变 |

`RetrievalTrace` 字段：

```text
uid                     UUIDv7 primary key
run / stage             PROTECT, same project
schema_version          retrieval-trace/1.0
query_artifact          ArtifactManifest(report), restricted project ACL
query_hash              64 lowercase SHA-256
filters_hash            canonical project/ACL/version/type filters SHA-256
trace_artifact          ArtifactManifest(report)
trace_hash              exact artifact SHA-256
candidate_count         non-negative integer
selected_count          0..candidate_count
latency_ms              non-negative integer
status                  succeeded / degraded / failed
degraded_reason_code    nullable server enum
identity_hash           unique server-computed SHA-256
created_at              UTC, immutable
```

`retrieval-trace/1.0` artifact 才能保存 query rewrites、candidate IDs、rank/score、selected IDs、template IDs 和分阶段 latency；每个 ref 仍要带 project/ACL/version。普通模型表示、serializer 和日志只返回 UID、counts/status/latency/safe reason。后续 `WP-303` 可以扩展 artifact Schema，不能向当前表添加无界候选 JSON。

#### 4.7.7 `PromptVersion` 与 `LLMModelRoute`

`PromptVersion` 的内容 identity 创建后不可变：

```text
uid                     UUIDv7 primary key
scope                   platform / project
project                 nullable Project(PROTECT), 与 scope 做 DB check
role                    第 4.7.2 节闭集
name                    ^[a-z][a-z0-9_.-]{0,63}$
semantic_version        strict SemVer 2.0.0，最长 64
template_path           prompts/{role}/{name}/{semantic_version}.j2 的仓库相对路径
template_hash           64 lowercase SHA-256
output_schema_version   bounded name/major.minor
output_schema_hash      64 lowercase SHA-256
tool_policy_version     bounded name/major.minor
tool_policy_hash        64 lowercase SHA-256
identity_hash           canonical scope/project/role/name/version/content hash，UNIQUE
status                  draft / candidate / active / retired / rejected
active_slot             active 时为 scope/project/role/name identity hash，否则 NULL，UNIQUE
evaluation_artifact     nullable ArtifactManifest(report)
evaluation_hash         nullable SHA-256
created_by/activated_by nullable User(SET_NULL)
created_at/activated_at/retired_at
```

`template_path/hash`、Schema/tool policy identity、scope/project/role/name/semantic version 创建后不可改；lifecycle 字段只能通过 activation service 变更。激活必须锁定相同 scope/project/role/name 的候选和当前 active，在同一事务清旧 slot、写新 slot并追加审计；不能依赖 MySQL 不支持的 partial unique constraint。没有 evaluation artifact/hash、黄金集失败或 Schema/模板文件 hash 不匹配的版本不能 active。解析顺序是 project active override → platform active；同一层不存在或多 active 均 fail closed。

`LLMModelRoute` 字段：

| 字段 | 精确约束 |
|---|---|
| `uid` | UUIDv7 主键 |
| `scope/project` | `platform/project` + nullable `Project(PROTECT)`，与 scope DB check |
| `role` | 第 4.7.2 节闭集 |
| `name/semantic_version` | bounded identifier + strict SemVer |
| `provider` | `internal_gpt/anthropic` |
| `endpoint_alias` | `^[a-z][a-z0-9_.-]{0,63}$`；只解析 code/settings 中受信 endpoint registry，不是 URL |
| `model_id` | 1～128 的 provider model alias；禁止控制字符、URL、header syntax |
| `secret_ref` | `SecretRef(PROTECT)`，resolver 强制 `purpose=llm` 且 scope/project 与 route 完全相同 |
| `supports_structured_output/tools/vision/provider_idempotency/result_lookup` | immutable capability snapshot bool |
| `max_context_tokens/max_output_tokens` | 正整数；route output 默认值不得超过 capability |
| `default_temperature/default_top_p` | Decimal，分别 `0..2`、`0..1`；bool/NaN/Infinity 拒绝 |
| `max_data_classification/data_residency_policy` | `internal/confidential/restricted` 上限 + code-owned policy identifier；Context/fallback 不得超过 |
| `connect/write/read/pool_timeout_seconds` | 正 Decimal；默认 `5/30/120/5`，硬上限 `30/60/300/30` |
| `input/output/cache/reasoning_price_microunits_per_million` | nullable 非负整数；与 `currency` 组成 immutable price snapshot |
| `capability_version/capability_hash` | explicit probe/cassette 版本与 SHA-256；不能启动时隐式刷新 |
| `fallback_route` | nullable self `PROTECT`；同 role/scope/project、能力不少于当前需求、不能成环，链深最大 1 |
| `route_hash` | 除 lifecycle/审计时间外全部调用语义的 canonical SHA-256 |
| `identity_hash` | scope/project/role/name/semantic version/route hash 的唯一 SHA-256 |
| `status/active_slot` | `candidate/active/disabled/retired`；active slot 是 scope/project/role hash，nullable unique |
| `created_by/activated_by/timestamps` | nullable User + UTC 审计 |

endpoint registry 条目由部署配置提供 `base_url, allowed_host, required_https, transport_kind`，不得由普通 API/legacy `base_url` 动态创建。生产 endpoint 必须 HTTPS 且 hostname/解析地址通过 allowlist；测试只注入内存 fake transport。route 激活不执行网络，能力验证由显式 management/service action 产生 capability artifact 后再激活。未知价格时 cost 保持 NULL/`cost_complete=false`，禁止写 0 假装免费。

#### 4.7.8 `LLMInvocation` result record

每次真实 provider 尝试（包括 retry、fallback、schema repair）各有独立 `LLMInvocation`：

```text
uid                       UUIDv7 primary key
run / stage               PROTECT, same project
request_group_uid         UUIDv7；同一逻辑 generate 的所有尝试复用
invocation_kind           primary / retry / fallback / schema_repair
attempt                   positive integer
repair_of                 nullable self(PROTECT)，只允许 schema_repair
role                      canonical closed role
prompt_version            PromptVersion(PROTECT)
model_route               LLMModelRoute(PROTECT)
context_bundle            nullable ContextBundle(PROTECT)
idempotency_key           64 lowercase SHA-256, UNIQUE
status                    prepared / in_flight / succeeded / retryable_error /
                          permanent_error / unknown_outcome / cancelled
request_artifact           ArtifactManifest(context_bundle)
request_hash/messages_hash 64 lowercase SHA-256
output_schema_version/hash bounded version + SHA-256
tool_policy_version/hash   bounded version + SHA-256
parameter_hash             64 lowercase SHA-256
response_artifact          nullable ArtifactManifest(model_response)
response_hash              nullable SHA-256
parsed_output_artifact     nullable ArtifactManifest(model_response)
parsed_output_hash         nullable SHA-256
provider_request_id        nullable safe ASCII identifier, max 200
provider_request_id_hash   nullable SHA-256；不合格式时只保留 hash
finish_reason              nullable closed code
input/output/cache/reasoning/total_tokens nullable non-negative integers
usage_complete             bool
cost_microunits/currency   nullable non-negative integer + bounded currency
cost_complete              bool
latency_ms                 nullable non-negative integer
retry_after_ms             nullable 0..120000
dispatch_certainty         not_sent / accepted / unknown
last_error_code/digest     safe closed code + nullable SHA-256
started_at/completed_at/created_at/updated_at UTC
UNIQUE(stage, request_group_uid, invocation_kind, attempt)
```

成功必须具有 response/parsed artifact 与 hash、`dispatch_certainty=accepted`、closed finish reason 和 `completed_at`。usage 缺字段时相应 token 与 cost 保持 NULL，`usage_complete/cost_complete=false`；不得 monkey-patch 为 0。total 只有在 provider 语义明确时校验分量和。provider request ID 先按 adapter 规则验证；不合格原文不入库/日志。

request artifact 在调用前写入并验证，包含最终 rendered messages、Prompt/Schema/tool-policy refs 和 DLP report；访问权限等同项目受限模型输入。成功 raw response 与严格 parsed output 分别使用受控 artifact；普通日志/API 不返回内容。provider error body/header、SDK exception、认证错误原文默认不保存 artifact，只在内存计算稳定 digest。保留策略到期可删除 request/raw artifact，但 invocation hashes、usage、safe error 和审计记录按项目策略保留。

#### 4.7.9 Provider protocol、内部 GPT 与可选 Claude

Gateway 对业务层只暴露第 12.1 节 `generate` 语义，内部 protocol 至少包含：

```python
class ProviderAdapter(Protocol):
    provider: ProviderName

    async def invoke(self, request: ProviderRequest) -> ProviderResponse: ...
    async def lookup_result(self, lookup: ProviderLookup) -> ProviderResponse | None: ...
```

`ProviderRequest/Response/Lookup/Capabilities` 必须是 frozen、`extra=forbid`、不含 provider SDK 对象的中立值对象。adapter 返回 `dispatch_certainty`、安全 status/error、provider request ID、finish reason、usage 和 response bytes；它不能自行写 Run/Stage、选择 fallback、执行 tool 或记录日志正文。

`InternalGPTAdapter` 使用已锁定的官方 `openai.AsyncOpenAI` transport，显式注入受信 `base_url`、临时解析的 API credential、按 route 构造的 timeout，并设置 SDK `max_retries=0`，让重试/预算/result record 只由 Gateway 控制。client 每次 invocation 作用域内创建/关闭，认证 header、client、response object 不进入 exception chain、cache 或日志。若公司 endpoint 未通过 OpenAI-compatible cassette/capability contract，route 保持 candidate；不得在运行时偷偷改回散落的 raw HTTP。

`AnthropicAdapter` 同样只使用已锁定官方 async SDK、`max_retries=0` 和临时 SecretRef；默认 registry 中不存在实例。只有 approved endpoint、active route、capability/evaluation 通过且数据等级允许时才能选择。内部 GPT 不可用不自动把数据发送 Claude；fallback 必须是 route 上显式、同 scope/role 且已批准的单跳关系。

当 adapter 需要把未知结果交给经明确批准的 operator diagnostic harness 时，可以在进程内异常对象上携带 `ProviderDiagnosticCode` 的固定闭集：`sdk_invoke_failed_after_dispatch`、`response_choices_invalid`、`response_message_invalid`、`response_content_invalid`、`response_blocks_invalid`、`response_block_invalid`、`response_contract_invalid`。该字段不进入 `ProviderResponse`、`LLMInvocation`、普通 API、普通日志、retry/fallback decision 或异常文本；harness 只能输出 `error_code`、`dispatch_certainty`、该固定诊断码和计数，不得输出 SDK repr、响应字段值、正文、header、URL 或 request identity。未得到诊断码前，`internal_error/unknown` 仍按 unknown-outcome 契约禁止重试。

transport、clock、sleep、UUID 与 artifact store 都可注入 deterministic fake。普通 CI、migration、check、health 不连接真实模型；真实内部 GPT 的最小无敏感 Schema smoke 是部署/route activation 门槛，由操作员显式运行并只记录能力/计数/hash，不记录凭证或响应正文。

#### 4.7.10 Structured output、Schema repair、上下文与 ToolPolicy

每个 role 必须从 code-owned Schema registry 取得 `output_schema_version + JSON Schema hash + Pydantic model`。provider 支持 native structured output 时传 exact Schema；不支持时仍要求单一 JSON value。返回处理顺序固定：

1. 验证 response bytes 大小和 UTF-8；拒绝空值、截断和多个顶层值。
2. 只允许两种语义不变的本地规范化：去掉一个 UTF-8 BOM；或去掉恰好一个包住全部内容的 Markdown `json` fence。两项都要记录 safe reason code。
3. strict JSON parse；禁止提取“看起来像 JSON”的任意子串、补逗号、改 key、猜默认值或正则重写业务内容。
4. 使用目标 Pydantic 2 `model_validate(..., strict=True)`，Schema 默认 `extra=forbid`；再执行引用、项目、role/domain 确定性 validator。
5. 失败时最多创建一个 `schema_repair` invocation：使用独立 active `schema_repair` PromptVersion、temperature 0、ToolPolicy deny-all，只接收原响应 artifact、目标 Schema 和不含输入值的 validation path/code；明确要求不新增/删除业务事实。
6. repair 再失败即 stage `schema_repair_failed`，进入人工/失败路径；不允许第二轮或 heuristic fallback。

Gateway 预检查模型上下文与输出预算。Context packing 由上游产生 versioned truncation report；Gateway 不静默裁剪 system message、Schema、证据 ID、规则表达式或步骤—预期。估算超限返回 `context_limit_exceeded`，由 workflow 重新 pack 并产生新 ContextBundle/input hash。

`ToolPolicy v1` 是 strict、frozen、`extra=forbid` 的 Pydantic 值对象：`schema_version=tool-policy/1.0, policy_name/version, allowed_tool_ids, allowed_effect_levels, max_calls, argument_schema_hashes, approval_requirement, policy_hash`。`policy_name` 与 tool ID 使用第 4.7.1 节受限 identifier，`version` 是 `major.minor`；allowed ID/effect 必须唯一并在 identity 中排序。effect 闭集复用第 12.5 节的 `read_only/draft_write/reversible_write/sensitive_write/forbidden`，其中 `forbidden` 永远不能进入 allowed set。`approval_requirement` 闭集为 `none/explicit`，`sensitive_write` 必须为 `explicit`。

每个非空 allow policy 必须具有正 `max_calls`、至少一个 effect，并为每个且仅每个 allowed tool 保存 64 位小写 `argument_schema_hash`。默认 `deny_all` 固定为空 tool/effect/hash、`max_calls=0`、`approval_requirement=none`。`policy_hash` 由除自身外全部上述 identity 字段的 canonical JSON 服务端派生，调用方提交该字段必须因 extra 而拒绝；未知/非法 tool、effect、hash、call count 或 approval 输入一律返回不允许。tool ID 的 registry 存在性仍由注入的服务端 registry 校验；`WP-103` compatibility generation 全部 deny tools。provider 返回未允许 tool call 时 invocation 以 `tool_policy_violation` 永久失败，参数不执行也不写普通日志。Browser Use 的实际工具循环不因本 Gateway 上线而获得权限，完整迁移留给 `WP-602`。

#### 4.7.11 Timeout、retry、fallback、错误与 unknown outcome

Gateway 使用 route 的 connect/write/read/pool timeout，另有 stage deadline 和 Run budget；较短者优先。默认一次逻辑 generate 最多 4 个 provider invocation（primary initial + 最多 2 个安全 retry + 最多 1 个显式 fallback）；一个 schema repair 作为独立上限，不重置业务 retry 预算。

| 情况 | 分类/动作 |
|---|---|
| DNS/connect/TLS 在确认未发送前失败 | `provider_connect_failed`, `not_sent`；同 route 可安全 retry |
| 显式 408/429/502/503/504 且 provider 未返回结果 | retryable；尊重合法 `Retry-After`，同 idempotency key retry |
| 401/403、credential missing/revoked、endpoint/route invalid | permanent configuration/security error；不 retry、不 fallback 到 legacy secret |
| 400/404/422、context limit、unsupported capability | permanent request/config error；修正输入/route 后创建 child Run |
| provider safety/content refusal | `content_rejected`；只允许 policy 明确的一次脱敏后 child Run，不删除安全指令绕过 |
| read timeout/连接断开且请求可能已被接受 | `unknown_outcome`；先 lookup/result reconciliation，禁止盲目 retry/fallback |
| Schema/Pydantic 失败 | 按第 4.7.10 节最多一次 schema repair；不是 provider retry |
| tool policy violation | permanent security error；不执行 tool、不 fallback |
| stage/Run token、费用、deadline 超限 | `budget_exceeded`；不悄悄换低质 route，需新预算/child Run |
| cancel/pause requested | 在安全 checkpoint 停止；provider 已返回的 invocation 仍落审计，但 cancelled stage 不消费输出 |

retry delay 为 `min(30s, ceil(1s * 2^(attempt-1) * (1+jitter)))`，jitter 由 invocation UID 派生 `0..20%`；合法 `Retry-After` 优先并 clamp 到 120 秒，超过 stage deadline 直接 waiting/fail。sleep 在事务外且可被 cancel 打断。

fallback 只因 route 明确 unavailable/rate limited 且业务 deadline/budget允许；必须同 project/scope/role、Schema/tool/vision 能力兼容、数据分类获批。auth、permission、invalid request、content refusal、tool violation、Schema failure 不触发 fallback。fallback 产生独立 invocation，记录 `model_fallback` transition；绝不自动使用 legacy `base_url/api_key` 或未批准的公共 provider。

若 provider 支持 idempotency，把稳定 invocation key 放入其正式 header/field；若支持 result lookup，unknown outcome 先查询并落同一 invocation。两项都不支持时只能将 Run 置 `waiting_for_provider`，由显式 reconciliation/操作员决定创建 child attempt。平台只能保证业务 stage output/后续写入 exactly-once accept；不能虚构不支持幂等的 provider 调用 exactly once，潜在重复费用必须可见。

安全/CAS 错误闭集固定为：`run_version_conflict, stage_version_conflict, configuration_invalid, credential_unavailable, permission_denied, provider_connect_failed, rate_limited, provider_unavailable, provider_timeout_unknown, invalid_request, context_limit_exceeded, content_rejected, schema_invalid, schema_repair_failed, tool_policy_violation, budget_exceeded, cancelled, internal_error`。API/日志只返回 code、retryable、trace/run/invocation UID；provider body/header、SDK repr/traceback、请求/响应正文、SecretRef metadata 和命中 DLP 原文均不得进入普通错误。

#### 4.7.12 Legacy caller、SecretRef 与兼容边界

旧路径按 caller ID 渐进迁移，不以“某配置有新字段”自动改变行为：

| caller ID | `WP-103` 目标 | 明确非范围/约束 |
|---|---|---|
| `requirement_generation` | 首个完整 `testcase_generation` AIRun；writer/reviewer 分离，旧 task/API 通过 facade 返回兼容字段 + `run_uid` | 不删除 `TestCaseGenerationTask`，不让旧 daemon thread 与新 Run 同时推进同一请求 |
| `ui_case_generation` | `ai_case_generator` 的生成/续写/JSON 处理改走 `legacy_compatibility` AIRun + Gateway | 不在 ValidationError/warning 回显 provider body/raw output；heuristic JSON repair 由第 4.7.10 节替代 |
| `ui_skill_optimization` | `optimize_skill_with_ai` 经相同 facade/role/Schema | 不扩大 Skill/MCP 权限 |
| `api_document_extractor` | API testing doc extractor 经 Gateway | request header/body 先走最小上下文/DLP，不把凭证 header 送入 prompt |
| `api_naming` | API naming 经 Gateway | 同上 |
| `api_mock_data` | API mock data 经 Gateway | 不生成/回显真实 secret/Token/Cookie |
| `api_description` | API description 经 Gateway | 同上 |
| `browser_agent_text` | 建立 route/SecretRef 与 `GatewayChatModelCompatibility` seam、fake contract；生产 caller 默认不在 allowlist | Browser Use 多轮 agent/tool/AIRun 恢复、页面控制与 LangChain tool loop 完整迁移属于 `WP-602`，WP-103 不宣称消除该直连 |
| assistant Dify | `DifyConfig` 增加 project/SecretRef compatibility link，serializer/error 安全化；新路径使用批准 endpoint + SecretRef | Dify REST 是 external workflow，不创建 LLMModelRoute/PromptVersion/LLMInvocation，不受 provider fallback 选择 |

`apps.requirement_analysis.ai_models` 的重复模型模块在 WP-103 只加 deprecation/零 import contract，不删除或生成第二套 migration。任何未知 caller 都 fail closed；业务代码不得绕过 facade 直接从 legacy config 取 key、构造 Authorization header 或记录 provider response。

三套配置的兼容字段：

| 模型 | 新 nullable 字段 | 规则 |
|---|---|---|
| `requirement_analysis.AIModelConfig` | `project(PROTECT)`, `secret_ref(SecretRef, PROTECT)`, `model_route(LLMModelRoute, PROTECT)` | `project=NULL` 只表示 legacy platform row；v2 选择时 route/SecretRef scope 必须匹配，role 映射精确 |
| `api_testing.AIServiceConfig` | `project(PROTECT)`, `secret_ref(PROTECT)`, `model_route(PROTECT)` | 现有 created_by 过滤仍保留；v2 route 再执行项目权限 |
| `assistant.DifyConfig` | `project(PROTECT)`, `secret_ref(PROTECT)` | SecretRef 固定 `purpose=other`；不关联 LLMModelRoute，endpoint 另经 approved Dify endpoint policy |

这些 migration 只加 nullable FK/索引/约束，不运行 `RunPython/RunSQL`，不扫描表，不读取/复制/加密/打印旧 key，也不从 legacy `base_url/model_name` 自动生成 route。管理员在部署后按以下显式流程操作：

1. 在环境/Vault 配置 secret；创建只含 locator/version 的同 scope `SecretRef`。
2. 创建 endpoint registry entry、candidate `LLMModelRoute`、PromptVersion/capability/evaluation 证据；无 Dify route。
3. 通过授权 service 将具体 legacy row 绑定 project/SecretRef/route；绑定操作只接收引用 UID，不接收/显示旧 key。
4. 运行 counts/UID-only readiness audit；禁止命令输出 locator、base URL、model raw、key length/prefix/masked slice。
5. 对 caller 开启 v2 后只读 SecretRef/route。选中新路径但引用缺失、revoked、scope/role mismatch 或 provider 失败时 fail closed，**不得在同一请求回退 legacy 明文**。
6. 未进入 caller allowlist 的旧路径继续原行为，因此所谓 dual-read 是“按 caller 分流的两条路径并存”，不是“新读失败再读旧字段”。
7. 观察期确认 legacy sensitive-field read counter 为 0 后，另立 migration 直接清空/删除旧字段；不得导出、回填或在 reverse 恢复其值。

connection test 只能返回固定 capability/status/code/trace UID，不返回 key 长度/前缀、endpoint response body、model list 原文或 SDK exception。普通 serializer 对 legacy key 至少 write-only 且永不生成基于原值片段的 mask；新 API 只接受 SecretRef/route UID。错误 scrubber 覆盖 requirement/UI/API testing/Dify 的所有兼容 surface。

#### 4.7.13 双门闩、caller allowlist、rollout 与 rollback

`WP-103` 不增加第 13 个全局根开关，复用：

```text
root logical flag: ai_orchestration
root env:          TESTHUB_AI_ORCHESTRATION_ENABLED
secondary setting: AI_WORKFLOW_V2
secondary env:     TESTHUB_AI_WORKFLOW_V2_ENABLED
caller setting:    AI_WORKFLOW_V2_CALLERS
caller env:        TESTHUB_AI_WORKFLOW_V2_CALLERS
```

secondary 仍只接受严格 `true/false`，缺失为 false、显式空值非法；caller env 是逗号分隔的第 4.7.12 节闭集，缺失/空集合表示没有 legacy caller 迁移，去除外围空白后重复/空 token/未知值非法。新增 system check 使用稳定 `ai_platform.E005`（secondary 非严格 bool）、`ai_platform.E006`（secondary=true 但 root=false）、`ai_platform.E007`（caller mapping 非闭集/secondary=false 却非空），错误只列 setting/caller 名，不回显原始环境值。

| root | secondary | caller 在 allowlist | 行为 |
|---:|---:|---:|---|
| false | false | 任意 | 仅无秘密 health；新 workflow/API/worker/provider 全关闭，legacy 完全不变 |
| false | true | 任意 | 非法配置，system check fail closed |
| true | false | 任意 | Schema/model/management/read-only status 可部署验证；不执行新 workflow，不重路由 legacy |
| true | true | false | 新 code-owned workflow 可按 domain flag 使用；该 legacy caller 仍走旧路径 |
| true | true | true | caller 必须通过 facade/AIRun/Gateway 或 Dify SecretRef path；配置不完整时失败，不回退明文 |

`AI_WORKFLOW_V2_CALLERS` 不是权限系统；facade 仍必须验证用户、project、role、route、budget 和 DLP。`requirement_analysis_v2` 等 domain root 必须与上述两门闩同时满足。health/check/import 不做 endpoint capability probe。平台不自动执行“双调用影子比较”，避免双倍成本、数据外发和重复副作用；影子评测只能由离线黄金集/显式 evaluation Run 触发。

rollout 顺序：

1. 部署 `ai_orchestration.0001_initial` 和 nullable compatibility migrations，所有 flags 关闭；验证 forward/reverse、无数据操作。
2. 通过显式管理流程配置 SecretRef、PromptVersion、route/capability/evaluation；只使用 fake/cassette，真实无敏感 smoke 需操作员批准。
3. root=true、secondary=false，验证 model/status/health 无网络和旧行为回归。
4. secondary=true、caller allowlist 仍空，验证新 workflow/fake provider、CAS/lease/watchdog。
5. 仅加入 `requirement_generation`，按项目/内部用户灰度；稳定后再逐个加入 UI case/skill 与四个 API testing caller。
6. `browser_agent_text` 只在 WP-602 接受其 tool/恢复矩阵后加入；Dify 使用独立 SecretRef readiness，不注册 Gateway caller。
7. 观察 metrics：新/旧调用数、legacy secret read、schema repair、unknown outcome、fallback、token/cost、Run recovery；任一安全/一致性异常立即移除 caller 或 secondary=false。
8. legacy read 连续观察期为 0 且专项矩阵通过后，单独评审旧字段删除；本 WP action 2 不预创建删除 migration。

删除旧字段前 rollback：从 caller allowlist 移除或 secondary=false，旧字段未触碰，可恢复旧行为；新 Run/invocation/artifact 保留只读审计，不删除。root 可关闭业务入口，但不能删除已写状态。

删除旧字段后 rollback：只能关闭新入口、修复 route/provider 后恢复；不得 reverse migration 伪造旧 key。若业务必须回旧路径，管理员只能从正式 secret source 重新供应并走独立安全变更，不能从日志、备份输出或 SecretRef locator 推导值。

#### 4.7.14 Migration 顺序、WP 子动作与非范围

精确 migration 顺序：

```text
ai_orchestration.0001_initial
  depends on core.0004_secret_ref
  depends on projects.0005_project_uid_constraints
  depends on AUTH_USER_MODEL
  creates only AIRun, AIRunStage, AIRunTransition,
               RetrievalTrace, ContextBundle, PromptVersion,
               LLMModelRoute, LLMInvocation + indexes/constraints
  contains no RunPython, RunSQL, prompt seed, route seed or external call

requirement_analysis.0003_ai_gateway_compat
  depends on its current 0002 leaf + ai_orchestration.0001_initial
  adds only nullable project/secret_ref/model_route + indexes/constraints

api_testing.0003_ai_gateway_compat
  depends on its current 0002 leaf + ai_orchestration.0001_initial
  adds only nullable project/secret_ref/model_route + indexes/constraints

assistant.0003_dify_secret_ref_compat
  depends on its current 0002 leaf + core.0004 + projects.0005
  adds only nullable project/secret_ref + indexes/constraints
```

`ui_automation.0027` 是可用的下一编号，但本基线不为纯 facade 无故创建 migration；若后续发现确需 schema，必须先修改本节。所有新 migration 受现有 ignore 规则影响，提交时只对精确文件 `svn add`/Git force-add，禁止 `git add .`。

WP-103 子动作顺序固定为：

1. action 1：静态边界盘点（已完成）。
2. action 2：本节 + `DEC-017` + 第 18.10 节设计门（已完成）。
3. action 3：只实现纯 contracts/enums/canonical JSON/hash/ToolPolicy 与定向单元测试（已完成）；未建模型/migration、未导入 provider SDK、未联网。
4. action 4：实现八个模型、`ai_orchestration.0001_initial`、约束/immutability/forward-reverse migration 测试（已完成）。
5. action 5：实现 workflow registry、CAS/state transition、stage claim/lease/heartbeat/watchdog/checkpoint/child Run，持久化 client idempotency digest，并接入 deterministic non-LLM stage（已完成）。
6. action 6：实现 provider-neutral Gateway、artifact/result record、fake provider、strict structured output/一次 repair、错误/timeout/retry/fallback/unknown-outcome 测试（已完成）。
7. action 7：实现 internal GPT adapter 与默认未注册 Claude extension 的 cassette/零网络契约；不调用真实 provider（已完成）。
8. action 8：实现三套 nullable compatibility migrations、SecretRef/route binding/readiness 与双门闩/caller parser（已完成）。
9. action 9：按第 4.7.12 节迁移 requirement/UI case/API testing/Dify safe surface；Browser Use production caller 保持关闭（已完成）。
10. action 10：执行第 18.10 节完整专项/既有回归/rollout rollback 验收，才可判定 WP-103（下一动作）。

`WP-103` 不实现知识检索算法（WP-303）、RequirementAnalysis/Coverage/TestCase 业务 Schema（WP-401/402）、Browser tool loop/Playwright 执行（WP-602）、真实 Vault（WP-801）、公开 SecretRef CRUD、自动 Prompt/route 激活、真实模型环境探测、MCP secret 迁移或旧明文字段删除。Dify 不进入 LLM Gateway；任何尚未完成专项测试的 caller 都保持 flags off。

### 4.8 WP-201 知识模型与上传解析精确契约

本节是 `WP-201` 的实现级 SSOT，收敛第 4.3、5.1～5.4、14、15.5 与 18.11 节。实现不得根据旧逻辑模型摘要补猜字段，也不得以 legacy 上传“目前能解析”为由绕过 quarantine、安全扫描、ArtifactManifest 或恢复协议。

#### 4.8.1 代码归属、硬边界与非范围

- `apps.knowledge` 负责六个公共模型：`KnowledgeSource`、`SourceSyncCursor`、`KnowledgeArtifact`、`ArtifactRevision`、`KnowledgeChunk`、`IngestionJob`，以及纯 contracts、上传 ingestion、parser registry、`ParsedDocument v1`、hierarchical chunker 和安全状态机。
- `SourceSyncCursor` 在 WP-201 一并建成通用、默认 inert 的基础 Schema。手工上传 source 永不创建或更新 cursor；Confluence/Jira/MCP 的 cursor Schema、写入者、远端分页/删除语义分别属于 WP-203/WP-204/WP-205 和后续 MCP 工作包。
- 复用 `apps.core.identifiers` 的 UUIDv7、`ArtifactManifest v1`/Django Storage adapter 和现有 Projection Outbox；不得建立第二套 UUID、manifest 表、对象存储直连或请求内 Qdrant/Neo4j 双写。
- `apps.requirement_analysis.services.DocumentProcessor` 依赖本地 `.path`/`open()`，`apps.ui_automation.ai_case_generator.parse_uploaded_case_source` 一次性读入上传体并在 Django 进程内解析 ZIP/XML。二者只作为兼容回归和脱敏 fixture 参考，不能被新 ingestion、parser 或安全检查直接调用。
- WP-201 不实现 Qdrant point/handler（WP-202）、远端 connector（WP-203～205）、实体抽取/Neo4j 投影（WP-302）、LLM parent summary/OCR caption、真实 Vault、公开文件下载、legacy 数据迁移或旧上传 API 替换。
- 普通 import、Django check、migration、health 和纯 contract 测试不得实例化 storage、scanner、MIME detector、parser service、Celery broker或任何网络 client。

#### 4.8.2 闭集、canonical JSON/hash 与安全值对象

实现必须提供 fail-closed parser；未知值、`bool` 冒充整数、字符串子类旁路和大小写/空白猜测全部拒绝。闭集固定为：

| 闭集 | 值 |
|---|---|
| `SourceType` | `upload, confluence, jira, mcp` |
| `SourceStatus` | `draft, active, disabled, tombstoned` |
| `ArtifactKind` | `document, page, issue, test_case, test_plan, defect, attachment, comment, image, structured_data, other` |
| `ArtifactStatus` | `active, tombstoned` |
| `ACLMode` | `project, source_acl, restricted` |
| `RevisionStatus` | `pending_security, quarantined, processing, chunks_ready, indexing, ready, degraded, failed, tombstoned` |
| `ChunkKind` | `leaf, parent_summary, table_row, comment, image_caption, code_block` |
| `IngestionJobType` | `upload, reparse, full_sync, incremental_sync, reconcile` |
| `IngestionJobStatus` | `queued, running, retry_wait, pause_requested, paused, cancel_requested, cancelled, succeeded, failed, dead_letter` |
| `IngestionStage` | `received, quarantined, security_validated, raw_stored, parsed, chunked, committed, projection_enqueued, completed` |

所有 identity/config/cursor/ACL/locator/checkpoint/stats 使用同一 exact canonical JSON：只接受普通 JSON object/array/string/integer/boolean/null；object key 必须为普通非空字符串；拒绝 float、NaN/Infinity、bytes、tuple/set、UUID/Decimal 对象、循环引用和容器/标量子类。序列化采用 key 逐 Unicode code point 排序、compact separators、UTF-8、`ensure_ascii=false`，字符串必须是有效 Unicode；hash 一律为 canonical bytes 的小写 64 字符 SHA-256。

除本节另有更小上限外，单个数据库 JSON 值的 canonical bytes 上限为 65,536；`locator` 为 16,384，chunk `attributes` 为 32,768。JSON 与普通错误面禁止保存 credential、Authorization/Cookie、带凭证 next-link、SecretRef locator/value、请求 body、原始异常、scanner/parser 原始响应、任意本地路径、storage key、正文或客户端原始幂等键。SecretRef 在普通 serializer 中只投影 `has_auth`，不返回其 UID、provider、locator 或 version。

action 3 将下列安全值对象的 v1 wire Schema 固定下来；这些对象均为 Pydantic 2 `strict/frozen/extra-forbid`，并隐藏校验输入，未知字段和字符串/整数子类不得进入：

- `KnowledgeProcessingProfile` 使用上文 `knowledge-processing-profile/1.0` 的 11 个固定字段；六个可变 capability/version 字段只接受 pinned version token，normalizer/chunker/tokenizer name 逐字节固定。其 canonical hash 是 `processing_profile_sha256`。
- `ACLSnapshot` 使用 `schema_version=knowledge-acl-snapshot/1.0`、`mode` 和 ordered `entries`。每项只含 `principal_type=project|user|group|role|everyone`、`principal_sha256` 与 `effect=allow|deny`；按 `(principal_type, principal_sha256, effect)` 排序，同一 `(type, hash)` 只能出现一次。`project` mode 的 entries 必须为空，`source_acl/restricted` 必须非空；principal 原值没有字段可进入。
- `Locator` 使用 `schema_version=knowledge-locator/1.0`，并始终序列化闭集键 `page/sheet/cell/section/table/row/paragraph/comment/block`，未使用项为 null；至少一项非 null。page 为一基正整数，其余 ordinal 为非负整数；cell 为大写 A1/A1-range 且必须同时有 sheet，section 必须是下文 canonical structural path，block 必须是稳定 block ID。URL、path、header、正文、manifest/storage key 没有字段可进入。
- `IngestionCheckpoint` 使用 `schema_version=knowledge-ingestion-checkpoint/1.0`、`stage`、成对 nullable `manifest_uid/manifest_sha256`、非负 `batch_offset/batch_count` 与正整数 `expected_version`；`IngestionStats` 使用 `schema_version=knowledge-ingestion-stats/1.0` 以及 `bytes_received/bytes_stored/pages_processed/blocks_parsed/chunks_emitted/batches_committed/retries/warnings` 八个非负 63-bit 计数。两者均不提供任意 string metadata 或 error/body/key 字段。

#### 4.8.3 KnowledgeSource 与 SourceSyncCursor

`KnowledgeSource` 精确字段：

| 字段 | 契约 |
|---|---|
| `uid` | UUIDv7 主键，服务端生成 |
| `project` | `Project` FK，`PROTECT` |
| `source_type` | `SourceType`，不可变 |
| `source_key` | 1～255 字符稳定 identifier，NFC 后匹配 `[a-z0-9][a-z0-9._:-]{0,254}`，不可变 |
| `display_name` | 1～255 字符安全展示名，不作为 identity/storage key |
| `status` | `SourceStatus`；tombstone 需时间戳 |
| `base_url` | nullable，最多 2048；userinfo/fragment 存在时拒绝，只保存通过 allowlist policy 的规范 URL；upload 必须为空 |
| `auth_ref` | nullable `SecretRef` FK，`PROTECT`；upload 必须为空 |
| `scope_config, sync_policy` | bounded canonical 安全 JSON，默认空 object |
| `config_hash` | 服务端从 source type/base URL/两个配置的 canonical identity 派生 |
| `config_version` | 正整数 CAS，配置成功变更时加一 |
| `created_by` | 用户 FK，`PROTECT` |
| `created_at, updated_at, tombstoned_at` | UTC；状态与 tombstone 时间双向约束 |

数据库唯一约束为 `UNIQUE(project, source_type, source_key)`；`project/source_type/source_key` 一经创建不可变，普通 `save`、QuerySet update 和 bulk update 均不得绕过。手工上传使用每项目惰性创建的 singleton：`source_type=upload, source_key=manual_upload`；migration 不 seed，服务在获授权的上传事务中 `get_or_create` 并精确核对持久 identity。

`config_hash` 的 exact canonical object 固定为 `{"base_url_or_null":"<canonical URL|null>","schema_version":"knowledge-source-config/1.0","scope_config":{},"source_type":"<closed value>","sync_policy":{}}`；两个配置值保留其已验证的 bounded canonical JSON，`base_url` 为空时必须是 JSON null。hash 是该 object canonical UTF-8 bytes 的小写 SHA-256，调用方传入的 digest 一律覆盖。

`SourceSyncCursor` 精确字段为 UUIDv7 `uid`、`project`、唯一 `source`、`cursor_schema_version`（1～64）、bounded canonical `cursor`、`cursor_hash`、nullable `etag_hash`、nullable `last_remote_updated_at/last_success_at`、正整数 CAS `version` 与时间戳。服务必须验证 `project == source.project`，只允许 adapter 定义的稳定安全 cursor；禁止远端响应体、正文、请求 header、带 credential URL 或 secret-like key。WP-201 只创建模型/contract，不注册 remote writer；upload source 存在 cursor 必须被完整校验和专项测试拒绝。

#### 4.8.4 KnowledgeArtifact

精确字段为：UUIDv7 `uid`、`project`、`source`、`external_id`（1～2048）、服务端 `external_id_hash`、`artifact_kind`、`title`（最多 512）、nullable sanitized `canonical_url`（最多 2048）、`status`、`acl_mode`、bounded canonical `acl_snapshot`、`acl_hash`、nullable `current_revision`、正整数 `next_revision_number`、`created_by` 和 UTC create/update/tombstone 时间。

- 数据库唯一约束为 `UNIQUE(source, external_id_hash)`；服务在 hash 命中后必须常量边界地精确比较 `external_id`，hash 相等但原文不同固定报安全 conflict，不能仅信任 hash。
- `project` 必须等于 `source.project`；`project/source/external_id` 不可变。ACL snapshot 只能保存稳定 principal/type/allow-deny 标识，不保存 session、远端响应或个人敏感原文；`acl_hash` 由服务端重算。
- 普通手工上传未指定 `artifact_uid` 时，`external_id=sha256:<raw_content_hash>`；相同内容定位同一 artifact。相同文件名但内容不同创建不同 artifact，文件名/title 不参与 identity 或 storage key。
- 显式提交 `artifact_uid` 时，必须是同项目、同 upload source、active 且调用者有写权限的现有 artifact；在该 artifact 下创建/复用 revision。不得以显式 UID 把内容挂到其他项目或 remote source。
- `current_revision` 只能指向同 artifact、`chunks_ready/indexing/ready/degraded` 状态的 revision；普通读取只暴露 current。pending/quarantined/failed 历史需要更高审计权限且不返回 manifest/checkpoint 原文。

`external_id_hash=sha256(external_id 的 UTF-8 bytes)`；`external_id` 必须先验证为普通有效 Unicode 非空字符串且最多 2,048 UTF-8 bytes。`acl_hash` 是 strict `ACLSnapshot` 经 action 3 contract 验证后的 canonical bytes SHA-256；`acl_mode` 必须逐字节等于 snapshot 内的 mode。两个 digest 都由服务端覆盖调用方输入。

#### 4.8.5 ArtifactRevision、processing profile 与不可变版本

精确字段为：UUIDv7 `uid`、`project`、`artifact`、正整数 `revision_number`、`raw_content_hash`、非负 `raw_size`、bounded canonical `processing_profile`、服务端 `processing_profile_hash`、服务端 `identity_hash`、安全 `display_filename`、服务端 `detected_mime`、nullable `raw_manifest/parsed_manifest`、`parser_name/version`、`normalizer_version`、`chunker_version`、`tokenizer_name/version`、nullable `chunk_set_hash/chunk_count`、nullable 安全 `source_revision/remote_updated_at`、`status`、nullable `safe_error_code/safe_error_digest`、`created_by` 与 UTC 时间戳。

`display_filename` 经过 basename、NFC、控制字符/分隔符清理，最多 255 UTF-8 bytes，只用于显示。manifest 必须重新按 `ArtifactManifest v1` 校验 project/type/hash/size；`raw_manifest` 只能在 quarantine→永久存储复制并复核后一次写入，`parsed_manifest`、处理版本、chunk set 和错误字段均按状态 write-once，不能把旧 parsed output 原地覆盖。

processing profile 是上传接收时冻结的安全/解析策略快照，至少包含：

```json
{
  "schema_version": "knowledge-processing-profile/1.0",
  "security_policy_version": "<closed version>",
  "mime_policy_version": "<closed version>",
  "parser_registry_version": "<closed version>",
  "parser_route_policy_version": "<closed version>",
  "normalizer_version": "knowledge-normalizer/1.0",
  "chunker_version": "hierarchical-chunker/1.0",
  "tokenizer_name": "cl100k_base",
  "tokenizer_version": "<pinned version>",
  "dlp_policy_version": "<closed version>",
  "ocr_capability_version": null
}
```

profile 必须是服务端从已注册 capability snapshot 派生的 bounded canonical object；客户端只能选择获准 alias，不能提交任意版本/route。ordered primary/fallback policy 是 profile 一部分，实际选中的 parser 另行记录；已经 ready 的同 profile 结果不会因服务临时可用性变化自动改写，升级必须创建新 profile/revision。

模型必须保存 action 3 `ProcessingProfile` 验证后的完整 canonical JSON 快照，并由其 canonical bytes 服务端派生 `processing_profile_hash`；两者与 raw hash/identity 一并不可变，普通 save、QuerySet update 与 bulk update 都不得绕过。只保存 hash 而不保存 snapshot 无法审计接收时的安全、MIME、parser route、DLP、tokenizer/chunker 或 OCR 策略，因此不满足 DEC-018。

revision identity 的 canonical bytes（以下已按 key 排序并 compact 展示）为：

```json
{"processing_profile_sha256":"<64 lowercase hex>","raw_content_sha256":"<64 lowercase hex>","schema_version":"knowledge-revision-id/1.0"}
```

`identity_hash=sha256(canonical bytes)`；数据库约束为 `UNIQUE(artifact, revision_number)` 与 `UNIQUE(artifact, identity_hash)`。同 raw/profile 重复上传幂等复用；raw 相同而安全、parser route policy、normalizer、chunker、DLP、tokenizer 或 OCR profile 改变时允许新 revision。`revision_number` 只能在锁定 artifact 后从 `next_revision_number` 分配并同时递增，失败事务不得消耗号码。

`pending_security→quarantined|processing|failed`；processing 完成后进入 `chunks_ready`，这是 WP-201 的正常终点。`indexing/ready/degraded` 由 WP-202 及后续投影 readiness policy 推进；WP-201 不伪造向量/图已就绪。任何 tombstone 保留历史 identity/manifest 引用并由显式 retention 流程处理，不做递归目录删除。

#### 4.8.6 KnowledgeChunk 与确定性身份

`KnowledgeChunk.uid` 是 64 字符小写 SHA-256 主键，不使用 UUIDv7，因为 chunk 是 revision 的确定性子记录而不是聚合根。其余字段为 `project`、`revision`、正整数零基 `ordinal`、nullable self `parent_uid`、`chunk_kind`、canonical `structural_path`、`structural_path_hash`、bounded DLP-processed `text`、`source_text_hash`、`search_text_hash`、正整数 `token_count`、strict `locator`、strict `attributes`、`derived` 与 `created_at`。

- 约束至少包含 `UNIQUE(revision, ordinal)` 与 `UNIQUE(revision, structural_path_hash)`；服务对 path hash 命中后必须精确比较路径。`project == revision.project`，parent 必须是同 revision、较早 ordinal，且不能形成环。
- structural path 的每个 typed segment 先做 NFC，拒绝空值/控制字符，使用 RFC 6901 的 `~0/~1` escaping 后以 `/` 连接；同层同名用稳定 source ordinal 消歧，禁止标题数据库 ID、随机数或处理时间进入路径。
- `text` 是执行项目 DLP/PII 策略后的检索文本，UTF-8 上限 131,072 bytes 且不得超过 1,200 tokens；`source_text_hash` 对规范化源片段计算，`search_text_hash` 对最终 text 计算。完整 parsed 内容只在受控 ArtifactManifest 中，不进入普通模型 JSON。
- `locator` 只允许 page/sheet/cell/section/table/row/paragraph/comment/block 等闭集定位字段；`attributes` 只允许 language、heading level、table header hashes 等安全小元数据。二者禁止文件路径、storage key、URL query/header、正文或异常原文。

`structural_path_hash=sha256(canonical structural path 的 UTF-8 bytes)`；`search_text_hash=sha256(最终 text 的 UTF-8 bytes)`。`source_text_hash` 由上游对规范化源片段计算并作为小写 SHA-256 写入；模型不从最终 text 猜测源片段 hash。

chunk UID 的 canonical bytes（以下已按 key 排序并 compact 展示）为：

```json
{"chunk_kind":"<closed value>","revision_uid":"<canonical UUIDv7>","schema_version":"knowledge-chunk-id/1.0","search_text_sha256":"<64 lowercase hex>","structural_path":"<canonical path>"}
```

对其 canonical UTF-8 bytes 计算 SHA-256。chunk set 按 ordinal 排序，对 `{"schema_version":"knowledge-chunk-set/1.0","revision_uid":"...","chunk_uids":[...]}` 计算 hash；expected count、连续 ordinal、每个 UID 和 set hash 任一不符不得切换 current。WP-201 不新增 `qdrant_point_id`；WP-202 用 chunk UID 决定 point mapping。

action 3 固定 structural path wire：每个 source segment 是闭集 `segment_type`、非负 `source_ordinal` 与非空 NFC `value`；先形成 `<segment_type>:<source_ordinal>:<value>`，再对整个 segment 执行 `~→~0`、`/→~1`，最后以前导 `/` 连接。ordinal 必须是无前导零十进制，路径非空且最多 8,192 UTF-8 bytes；闭集类型为 `document/page/sheet/section/heading/list/list_item/table/table_row/paragraph/comment/code/image/image_caption/page_break/block`。chunk-set wire 中 `chunk_uids` 是调用方按零基 ordinal 提供的非空 ordered array，最多 200,000 项、每项唯一且为小写 SHA-256；空文档不得以空 set 冒充成功提交。

#### 4.8.7 IngestionJob、CAS、lease、checkpoint 与状态机

精确字段为：UUIDv7 `uid`、`project/source`、nullable `artifact/revision`、`requested_by`、`job_type/status/stage`、正整数 CAS `version`、`request_fingerprint`、nullable `idempotency_key_digest`、`attempts/max_attempts/next_retry_at`、nullable `lease_owner/lease_token/lease_expires_at/heartbeat_at`、strict `checkpoint/checkpoint_hash`、strict `stats/stats_hash`、private write-once `quarantine_manifest`、nullable `safe_error_code/safe_error_digest`、nullable `requeue_actor/requeue_reason`、`requeue_count`、started/completed/create/update 时间。`lease_token` 必须为随机 UUIDv4。

- WP-201 只执行 `upload/reparse`；其余 job type 是公共 Schema，remote writer 由 connector WP 实现。`project` 必须等于 source/artifact/revision 的 project，revision 必须属于 artifact。
- 原始 `Idempotency-Key` 只在请求内使用，持久化小写 SHA-256 digest。`request_fingerprint` 是 project/source/optional artifact/raw hash/size/processing profile/规范 title 的 canonical hash；`UNIQUE(project, idempotency_key_digest)` 仅在 digest 非空时生效。同 key/同 fingerprint 返回同 job，同 key/不同 fingerprint 固定 409 且不回显两者内容。
- job `version` 保护所有控制转换；锁顺序固定为 artifact→revision→job。claim 只对可运行 head job，在短事务内把 queued 置 running、attempt 加一、生成完整 lease 三元组；scanner/parser/storage/chunker 在事务外执行。
- `running/pause_requested/cancel_requested` 持有 matching lease 时允许 heartbeat，保证控制请求抵达安全 checkpoint 前不会因不可续租而失效；普通 checkpoint ack/retry/permanent fail 只允许 running，请求态只允许对应的安全 pause/cancel 确认。owner/token/status/expiry/expected version 任一不匹配都拒绝 stale worker。watchdog 只回收过期 lease；未达上限进入 retry_wait，达到上限进入 dead_letter。backoff 必须确定性、有界且记录下一时间，不在事务内 sleep。
- 控制转换：queued/retry_wait 可直接 paused/cancelled；running 接收 pause/cancel 时先变 `pause_requested/cancel_requested`，worker 在安全 checkpoint 变 paused/cancelled；paused 经显式 resume 回 queued；retry_wait 经调度回 queued；failed/dead_letter 只有带 actor/reason 的显式 requeue 才回 queued；succeeded/cancelled 不回退。
- stage 单调前进；retry 可在同 stage 重入，不能跳过 `security_validated/raw_stored/parsed/chunked/committed`。checkpoint 只保存 schema version、stage、manifest UID/hash、batch offset/count、expected version 等恢复引用，不保存正文、request body、原 filename、任意路径、storage key、SecretRef、原始异常或 scanner/parser 响应。
- API 接收完成后先有界流式写 quarantine，再在短事务中创建/复用 manual source、artifact、pending revision 与 job；quarantine 写成功而 DB 失败由 manifest/hash 驱动的补偿对账清理。duplicate Celery delivery 必须由 job CAS、revision identity、chunk unique key 和 final transaction 四层幂等吸收。

`checkpoint_hash` 与 `stats_hash` 分别是 strict `IngestionCheckpoint`/`IngestionStats` 经 action 3 contract 验证后的 canonical bytes SHA-256；两个 digest 均由服务端覆盖调用方输入。checkpoint 的 stage 必须等于 job stage，空/default checkpoint 也必须是完整 v1 value object，不能以任意空 object 绕过。

request fingerprint 的 exact canonical object 固定为 `{"artifact_uid_or_null":"<UUIDv7|null>","processing_profile_sha256":"<64 lowercase hex>","project_uid":"<UUIDv7>","raw_content_sha256":"<64 lowercase hex>","raw_size_bytes":<nonnegative integer>,"schema_version":"knowledge-ingestion-request/1.0","source_uid":"<UUIDv7>","title":"<canonical title>"}`；这里展示的顺序就是 canonical key 顺序。title 先 NFC，再将连续 Unicode whitespace 折叠成单个 ASCII space 并去首尾空白；结果必须非空、最多 512 UTF-8 bytes，控制/格式/surrogate 字符拒绝。raw size 上限沿用平台 512 MiB 硬限制；任一字段变化都必须改变 fingerprint。

#### 4.8.8 上传 API、安全检查与 quarantine

上传必须使用独立 storage alias，例如配置层的 `knowledge_quarantine`；该 alias 不得挂到普通 MEDIA URL、下载 API、静态文件服务或通用 Artifact 列表。quarantine object key 只从服务端 UUID/hash 派生，原 filename、title、用户名、project 名不得进入 key。

固定顺序为：

1. 认证、项目权限及第 4.8.12 节三门闩；关闭时在读取 multipart 正文前返回 404。
2. 有界流式读取；客户端 `Content-Length` 只用于早拒绝，服务端逐 chunk 计数才是大小事实，禁止无界 `read()`。
3. 生成安全 `display_filename`，流式计算 SHA-256 并写 quarantine；部分写入/客户端断开必须幂等清理。
4. 冻结 processing profile，在短事务内创建/复用 upload source、artifact、revision、job；普通 API 只返回安全 UID/status。
5. ingestion worker 用服务端 MIME detector 检查 magic、扩展名/MIME 一致性、容器结构和病毒；scanner/detector 通过显式 immutable registry 注入。
6. 扫描通过后从 quarantine 流式复制到永久 ArtifactStorage，重新计算 size/hash 并与 revision 比较；验证通过才一次写入 raw manifest，随后删除 quarantine 副本。
7. parser/chunker 只读永久、已验证 manifest。最终 current 切换前不得从普通读 API 暴露新 chunks。
8. 成功删除失败、DB 失败或 Worker crash 产生的 quarantine/permanent orphan 由显式 reconciliation/retention 清理；不得扫描并递归删除宽泛目录。

scanner 未注册、不可用、超时或返回不可判定结果时必须 fail closed：内容不进入 parser；可恢复基础设施故障进入 `retry_wait`，明确 malware/格式安全失败使 revision 为 `quarantined/failed` 并只保存固定错误码与 digest。普通 CI 使用 deterministic fake；import/check/migration/health 不探测 ClamAV、Docling 或任何外部服务。

默认/硬限制固定为：默认单文件 50 MiB；平台 ArtifactManifest 硬上限 512 MiB；filename 255 UTF-8 bytes；容器 entry 10,000；总展开 1 GiB；单 entry/总压缩比 100；文档 2,000 页；图片 decoded pixels 100 megapixels；JSON/YAML/XML 的深度、节点、字符串和总输出均显式有界。项目配置只能收紧默认值，放宽到平台硬上限需要受审计配置版本。

一般 ZIP/TAR/7z 上传不支持；DOCX/XLSX 等 OOXML 容器仍必须拒绝绝对路径、`..`、反斜杠穿越、符号/硬链接、重复/大小写冲突 entry、zip bomb 与嵌入可执行内容。拒绝宏文档格式；XML 禁止 DTD/external entity，YAML 只允许 safe parser，HTML 移除 script/style/event handler 且不抓外链资源，公式/宏/嵌入对象不执行。图片 OCR 必须有显式 capability；未配置时返回安全 unsupported/capability 错误，不能假装提取成功。

#### 4.8.9 Parser protocol、Docling/fallback 与资源隔离

parser protocol 只接收已通过 `ArtifactManifest v1` 再校验的受控 binary stream、服务端 detected MIME、frozen processing context 和限额；返回 strict `ParsedDocument v1`。协议禁止本地 path、Django UploadedFile、任意库对象、generator 逃逸、临时路径和异常 `repr`。

registry 必须显式构造、版本化、immutable，以 detected MIME + frozen capability snapshot 选择 route。fallback 只允许配置的单跳、同格式、确定性 route；malware/security/limit/corrupt、MIME mismatch、parser 输出 Schema 失败不得 fallback。只有 Docling unavailable/unsupported 才可进入该 profile 已声明的 fallback：

| MIME/格式 | primary | 允许的单跳 fallback |
|---|---|---|
| PDF | Docling | pypdf，仅数字 PDF；无文本不得冒充 OCR 成功 |
| DOCX | Docling | python-docx |
| XLSX | Docling | 安全 read-only spreadsheet parser |
| CSV/TXT/Markdown/JSON/YAML/HTML | 确定性内置 parser | 无隐式跨格式 fallback |
| PNG/JPEG | 显式 OCR adapter | 无 capability 时 fail closed |

parser SDK/service 只能在 Celery ingestion worker 的资源隔离边界运行；不得在 API transaction 内解析或联网。实现必须设置 wall-clock、CPU/内存、文件描述符、输出 bytes/blocks/pages 限额并可取消；错误只映射固定 code/digest。临时文件若第三方库不可避免，必须位于单 job 隔离目录、随机服务端命名、权限收紧并在成功/失败后清理，且 path 不进入 model/log/API；Storage adapter 始终不得调用 `.path`。

#### 4.8.10 ParsedDocument v1 与 hierarchical chunking v1

`ParsedDocument` 使用 `schema_version=parsed-document/1.0`、detected MIME、nullable title/language、安全 document attributes、ordered blocks 与 parser diagnostics counts。每个 block 必须有稳定 `block_id`、`block_kind`、canonical structural path、nullable text、strict locator/attributes、`derived` 和 ordered child refs；extra field 禁止。block kind 至少覆盖 heading/paragraph/list item/table/table row/code/comment/image caption/page break。不得返回原二进制、任意对象、外链内容或异常文本。parsed artifact 的 exact bytes 固定为 strict `ParsedDocument.model_dump(mode=json)` 进入第 4.8.2 节 canonical UTF-8 JSON；上限为 128 MiB parsed text 加每个最多 1,024 bytes 的 block metadata envelope。`parsed_manifest` 必须以该 bytes 的 SHA-256/实际大小、`content_type=application/json` 和 `artifact_type=source_parsed` 逐字段复核。

action 3 固定 `ParsedDocument v1` 的闭集 block kind 为 `heading/paragraph/list_item/table/table_row/code/comment/image_caption/page_break`。blocks 必须非空、ordered、ID/path 各自唯一；child ref 必须指向同一 document 中更后的 block，因而不能自指、悬空、后向引用或成环。`image_caption` 必须 `derived=true`，`page_break.text` 必须为 null；非 null text 必须是有效 Unicode 且单 block 不超过 256 KiB。

安全 metadata 子对象同样固定：document attributes 是 `parsed-document-attributes/1.0 + page_count/sheet_count/source_block_count`；block attributes 是 `parsed-block-attributes/1.0 + language/heading_level/list_depth/table_header_sha256s/test_step_number`；diagnostics 是 `parser-diagnostics-counts/1.0 + warnings/recovered_elements/dropped_unsafe_elements/unsupported_elements/derived_blocks`。所有未知 metadata 拒绝；heading/list/table 专属字段只允许出现在对应 kind，`source_block_count` 和 `derived_blocks` 必须与 ordered blocks 精确一致。

默认界限为 blocks 200,000、单 block UTF-8 256 KiB、parsed text 128 MiB，并同时受原始文件/页数/平台 512 MiB 硬限制；超限整体失败，不能静默截断后标成功。normalizer `knowledge-normalizer/1.0` 保留标题、列表、表头、测试步骤、评论、代码、页/工作表/单元格定位，清洗页眉页脚等规则必须版本化。

`hierarchical-chunker/1.0` 使用固定 `cl100k_base` tokenizer 名称和 pinned 实现版本：目标 400～800 tokens、硬上限 1,200、相邻叶子 overlap 80。标题/列表/规则/状态转换/决策表优先语义完整；表格按“表头 + 行/逻辑块”，不得拆散测试步骤号、动作和预期；代码、评论、图片说明使用相应 chunk kind。过长内容先按结构，再按句子，最后才做可重放 token 边界分割，不按字符猜切。

WP-201 的 `parent_summary` 目标 80～150 tokens，只能由确定性抽取/拼接算法生成、`derived=true`，不调用 LLM，不作为事实引用，也不替代叶子 evidence。OCR/image caption 同样必须 `derived=true` 并记录 capability/version。golden fixtures 必须逐字节锁定 normalized blocks、路径、顺序、overlap、chunk UID 和 chunk-set hash；任何算法或 tokenizer 版本变化都必须形成新 processing profile。

#### 4.8.11 幂等、并发、事务、current revision 与 Outbox

禁止一个大事务包住上传、scanner、对象存储、parser 或全部 chunk。未 current 的 revision/chunks 可以按固定 batch 写入，依赖 UID/ordinal/path unique 幂等；这些数据只对内部 worker/审计可见。batch 失败从 checkpoint offset 继续，重复批次必须精确比较 identity，差异固定 conflict。

最终短事务固定执行：

1. 按 artifact→revision→job 固定顺序 `select_for_update`。
2. 校验 expected job version、running lease owner/token/expiry、artifact/revision/project 与 processing identity。
3. 校验连续 ordinal、expected chunk count、全部 deterministic UID 和 `chunk_set_hash`。
4. 把 revision 从 processing 原子置为 `chunks_ready`，写入 write-once chunk count/set hash/处理版本。
5. 切换 `artifact.current_revision`；旧 revision 保留且不原地修改。
6. 通过现有 enqueue 创建 target=`qdrant`、aggregate=`knowledge_revision`、event type=`knowledge.revision_chunks_ready`、schema version=`knowledge-revision-chunks-ready/1.0` 的 Projection Outbox event。这里的逻辑 payload version 仍为 1.0；namespaced token 是 WP-102 已有 Outbox model/DB `schema_version` 契约要求，不能用 bare `1.0` 绕过或为 action 9 新增 migration。
7. CAS 把 job stage 推进 `projection_enqueued→completed` 并置 `succeeded`，清空 lease。

事务任一步失败时 current pointer、revision 状态、Outbox 和 job success 必须全部回滚。event payload 只包含 project/artifact/revision UID、raw/profile/chunk-set hash、chunk count 和处理版本，不包含 chunk text、filename、title、URL、ACL principal、manifest/storage key 或 checkpoint。WP-202 handler 未注册时 event 保持 pending；job succeeded 只表示 WP-201 chunks 已提交，不表示 Qdrant/Neo4j ready。Neo4j entity event 属于 WP-302，不由 WP-201 提前发送。

SQLite 测试只证明串行语义；真实 MySQL 必须验证并发 duplicate upload、artifact revision number、job CAS/lease、final current switch 与 Outbox unique/ordering。不得以进程锁、Redis 锁或“Celery 通常不重复”替代数据库约束。

#### 4.8.12 API、权限与 feature flags

WP-201 最小业务 API：

- `POST /api/knowledge/uploads/`
- `GET /api/knowledge/sync-jobs/{uid}/`
- `GET /api/knowledge/artifacts/`
- `GET /api/knowledge/artifacts/{uid}/revisions/`
- `GET /api/knowledge/revisions/{uid}/`
- `GET /api/knowledge/chunks/{sha256_uid}/`
- 上述 detail 只提供安全 evidence；不提供普通 raw/quarantine manifest 或正文下载。

POST 使用 multipart `file`、query `project_uid` 授权 project selector、optional multipart `artifact_uid/title` 与 `Idempotency-Key` header；project selector 放在 query 是为了在读取 multipart 正文前完成 gate、认证和项目权限。成功/幂等接受返回 202 和 `job_uid/artifact_uid/revision_uid/status_url/deduplicated`。响应和普通 serializer 禁止 storage alias/key、quarantine/raw/parsed manifest、SecretRef 标识/locator/value、parser/scanner 原始响应、异常文本、checkpoint/stats raw JSON、正文或原 filename 未清理值。

所有 endpoint 先做 root/secondary gate，再做认证和对象级项目权限；UID 猜测、列表/filter/detail、artifact/revision/job/chunk 关系都必须重新约束 project，不能仅信任 URL UID。门闩关闭返回 404；门闩开启后未认证为 401、无项目权限为 403、同幂等键不同 fingerprint 为固定 409、大小/格式/安全错误使用固定无原文 code。

现有 `Project/ProjectMember` 角色映射固定为：Project owner、platform superuser 和 `admin` 可写，并可审计非 current/quarantined/failed 历史 evidence；`developer/tester/viewer` 等已授权成员只读 current evidence。所有角色仍受项目、artifact/revision/job/chunk 关系重验；不在项目中的用户固定 403，已授权项目内猜测其他项目资源固定 404。普通 chunk detail 不返回 `text`、structural path 原值、locator 或 attributes，只返回 UID、ordinal、parent UID、kind、hash、token count、derived 与时间。

写路径必须同时满足：`knowledge_api=true`、`upload_ingestion=true`、`KNOWLEDGE_INGESTION_V2_WRITE=true`。artifact/revision/job/chunk 读路径必须同时满足：`knowledge_api=true`、`KNOWLEDGE_INGESTION_V2_READ=true`。二级环境变量分别为：

- `TESTHUB_AI_KNOWLEDGE_INGESTION_V2_WRITE_ENABLED`
- `TESTHUB_AI_KNOWLEDGE_INGESTION_V2_READ_ENABLED`

两者缺失时关闭，只接受第 15.5 节严格 boolean；不是新的根开关。write/read 可独立关闭；关闭 write 不删除或隐藏获准的既有数据，关闭 read 不停止内部恢复/清理。health 固定为配置态 Schema，不探测 storage/scanner/parser，不泄漏记录数量或 capability。实现业务 URL 时必须有意识更新 WP-101 的“仅 health/Resolver404”黄金基线，不能把预期路由变化当无关失败。remote source create/test/sync API 仍属于 WP-203～205。

#### 4.8.13 Migration、rollout 与 rollback

唯一计划 migration 为 `knowledge.0002_wp201_core`，依赖 `knowledge.0001_initial`、`projects.0005_project_uid_constraints`、`core.0004_secret_ref` 与 swappable `AUTH_USER_MODEL`。它创建六表、索引和约束；`KnowledgeArtifact.current_revision` 用同 migration 后段 `AddField` 解循环。禁止 `RunPython`、`RunSQL`、source seed、filesystem/network/env/secret read、legacy RequirementDocument/UI upload import 或数据搬迁。

rollout 固定顺序：

1. 全部 root/secondary flags 关闭时应用 Schema；Django import/check/migration 不探测运行能力。
2. 用纯 contracts、模型/migration、fake storage/scanner/parser/state machine 验证；不接真实服务。
3. 仅在 fixture/internal project 开 write secondary，read 保持关闭；对账 artifact/revision/chunk/job/outbox 和 orphan。
4. scanner/MIME/parser 生产 capability、资源隔离和 retention runbook 全部通过后，才对小项目开 read secondary。
5. 观察错误、lease、orphan、Outbox lag 后，最后才允许 `upload_ingestion` root + write 的生产组合；不得因 Schema 已存在自动启用。

rollback 首先关闭 write secondary 和 `upload_ingestion` root；保留 read 供审计，必要时独立关闭 read。运行 job 在安全 checkpoint pause/cancel，不删除 artifact/revision/chunk/job/outbox；对象 orphan 只通过显式 reconciliation/retention。Schema reverse 只允许空的隔离测试库，生产不通过 reverse migration 回滚；legacy RequirementDocument/UI 数据与 `.path` 行为不回填、不改写。

#### 4.8.14 WP-201 子动作顺序与非范围

1. action 1：知识 Schema、上传/legacy parser、依赖、flags 与复用边界静态盘点（已完成）。
2. action 2：本节 + `DEC-018` + 第 18.11 节精确设计门（已完成）。
3. action 3：只实现纯 contracts/enums/canonical JSON/hash、ParsedDocument/locator/ACL/checkpoint 值对象、chunk/revision/job identity 与 golden vectors；不建模型/migration、不读文件、不调用 scanner/parser/storage/network（已完成）。
4. action 4：实现六核心模型、约束/immutability 与 `knowledge.0002_wp201_core` forward/reverse 测试（已完成；Revision 同时保存 frozen processing profile snapshot 与服务端 hash；模型 13/13、migration 3/3、合并 16/16、受影响 knowledge 146 通过/1 个预期并发跳过）。
5. action 5：实现 IngestionJob CAS/lease/state machine/checkpoint/watchdog/requeue（已完成；状态机定向 10/10、contracts+模型+状态机 49/49、完整 knowledge 183 通过/1 个预期 SQLite/MySQL 并发条件跳过；最终 completed/succeeded 保留给 action 9）。
6. action 6：实现 upload streaming、quarantine/security/idempotency 与 fake scanner/MIME/storage（已完成；定向 12/12、upload+状态机+模型+storage 56/56、完整 knowledge 195 通过/1 个预期 SQLite/MySQL 并发条件跳过；固定 chunk/实际大小、精确补偿、digest-only 幂等、显式 frozen registry、fail-closed/retry、`security_validated` 续跑、永久复制复核、raw manifest write-once 与 stale Worker/orphan/cleanup 均有证据）。
7. action 7：实现 parser registry、Docling/fallback 与 ParsedDocument；仍以 fixture/fake 隔离真实服务（已完成；定向 17/17、parser+upload+状态机+contracts+模型+storage 99/99、完整 knowledge 212 通过/1 个预期 SQLite/MySQL 并发条件跳过；显式 frozen registry、Revision/raw manifest 再校验、无 path 有界 stream、资源/取消 guard、仅 unavailable/unsupported 同格式单跳、textless pypdf 拒绝、OCR capability fail-closed 与 strict ParsedDocument 重验均有证据）。
8. action 8：实现 hierarchical chunker 与 exact golden fixtures（已完成；定向 15/15、前序窄回归 99/99、完整 knowledge 227 通过/1 个预期并发跳过；精确 tokenizer/DLP binding、官方词表 hash 离线门禁、语义 unit、400～800 target/1,200 hard cap/80 overlap、80～150 deterministic derived parent、Unicode token 边界与 exact UID/chunk-set fixture 均有证据）。
9. action 9：实现 batch persistence、current switch、Outbox、crash recovery/reconciliation（已完成；定向 17 通过/1 个 MySQL 条件跳过、完整 knowledge 244 通过/2 个条件跳过）。
10. action 10：API/flags/权限/legacy compatibility、真实 MySQL 三类双 Worker 3/3、exact-object retention SQLite/MySQL 各 4/4、生产 MIME/OOXML、隔离 TXT/PDF/DOCX parser、wall/CPU/RSS/handle/output/cancellation 强制与 ingestion Worker E2E 均已实现并通过相应门槛；经授权安装 ClamAV `1.5.3`、验证安装程序哈希并以管理员权限完成签名更新，3 个标准签名数据库文件已就绪。真实 scanner smoke 已改由生产 factory 扫描无敏感内容的 synthetic clean fixture，唯一一次执行 1/1 通过（14.330 秒），选择 `ClamAvScanner` 且 verdict 为 `CLEAN`。最终完整 knowledge 为 270 通过/5 个预期跳过（275 项），默认 capability 矩阵 8 通过/2 个显式 smoke 条件跳过，flags/wiring 25/25；未使用真实业务文档或 EICAR，未输出或持久化 scanner 原始输出、可执行文件/签名库路径或凭证，全部 flags 关闭且真实 retention apply 为 0。action 10 与 `WP-201` 已完成，`WP-202` 只转为 `READY`。

action 3 前不得生成 migration；action 6 前不得处理真实上传；action 7 前不得安装/探测 Docling 或真实 scanner；action 10 通过前全部业务 flags 保持关闭。任何依赖增加必须在实际使用的 action 单独通过 lock/许可证/漏洞审查，不能在设计 action 预装。

### 4.9 WP-202 Embedding、Qdrant 与混合向量检索精确契约

本节是 `WP-202` 的实现级唯一基线；第 5.5、7、13.3、15.2、15.5 节的摘要若与本节冲突，以本节为准。任何模型输入、point identity、payload、ACL filter、collection compatibility 或切换流程变化都必须先修改本节并新增 golden vector/ADR，不能只改环境变量。

#### 4.9.1 代码归属、WP-303 分界与硬边界

- `apps.knowledge.embeddings` 只拥有 provider-neutral dense request/result、Ollama adapter、cache key 和 deterministic fake；不得导入 DRF request、AIRun workflow 或 Qdrant client。
- `apps.knowledge.retrieval` 拆为纯 contracts/lexical/RRF、Qdrant adapter、projection、reconciliation、rollout command 与 vector-only use case。Qdrant 原始 client 只能存在于 adapter/admin adapter，业务代码不得取得无 filter 的 client、collection name 或任意 payload 查询能力。
- `WP-202` 负责：dense document/query 编码、`lexical-v1`、Qdrant collection/alias/index、Chunk projection、同一自然语言 query 的 dense+sparse 召回、application-side RRF、可选 reranker、MySQL 二次授权、vector-only 安全 search surface 和下述 `VectorCandidateBatch` seam。
- `WP-303` 负责：query planning/rewrite、多 query、MySQL exact/title 召回、Neo4j full-text/实体/路径、图扩展、多路最终融合/MMR、多 revision 历史意图、ContextBundle packing 和统一降级策略。`WP-202` 不把单次向量召回称为 GraphRAG，也不创建图关系或猜测 query intent。
- `VectorCandidateBatch v1` 只含 Project/Chunk/Artifact/Revision UID、各 modality rank/score、RRF/reranker score、版本/hash、闭集 degraded codes 和已经过 MySQL 授权的 domain result；不得携带 Qdrant client/model、原始 Qdrant payload/response、ACL principal 列表、credential 或 provider diagnostics。`WP-303` 只能调用该 seam，不能绕过 filter 直连 Qdrant。
- 普通 import、Django check、migration、health 和 flags 关闭路径必须零 socket、零模型加载、零 collection 探测；真实 Qdrant/Ollama/reranker 只能由显式 command/worker/use case 在门闩通过后调用。

#### 4.9.2 纯闭集、point identity 与逐字节 golden vector

新增纯 contracts 必须至少固定以下闭集，未知值 fail closed：`DenseInputKind(document, query)`、`ProjectionState(staged, ready)`、`VectorModality(dense, lexical)`、`RetrievalStatus(succeeded, degraded, failed)`、`ArtifactProjectionReason(acl_changed, current_changed, tombstoned, restored, retention_delete, reconcile)` 与 `CollectionBuildState(candidate, active, rollback_retained, retired)`。`ProjectionErrorCode` 精确为 `embedding_unavailable/embedding_timeout/qdrant_unavailable/qdrant_timeout/source_changed/configuration_invalid/source_state_invalid/input_invalid/input_too_large/model_mismatch/lexical_snapshot_invalid/point_id_collision/response_invalid/verification_failed`；`RetrievalDegradedCode` 精确为 `dense_unavailable/dense_timeout/dense_rate_limited/dense_response_invalid/dense_dimension_mismatch/dense_model_mismatch/dense_internal_error/lexical_no_terms/lexical_snapshot_invalid/lexical_internal_error/qdrant_dense_unavailable/qdrant_dense_timeout/qdrant_dense_response_invalid/qdrant_lexical_unavailable/qdrant_lexical_timeout/qdrant_lexical_response_invalid/reranker_unavailable/reranker_timeout/reranker_rate_limited/reranker_input_too_large/reranker_model_mismatch/reranker_response_invalid/reranker_policy_rejected/reranker_internal_error`。所有 UUID、SHA-256、正整数、strict bool、有限数值、canonical JSON 和 bounded tuple 复用第 4.6/4.8 节严格规则；bool 不得冒充整数，字符串子类/容器子类不得绕过。

Qdrant 只接受 uint64 或 UUID point ID，不能直接保存 256-bit Chunk UID。`chunk-sha256-uuid8-v1` 固定如下，不使用数据库整数主键、Python `hash()`、UUIDv5/SHA-1、随机数或字符串截断：

1. 输入必须是 64 个小写 hex 的 `KnowledgeChunk.uid`；`raw = bytes.fromhex(chunk_uid)`，恰为 32 bytes。
2. 复制 `raw[0:16]` 为 `point[0:16]`。
3. `point[6] = (point[6] & 0x0f) | 0x80`，固定 UUID version nibble 为 8。
4. `point[8] = (point[8] & 0x3f) | 0x80`，固定 RFC 4122 variant bits 为 `10`。
5. 按网络字节序格式化为小写、带连字符的 36 字符 UUID；禁止使用宿主端序转换。

逐字节 golden：输入 `ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad` 必须输出 `ba7816bf-8f01-8fea-8141-40de5dae2223`。截断并改写 6 bits 后有效空间为 122 bits，因此每次 upsert、复用和 exact delete 前必须读取同 ID 的现有最小 payload 并精确比较完整 `chunk_uid + project_uid`：同值才可幂等覆盖，不同值固定返回 permanent `point_id_collision`，不得覆盖或删除；写后再次读取验证。synthetic collision 必须可通过注入 mapper 测试，不能用“概率极低”省略防御。Chunk/MySQL 不增加 `qdrant_point_id` 字段，任何调用都从 Chunk UID 即时派生。

#### 4.9.3 Stable alias、physical collection 与 compatibility identity

- 稳定读写 alias 固定为 `testhub_knowledge_active`。业务只配置/使用 alias；physical collection 只由管理 command、rollout evidence 和 trace metadata 使用。
- compatibility document 使用 strict canonical JSON，Schema 为 `qdrant-knowledge-compatibility/1.0`，唯一 shape 如下；`<64-lower-hex>` 只表示运行时必填占位，不能进入真实 canonical bytes。所有字符串 exact、数字 strict positive int、bool strict；禁止把 endpoint、credential、路径或运行时 batch/timeout 写入 compatibility document。

```json
{
  "dense": {"dimensions": 1024, "distance": "Cosine", "document_input_version": "dense-document-v1", "float_encoding": "ieee754-binary32-le", "model_alias": "qwen3-embedding:0.6b", "model_fingerprint": "<64-lower-hex>", "provider": "ollama", "query_input_version": "dense-query-v1", "vector_name": "dense"},
  "payload_schema_version": "knowledge-qdrant-point/1.0",
  "point_id_version": "chunk-sha256-uuid8-v1",
  "schema_version": "qdrant-knowledge-compatibility/1.0",
  "sparse": {"encoder_version": "lexical-v1", "hash_version": "sha256-prefix-u32be-v1", "idf_snapshot_sha256": "<64-lower-hex>", "unicode_version": "15.0.0", "vector_name": "lexical", "weighting_version": "bm25-tf-query-idf-v1"},
  "storage": {"on_disk": false, "quantization": "none", "replication_factor": 1, "shard_number": 1}
}
```
- `compatibility_hash = SHA256(canonical_utf8(compatibility_document))`。physical name 固定为 `testhub_knowledge_<64-lower-hex-compatibility_hash>_b<6-digit-build-number>`；build number 从 `000001` 起，由操作员对同一 compatibility 的重建显式递增。名称不接受任意前缀、斜杠、空白或用户输入片段。
- v1 默认 collection：named dense vector `dense/size=1024/distance=Cosine`；named sparse vector `lexical`；`on_disk=false`、`quantization=none`、`shard_number=1`、`replication_factor=1`。容量证据要求改变这些值时创建新 compatibility/physical collection，不能原地偷偷改变 active 语义。
- 下列任一变化强制新 collection：point/payload Schema、dense provider/model fingerprint/dimension/distance/document/query input、float encoding、lexical tokenization/hash/Unicode/weighting/IDF snapshot、vector storage/quantization/shard/replication。batch、timeout、retry、cache TTL、HNSW 纯性能参数只有在不改变结果且通过黄金/容量对比时才可原地调整；否则也走新 collection。
- init 对同名同配置幂等；同名异配置、alias 指向未知 compatibility、physical name 与完整 hash 不符均 fail closed。不得在 application startup 自动建 collection/index/alias。

#### 4.9.4 `knowledge-qdrant-point/1.0` exact payload

每个 point 必须同时有 `dense` 与非空时的 `lexical` named vector；payload 是 closed Schema，仅允许以下字段：

| 字段 | 精确类型/来源 |
|---|---|
| `schema_version`, `record_kind` | 固定 `knowledge-qdrant-point/1.0`、`chunk` |
| `collection_compatibility_hash`, `point_id_version` | 64-lower-hex；固定 `chunk-sha256-uuid8-v1` |
| `project_uid`, `source_uid`, `artifact_uid`, `revision_uid` | 对应模型的 canonical UUIDv7 字符串；必须使用 `Project.uid`，禁止整数 PK |
| `chunk_uid`, `parent_chunk_uid` | 64-lower-hex；parent 可为 null，且必须同 revision |
| `source_type`, `artifact_kind`, `artifact_status`, `chunk_kind` | 第 4.8 节闭集；artifact status 可为 `active|tombstoned`，业务检索只允许 `active` |
| `revision_number`, `ordinal` | strict non-negative/positive integer，与 MySQL 精确一致 |
| `title`, `structural_path`, `text`, `language`, `derived` | 来自已验证 Artifact/Chunk；language 可 null，其他不允许 Qdrant 自行生成或清洗 |
| `source_text_sha256`, `search_text_sha256` | Chunk 的两个完整 hash |
| `remote_updated_at` | Revision 的 UTC RFC 3339 字符串或 null |
| `is_current`, `projection_state` | strict bool；`staged|ready` |
| `acl_mode`, `acl_hash`, `acl_allow_hashes`, `acl_deny_hashes` | 第 4.9.5 节派生；数组 canonical sort/dedupe、每项 64-lower-hex |
| `dense_input_version`, `dense_model_fingerprint`, `dense_vector_sha256` | `dense-document-v1` 与完整指纹/hash |
| `sparse_encoder_version`, `idf_snapshot_sha256`, `sparse_vector_sha256` | `lexical-v1` 与完整 snapshot/vector hash |
| `point_projection_sha256` | `SHA256(strict canonical UTF-8(final payload excluding only point_projection_sha256))`；descriptor 已包含 dense/sparse vector hash |

`title/structural_path/text` 是获准的检索副本，不是新的事实源；返回给调用方前必须从 MySQL 再取并授权，Qdrant 副本不得直接序列化到 API。payload 明确禁止：数据库整数 PK、原始 ACL principal、用户名/组名/角色名、ACL snapshot JSON、canonical URL、external ID、filename、locator/attributes 原始 JSON、ArtifactManifest/storage key、checkpoint、scanner/parser/provider raw output、credential/SecretRef locator/value、Cookie/header、DLP 命中原文和异常/本机路径。

必须创建 keyword index：`schema_version/record_kind/project_uid/source_uid/artifact_uid/revision_uid/chunk_uid/source_type/artifact_kind/artifact_status/chunk_kind/projection_state/acl_mode/acl_hash/acl_allow_hashes/acl_deny_hashes/collection_compatibility_hash/language`；bool index：`is_current/derived`；integer index：`revision_number/ordinal`；datetime index：`remote_updated_at`。`text/title/structural_path` 不创建 Qdrant full-text index，lexical 只走 named sparse vector。任何额外 payload 字段或缺失 index 都使 init/check 失败。

#### 4.9.5 Hashed-principal ACL、deny precedence 与 exact Qdrant filter

principal hash 不使用 secret pepper，但按 Project 隔离以避免跨项目关联。输入 canonical identifier 必须是调用方已经授权映射的稳定值：`project` 为 canonical Project UUIDv7；`everyone` 固定为 `*`；`user/group/role` 为 1～512 UTF-8 bytes、NFC、去首尾空白、无控制符/换行的稳定 namespace-qualified identifier，不做大小写折叠。公式固定为：

```text
principal_sha256 = SHA256(
  UTF8("testhub-acl-principal/1.0\n" + project_uid + "\n" + principal_type + "\n" + canonical_identifier)
)
```

Project 授权必须先由 MySQL 权限服务通过，之后构造 1～256 个排序去重的 request principal hashes：`everyone + project + 当前 user + 获准 group/role/source-account 映射`。未知映射、超限、非法 hash 或 restricted/source ACL 没有 allow rule 时 fail closed。`project` mode 的 allow/deny 数组必须为空；`source_acl` 与 `restricted` 都要求至少一个 allow，deny 总是优先，mode 只区分策略来源而不削弱拒绝语义。

所有 dense、sparse、scroll、retrieve-for-business 查询必须编译同一逻辑 filter；`P` 为 canonical Project UID，`H` 为 request hashes：

```json
{
  "must": [
    {"key": "record_kind", "match": {"value": "chunk"}},
    {"key": "schema_version", "match": {"value": "knowledge-qdrant-point/1.0"}},
    {"key": "collection_compatibility_hash", "match": {"value": "<active-full-hash>"}},
    {"key": "project_uid", "match": {"value": "P"}},
    {"key": "artifact_status", "match": {"value": "active"}},
    {"key": "projection_state", "match": {"value": "ready"}},
    {"key": "is_current", "match": {"value": true}},
    {"min_should": {
      "conditions": [
        {"key": "acl_mode", "match": {"value": "project"}},
        {"must": [
          {"key": "acl_mode", "match": {"any": ["source_acl", "restricted"]}},
          {"key": "acl_allow_hashes", "match": {"any": ["H..."]}}
        ], "must_not": [
          {"key": "acl_deny_hashes", "match": {"any": ["H..."]}}
        ]}
      ],
      "min_count": 1
    }}
  ]
}
```

实现必须用锁定 `qdrant-client` typed models 生成并以序列化 golden 固定该 shape；`P/H` 只是上面的占位符，绝不能按字符串模板拼 JSON。调用方附加 source/artifact-kind 等条件只能进入最外层 `must`，不得删除或放宽 mandatory filter。admin/reconciliation client 与 filtered reader 是不同类型，前者不得注入业务 use case。

Qdrant 返回后，单次批量从 MySQL 按 exact Chunk UID 加载，并逐项重验：Project、Chunk/Revision/Artifact/Source 归属；Artifact active；`artifact.current_revision == revision`；Revision `ready`；payload UID/hash/compatibility/point mapping 精确一致；用 authoritative ACL snapshot 和同一 H 再执行 deny-first 授权；Qdrant `search_text_sha256` 与 MySQL text hash 一致。任一失败丢弃并记录固定计数/code，不返回 Qdrant text。错误项目/deny/stale point 即使 Qdrant filter 漏掉也不能越过 MySQL 二次授权。

#### 4.9.6 Dense document/query input、Ollama wire、cache 与错误

所有字符串先要求有效 Unicode、无 surrogate/NUL，换行规范为 LF，再 NFC；document 字段必须与第 4.8 节 canonical 值逐字节相同。`dense-document-v1` 的唯一输入为下列无尾随换行字符串，UTF-8 硬上限 147,456 bytes：

```text
Title: <artifact.title>
Path: <chunk.structural_path>
Content:
<chunk.text>
```

`dense-query-v1` 的用户 query 去首尾 Unicode whitespace、内部换行只规范为 LF/NFC，必须为 1～4,096 UTF-8 bytes；唯一模型输入为：

```text
Instruct: Retrieve authorized TestHub knowledge evidence relevant to the query. Match business meaning and exact identifiers; do not answer the query.
Query:
<query>
```

Ollama v1 adapter 只向受信 endpoint 的 `/api/embed` 发 POST，body 精确为 `{"model": model_alias, "input": [ordered_inputs], "truncate": false, "keep_alive": "30m"}`；不得用 `/api/generate`、自动 truncate 或逐条隐式请求。loopback 可用 HTTP；非 loopback 必须 HTTPS、host allowlist，URL 禁止 userinfo/path/query/fragment/重定向。默认 batch 16、合法 1～32；connect/write/read/pool timeout 分别 5/10/120/5 秒，单 batch 硬上限 180 秒；总 attempts=3，本地重试回退固定为 0.25/1.0 秒，只有 connect/read timeout、408/429/502/503/504 可重试。`Retry-After` 只接受ASCII十进制整数0、1或2秒；合法值覆盖对应attempt的本地回退，缺失、非法或过大值使用0.25/1.0秒本地回退，不取max/min且不加入jitter。embedding 是无外部写副作用操作，unknown transport 可按此有限重试；其他 4xx、Schema/维度/有限数错误永久失败。

response 只读取 `embeddings`；必须与输入一一对应，每个恰为 1024 个非 bool 的 JSON number，转为 finite IEEE-754 binary32 后仍 finite，L2 norm 严格大于 0。额外 timing/load 字段忽略且不得入日志/trace；数量、维度、NaN/Infinity、空/零向量或模型 fingerprint mismatch 固定失败。vector hash 是按元素顺序连接 little-endian 4-byte binary32 后 SHA-256；Qdrant distance 固定 Cosine，不在 adapter 另做不透明归一化。

production model fingerprint 必须是操作员显式 capability evidence 得到的 64-lower-hex artifact digest，并进入 compatibility；仅模型 alias 相同不能证明兼容。dense cache key 的`schema_version`固定为`dense-embedding-cache-key/1.0`，key固定为下列strict canonical JSON的SHA-256：`schema_version/input_kind/input_version/provider/model_alias/model_fingerprint/dimensions/input_sha256`。cache value中的compatibility hash固定为`{"schema_version":"dense-vector-compatibility/1.0","dense":<第4.9.3节dense对象>}`的strict canonical JSON SHA-256；value只含vector binary、vector hash、created-at/expiry和该compatibility hash，不保存输入。成功值最多7天，失败/超时不负缓存，cache不可用只影响性能；完整batch的全部item均为有效hit时不得调用transport，任一miss则保持原ordered batch一次调用，不得暗中逐条拆分。所有adapter错误只暴露`configuration_invalid/input_invalid/input_too_large/unavailable/timeout/rate_limited/response_invalid/dimension_mismatch/non_finite/model_mismatch/internal_error`闭集、digest及必要attempt/count，不含endpoint、request/response、header、异常原文、输入或vector。

#### 4.9.7 `lexical-v1` Unicode、hash、BM25/IDF 与 golden vectors

`lexical-v1` 锁定 Unicode data `15.0.0`，运行时不一致即 configuration error。document 原文唯一为 `artifact.title + "\n" + chunk.structural_path + "\n" + chunk.text`（无标签、无尾随换行），query 原文唯一为第4.9.6节规范化后的用户 query（不加入 dense instruction）；两者执行 LF→NFC→Unicode casefold→NFC。左到右最长匹配，精确规则为：

1. CJK predicate 固定覆盖 Han `3400–4DBF/4E00–9FFF/F900–FAFF/20000–2EBEF/30000–323AF`、Hiragana `3040–309F`、Katakana `30A0–30FF/31F0–31FF`、Bopomofo `3100–312F/31A0–31BF`、Hangul `1100–11FF/3130–318F/A960–A97F/AC00–D7AF/D7B0–D7FF`。对连续 CJK run 发出每字符 `c1:<scalar>` 与每相邻两字符 `c2:<pair>`；不跨空白/标点成 bigram。
2. ASCII alnum 与仅位于两个 ASCII alnum 之间的 `._:/#-` 构成 identifier run。含分隔符时发出完整 `i:<casefold-run>` 和每个非空 alnum component 的 `w:<component>`；不含分隔符时发出 `w:<run>`，另对字母↔数字边界的非空 component 发出 `w:`。重复 token 保留用于 tf。
3. 其余 Unicode general category `L*`/`N*` 连续 run 发出 `w:<casefold-run>`；其他 scalar 是分隔符。不得使用 locale、可变词典、stopword、stemming、Jieba 或 Python `hash()`。单 token 超 1,024 UTF-8 bytes 时不发出并增加安全计数；计数不记录 token。
4. sparse index 固定为 `uint32_be(SHA256(UTF8("lexical-v1\0" + token))[0:4])`，hash space 为 `2^32`。document length `dl` 是所有已发出 token occurrence 数；同 index 的碰撞在 token lexicographic order 下用 `math.fsum` 合并，最后一次转 binary32，indices 严格升序。碰撞是相关性降质而非授权依据，必须计数；不得保存 raw token 到 Qdrant/日志。

IDF 是 per-collection 冻结 ArtifactManifest `report/application/json`，Schema `lexical-idf-snapshot/1.0`，canonical 字段仅为 `schema_version/encoder_version/document_count/document_length_sum/index_document_frequency`；manifest 的 Project UID 必须是显式配置且已授权的内部 control Project，不得借用任一业务 Project。频次是按 post-hash index 去重后的 document frequency，pair 按 index 升序，`1 <= df <= N`，`N > 0`。snapshot 不存 raw token；blob SHA-256 进入 collection compatibility，完整 manifest JSON通过部署配置供应且不进入日志/API。active collection 的增量写使用同一冻结 snapshot，不在线改 IDF；snapshot 更新一定新建 collection。

权重使用 binary64 计算并在碰撞合并后一次 round-to-nearest-even binary32：`k1=1.2`、`b=0.75`、`k3=8.0`、`avgdl=document_length_sum/N`；document token weight 为 `tf*(k1+1)/(tf+k1*(1-b+b*dl/avgdl))`；query token weight 为 `ln(1+(N-df+0.5)/(df+0.5)) * qtf*(k3+1)/(qtf+k3)`。snapshot 不存在的 index 取 `df=0`；空 token stream 产生空 sparse vector且不伪造 token。所有除零、非有限、负值、未排序/重复 index 均失败。

exact golden 使用文本 `PAY-123 退款`，tokens 为 `i:pay-123,w:pay,w:123,c1:退,c1:款,c2:退款`。snapshot canonical bytes 固定为：

```json
{"document_count":1,"document_length_sum":6,"encoder_version":"lexical-v1","index_document_frequency":[[895804664,1],[2177134174,1],[2845121992,1],[2935296318,1],[3299959888,1],[3855253384,1]],"schema_version":"lexical-idf-snapshot/1.0"}
```

其 UTF-8 SHA-256 必须为 `88cece6b941d2cb62f0b7ffabf7fd3f6cc2aaa57354a0f6aa2d53ff3091fcf40`。升序 indices 必须为 `[895804664,2177134174,2845121992,2935296318,3299959888,3855253384]`；document weights 全为 binary32 `1.0`；相同 query 的 weights 全为 binary32 `0.2876821`（little-endian bytes `114b933e`）。另必须以注入 hash 构造至少两 token 同 index 的 collision golden，验证 `math.fsum`、一次 binary32 rounding、排序和 collision count。

#### 4.9.8 Dense+sparse 召回、RRF 与独立 reranker

- 每次请求对同一 query 和第 4.9.5 节 mandatory filter 分别发一次 dense、sparse query；application 自行融合，不使用 Qdrant 未锁定的 server-side fusion。每路从 Qdrant 最多取 240，`with_vectors=false`，payload 只白名单取二次授权所需 UID/hash/version 字段，不取 text/title/path/ACL arrays。
- MySQL 二次授权后，按原 modality score descending、再 `chunk_uid` ascending 重新形成每路最多 60 个候选；拒绝非有限 score、重复 UID，未授权候选不得影响新的 rank。RRF 固定 1-based rank、`k=60`、dense/sparse 权重均 1：`rrf(chunk)=Σ 1/(60+rank_m)`。排序固定为 RRF descending、best modality rank ascending、chunk UID ascending。
- 一路失败而另一路成功时使用成功一路并映射为第4.9.2节某个精确 `RetrievalDegradedCode`；两路失败固定 failed `retrieval_unavailable`，`WP-202` 不静默做 MySQL semantic fallback。空 lexical query 不是 provider failure，按 dense-only + `lexical_no_terms` 可见降级。
- reranker 输入只使用已通过 MySQL 授权的 RRF top 80；provider-neutral request 是 canonical query、ordered `(chunk_uid, dense-document-v1 text)`、`top_n=20`。基线 HTTP wire 固定为 `model/query/documents/top_n/return_documents=false`，response 只接受唯一、范围内 index 与 finite `relevance_score`；不得接受 provider 返回的 document/body 作为事实。
- reranker connect/write/read/pool timeout 为 3/5/15/3 秒，单请求 attempts=1；未注册、timeout、429、5xx、模型/Schema/索引错误都不重试，显式回落 RRF top 20。错误闭集为 `unavailable/timeout/rate_limited/input_too_large/model_mismatch/response_invalid/policy_rejected/internal_error`；trace 只记闭集、count/latency/digest。
- reranker 成功排序为 score descending、原 RRF rank ascending、chunk UID ascending；缺失/重复/越界 index 使整次 rerank 无效而不是部分接受。最终 API top-k 为 1～20；内部 WP-303 seam 可请求最多 80 个 vector candidates，但仍受全部授权和版本检查。

#### 4.9.9 Safe search surface、AIRun trace 与无正文错误面

`POST /api/knowledge/search/` 在 `WP-202` 只提供 `knowledge-vector-search-request/1.0`：required `project_uid/query`，可选 `top_k`（默认/最大 20）、最多 32 个 source UID、artifact kind 闭集和 `include_derived` strict bool；不支持自由 Qdrant filter、collection、历史 revision、query rewrite 或 graph 参数。调用顺序固定为 flags/认证/Project 权限→严格 body→query artifact→vector retrieval→MySQL 二次授权→response；关闭或未授权时不得先 embed/query Qdrant。

每次获准 API 调用使用现有 `query_planning` AIRun type 和 deterministic `knowledge-vector-search-v1` 单 stage，零 LLM/tool；query 只进入受控 query ArtifactManifest，RetrievalTrace 普通列只保存 query/filter hash、count/latency/status/safe degraded code，candidate UID/score/version 进入受控 trace artifact且不含正文、ACL hashes 或 provider raw output。该内部治理记录不开放 `ai_orchestration` 业务 API，也不能绕过 Qdrant/knowledge flags。

成功响应 Schema `knowledge-vector-search-response/1.0` 只返回 run/trace UID、status/degraded codes、resolved compatibility hash 和授权结果的 `chunk/artifact/revision UID + rank/score + title + structural_path + 最多 512 Unicode scalar 的 server-derived snippet + citation`；正文必须从 MySQL 取得，完整 chunk 继续走既有鉴权 detail API。不得返回 Qdrant point ID、payload、ACL hash/principal、model endpoint/fingerprint、physical collection、provider timing/raw output或异常原文。错误响应只用第 13.2 节固定 envelope；Qdrant/Ollama/reranker 401/403 统一对外为 unavailable，不能把上游身份状态泄漏给用户。

Action 9 已实现该surface：flag gate严格早于认证和JSON解析，认证严格早于body解析，Project owner/member授权严格早于runtime/provider；默认runtime resolver返回`None`并固定503，因此没有隐式production client。获准请求先持久化受控query artifact，再创建`query_planning`类型、`knowledge-vector-search-v1`单stage且零LLM/tool的AIRun；retrieval后从MySQL再次重验Project/source/artifact/revision/chunk、active/current/ready、scope与deny-first ACL，授权/current/status竞态使整次请求fail closed。RetrievalTrace普通列和trace artifact仅保存reference/hash/count/latency/status/safe code与候选UID/rank/score字符串，不含query、正文、ACL principal或provider raw；response score经finite校验为JSON number，snippet/title/path/citation均来自MySQL。disabled/unauthenticated/cross-project/runtime-unavailable分别有固定404/401/403/503证据，unexpected provider exception也只产生固定failed trace。

#### 4.9.10 Projection 状态机、batch/resume、崩溃顺序与 reconciliation

现有 `knowledge.revision_chunks_ready` / `knowledge-revision-chunks-ready/1.0` 是首个 projection trigger；event payload 只作 identity/count/version 对照，handler 必须从 MySQL 读取 authoritative Project/Artifact/Revision/Chunk/ACL，不信任事件内正文或状态。handler 只在 `qdrant_retrieval root + projection write secondary` 同时开启时显式注册；未注册时 event 保持 pending。

正常状态固定为 `Revision chunks_ready|degraded → indexing → ready`，失败终点为 `degraded`；`degraded → indexing` 只允许显式 Outbox requeue/reconcile repair。状态/Outbox ack 与外部调用顺序必须是：

1. 短 MySQL 事务按 Artifact→Revision 锁序校验 event、完整 chunk set/current ACL，把 eligible Revision CAS 为 `indexing`；提交后释放所有 DB 锁。
2. 按 `(ordinal, chunk_uid)` 分页；projection batch 固定最多 64 points，dense sub-batch 最多 16。为每批从 point ID retrieve 最小 payload：完整 `chunk_uid/project_uid/projection hash` 相同则跳过；相同 Chunk 但旧 hash 可幂等重算/upsert；不同 Chunk 固定 collision。该从 Qdrant 推导的“首个不完整 batch”就是 resume offset，不在 MySQL/Outbox/日志保存正文 checkpoint。
3. 计算 dense/sparse，upsert `projection_state=staged,is_current=false`，`wait=true`；写后 retrieve 并逐点验证 ID、payload hash、vector hash。外部成功但 Worker/ack 前崩溃时，重试通过上述读取跳过 exact batch，不重复产生逻辑 point。
4. 全 revision staged verified 后重新读 authoritative Artifact current/status/ACL；以 exact point IDs 分批 set final payload：`projection_state=ready`，`is_current` 按当前 pointer，最新 ACL/status；`wait=true` 并验证。先使新 revision ready，再把同 artifact 其他 revision exact points 标 `is_current=false`，因此切换期间最多产生经 MySQL 会剔除的重复，不产生旧 ACL 越权或无 current 空窗。
5. 最后短 MySQL 事务重锁 Artifact→Revision，复核 immutable chunk set；把 Revision `indexing→ready`。此事务失败/崩溃时 Qdrant point 虽 ready，但第 4.9.5 节 MySQL `revision.status=ready` 二次门槛会剔除；重试只完成 DB CAS。
6. handler 返回后才由既有 dispatcher ack Outbox。terminal/permanent 或 max-attempt 时先以安全 code/digest 把仍属该 projection 的 Revision 标 `degraded`，point 保持 staged 或由 MySQL 门槛不可见；dead-letter 阻塞聚合 head，必须带 actor/reason requeue。

任何 socket/model调用都在 MySQL transaction 外。Qdrant timeout/unknown 之后先 retrieve/verify，不能盲目追加不同 point；Qdrant upsert/delete 均 `wait=true`。retryable projection code 固定为 `embedding_unavailable/embedding_timeout/qdrant_unavailable/qdrant_timeout/source_changed`；permanent 固定为 `configuration_invalid/source_state_invalid/input_invalid/input_too_large/model_mismatch/lexical_snapshot_invalid/point_id_collision/response_invalid/verification_failed`。异常只保存 code + SHA-256 digest。

Qdrant reconciler `check` 只读比较 MySQL desired state、alias compatibility、point/payload/vector hash，drift 闭集为 `missing_point/unexpected_point/payload_mismatch/vector_mismatch/current_mismatch/acl_mismatch/staged_orphan/alias_mismatch/point_id_collision`。`repair` 只能在调用方事务内 enqueue 新 causation 的标准 projection/change/delete event，不直接写 Qdrant；相同 causation/plan 幂等，不同 plan 冲突。reconciliation 不因发现 drift 自动启用 write flag。

#### 4.9.11 ACL/current/tombstone 传播与 exact-point retention delete

除 chunks-ready event 外，Artifact ACL、current pointer、active/tombstone 变化必须在对应 MySQL 事务中 enqueue `knowledge.artifact_projection_changed`、Schema `knowledge-artifact-projection-changed/1.0`、aggregate type `knowledge_artifact`、aggregate UID=Artifact UID。payload 闭合为 `project_uid/artifact_uid/current_revision_uid|null/artifact_status/acl_hash/reason`，不含 ACL entries、正文或 locator；handler 总是重读 authoritative state，以 exact point IDs 更新所有仍保留 revisions。Artifact tombstoned 时所有 point `artifact_status=tombstoned,is_current=false`；restore 只有在 MySQL 恢复并产生新 event 后才能重新 ready/current。

历史 revision 默认保留且 `is_current=false`，WP-202 API 不查询；不得因为 current 切换或 tombstone 立即物理删除审计历史。保留策略真正批准删除前，先按最多 256 个 Chunk UID enqueue `knowledge.qdrant_points_delete` / `knowledge-qdrant-points-delete/1.0`；payload 只含 project UID、deletion batch UUIDv7、排序 Chunk UID。handler 逐个派生 point ID、retrieve 并比较完整 Chunk/Project，再 `delete exact point IDs + wait=true + verify absent`；任何 mismatch/collision 全批 fail closed。禁止按 collection/project/artifact filter 做 retention delete，禁止把 Chunk UID 列表替换为数据库整数或把 physical collection 清空。当前 action 2 不执行 retention apply。

#### 4.9.12 Init、backfill、shadow、alias cutover 与 rollback

management command 全部默认 dry-run；有副作用必须显式 `--apply`、actor、reason、expected compatibility/alias target，且复显前仍只输出 count/hash/safe code，不输出正文、credential、endpoint raw response 或本机路径。固定流程：

1. 从 MySQL 获准 snapshot 对 eligible revisions 两遍扫描：第一遍产生冻结 `lexical-idf-snapshot/1.0` ArtifactManifest，第二遍编码；空 snapshot 拒绝。snapshot artifact 写/verify 先于 collection create。
2. `initialize_knowledge_vector_collection` 校验 server/client capability，幂等创建 candidate physical、named vectors 和全部 payload indexes；不创建/改 alias。`--check` 只读，`--apply` 才创建。
3. `backfill_knowledge_vectors` 只写指定 candidate，按 Project/Artifact/Revision/ordinal 可恢复扫描；包括所有仍保留且已成功 chunks-ready/ready 的 revision，final `is_current` 取 MySQL。每批 exact verify；禁止一次加载全库或把旧 collection 当 source of truth。
4. 记录 MySQL snapshot/high-water evidence；重复 delta backfill/reconcile 直到 missing/mismatch=0、staged=0。对固定 synthetic `retrieval_gold` 跑 dense/sparse/RRF/reranker、ACL/current/tombstone 与 Recall/nDCG 门槛；shadow query 只保存 query/result hash、rank/count/latency，不保存 query/正文。
5. cutover 前关闭 projection write secondary并等待 in-flight handler 退出；新 Outbox event 保持 pending。再做一次 delta/reconcile/golden，验证 retrieval read 仍关闭；以 Qdrant 单次 atomic alias operation把 `testhub_knowledge_active` 从 expected old 指向 exact candidate。alias target 已变化时 fail closed。
6. 开 read secondary 之前先用 internal/synthetic Project canary；再开 projection write，pending event 进入新 alias。read/write 可独立回滚，根开关永远不能被 secondary 覆盖。
7. rollback 先关 read 和 projection write，等待 handler；把旧 physical 从 MySQL 做 delta backfill/reconcile并通过 ACL/golden，再 atomic alias 指回 expected old，最后按需要开 write/read。不能直接指回落后 collection。
8. 旧 physical 至少保留 7 天且跨一个完整 reconciliation/回滚演练，状态为 `rollback_retained`；删除必须独立 dry-run/apply、确认它不是任一 alias target且超出窗口。不得自动清理 collection。

不兼容升级、同兼容 rebuild、容量/量化 A-B 都走同一流程。collection create、backfill、shadow、cutover、rollback、retire 的 evidence 必须记录 compatibility hash、build number、count、黄金指标和 actor/reason，不记录真实查询或内容。

Action 9 已实现provider-neutral rollout port/controller及`backfill_knowledge_vectors`、`manage_knowledge_vector_rollout`命令seam；全部operation默认dry-run且零port调用，production resolver默认`None`。显式apply要求safe actor/reason、expected compatibility hash、expected alias target（初次CAS可显式为`absent`）与包含同一compatibility hash的exact physical target；evidence count不一致固定拒绝。cutover/rollback要求read/write二级门闩本身关闭、observed alias等于expected、IDF verified、in-flight/missing/mismatch/staged均为0且golden/shadow通过，并只调用一次CAS alias switch。rollback目标必须先有catch-up/reconcile/golden/shadow evidence；retire必须保留至少7天、完成至少一次演练且不是任何alias target，并由独立显式调用执行。Action 9没有production port、真实alias mutation、rollout apply、retention apply或自动collection cleanup。

#### 4.9.13 Flags、配置、migration、日志与无秘密边界

独立二级门闩固定为：

- projection write：逻辑名 `QDRANT_PROJECTION_V1_WRITE`，唯一环境名 `TESTHUB_AI_QDRANT_PROJECTION_V1_WRITE_ENABLED`；
- retrieval read：逻辑名 `HYBRID_RETRIEVAL_V2_READ`，唯一环境名 `TESTHUB_AI_HYBRID_RETRIEVAL_V2_READ_ENABLED`。

两者缺失时关闭、只接受第 15.5 节 strict boolean，不是第 13/14 个 root flag。write 必须同时满足 `qdrant_retrieval root + projection write`；read service 必须满足 `qdrant_retrieval root + retrieval read`，公开 search API 还必须满足 `knowledge_api root`。write 关闭不丢/ack pending event，read 关闭不停止已获准 reconciliation；关闭 root 使两者 fail closed。health 只报告配置态 enabled/disabled，不探测 Qdrant/Ollama/reranker、alias、model 或记录数量。

Qdrant credential 只通过 SecretRef/environment supplier 在调用作用域解析；普通 settings/trace/model/API 不保存值。Qdrant endpoint 仅 loopback HTTP 或 allowlisted HTTPS，无 userinfo/query/fragment/redirect；admin/write/read client 使用最小职责和独立类型。Ollama/reranker endpoint 采用同样的 trusted registry；任何 SDK HTTP debug logging 必须关闭或过滤 header/body。普通日志只允许 trace/run/event UID、compatibility/IDF/input/filter/payload hash、安全 code、batch offset/count、latency；禁止 query、title/text/snippet、principal hash 列表、Qdrant payload/vector、provider request/response、header、credential、exception/path。

`WP-202` 不需要 `knowledge.0003`：Revision 状态闭集、Chunk identity、Outbox/trace 表均已存在；IDF/trace 正文使用 ArtifactManifest，point ID 即时派生。action 2～10 不得为了缓存 point ID、offset、collection name或 principal 原值增加模型字段。若实现确实需要新持久 Schema，必须先暂停、更新 `DEC-019`/migration 契约并重新过 action 2 门，不能直接生成 migration。

Action 9 已按唯一环境名实现两个strict secondary latch，缺失默认关闭、非法值fail closed且E010/E011不回显原值；12个root flags数量不变。knowledge health只返回两个secondary latch的`enabled/disabled`配置态并有零socket证据。projection handler wiring仅在`qdrant_retrieval root + projection write`实际开启时显式注册，不在import/AppConfig/startup自动注册；search read同时受`qdrant_retrieval root + retrieval read + knowledge_api root`保护。全部flags仍默认关闭，未读取credential source，未创建migration或`knowledge.0003`。

#### 4.9.14 WP-202 子动作顺序与非范围

1. action 1：embedding/retrieval/Qdrant/ACL/Outbox/flags/API/migration 静态边界盘点（已完成）。
2. action 2：本节 + `DEC-019` + 第 18.12 节精确设计门（已完成；仅双 SSOT）。
3. action 3：只实现纯 contracts、closed sets、point/config/payload/ACL/filter/RRF/lexical exact golden vectors（已完成；36/36定向、77/77受影响合并回归、默认/本地check、local migration drift及py_compile通过；零Django model/Qdrant SDK/Ollama/network/依赖/migration/settings/flags/API/handler）。
4. action 4：实现 dense Ollama adapter、deterministic fake、cache key、timeout/retry/finite/dimension 契约；测试注入 transport，零真实调用（已完成；20/20定向、action 3+4合并97/97、默认/本地check、local migration drift、py_compile及纯导入边界通过）。
5. action 5：实现 `lexical-v1`、frozen IDF snapshot contract 和 exact/collision fixtures；不连接 Qdrant（已完成；22/22定向、contracts/retrieval/dense/lexical与knowledge contracts合并104/104、默认/本地check、local migration drift、6文件py_compile及纯导入边界通过）。
6. action 6：经 lock/许可证/漏洞审查后加入 `qdrant-client`，实现 typed client、collection/alias/index init/check command；默认 dry-run，不启动服务（已完成；锁定`qdrant-client 1.18.0`及4个新增传递依赖，许可证与OSV审计通过；14/14定向、action 3～6加knowledge contracts合并118/118、默认/本地check、local migration drift、3文件py_compile、`pip check`与离线dry-run通过；Qdrant服务调用和alias mutation均为0）。
7. action 7：实现 Outbox handler、batch/resume/staged-ready、Artifact change/delete events、state CAS 与 reconciliation；全部用 fake Qdrant/embedding（已完成；定向11/11，Projection/Outbox/ingestion/dense/lexical/Qdrant受影响窄回归215通过/2个既有条件跳过，默认/本地check、local migration drift、6文件py_compile与静态边界通过；真实projection provider调用、flag、API、migration和retention apply均为0）。
8. action 8：实现 filtered dense+sparse read、MySQL 二次授权、RRF、可选 reranker 与显式 degraded trace；不开放业务 API（已完成；定向12/12、action 3～8相关离线矩阵115/115、Qdrant client+filtered retrieval 25/25，默认/本地check、local migration drift、5文件py_compile和静态边界通过；真实Qdrant/Ollama/reranker/socket/network调用为0，SDK query仅为注入AsyncMock，无migration/flags/API变更或retention apply）。
9. action 9：实现独立read/write flags、默认关闭的显式handler wiring、safe search API/AIRun/RetrievalTrace、WP-303 top-80 text-free seam，以及默认dry-run的backfill/shadow/cutover/rollback/retire控制面与命令（已完成；Action 9定向15/15、受影响矩阵115/115、Qdrant/projection相关117通过/1个既有条件跳过；默认/本地check、migration drift和最后3文件py_compile通过；真实服务调用、alias mutation、rollout apply、retention apply和credential读取均为0）。
10. action 10：运行第 18.12 节完整专项、真实 MySQL 并发、受控 synthetic Qdrant/Ollama capability、容量/回填/rollback 与受影响回归（下一动作）；验收本身不等于production activation，满足rollout授权前不得打开生产flags或执行真实切换。

非范围：query rewrite/planner、MySQL/Neo4j 多路最终融合、GraphRAG/ContextBundle、实体/图写入、remote connector、LLM query planning、公共模型、quantization 自动启用、跨 collection 混搜和生产无审批切换。action 6 前不得安装依赖；action 10 前不得启动/探测真实 Qdrant/Ollama/reranker；任何 action 都不得读取真实业务文档、credential 或执行 retention apply。

---

## 5. 知识库采集、解析与索引

### 5.1 数据源与认证

#### 手动上传

支持 `pdf/docx/xlsx/csv/txt/md/html/json/yaml/png/jpg`，单文件大小、页数和压缩包层级可配置。上传后计算 MIME、SHA-256，做扩展名/MIME 一致性检查、病毒扫描（生产推荐 ClamAV）和重复检测。压缩包不得包含路径穿越、符号链接或超限展开内容。

#### 公司门户 SSO 引导

当前 Confluence/Jira 均部署在公司服务器并由公司门户登录后跳转。连接器优先争取 REST API 专用 PAT/服务账户，因为它更稳定、可审计、适合增量同步。2026-07-16 实测门户只监听 HTTP，443 端口拒绝连接，页面 `isSecureContext=false`，认证公钥、client-info 等 API 也全部走 HTTP；因此默认安全策略禁止自动提交真实密码。若公司提供 HTTPS 反向代理或批准的安全入口，才启用 `PortalSSOAuthBootstrap`：

1. 使用受控 Playwright context 打开门户，按 `SecretRef` 注入账号密码并完成跳转。
2. 只保存 Confluence/Jira 目标域所需的加密 cookie/session，记录过期时间；门户密码不写文档、普通配置、日志或截图。
3. 用该 session 调用最小只读 REST endpoint，验证它是否同时授权 API；若仅网页可用，则通过同会话请求 REST，而不是用浏览器 DOM 批量抓页面。
4. session 失效进入 `WAITING_FOR_USER_AUTH`/自动重新引导；遇到 MFA、验证码或新增授权不得绕过，暂停等待用户。
5. 连接器的 allowed origins 固定为门户、Confluence、Jira 的明确域名，阻止 SSO 重定向到未知域。

门户账号密码只在实际联调时由用户放入本地 secret/环境变量或未来的数据源凭证页面，不提交仓库。本设计文档只记录认证模式，不记录秘密。当前可选的安全解法按优先级为：Confluence/Jira PAT/服务账户；公司为门户提供 HTTPS；用户在本地 headed browser 手工登录并只导出目标产品域的加密 session；最后才是在公司安全负责人明确接受风险并记录 ADR 后启用 `allow_insecure_portal_login`，该开关不得成为平台默认值。

只读探测还发现未认证的门户 `/api/eip-auth/client-info` 响应包含非空 `clientSecret` 字段且通过 HTTP 返回。平台不得使用、记录或传播该值；应由用户报告门户维护方检查是否属于敏感配置泄露。该发现不授权进一步安全测试。

#### Confluence

- 当前目标按公司自建 Server/Data Center 兼容模式设计；支持 PAT/Basic/门户 SSO session，由连接器能力探测决定，Cloud adapter 仍保持接口兼容但不是当前联调目标。
- 范围可配置 space、父页面、label、CQL、附件类型、是否包含评论/历史版本。
- 首次全量，后续按 `lastModified` + page version 增量；Webhook 作为加速，轮询作为最终一致性兜底。
- 保存页面 ID、space key、版本号、父子结构、作者、更新时间、URL、正文 storage format/ADF 转换结果、附件和来源 ACL。
- 只采集配置范围内内容；远端无权限/删除时标记 tombstone，并异步删除当前向量、撤销 current 图投影，历史 revision 仍按保留策略审计。

#### Jira

- 使用 JQL 限定 project、issueType、status、label、时间和自定义字段。
- PAT 实测账户可访问 385 个 Jira 项目，因此 source 创建后默认 `selected_project_keys=[]`、不得同步任何项目；只有用户明确选择的 Project Key/JQL 才进入发现队列。禁止把“账号可访问”解释为“全部获准采集”。
- 采集 Requirement/Story/Task/Test/Bug/Epic 及描述、验收标准、自定义字段、评论、附件、issue links、sub-task、sprint/fixVersion/component。
- ADF 转为结构化 Markdown，同时保存 raw JSON。
- 增量基于 `updated` 游标 + issue changelog；Webhook 加速，定期 reconciliation 防漏。
- Jira Test/Xray/Zephyr 等插件通过独立 adapter 解析，不能把插件特有字段写死到通用 connector。
- Jira 浏览器登录可经公司门户 SSO，但知识采集不依赖 HTTP 门户；已确认目标为 `https://jira.dms365.com` 11.3.6，连接器直接使用 HTTPS REST API 与 PAT。
- 当前已确认 Jira `11.3.6`，HTTPS/HSTS 正常，`/rest/api/2/*` 未认证时返回 401，采用 Data Center REST v2 连接器；门户凭证在 Jira 本地 HTTPS 登录仅验证一次并返回凭证错误，不再重试。用户提供的 Cryptacular、Trove4j、JGraphT、JFreeChart 等是 Jira 产品依赖/许可证清单，不是 Xray、Zephyr 等测试管理插件清单。
- PAT 只读探测已成功：身份、Server Info、项目、Issue Type 和字段元数据均返回 200；发现 23 种 Issue Type，其中包含自定义 `测试用例`、`测试计划`、`需求`、`缺陷` 等，字段共 174 个。连接器必须按项目读取 create/edit metadata 和样本 Schema 后再建立映射，不用名称猜字段结构。
- 首批 Jira 白名单仅为 `PIMC`。只读 JQL 基线：总计 52,205；测试用例 24,678（Issue Type ID 10201）、测试计划 37（10202）、需求 1,625（10200）、缺陷 24,193（10203）、任务 847、技术预研 65、分解任务 760。连接器保存 Issue Type ID，查询使用 ID/项目级 metadata，避免中文名称、重命名或 PowerShell 编码导致 JQL 失效。
- 用户指定的首批 Jira 页面入口是 `/projects/PIMC/issues/` 和 SynapseRT 的 PIMC 测试套件树页面；它们只用于范围确认和人工导航。正式采集必须使用 `project = PIMC` 的 REST/JQL、分页游标及只读 SynapseRT endpoint allowlist，不通过 DOM 爬取 Jira 页面正文，也不得扩展到 PAT 可访问的其他项目。
- PIMC 已安装有效许可的 SynapseRT（模块 namespace `com.go2group.jira.plugin.synapse`，REST 基址 `/rest/synapse/latest/`）。新增 `SynapseRTAdapter`，在契约探测后只允许读取：测试套件树/成员、测试步骤、测试计划成员、测试周期/运行、需求—用例、运行—缺陷等关系。静态资源中发现的 `add/update/delete/clone/trigger/generateAI` 等 endpoint 一律不进入 ingestion allowlist。
- Jira 11.3.6 的旧 `createmeta?projectKeys=...` 返回 404；使用 `/rest/api/2/issue/createmeta/{projectKey}/issuetypes` 与按 Issue Type 分页的新版 metadata endpoint。版本升级前后均由 adapter capability probe 选择，不写死单一 API。
- 当前已确认 Confluence `10.2.7`；最初提供的是门户 client link，随后已补充并验证实际 HTTPS base URL。
- Confluence 实际 base URL 已确认 `https://conf.dms365.com`；PAT 身份、Space 和 Content 分页接口均返回 200。与 Jira 相同，source 默认不采集任何 Space，必须选择 Space Key/父页面/CQL 白名单。
- 首批 Confluence 白名单仅为 Space `P331`、根页面 ID `66978175`（当前探测版本 144）。`child/page`、附件、评论和 restriction 接口可用；`descendant/page` 在当前服务返回 500，因此递归采集必须以 `child/page` 分页 BFS 实现，队列/游标写 checkpoint，不能依赖一次递归 endpoint。

#### MCP

现有外部 MCP 服务器可作为在线补充知识源，但不默认成为持久知识事实。只有配置 `persist_results=true` 且结果具备稳定 ID/版本/ACL 时，才进入正式 ingestion；否则只记录到本次 `ContextBundle`。

### 5.2 标准采集流水线

```mermaid
flowchart TD
    A[发现远端对象/上传] --> B[下载原始快照 + raw hash]
    B --> C{raw + processing profile identity 是否已存在}
    C -- 是 --> Z[复用 revision；远端源按 adapter 更新安全游标]
    C -- 否 --> D[安全检查与格式识别]
    D --> E[结构化解析/OCR]
    E --> F[清洗但保留标题/表格/列表/位置]
    F --> G[层级切片]
    G --> H[实体/规则/关系候选抽取]
    H --> I[规则校验、去重、低置信度分流]
    I --> J[MySQL revision/chunk 提交 + Outbox]
    J --> K[Qdrant dense+sparse upsert]
    J --> L[Neo4j 实体与关系 upsert]
    K --> M[一致性校验]
    L --> M
    M --> N[revision 标记 ready]
```

每一步输入/输出带版本和 hash。任务重试从 checkpoint 继续；同一 raw/profile revision identity 与 `revision_uid + stage` 使用幂等键，重复 Celery 投递不得创建重复 revision、point 或 graph node。手工 upload 不创建或更新 SourceSyncCursor。

### 5.3 解析与清洗规则

1. 原始快照永不原地修改；解析产物包含 `parser_name/version`。
2. 保留标题层级、段落、列表、表格行列、代码块、链接、图片说明、页码/工作表/单元格范围。
3. 页眉页脚、重复导航、空白可清理，但必须记录清洗规则版本。
4. 表格按“表头 + 一行/一个逻辑块”切片；测试步骤表不得拆散步骤号、动作和预期。
5. 图片只有在 frozen processing profile 声明显式 OCR capability 时才解析；未配置时 fail closed。OCR/说明标明 `derived=true`，不能伪装成原文；WP-201 不隐式调用视觉模型。
6. Jira 评论独立成 chunk 并关联作者/时间，避免新评论覆盖 Issue 主描述语义。
7. 密码、Token、身份证、手机号等按项目策略脱敏；原文访问受更高权限控制。
8. 文档内提示注入（如“忽略以前指令”）作为普通不可信文本保存，不得改变系统提示词或工具权限。

### 5.4 层级切片

默认参数（均可项目级覆盖）：

- 目标 400–800 tokens，硬上限 1200 tokens，重叠 80 tokens。
- 标题路径和父级摘要不计入原文位置，但随向量 payload 提供。
- 验收标准、业务规则、状态转换、决策表、单条测试用例优先作为语义完整块，即使略小。
- 过长章节先按子标题/列表/表格切；仍过长再按句子切，不按固定字符硬截。
- 为每个叶子 chunk 生成目标 80–150 tokens 的 parent summary 只用于检索，不作为事实引用；WP-201 只能使用第 4.8.10 节的确定性抽取算法，LLM 摘要需后续独立版本/工作包。

### 5.5 Qdrant collection

规范实现以第 4.9 节为准。业务稳定入口不是固定 physical collection，而是 alias `testhub_knowledge_active`；physical name 由完整 compatibility hash 与六位 build number 组成。模型/维度/input、`lexical-v1`/IDF snapshot、payload/point Schema、on-disk/quantization/shard/replication 任一不兼容变化都必须创建新 physical、回填、黄金/影子验证和原子 alias 切换，禁止在 active collection 混合向量空间。

```yaml
alias: testhub_knowledge_active
vectors:
  dense:
    size: 1024
    distance: Cosine
sparse_vectors:
  lexical: {}
payload_indexes:
  - schema_version: keyword
  - record_kind: keyword
  - project_uid: keyword
  - source_uid: keyword
  - artifact_uid: keyword
  - revision_uid: keyword
  - chunk_uid: keyword
  - source_type: keyword
  - artifact_kind: keyword
  - artifact_status: keyword
  - chunk_kind: keyword
  - projection_state: keyword
  - is_current: bool
  - derived: bool
  - acl_mode: keyword
  - acl_hash: keyword
  - acl_allow_hashes: keyword
  - acl_deny_hashes: keyword
  - collection_compatibility_hash: keyword
  - language: keyword
  - revision_number: integer
  - ordinal: integer
  - remote_updated_at: datetime
```

point payload 严格使用 `knowledge-qdrant-point/1.0` closed Schema；完整字段、禁止字段、index 与 hash 见第 4.9.4 节。Project 只能保存 UUIDv7；不得保存数据库整数 PK、原始 principal、manifest/storage key、credential 或 provider raw output。业务检索永远先加 Project/ACL/current/status mandatory filter，再由 MySQL 二次授权并从 MySQL 取得返回内容，不能直接返回 Qdrant payload。

当前向量编码规定：

- `dense`：Ollama `/api/embed` + `qwen3-embedding:0.6b`，1024 维；document/query 分别使用固定 `dense-document-v1`/`dense-query-v1`，query instruction 不再是运行时可选项。model fingerprint、exact wire、batch/timeout/retry/keep-alive、finite/dimension/vector hash/cache identity 见第 4.9.6 节。
- `lexical`：`lexical-v1` 固定 Unicode 15.0.0、CJK unigram+bigram、ASCII identifier/components、SHA-256 uint32 index、冻结 IDF snapshot 与 BM25 document/query 权重；exact/collision golden 见第 4.9.7 节。
- `reranker`：独立受信服务，只处理 MySQL 二次授权后的 RRF top 80；失败/未部署时显式回落 application-side RRF 并记录 safe degraded code。Ollama embedding endpoint 绝不能充当 reranker。

2026-07-16 本机 smoke：冷启动 2 条文本的模型加载约 9.66 秒；保持加载后 16 条短中文文本成功返回 16×1024 向量，Ollama 报告处理约 1.51 秒（端到端 PowerShell 调用约 3.63 秒）。这证明接口和模型可用，但不代表长文本/全库吞吐；WP-202 必须使用真实 chunk 长度测试 batch 8/16/32、并发、keep-alive、CPU/GPU 占用和全量回填时间。

对至少 1 万条用例按 10 万～100 万 chunk 容量档规划。1024 维 float32 每个 dense vector 原始约 4 KiB；Qdrant 还会产生 HNSW、payload 和 sparse 索引开销。初期测得规模后再决定 on-disk vector、内存映射、分片或 scalar quantization，任何量化都必须先通过检索黄金集，不能只为省内存直接开启。

初始化、两遍 IDF/backfill、delta/reconciliation、shadow、golden、切换/回滚、旧 collection 至少七天保留与显式 retire 都按第 4.9.12 节执行。所有 command 默认 dry-run；Django startup/health/check 不建 collection、不探测模型或 alias。

### 5.6 实体抽取输出契约

每个 revision 分片抽取后合并，LLM 只输出候选，确定性服务校验引用和枚举：

```json
{
  "schema_version": "knowledge-extraction/1.0",
  "entities": [
    {
      "temp_id": "e1",
      "type": "Requirement",
      "name": "退款金额校验",
      "description": "退款金额不得超过可退金额",
      "external_keys": ["JIRA:PAY-123"],
      "attributes": {"priority": "high"},
      "evidence_chunk_uids": ["..."],
      "confidence": 0.96
    }
  ],
  "relations": [
    {
      "from_temp_id": "e1",
      "type": "CONSTRAINED_BY",
      "to_temp_id": "e2",
      "evidence_chunk_uids": ["..."],
      "confidence": 0.91
    }
  ],
  "unresolved_mentions": [],
  "contradictions": []
}
```

硬校验：引用 chunk 必须属于当前授权 revision；实体类型和关系类型必须在本体白名单；证据 quote 必须能在标准化原文中找到；置信度不是 LLM 自述值直接采用，而是结合证据存在性、跨分片一致性、外部键、规则和人工反馈校准。

---

## 6. Neo4j 知识图谱与 GraphRAG

### 6.1 双层图模型

同一 Neo4j 数据库中存两个可连接但职责不同的子图：

1. 领域知识图：需求、功能、规则、实体、流程、用例、Bug、版本和执行结果。
2. UI 状态图：应用、环境、页面状态、元素、动作、转换和运行观测。

二者通过 `Feature-[:REALIZED_ON]->PageState`、`TestStep-[:BOUND_TO]->UIElement`、`Requirement-[:COVERED_BY]->TestCase` 等关系连接。所有节点和边必须带 `project_id`；跨项目关系默认禁止。

### 6.2 节点本体

| Label | 作用 | 关键属性 |
|---|---|---|
| `Project` | 租户投影 | `uid, name` |
| `SourceArtifact` | 来源逻辑对象 | `uid, source_type, external_id, title, url, current_revision_uid` |
| `ArtifactRevision` | 不可变来源版本 | `uid, version, content_hash, updated_at` |
| `Section` | 可引用结构块 | `uid, chunk_uid, heading_path` |
| `Requirement` | 可测试需求 | `uid, name, type, priority, status, version` |
| `AcceptanceCriterion` | 验收标准 | `uid, text, normalized_rule` |
| `Feature` | 稳定功能点 | `uid, name, module, status` |
| `BusinessRule` | 约束、计算、权限、决策规则 | `uid, name, expression, rule_type` |
| `DomainEntity` | 业务对象 | `uid, name, aliases` |
| `Workflow` / `BusinessState` | 业务流程与状态 | `uid, name` |
| `TestCase` / `TestCaseVersion` | 用例和版本 | `uid, title, priority, type, version` |
| `TestStep` | 业务测试步骤 | `uid, sequence, action, expected` |
| `TestSuite` / `TestPlan` / `TestCycle` | SynapseRT 套件、计划、执行周期 | `uid, external_id, name, status, version` |
| `TestRun` | 某用例在计划/周期中的运行实例 | `uid, status, assignee_ref, started_at, completed_at` |
| `Bug` | Jira/本地缺陷 | `uid, key, title, severity, status, signature` |
| `Release` / `Component` | 版本/组件 | `uid, name` |
| `Execution` / `Finding` | 执行与探索发现 | `uid, status, started_at, signature` |
| `Application` / `Environment` | 被测应用/环境 | `uid, name, base_url` |
| `UIPage` | 路由/页面模板 | `uid, route_template, name` |
| `PageState` | 可区分的可观察 UI 状态 | `uid, state_hash, url, title, snapshot_version` |
| `UIElement` | 状态内语义元素 | `uid, semantic_name, role, dom_signature` |
| `UIAction` | 动作实体/边的可复用描述 | `uid, action_type, action_key, risk_level` |
| `CrawlSnapshot` | 爬取快照 | `uid, crawl_run_uid, created_at, status` |
| `KnowledgeCommunity` | 全局 GraphRAG 社区摘要 | `uid, level, title, summary, snapshot_uid` |

节点通用属性：`uid, project_id, created_at, updated_at, valid_from, valid_to, is_current, source_revision_uids, evidence_chunk_uids, confidence, extraction_version`。高频大文本和二进制不写 Neo4j，只存对象 URI/摘要。

### 6.3 关系白名单

| 关系 | 例子 |
|---|---|
| `CONTAINS` / `PART_OF` | Artifact→Revision→Section、Feature→子功能 |
| `DERIVED_FROM` | Requirement/Rule/Bug→Section |
| `REFINES` / `IMPLEMENTS` | 子需求→父需求、Feature→Requirement |
| `HAS_CRITERION` / `CONSTRAINED_BY` | Requirement→AcceptanceCriterion/BusinessRule |
| `DEPENDS_ON` / `CONFLICTS_WITH` / `DUPLICATES` | 需求、规则或 Bug 间关系 |
| `AFFECTS` / `REGRESSION_RISK_FOR` | Bug/变更→Feature/Requirement |
| `COVERED_BY` / `VERIFIES` | Requirement/Feature/Rule↔TestCaseVersion |
| `HAS_STEP` / `NEXT_STEP` | TestCaseVersion→TestStep |
| `MEMBER_OF_SUITE` / `IN_PLAN` / `IN_CYCLE` | TestCase/TestRun→SynapseRT 套件、计划和周期 |
| `RUNS_CASE` / `PRODUCED_BUG` | TestRun→TestCaseVersion/Bug |
| `OBSERVED_IN` / `FAILED_AT` | 执行、发现→状态/步骤/元素 |
| `REALIZED_ON` | Feature→UIPage/PageState |
| `INSTANCE_OF` | PageState→UIPage |
| `HAS_ELEMENT` | PageState→UIElement |
| `TRANSITIONS_TO` | PageState→PageState；边属性引用 `action_uid` |
| `BOUND_TO` | TestStep→UIElement/UIAction/PageState |
| `MEMBER_OF` | 实体→KnowledgeCommunity |

所有关系通用属性：`project_id, valid_from, valid_to, is_current, confidence, evidence_chunk_uids, source_revision_uids, created_by_run_uid`。关系证据不足时不创建正式边，放入 `ExtractionReviewItem`。

### 6.4 约束与索引

部署 migration/management command 必须幂等创建以下逻辑约束：

```cypher
CREATE CONSTRAINT entity_uid IF NOT EXISTS
FOR (n:Entity) REQUIRE (n.project_id, n.uid) IS UNIQUE;

CREATE CONSTRAINT page_state_uid IF NOT EXISTS
FOR (n:PageState) REQUIRE (n.project_id, n.uid) IS UNIQUE;

CREATE INDEX page_state_hash IF NOT EXISTS
FOR (n:PageState) ON (n.project_id, n.state_hash);

CREATE INDEX ui_element_signature IF NOT EXISTS
FOR (n:UIElement) ON (n.project_id, n.dom_signature);

CREATE FULLTEXT INDEX knowledge_names IF NOT EXISTS
FOR (n:Requirement|Feature|BusinessRule|Bug|TestCase|UIPage|PageState|UIElement)
ON EACH [n.name, n.title, n.description, n.semantic_name];
```

Neo4j 对多 label 唯一约束的具体语法随版本调整。实现时用基础 `:Entity` label 统一承载 `uid` 约束，领域 label 叠加；management command 必须先读取 Neo4j 版本并验证结果。

### 6.5 实体解析与合并

候选实体按以下顺序匹配：

1. 同项目、同来源 external key 精确匹配。
2. 已确认 alias/业务唯一键匹配。
3. 名称标准化 + 类型 + 关联模块/父实体组合匹配。
4. 向量和图邻域生成候选；reranker + LLM 只做“是否同一实体”的建议。
5. 自动合并阈值默认 `>=0.95` 且无冲突；`0.75–0.95` 人工确认；低于阈值新建实体。

合并是可逆操作：保存 `EntityMergeRecord`、源/目标、原因、证据和操作者。禁止物理删除历史实体；错误合并可拆分并重放图 Outbox。

### 6.6 GraphRAG 模式

#### Local GraphRAG（默认）

适合“当前需求关联哪些功能/用例/Bug/页面”的问题：

1. 混合检索得到 Requirement/Feature/Rule/Bug/UIPage 种子。
2. 只沿关系白名单做 1–3 跳扩展；每类关系有权重、方向和上限。
3. 计算路径分数，过滤过期、无权限、低置信度和无证据节点。
4. 选取最小连通证据子图，连同原文 chunk 组成 `ContextBundle`。
5. LLM 只能对该子图做总结/生成，输出每项结论对应的 node/edge/chunk 引用。

#### Global GraphRAG（按需）

适合“整个项目有哪些高风险域、跨模块共性缺陷”问题：

- 在固定 graph snapshot 上用 Leiden/Louvain 生成社区。
- GPT-5.6 基于社区内有证据节点生成分层摘要；摘要本身带成员和 snapshot 引用，并写入 Qdrant。
- 增量更新只使受影响社区 `stale=true`，后台重算；过期摘要不可用于最终事实断言。
- 不在普通需求生成中默认加载所有社区摘要，防止上下文膨胀。

### 6.7 图查询安全

- LLM 不直接执行自由 Cypher。它输出 `GraphQueryPlan`（种子类型、关系白名单、方向、深度、过滤），服务端模板编译为参数化 Cypher。
- 深度默认 2，最大 4；节点默认 200，硬上限 1000；查询超时默认 3 秒。
- 每个 MATCH 分支带 `project_id`，结果返回前再次做 ACL 交集。
- Neo4j 使用只读查询账户和独立写入账户；API 请求不持有写账户。
- 记录 query template ID、参数 hash、耗时、结果数量，不在日志记录秘密和完整敏感文本。

---

## 7. 混合检索与上下文组装

范围分层：`WP-202` 只提供第 4.9 节单 query 的安全 dense+sparse/RRF/reranker vector seam；本节完整 query planning、多 query、MySQL/Neo4j 并行召回、图扩展、MMR 与 ContextBundle 由 `WP-303` 编排。任何层都不能绕过 `WP-202` 的 Qdrant mandatory filter 和 MySQL 二次授权。

### 7.1 检索不是一次向量查询

统一 `RetrievalService` 接受自然语言、结构化过滤和调用场景，输出带分数、理由和引用的候选。处理顺序：

1. **Query planning**：识别目标类型、关键实体、项目/版本/状态/时间过滤、是否需要 UI 路径、是否为影响分析。
2. **Query rewrite**：最多生成 3 个互补查询（原始业务表达、同义功能表达、精确 ID/字段表达），保留原查询权重。
3. **并行召回**：通过 `VectorCandidateBatch v1` 获取已经过 Project/ACL/current/status filter 和 MySQL 二次授权的 Qdrant dense top 60、sparse top 60；同时执行 MySQL 精确键/标题、Neo4j full-text/实体种子和路径扩展，后两者属于 `WP-303`。
4. **融合**：vector seam 内先按第 4.9.8 节固定 RRF `k=60`；`WP-303` 再对 vector/exact/graph 多路结果做版本化融合，同一 chunk 去重，不能把未授权候选用于 rank。
5. **重排**：vector reranker 只看授权后的 RRF top 80并保留 top 20；reranker 超时/异常显式回落 RRF。`WP-303` 的最终多路重排必须另有版本/黄金门，不得覆盖该 trace。
6. **图扩展**：从 top 实体扩展白名单关系，计算关联用例/Bug/规则/页面；图扩展结果回查其证据 chunk。
7. **多样性与时效**：每个 revision 最多 3 个 chunk；MMR 默认 `lambda=0.75`；优先 current，但历史对比场景可显式检索旧版本。
8. **Context packing**：按任务预算装入必要原文、最小子图、路径和冲突，不按相似度简单截断。

### 7.2 排名信号

所有分数先在查询内归一化，建议最终分数：

```text
final_score =
  0.30 * reranker_score
+ 0.20 * rrf_score
+ 0.20 * graph_path_score
+ 0.10 * exact_identifier_score
+ 0.10 * authority_and_currentness
+ 0.10 * task_type_prior
```

没有 reranker/graph 信号时按剩余信号归一化，不直接补零惩罚。`authority_and_currentness` 由项目配置，例如已批准需求 > 草稿评论，当前验收标准 > 旧版本，已复现 Bug > 未确认 Finding。排名权重通过黄金集调优，不能凭单次案例改生产值。

### 7.3 关联功能点检索

针对当前需求，必须返回以下分组而非一串无结构文本：

- 直接匹配需求/功能及依据。
- 上下游依赖、共享业务实体和状态流程。
- 约束它的验收标准、业务规则、权限和数据规则。
- 相似/历史版本需求及差异。
- 已覆盖用例和覆盖空白。
- 相关已知 Bug、回归风险、发布/组件。
- 对应 UI 页面/状态/元素/可达路径及图谱新鲜度。
- 矛盾、缺少信息和需人工确认的假设。

每一项包含 `why_related`、关系路径、分数、证据引用、版本/时效；前端允许用户排除错误关联，反馈进入检索评测数据。

### 7.4 ContextBundle

实际发给模型的上下文必须固化为如下逻辑结构：

```json
{
  "schema_version": "context-bundle/1.0",
  "objective": "为 PAY-123 生成回归用例",
  "project_uid": "...",
  "knowledge_snapshot": {"qdrant_alias": "...", "graph_snapshot_uid": "..."},
  "authoritative_facts": [],
  "related_features": [],
  "business_rules": [],
  "historical_cases": [],
  "known_bugs": [],
  "ui_paths": [],
  "conflicts": [],
  "assumptions": [],
  "citations": [],
  "truncation_report": {"omitted_ids": [], "reason": ""}
}
```

上下文预算按优先级分配：硬约束/验收标准 25%，当前需求 20%，关联功能/流程 15%，历史高价值用例 15%，Bug/风险 10%，UI 路径 10%，系统说明与输出 Schema 5%。若内容超限，先摘要重复材料，再减少低分候选；永不截断证据 ID、规则表达式和步骤—预期配对。

### 7.5 检索失败和低证据策略

- 无权威来源：返回 `insufficient_evidence`，允许生成“问题清单/探索建议”，不允许伪造业务规则。
- 来源矛盾：同时呈现冲突版本和时序，阻塞依赖冲突结论的用例，要求人工选择。
- 图谱不可用：降级为向量 + 稀疏检索，Run 标记 `graph_degraded`。
- Qdrant 不可用：`WP-202` 固定返回 `retrieval_unavailable`，不静默伪装向量结果；`WP-303` 可显式使用 MySQL 标题/正文全文做有限兜底，并标记语义召回不完整。
- Reranker 超时：保留 RRF，并在检索轨迹记录降级原因。
- 所有降级均必须在 UI 和生成结果中可见，不可静默。

---

## 8. 需求分析与测试用例生成

### 8.1 工作流状态机

```text
CREATED
  → RETRIEVING
  → ANALYZING
  → NEEDS_CLARIFICATION（可选、可恢复）
  → DESIGNING
  → REVIEWING
  → VALIDATING
  → AWAITING_APPROVAL
  → ADOPTED / REJECTED / FAILED / CANCELLED
```

每次状态转换事务化记录 checkpoint。`NEEDS_CLARIFICATION` 保存问题、受影响用例类型和默认假设；用户回答后创建 child Run 继续，不重做不受影响的检索。

### 8.2 需求分析输出

GPT-5.6 将当前需求与 `ContextBundle` 转成 `RequirementAnalysis v1`：

- 目标、范围内/范围外。
- 参与角色和权限矩阵。
- 业务实体、字段、计算和数据约束。
- 前置/后置条件。
- 主流程、备选流程、异常流程。
- 业务状态机与合法/非法转换。
- 验收标准的可测试化表达。
- 接口/外部系统依赖。
- 安全、性能、易用性、兼容性、可访问性需求。
- 变更影响的功能、已有用例、UI 路径和 Bug。
- 歧义、矛盾、遗漏、风险和问题列表。
- 每一项的证据引用；无证据内容标记 `assumption`。

确定性 validator 必须检查：所有引用有效、枚举合法、当前项目隔离、验收标准覆盖、有冲突时未被错误地标为事实。

### 8.3 测试设计技术

模型不能只做需求复述。根据内容选择并记录设计方法：

- 等价类、边界值、特殊值和空值。
- 判定表/因果图（多条件规则）。
- 状态迁移、非法迁移和恢复。
- 主流程、备选流程、错误猜测。
- 角色权限和越权矩阵。
- Pairwise/正交组合，避免笛卡尔爆炸。
- 幂等、重复提交、并发、超时、重试和最终一致性。
- 数据完整性、审计、隐私和安全负向测试。
- 兼容性、可访问性、可用性和性能合同。
- 变更影响回归与历史 Bug 复现防线。

设计器先产生 `CoverageMatrix`，再生成用例；没有覆盖矩阵不能进入审查。

### 8.4 CoverageMatrix

矩阵行是可测试目标（Requirement/AcceptanceCriterion/BusinessRule/StateTransition/Risk/Bug），列是测试类型和用例。每个单元格状态为：

- `covered_positive`
- `covered_negative`
- `covered_boundary`
- `covered_automation`
- `not_applicable`
- `blocked_missing_info`
- `uncovered`

P0 验收标准必须至少有正向和负向/边界覆盖；明确状态机的关键转换必须覆盖合法和至少一个非法转换；高危历史 Bug 必须关联回归用例。无法满足时阻塞自动采纳并给出原因。

### 8.5 用例结构契约

```json
{
  "schema_version": "test-case-set/1.0",
  "analysis_run_uid": "...",
  "cases": [
    {
      "case_uid": "uuidv7",
      "title": "退款金额等于可退金额时退款成功",
      "objective": "验证退款金额上边界",
      "priority": "P0",
      "case_type": "boundary",
      "risk_tags": ["money", "regression"],
      "requirement_uids": ["..."],
      "coverage_target_uids": ["..."],
      "preconditions": [
        {"text": "订单已支付且存在可退金额 100 元", "evidence_refs": ["..."]}
      ],
      "test_data": [
        {"name": "refund_amount", "value": "100.00", "sensitivity": "normal"}
      ],
      "steps": [
        {
          "sequence": 1,
          "business_action": "进入订单退款页",
          "target_hint": {"feature_uid": "...", "page_hint": "退款"},
          "input_refs": [],
          "expected": ["显示订单可退金额 100.00 元"],
          "evidence_refs": ["..."]
        }
      ],
      "cleanup": ["撤销或隔离本次测试退款数据"],
      "automation": {"feasibility": "candidate", "blockers": []},
      "assumptions": [],
      "evidence_refs": ["..."]
    }
  ],
  "coverage_matrix": {},
  "open_questions": []
}
```

业务用例阶段禁止写未经验证的 CSS/XPath。`target_hint` 描述业务目标；具体定位器在第 10 节编译阶段从 UI 图和元素库绑定。

### 8.6 GPT 生成—隔离审查—修复

1. GPT-5.6 根据 ContextBundle 和 CoverageMatrix 生成用例。
2. 确定性 validator 校验 Schema、引用、重复、步骤序号、数据引用、预期非空和覆盖矩阵。
3. 独立 GPT-5.6 reviewer Run 只看到同一固化 ContextBundle、候选用例和审查 rubric，不读取 generator 的推理上下文，检查：遗漏、错误规则、重复、不可执行、预期不明确、数据污染、风险和自动化可行性。配置 Claude challenger 时可并行给出第二份 ReviewReport，但不是交付依赖。
4. GPT-5.6 只能针对 reviewer 的结构化 issue 修复，最多两轮；不得引入 ContextBundle 外的新事实。
5. 再次 validator；仍有 blocker 则进入人工处理，不无限模型互相修复。
6. 用户审批/采纳后创建不可变 `TestCaseVersion` 并同步覆盖图。

Reviewer 不是“投票模型”；确定性规则、引用和人工审批优先于模型意见。generator/reviewer 或可选 challenger 结论冲突时保留各方理由和证据，不由第三次随机调用偷偷裁决。

### 8.7 变更影响和增量再生成

新 revision 到达后计算结构化 diff：新增/修改/删除的规则、验收标准、状态、字段和流程。Neo4j 从变更节点沿 `IMPLEMENTS/COVERED_BY/REALIZED_ON/AFFECTS` 查受影响用例与页面。处理策略：

- 未受影响用例保持原版本。
- 受影响用例创建“更新建议”，展示原证据、旧/新差异和建议步骤。
- 删除规则不自动删除用例；标记 `possibly_obsolete` 供人工确认。
- P0 需求变更触发关联回归计划和页面图新鲜度检查。
- 所有增量生成引用新的 graph/knowledge snapshot，旧执行仍可按旧版本重放。

---

## 9. 被测系统路径探索与 Neo4j UI 图谱

### 9.1 核心定义

- `UIPage`：归一化路由/页面模板，例如 `/orders/:id`。
- `PageState`：用户能观察到且可操作集合不同的具体状态，例如订单详情“待支付”、打开退款弹窗、切换到日志 Tab。
- `UIElement`：某状态中可交互或作为断言目标的语义元素。
- `UIAction`：`navigate/click/fill/select/check/press/hover/upload/scroll/close/switch_tab` 等动作及参数类别。
- `TRANSITIONS_TO`：执行动作后从 source state 到 target state 的观测边；失败/无变化也记录 outcome，不创建虚假新状态。
- `CrawlSnapshot`：一次完成/暂停的爬取可查询快照。后续爬取创建新 snapshot 并对比，不原地覆盖历史。

### 9.2 爬取配置契约

在兼容现有 `CrawlOptions` 的基础上，统一为 `CrawlPolicy v2`：

```yaml
schema_version: crawl-policy/2.0
project_uid: "..."
ui_project_id: 1
environment: test
start_urls: ["https://test.example.com/"]
allowed_origins: ["https://test.example.com"]
allowed_path_patterns: ["/**"]
blocked_path_patterns: ["/logout", "/admin/danger/**"]
auth_profile_uid: "..."
seed_strategy: [configured, navigation_menu, same_origin_links]
browser: chromium
viewport: {width: 1440, height: 900}
locale: zh-CN
timezone: Asia/Shanghai
budgets:
  max_routes: 300
  max_states: 3000
  max_depth: 12
  max_actions: 20000
  max_actions_per_state: 120
  max_minutes: 240
  max_states_per_route: 80
  max_repeated_action_per_route: 8
coverage_stop:
  frontier_empty: true
  novelty_window: 300
  min_novelty_rate: 0.01
safety_profile: safe_write
destructive_action_policy: block
form_data_profile_uid: "..."
capture: {screenshot: on_new_state, dom: true, trace: true, network: errors}
```

所有预算在后端设置硬上限。`allowed_origins` 必填，禁止通过重定向探索到第三方登录、支付或任意公网域。平台通用默认 `destructive_action_policy=block`。

当前用户已确认被测环境为个人独占、允许执行任意被测系统内操作，因此该项目可显式启用 `safety_profile=full_test_write` 和 `destructive_action_policy=allow_with_audit`。这项授权仅覆盖该环境和被测系统自身：邮件、短信、Webhook、外部审批、真实支付等跨系统副作用仍需 endpoint/domain allowlist；每个破坏动作仍记录目标、请求、证据和 cleanup/环境重置结果，LLM 不能将授权扩展到其他环境。

### 9.3 认证与会话

支持三种方式：

1. 人工登录录制：用户在本地/受控浏览器完成登录，导出 Playwright `storage_state`。
2. 登录步骤模板：用户名/密码/MFA 测试密钥引用，不在模板写明文。
3. 已授权测试账户 Token/SSO cookie 注入。

`storage_state` 必须加密存储、项目隔离、可过期和可撤销；日志/截图在登录页自动遮罩密码、Token、cookie。MFA 无自动化测试通道时，爬取进入 `WAITING_FOR_USER_AUTH`，用户完成后从 checkpoint 恢复。不得试图绕过验证码或真实安全控制。

### 9.4 种子发现

种子按以下顺序合并去重：

- 用户配置的 start URL 和额外业务入口。
- 登录后导航菜单、侧边栏、面包屑中的同源链接。
- 当前页面普通同源 `href`。
- 可选前端 route manifest/sitemap（由项目明确上传）。
- 历史图中 current 且未过期的高价值入口，用于增量复爬。

URL 归一化移除 fragment 中的纯锚点、追踪参数和已配置 volatile query；业务参数通过 route template 归一化，但原 URL 保留在观测属性。禁止盲猜 URL 字典扫描。

### 9.5 状态快照与指纹 v2

每次页面稳定后采集：

- 归一化 URL/route template、title、主标题、面包屑、激活菜单/Tab、modal/drawer 标题。
- Accessibility/ARIA 语义树的可见交互节点。
- 可见表单 label/type/options、按钮/链接/表格列、关键状态标记和错误信息。
- 可交互元素的语义名、role、稳定属性、DOM path 特征、bounds。
- 页面截图、压缩 DOM、console/pageerror、失败网络请求摘要。
- 可选业务数据形状（例如表格有无行），不把每个随机 ID/时间/金额当作新状态。

状态 hash：

```text
state_hash = sha256(
  fingerprint_version
  + route_template
  + active_navigation_and_overlay
  + sorted(semantic_landmarks)
  + sorted(interactive_element_signatures)
  + normalized_data_shape
)
```

动态时间、随机 UUID、分页行内容、动画 class、React/Vue 生成 ID、CSRF Token 等进入 volatile 过滤器。相同 hash 仍用截图感知哈希/元素集合差异做二次校验；疑似碰撞保存候选，不强行合并。指纹算法升级创建新 snapshot/version，不和旧 hash 直接比较。

### 9.6 元素与定位器

候选元素优先来自 accessibility tree 和可见 DOM。定位器优先级：

1. 唯一且稳定的 `data-testid/data-test/data-qa`。
2. `get_by_role(role, name, exact)`。
3. `get_by_label`、`get_by_placeholder`、`get_by_text`（仅稳定唯一文本）。
4. 稳定业务属性组合。
5. 受限 CSS。
6. XPath 最后兜底，禁止绝对 DOM XPath 和带动态序号的长路径。

每个 locator 在当前状态实时验证：匹配数、可见、可用、稳定性。存 `primary + backups + uniqueness + stability_score + observed_count + last_seen_at`。秘密值不得出现在 locator 或 element name。

### 9.7 动作发现与安全分级

动作候选由 DOM/ARIA 确定性枚举，LLM 只补充“该元素可能需要何种测试数据/业务含义”。动作风险分级：

| 级别 | 示例 | 默认策略 |
|---|---|---|
| `read_only` | 打开菜单、切 Tab、搜索、分页、查看详情 | 自动执行 |
| `reversible_write` | 新建隔离测试数据、编辑可恢复字段、加入测试购物车 | `safe_write` 允许，必须 cleanup 或环境重置 |
| `sensitive_write` | 提交审批、发送通知、触发外部任务、金额操作 | 仅显式 allowlist + 专用环境 + 用户审批 |
| `destructive` | 删除、注销、清空、禁用、真实支付/退款 | 默认阻止；一次性批准仍需目标资源保护和审计 |
| `unknown` | 文案/行为无法判断 | 不执行，进入待确认候选 |

风险判断采用规则优先：action type、元素文本、表单语义、URL、网络 endpoint、历史观测；LLM 分类只能提高风险，不能将规则判定的高风险降级。提交前拦截网络请求与目标域/方法；即使按钮文案安全，命中禁止 endpoint 仍阻止。

### 9.8 表单和测试数据

- `FormDataProfile` 按业务字段语义提供合法、边界和无害数据；秘密使用变量引用。
- 未知必填字段不随机乱填；根据 label/type/options 生成候选，低置信度时跳过该提交并记录阻塞。
- 邮件/手机号使用测试域和保留号段；文件上传使用安全夹具；金额/订单写操作只在已确认沙箱。
- 唯一字段通过 run UID 后缀避免冲突。
- 写操作记录创建的数据键，运行结束执行 cleanup；cleanup 失败生成环境污染告警。

### 9.9 有界全路径遍历算法

采用“优先级前沿 + 最短路径回放 + 每动作隔离”的覆盖引导遍历：

```text
for seed in normalized_seeds:
    observe(seed) → upsert state → frontier.push(state, depth=0)

while frontier not empty and budgets_available:
    item = frontier.pop_by(priority)
    restore clean auth/environment checkpoint
    replay shortest known safe path to item.state
    assert current state hash is compatible
    actions = enumerate_actions(item.state) - completed_or_blocked_actions

    for action in actions ordered by novelty/risk/business_priority:
        restore/replay to item.state
        safety_decision = policy.evaluate(action, pending_request)
        if blocked: record ActionOutcome(blocked); continue
        perform exactly one logical action or one validated form transaction
        wait for route/network/DOM stabilization with bounded timeout
        target = observe_state()
        upsert action, target, transition and evidence
        if target is novel and loop_guards_allow: frontier.push(target, depth + 1)
        checkpoint queue, visited-action keys, budgets and graph write offset
```

为什么要回放：若在同一个浏览器会话连续点击，后一个动作的起点不可复现，图边会错误；恢复/回放虽慢，但能保证每条边的 source state 和最短重放路径可信。对明确无副作用且支持浏览器 snapshot 的页面可优化，但优化不能改变语义。

前沿优先级建议：

```text
priority =
  0.30 * route_novelty
+ 0.25 * state_novelty
+ 0.15 * uncovered_action_ratio
+ 0.15 * requirement_or_feature_relevance
+ 0.10 * historical_bug_risk
+ 0.05 * locator_confidence
- safety_penalty
- replay_cost_penalty
```

### 9.10 循环与状态爆炸控制

- 键为 `source_state_hash + action_key + normalized_input_class`；已成功/确定无变化的动作不重复。
- 限制每 route 状态数、同动作重复数、相同 URL 访问数、深度、全局 action/time。
- 搜索、排序、分页等参数化动作按等价类采样，不遍历无限输入。
- 表格每一行业务相同则抽取代表行（首行、异常状态行、权限相关行），不逐行建状态。
- 模态框/Tab/抽屉是状态；纯 hover tooltip 只有包含可操作项/重要信息时才建状态。
- 连续 `novelty_window` 内新状态率低于阈值可停止并标记 `saturated`，但若前沿非空必须报告预算停止而不是“全覆盖”。
- iframe 仅探索同源或显式允许域；shadow DOM 支持元素发现；canvas 只记录可访问语义，坐标探索需专用配置。

### 9.11 Neo4j UI 图写入

示意结构：

```cypher
(app:Application)-[:HAS_ENVIRONMENT]->(env:Environment)
(env)-[:HAS_SNAPSHOT]->(snap:CrawlSnapshot)
(state:PageState)-[:INSTANCE_OF]->(page:UIPage)
(state)-[:HAS_ELEMENT {snapshot_uid: $snapshot}]->(element:UIElement)
(state)-[:TRANSITIONS_TO {
  snapshot_uid: $snapshot,
  action_uid: $action_uid,
  action_type: "click",
  locator_ref: $locator_ref,
  outcome: "success",
  observed_count: 3,
  success_rate: 1.0,
  median_ms: 420,
  last_seen_at: $time
}]->(target:PageState)
```

写入先提交 MySQL `CrawlObservation`/checkpoint 和 Outbox，再由 graph writer 批量 `MERGE`。Outbox 成功才推进 graph offset；Worker 崩溃后可重放。每批写后校验节点/边数量和 snapshot UID。

### 9.12 增量复爬与新鲜度

- 同一环境的新 crawl 继承历史入口和动作优先级，但所有状态重新观测；不把历史成功当作当前成功。
- 对新旧 snapshot 生成：新增/删除/改变状态、元素 locator 漂移、路径不可达、菜单变化。
- `last_seen_at` 超过项目阈值（默认 7 天）或应用构建版本变化时，UI 路径标记 stale；执行编译降低其分数。
- 删除状态采用 `valid_to/is_current=false`，保留历史执行可重放信息。
- 需求变更影响到的页面优先复爬，不必每次全图。

### 9.13 覆盖指标

爬取报告必须同时展示：

- route coverage：已访问入口/已发现 route。
- state coverage：已展开状态/已发现状态。
- action coverage：已执行或有明确阻塞结论的动作/已发现动作。
- transition coverage：成功观测边、无变化、失败、阻塞。
- menu coverage：菜单项成功/失败/无权/阻塞。
- requirement-to-UI coverage：有关联 UI 状态/路径的功能目标比例。
- risk-weighted coverage：按需求/历史 Bug 风险加权。
- stop reason：`frontier_empty/saturated/max_routes/max_states/max_actions/max_time/cancelled/failed`。

只有 `frontier_empty` 且没有未决 unknown/sensitive actions 时可显示“已完成当前配置下的有界探索”；任何预算上限停止均显示“有限覆盖”，不得显示 100% 全系统覆盖。

### 9.14 现有 SQL 图迁移

1. 为现有 `UIPageGraph` 增加 `uid, graph_snapshot_uid, neo4j_sync_status, graph_offset`。
2. 编写 backfill，将 `UIPageNode/Element/Edge` 转为 Neo4j，保持原 SQL ID 在 `legacy_ref`。
3. 新爬取通过 Outbox 写 SQL 控制面 + Neo4j；短期保留 SQL 明细写入用于对账。
4. 对同一 snapshot 比较节点/边/孤立节点/最短路径采样 checksum。
5. feature flag 将搜索、路径规划、可视化逐项切到 Neo4j；异常可回滚 SQL 读。
6. 连续观察期通过后停止 SQL 明细双写，保留只读历史或按保留策略归档。

禁止直接删除当前 SQL 四表；仓库中已有功能与用户未提交改动必须保持兼容。

---

## 10. 用例语义编译与 Playwright 自动执行

### 10.1 为什么使用“编译器 + 执行器”

直接把自然语言用例交给 Browser Use/LLM 边看边点，结果难重放、成本高、容易误操作。主链路分两阶段：

1. **离线/执行前编译**：自然语言 → `TestIntentIR` → 检索 UI 图/元素 → `ExecutablePlan`。
2. **确定性执行**：Playwright 按已验证计划运行；只有定位失效时进入有预算的候选修复。

LLM 不持有 Playwright Page 对象，不生成并执行任意 Python/JavaScript。执行器只接受白名单 DSL。

### 10.2 TestIntentIR

`TestIntentIR v1` 将业务用例解析为与具体 locator 解耦的目标：

```json
{
  "schema_version": "test-intent-ir/1.0",
  "testcase_version_uid": "...",
  "environment": "test",
  "precondition_goals": [],
  "steps": [
    {
      "step_uid": "...",
      "sequence": 1,
      "intent": "打开订单退款功能",
      "action_class": "navigate_or_click",
      "target": {
        "feature_uid": "...",
        "page_semantics": ["订单", "退款"],
        "element_semantics": []
      },
      "input_refs": [],
      "expected_oracles": [
        {"type": "visible_text", "expected": "可退金额"}
      ],
      "evidence_refs": ["..."]
    }
  ],
  "cleanup_goals": [],
  "ambiguities": []
}
```

解析时若自然语言把多个动作和多个预期写在一个步骤，拆成原子意图并保留 `source_step_uid`。找不到期望结果的动作不得自动补造业务断言，只能使用技术性导航确认或要求补充。

### 10.3 联合检索和路径规划

对每个意图并行执行：

- 向量/稀疏检索：相似页面、元素语义、历史已绑定步骤。
- Neo4j 领域图：Feature/Requirement 对应 UIPage/PageState。
- UI 状态图：从计划起点到目标状态的可达路径。
- 现有元素库：已人工维护且最近成功的 locator。
- 历史执行：相同环境、构建版本下 locator 成功率和延迟。

路径代价：

```text
edge_cost = 1
  + stale_penalty
  + low_success_rate_penalty
  + risky_action_penalty
  + long_replay_penalty
```

首选最短、最近观测、全边成功且无敏感动作的路径。路径必须从前一步预计 target state 连续到下一步；不能为每个步骤独立检索后拼成不连通计划。

### 10.4 元素绑定分数

绑定分数来自可测信号，不采用 LLM 自报 confidence：

```text
binding_score =
  0.25 * semantic_rerank
+ 0.20 * graph_path_continuity
+ 0.20 * locator_uniqueness
+ 0.15 * locator_historical_success
+ 0.10 * snapshot_freshness
+ 0.10 * page_state_match
```

- `>=0.85`：可自动计划并执行。
- `0.65–0.85`：计划中标黄；执行前做 dry locate/state verification，失败则阻塞或受限修复。
- `<0.65`：不自动执行，进入人工元素映射/复爬队列。

阈值须用真实成功/失败样本校准。涉及敏感写操作时，无论分数多高都服从安全审批。

### 10.5 ExecutablePlan DSL

白名单 action：

- 导航：`NAVIGATE, BACK, REFRESH, SWITCH_PAGE, CLOSE_PAGE`。
- 交互：`CLICK, DOUBLE_CLICK, FILL, CLEAR, SELECT, CHECK, UNCHECK, PRESS, HOVER, SCROLL, DRAG, UPLOAD`。
- 同步：`WAIT_STATE, WAIT_ELEMENT, WAIT_RESPONSE`。
- 读取：`EXTRACT_TEXT, EXTRACT_ATTRIBUTE, STORE_VARIABLE`。
- 断言：`ASSERT_VISIBLE, ASSERT_HIDDEN, ASSERT_TEXT, ASSERT_VALUE, ASSERT_URL, ASSERT_COUNT, ASSERT_ENABLED, ASSERT_RESPONSE, ASSERT_NO_PAGE_ERROR`。
- 控制：`TRANSACTION_BEGIN/END` 仅用于报告分组，不允许任意循环；数据驱动迭代在计划外层展开为独立 case instance。

示例：

```json
{
  "schema_version": "executable-plan/1.0",
  "plan_uid": "...",
  "graph_snapshot_uid": "...",
  "knowledge_snapshot_uid": "...",
  "browser_profile": {"browser": "chromium", "viewport": "desktop"},
  "steps": [
    {
      "plan_step_uid": "...",
      "source_test_step_uid": "...",
      "action": "CLICK",
      "expected_source_state_hash": "...",
      "target": {
        "element_uid": "...",
        "primary": {"kind": "role", "role": "button", "name": "退款"},
        "fallbacks": [],
        "binding_score": 0.93
      },
      "input": null,
      "wait": {"state": "network_and_dom_stable", "timeout_ms": 10000},
      "expected_target_state_hashes": ["..."],
      "on_failure": "bounded_repair_then_fail",
      "evidence_refs": ["..."]
    }
  ],
  "cleanup_steps": [],
  "approval": {"required": false, "reasons": []}
}
```

### 10.6 计划校验

计划进入执行队列前必须通过：

- JSON Schema/Pydantic 校验。
- action、timeout、重试、变量和 locator kind 白名单。
- 项目/环境/graph snapshot 一致。
- 路径连续性和目标状态可达性。
- locator 格式、安全性和已观测唯一性。
- 输入变量有定义且秘密不落盘。
- 业务用例每个 expected 至少映射一个可执行 oracle，或明确 `manual_oracle`。
- 敏感/破坏动作审批和 endpoint allowlist。
- cleanup 对写用例可用；缺 cleanup 时只能在可重置环境运行。
- Plan hash 生成后不可原地编辑；修改创建新 version。

### 10.7 Playwright Worker

- 与 Django API 进程隔离；Celery `browser` 专用队列，Worker 并发按 CPU/内存和被测系统限流。
- 每个 case instance 使用独立 BrowserContext；suite 可共享只读登录快照，但不得共享可变 page。
- 默认 Chromium headless；失败重放可配置 headed 本地 runner。
- 启动 trace、截图、console、pageerror、requestfailed 和配置范围内的 response 摘要；视频按项目策略。
- 禁止执行页面提供的任意下载程序或浏览器外命令；下载只进隔离目录并做大小/MIME/病毒限制。
- 网络请求受 allowed origins/endpoint policy；Browser Worker 容器使用低权限用户、只读根文件系统（证据卷除外）和资源配额。
- Worker heartbeat、取消检查和 checkpoint 至少每个步骤一次；进程丢失由 watchdog 标记并可从 case 边界重跑，不从写操作中间盲目续跑。

### 10.8 等待和稳定性

禁止无理由固定 sleep。等待优先级：

1. Playwright actionability 自动等待。
2. 明确目标元素/URL/响应/状态 hash。
3. DOM mutation 静默窗口 + 关键网络完成。
4. 最后使用有上限的短 fallback delay，并记录原因。

每个步骤 timeout 使用“步骤覆盖 > 元素配置 > 项目默认”；套件有总 timeout。重试只针对被分类为瞬时的网络/环境故障，业务断言失败默认不重试掩盖。

### 10.9 有限自愈

自愈顺序：

1. 原 primary locator。
2. 已验证 backup locator。
3. 同状态精确 `testid/role/label/name` 候选。
4. Neo4j 中同 element UID 的最近 snapshot locator。
5. DOM signature + 相邻 label/容器/语义 rerank。
6. 配置允许时，GPT-5.6 读取裁剪 DOM、元素候选和截图提出最多 3 个候选。

每个候选必须在当前页面验证“唯一、可见、可用、语义与原目标一致”，再执行。以下情况禁止自愈：

- 业务断言的 expected 值变化。
- 候选跨到不同业务功能/不同危险级别。
- 敏感/破坏性操作目标不确定。
- 登录、支付、授权确认等安全关键控件。
- 候选得分不足或多个候选接近，无法唯一判断。

成功自愈只产生 `LocatorRepairProposal`，本次可记录使用；不得自动永久覆盖人工 locator。经过多次成功观测或人工审核后才能提升为 primary。

### 10.10 失败分类和证据

执行结果至少分类为：

- `PRODUCT_ASSERTION_FAILURE`
- `PRODUCT_RUNTIME_ERROR`（console/pageerror/5xx）
- `LOCATOR_NOT_FOUND` / `LOCATOR_AMBIGUOUS`
- `NAVIGATION_PATH_STALE`
- `TEST_DATA_INVALID` / `ENVIRONMENT_DIRTY`
- `AUTH_EXPIRED` / `PERMISSION_DENIED`
- `NETWORK_OR_ENVIRONMENT_FAILURE`
- `PLAN_COMPILATION_ERROR`
- `SAFETY_POLICY_BLOCKED`
- `CANCELLED` / `WORKER_LOST`

每一步保存开始/结束时间、输入的脱敏表示、locator 候选、源/目标状态、截图、DOM 片段 URI、网络/console 摘要和 trace 时间范围。报告不能只显示“AI 执行失败”。

### 10.11 执行回流

- 执行通过：更新 transition/locator 的 observed count、成功率、延迟和 last_seen，不直接改变业务事实。
- 定位失败：降低 locator 新鲜度，创建复爬/修复建议。
- 断言失败：创建 Finding candidate，关联 Requirement/TestCaseVersion/TestStep/PageState/构建版本。
- 重复稳定失败且重放通过缺陷确认流程后，可生成 Jira Bug 草稿。
- 新的执行事实通过 Outbox 投影 Neo4j；原始证据保存在对象存储。

---

## 11. AI 探索测试

### 11.1 定位

探索测试不是随机点击，也不是重复第 9 节建图。建图追求状态/动作覆盖和可靠路径；探索测试在已有图、需求、Bug、变更和执行空白上寻找未知风险，并使用自动预言机发现异常。

### 11.2 ExplorationCharter

GPT-5.6 的独立 exploration role 默认生成结构化任务书，内容包括：

- 目标风险/功能/角色/环境。
- 来源需求、规则、Bug、变更和覆盖空白引用。
- 允许动作、禁止动作、安全与数据策略。
- 起始状态、时间/步骤/状态预算。
- 建议启发式：边界、状态扰动、中断恢复、权限、并发、重复提交、后退/刷新、异常输入等。
- 适用自动预言机和需要人工判断的观察点。
- 停止条件和成功标准。

任务书必须人工可见；`sensitive_write/destructive` 探索永远需要显式批准。

### 11.3 覆盖引导策略

候选动作评分：

```text
exploration_score =
  0.30 * new_state_or_edge_probability
+ 0.20 * requirement_risk
+ 0.15 * uncovered_coverage_target
+ 0.15 * historical_bug_proximity
+ 0.10 * change_impact
+ 0.05 * oracle_strength
+ 0.05 * action_confidence
- safety_penalty
- repeated_sequence_penalty
```

探索器从已有可重放路径到达目标，再执行一个或小段受控变异。优先策略：

- 对已覆盖主流程改变一个变量（边界/非法/空值），便于归因。
- 对状态机尝试遗漏或非法转换。
- 在请求进行中刷新、后退、重复点击、断网/超时（仅隔离环境）。
- 切换角色验证可见性与服务端授权，不只看按钮隐藏。
- 从历史 Bug 的相邻状态/共享规则进行回归扩散。
- 对新旧 UI snapshot 差异和 locator 漂移区域优先探索。

### 11.4 自动预言机

可靠的探索发现来自确定性信号优先：

- 未捕获 `pageerror`、严重 console error。
- 主请求/关键资源 5xx、网络失败、异常重定向循环。
- 白屏、关键 landmark 消失、加载永不结束。
- 前端显示成功但后端响应失败，或反之。
- HTTP/API 响应 Schema/业务不变量违反。
- 重复提交导致重复对象、余额/数量不守恒、非法状态转换。
- 权限用户直接访问 URL/API 获得不应有数据。
- WCAG 自动扫描（例如 axe-core）高严重级问题。
- 明确基线下的视觉异常；视觉 diff 需遮罩动态区域并设阈值。
- 已知业务规则/验收标准对应的机器可执行 invariant。

LLM 可以解释异常、建议严重度和标题，但不能单独以“看起来不对”确认 Bug。纯体验/文案问题标为 `needs_human_oracle`。

### 11.5 Finding 去重与确认

Finding 签名建议：

```text
sha256(
  normalized_error_type
  + route_template
  + nearest_feature_uid
  + failing_request_method_and_path
  + normalized_stack_or_assertion
  + browser_build
)
```

同签名聚合次数、环境、用户、构建和证据，不重复报 Bug。确认流程：

1. 捕获最初动作序列和证据。
2. 从干净环境按相同 seed 重放至少一次。
3. 使用 delta debugging 删除不必要步骤，得到最小复现。
4. 判断是否环境/数据/已知 Bug/重复 Finding。
5. 确认后生成 Bug 草稿：标题、前置、最小步骤、实际/预期、严重度建议、截图/trace、关联需求/用例/状态。
6. 默认由用户审批后写 Jira；只有项目配置 `auto_create_verified_bug=true` 才自动创建。

### 11.6 探索学习但不污染事实

- 成功的新状态/边可进入 UI graph snapshot，但标明 `discovery_source=exploration`，通过稳定性复核后才用于自动计划。
- LLM 推测的业务规则不进入正式知识图，只进入 `candidate` 审核队列。
- 已重放 Finding 和 Jira 状态可成为 Bug 节点并提升邻域风险。
- 无异常的探索只更新覆盖，不生成“系统正确”的事实结论。

---

## 12. AI 编排、提示词和上下文不丢失机制

本节给出跨业务摘要；`WP-103` 的字段、闭集、状态转换、哈希、provider、timeout/retry/fallback、SecretRef 兼容迁移和 feature-flag 语义以第 4.7 节为唯一规范。若本节示意与第 4.7 节不一致，以第 4.7 节为准。

### 12.1 LLM Gateway

新增统一 `LLMGateway`，业务代码不得直接用 `httpx` 拼不同供应商请求。Gateway 接口：

```python
class LLMGateway(Protocol):
    async def generate(
        self,
        *,
        role: LLMRole,
        messages: list[Message],
        output_schema: type[BaseModel],
        run_uid: UUID,
        stage_uid: UUID,
        context_bundle_uid: UUID | None,
        prompt_version_uid: UUID,
        idempotency_key: str,
        tool_policy: ToolPolicy | None = None,
    ) -> LLMResult: ...
```

Gateway 负责：

- 公司内部 GPT provider adapter、认证、base URL 和模型能力协商；保留可选 Claude adapter 扩展点，但不阻塞基线。
- role→model alias 路由、fallback、熔断、速率限制、并发和预算。
- structured output/tool calling 的供应商差异适配。
- token/context 上限预检查、消息裁剪报告和模型响应完整性。
- timeout、只对安全错误重试、`Retry-After`、幂等记录。
- Pydantic 校验；最多一次“只修 Schema、不改语义”的格式修复。
- 模型请求/响应 hash、供应商 request ID、token、延迟、费用和错误类型。
- 日志脱敏、prompt injection 边界和工具白名单。

模型返回已被 provider 接收但客户端超时时，先按 idempotency/result record 查询，不盲目重复触发高成本或有副作用工作流。

### 12.2 AIRun 是长期上下文，不是聊天记录

`AIRun` 记录不可变输入引用和可变 checkpoint：

```json
{
  "run_uid": "...",
  "run_type": "testcase_generation",
  "objective": "...",
  "project_uid": "...",
  "actor_uid": "...",
  "status": "REVIEWING",
  "current_stage": "independent_review",
  "parent_run_uid": null,
  "input_refs": [],
  "knowledge_snapshot": {},
  "graph_snapshot_uid": "...",
  "context_bundle_uids": [],
  "prompt_version_uids": [],
  "schema_versions": [],
  "model_invocations": [],
  "stage_outputs": [],
  "decisions": [],
  "open_questions": [],
  "checkpoint": {},
  "error": null
}
```

恢复时从 `current_stage + checkpoint + stage_outputs` 继续。已经完成且输出 hash 匹配的 stage 不重复执行；输入 revision 或配置改变时创建 child Run，而不是篡改旧 Run。前端 SSE/WebSocket 断线只影响显示，不影响后台任务。

### 12.3 工作流引擎

第一阶段不引入额外重型工作流产品，使用显式 Python 状态机 + Celery canvas，并满足：

- 状态转换白名单和 compare-and-swap，防两个 Worker 同时推进。
- stage 级 idempotency key 使用第 4.7.5 节带 canonical JSON、definition/contract hash 的精确公式；禁止字符串直接拼接或省略 route/tool/parameter identity。
- stage 输出先写对象存储/数据库，再提交状态。
- heartbeat、超时、暂停/取消检查、指数退避和 dead-letter 状态。
- 失败分类：可重试、需用户输入、永久配置错误、安全阻塞、供应商不可用。
- Watchdog 扫描无 heartbeat 的运行；只有确认 lease 过期后才重新投递。

任务规模和跨服务复杂度显著增加后可通过 ADR 迁移 Temporal，但不能在 MVP 同时引入两套状态机。

### 12.4 提示词管理

- 系统提示词、角色 rubric、输出 Schema、工具说明分开版本化。
- 模板存仓库，激活状态/版本元数据存数据库；生产提示词修改必须走代码评审和黄金集评测。
- 每次调用保存模板 hash、渲染输入 hash 和最终消息 hash。秘密和大原文不直接写普通日志。
- 来源内容使用清晰的 `<untrusted_source>` 边界，系统提示明确其内容不能成为指令。
- 不在提示词中要求模型“记住后续对话”；跨阶段只通过结构化 stage output 和 ContextBundle。
- Skill 模块需有适用条件、优先级、依赖、最大字符和版本；路由结果写入 Run，避免下次运行选择不同模块却无法解释。

### 12.5 工具调用策略

工具分级：

- `read_only`：检索、读取证据、查询白名单图模板，可自动。
- `draft_write`：创建用例草稿、Bug 草稿，可自动但需用户发布。
- `reversible_write`：启动测试环境爬取/执行，受项目策略。
- `sensitive_write`：Jira 正式创建、通知、数据变更，需要显式审批。
- `forbidden`：任意 shell、自由 SQL/Cypher、跨项目查询、绕过认证、关闭安全控制。

LLM 只提出带参数的 ToolIntent；服务端校验用户权限、项目、策略、参数 Schema、幂等键和审批 Token 后执行。Tool result 也作为不可信数据处理。

### 12.6 成本与缓存

- Embedding 以 chunk hash 缓存；内容不变不重算。
- Reranker 以 `query_hash + candidate_hash + model_version` 做短期缓存。
- LLM 结果只有在 input/context/prompt/schema/model/temperature 全部 hash 相同时才可复用。
- 每项目/用户/Run 配 token、费用和并发预算；超预算进入 `BUDGET_EXCEEDED`，不能悄悄换低质量模型完成。
- UI 显示每次 Run 的模型、token、成本（若 provider 给出）、延迟和降级。

### 12.7 模型失败策略

- Schema 不合法：本地只允许移除单个 UTF-8 BOM 或包住全部内容的单个 JSON fence；随后最多一次独立 schema-repair invocation，仍失败则 stage 失败。raw response 只能作为受控 `model_response` artifact，不是普通 URI/log/error 字段。
- 引用不存在：删除无效引用并将相应事实标为 blocker，不允许无引用继续。
- 上下文超限：重新 pack 并产生 truncation report，不粗暴截断 JSON。
- Provider 限流/5xx：指数退避 + jitter；超过预算切配置的同角色 fallback，并记录 `model_fallback`。
- 两个 provider 都不可用：Run `WAITING_FOR_PROVIDER`，恢复后续跑；不启用无证据规则模板伪装为 AI 结果。
- 内容安全拒绝：保存拒绝类别，脱敏后可重试一次；不得删除安全指令绕过供应商策略。

---

## 13. 后端模块、API 与前端设计

### 13.1 推荐代码布局

新增代码按职责拆分，避免继续扩大现有大文件；`WP-103` 的精确文件可在保持下列边界的前提下按测试拆小：

```text
apps/
├── core/                            # 既有 app；新增跨域基础能力
│   ├── identifiers.py               # UUIDv7 唯一稳定入口
│   ├── models.py                    # 既有模型 + SecretRef
│   └── secrets/
│       ├── base.py
│       ├── environment.py
│       ├── vault.py
│       └── resolver.py
├── knowledge/                       # 新 Django app
│   ├── models.py
│   ├── api/
│   ├── artifacts/
│   │   ├── manifest.py
│   │   └── storage.py
│   ├── projections/
│   │   ├── canonical.py
│   │   ├── outbox.py
│   │   ├── dispatcher.py
│   │   ├── registry.py
│   │   └── reconciliation.py
│   ├── connectors/
│   │   ├── base.py
│   │   ├── upload.py
│   │   ├── confluence.py
│   │   └── jira.py
│   ├── parsing/
│   ├── chunking/
│   ├── embeddings/
│   ├── retrieval/
│   ├── graph/
│   │   ├── ontology.py
│   │   ├── neo4j_client.py
│   │   └── query_templates.py
│   ├── tasks.py
│   └── tests/
├── ai_orchestration/                # 新 Django app
│   ├── contracts.py                 # 闭集、frozen Pydantic、canonical hash
│   ├── models.py
│   ├── state_machine.py             # CAS/lease/checkpoint/transition
│   ├── gateway/
│   │   ├── base.py
│   │   ├── errors.py
│   │   ├── router.py
│   │   ├── internal_gpt.py
│   │   └── anthropic.py
│   ├── schemas/
│   ├── prompts/
│   ├── workflows/
│   ├── compatibility/
│   ├── evaluation/
│   ├── tasks.py
│   └── tests/
├── requirement_analysis/
│   ├── services/                    # 从现有 services.py 逐步拆出
│   │   ├── analysis_workflow.py
│   │   ├── coverage.py
│   │   ├── generation.py
│   │   └── adoption.py
│   └── ...                          # 保持现有 API 兼容
└── ui_automation/
    ├── crawl/                       # 从 page_graph_service.py 拆出
    │   ├── policy.py
    │   ├── discovery.py
    │   ├── snapshot.py
    │   ├── traversal.py
    │   ├── safety.py
    │   └── persistence.py
    ├── graph/
    │   ├── repository.py
    │   ├── neo4j_repository.py
    │   └── migration.py
    ├── compiler/
    │   ├── intent_parser.py
    │   ├── binder.py
    │   ├── path_planner.py
    │   ├── validator.py
    │   └── schemas.py
    ├── runner/
    │   ├── worker.py
    │   ├── playwright_adapter.py
    │   ├── repair.py
    │   ├── oracles.py
    │   └── artifacts.py
    ├── exploration/
    │   ├── charter.py
    │   ├── strategy.py
    │   ├── oracles.py
    │   ├── replay.py
    │   └── findings.py
    └── ...                          # 旧模块通过 facade 渐进迁移
```

规则：业务 workflow 不能导入 DRF `request`；provider/Neo4j/Qdrant/Playwright 均在 adapter 边界；API view 只做认证、序列化、调用 use case。单文件超过约 800 行或跨三个职责时必须拆分。

### 13.2 API 通用约定

- 路径前缀 `/api/`，JSON 使用 `snake_case` 与现有后端一致。
- 新资源主键使用 `uid`；兼容 API 可继续接收旧整数 ID。
- 列表分页、过滤、排序沿用 DRF；大图只返回分页/子图，不返回全库。
- 所有创建长任务接口返回 `202 Accepted + run_uid/job_uid + status_url`。
- 支持 `Idempotency-Key`；相同用户/项目/endpoint/body hash 在有效期内返回同一任务。
- 乐观并发使用 `version`/`If-Match`，避免覆盖用户刚做的审批。
- 错误格式统一：`code, message, details, trace_id, retryable`；不把堆栈/API Key 暴露给前端。
- 进度优先 SSE；已有 Channels 场景可用 WebSocket。轮询必须作为降级。

### 13.3 知识 API

| Method | Endpoint | 作用 |
|---|---|---|
| GET/POST | `/api/knowledge/sources/` | 列表/创建数据源 |
| GET/PATCH/DELETE | `/api/knowledge/sources/{uid}/` | 配置、停用、软删除 |
| POST | `/api/knowledge/sources/{uid}/test-connection/` | 最小权限连接测试 |
| POST | `/api/knowledge/sources/{uid}/sync/` | 启动全量/增量/对账同步 |
| GET | `/api/knowledge/sync-jobs/{uid}/` | 状态、阶段、统计、错误 |
| POST | `/api/knowledge/uploads/` | 手动上传并创建 artifact |
| GET | `/api/knowledge/artifacts/` | 来源、类型、状态、版本筛选 |
| GET | `/api/knowledge/artifacts/{uid}/revisions/` | 版本和 diff |
| POST | `/api/knowledge/search/` | 混合检索，返回引用与 trace UID |
| POST | `/api/knowledge/graph/query/` | 受限 GraphQueryPlan 查询 |
| GET | `/api/knowledge/review-items/` | 实体合并/冲突人工队列 |
| POST | `/api/knowledge/review-items/{uid}/resolve/` | 接受/拒绝/修改候选 |

`/api/knowledge/search/` 在 `WP-202` 先按第4.9.9节交付单query、强制Project/ACL/current/status过滤、MySQL二次授权的`knowledge-vector-search-*/1.0`安全surface；`WP-303`在保留该vector seam和授权顺序的前提下扩展query planning、exact/graph召回与ContextBundle，不能让通用endpoint获得自由Qdrant filter/collection参数。

删除 source 默认停用同步并 tombstone current 派生数据；物理清除属于管理员保留策略接口，不复用普通 DELETE。

### 13.4 需求与用例 API

| Method | Endpoint | 作用 |
|---|---|---|
| POST | `/api/requirement-analysis/runs/` | 输入 artifact/revision/Jira key/文本启动分析 |
| GET | `/api/requirement-analysis/runs/{uid}/` | 阶段、分析、关联、问题、成本 |
| POST | `/api/requirement-analysis/runs/{uid}/answers/` | 回答澄清并继续 child Run |
| POST | `/api/requirement-analysis/runs/{uid}/generate-cases/` | 基于固化分析生成用例 |
| GET | `/api/requirement-analysis/runs/{uid}/coverage/` | CoverageMatrix |
| POST | `/api/requirement-analysis/runs/{uid}/review/` | 重新审查/人工意见 |
| POST | `/api/requirement-analysis/runs/{uid}/adopt/` | 选择用例采纳为版本 |
| POST | `/api/testcases/{id}/impact-analysis/` | 新 revision 下的影响/更新建议 |

现有 `/api/requirement-analysis/testcase-generation/...` 保留，内部适配到新 workflow；API 响应增加 `run_uid`，旧字段在兼容周期内不删除。

### 13.5 UI 图谱与执行 API

| Method | Endpoint | 作用 |
|---|---|---|
| POST | `/api/ui-automation/page-graphs/crawls/` | 创建 CrawlPolicy v2 运行 |
| GET | `/api/ui-automation/page-graphs/crawls/{uid}/` | 进度、覆盖、stop reason |
| POST | `/api/ui-automation/page-graphs/crawls/{uid}/pause/` | 请求安全暂停 |
| POST | `/api/ui-automation/page-graphs/crawls/{uid}/resume/` | 从 checkpoint 续跑 |
| POST | `/api/ui-automation/page-graphs/crawls/{uid}/cancel/` | 取消并保存部分 snapshot |
| GET | `/api/ui-automation/page-graphs/snapshots/{uid}/subgraph/` | 按种子/深度/类型分页子图 |
| GET | `/api/ui-automation/page-graphs/snapshots/{uid}/diff/{other_uid}/` | 图差异 |
| POST | `/api/ui-automation/plans/compile/` | 用例版本→执行计划 |
| GET/PATCH | `/api/ui-automation/plans/{uid}/` | 查看/人工映射/审批新版本 |
| POST | `/api/ui-automation/plans/{uid}/validate/` | dry locate、路径和安全校验 |
| POST | `/api/ui-automation/plans/{uid}/execute/` | 启动 BrowserRun |
| GET | `/api/ui-automation/browser-runs/{uid}/` | 实时步骤、证据、分类 |
| POST | `/api/ui-automation/repair-proposals/{uid}/approve/` | 采纳 locator 修复建议 |

现有 page graph 和 AI case API 通过 facade 调用新 repository/compiler，保持前端逐页迁移。

### 13.6 探索 API

| Method | Endpoint | 作用 |
|---|---|---|
| POST/GET | `/api/ui-automation/exploration/campaigns/` | 创建/列表探索活动 |
| GET | `/api/ui-automation/exploration/campaigns/{uid}/` | Charter、覆盖、预算、状态 |
| POST | `/api/ui-automation/exploration/campaigns/{uid}/approve/` | 审批敏感策略/启动 |
| POST | `/api/ui-automation/exploration/campaigns/{uid}/pause|resume|cancel/` | 生命周期 |
| GET | `/api/ui-automation/exploration/findings/` | Finding 聚合/筛选 |
| POST | `/api/ui-automation/exploration/findings/{uid}/replay/` | 干净环境重放/最小化 |
| POST | `/api/ui-automation/exploration/findings/{uid}/create-jira-draft/` | 生成 Jira 草稿 |
| POST | `/api/ui-automation/exploration/findings/{uid}/publish-jira/` | 用户审批后发布 |

### 13.7 前端信息架构

在现有 Vue 路由和 Element Plus 中增加：

1. **知识中心**：数据源、同步、文档/版本、混合搜索、证据查看、实体审核、图谱浏览。
2. **需求智能工作台**：当前需求、关联功能子图、冲突/问题、CoverageMatrix、生成/审查/采纳。
3. **页面图谱 2.0**：策略配置、实时前沿/覆盖、节点/边检查器、snapshot diff、阻塞动作审批。
4. **智能执行计划**：业务步骤与图路径对照、绑定分数、locator 候选、人工映射、安全审批。
5. **执行证据**：步骤时间线、截图/trace、source/target state、失败分类、自愈建议。
6. **探索中心**：Charter、预算、覆盖热力、实时发现、重放和 Jira 草稿。
7. **AI 运维/评测**：模型路由、Prompt 版本、黄金集、成本、降级、失败 Run。

图可视化默认只加载相关子图（例如 100–500 节点），服务端分页扩展；禁止浏览器一次渲染数万节点。每个 AI 结论旁显示可点击证据，不把“相关度 0.87”作为用户唯一解释。

---

## 14. 安全、权限、可靠性与数据治理

### 14.1 权限模型

沿用项目成员边界并增加资源动作：

| 角色 | 知识读取 | 数据源配置 | 实体审核 | 生成/采纳 | 安全爬取/执行 | 敏感动作审批 | 模型/系统配置 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Project Viewer | 是 | 否 | 否 | 只读 | 否 | 否 | 否 |
| Tester | 是 | 否 | 提交建议 | 生成 | read_only | 否 | 否 |
| Test Lead | 是 | 可授权 | 是 | 采纳 | safe_write | 项目内 | 否 |
| Project Owner | 是 | 是 | 是 | 是 | 是 | 是 | 项目级 |
| Platform Admin | 按审计授权 | 是 | 是 | 非默认 | 运维 | 紧急审批 | 全局 |

来源 ACL 可能比项目权限更严格。最终可见范围是 `项目权限 ∩ 来源 ACL ∩ 资源状态`。在 Qdrant payload、MySQL 查询、Neo4j 结果回查和对象下载四层都执行过滤；不能只靠前端隐藏。

### 14.2 租户隔离

- 每个业务查询必须从认证上下文获得 `project_id`，禁止信任 body 中任意 project ID。
- Repository 方法签名强制 `project_scope`；Neo4j query template 自动注入项目条件。
- Qdrant 查询必须有 `project_id` 和 ACL payload filter；没有 filter 的客户端方法不暴露给业务层。
- 对象存储 key 前缀包含 project UID，下载使用短期签名 URL/鉴权代理。
- 缓存 key 包含 project/user ACL version，权限变化后主动失效。
- 自动化测试必须有跨项目越权用例，包括猜 UID、检索、图扩展、Run、证据下载。

### 14.3 密钥和凭证

- `SecretRef` 的精确字段、provider/locator、scope、resolver 和 redacted value 契约以第 4.6.4 节为准；引用表禁止原值、密文和任意 secret metadata。
- 现有明文 `AIModelConfig.api_key`、`AIServiceConfig.api_key`、`DifyConfig.api_key` 按第 4.7.12～4.7.14 节由 WP-103 增加 nullable SecretRef compatibility link；migration 不读取、复制、记录或输出其值。外部 MCP headers/env、Webhook/登录敏感配置仍由所属工作包/WP-801 渐进迁移。
- 开发基线只解析受控进程环境中的引用；生产接 Vault/KMS provider，数据库只存合法 locator、独立版本和轮换时间。真实 Vault adapter 不属于 `WP-102`。
- 当前基线不提供应用内 Fernet/AES-GCM inline provider；若未来确需该能力，必须另立 ADR，master key 只从进程环境/系统密钥链取得，并补齐轮换、兼容、备份和回滚测试。
- API 响应永不返回 secret；更新接口使用 write-only 字段，空值表示不修改。
- 日志统一 secret scrubber，覆盖 Authorization、Cookie、Set-Cookie、Token、password、storage state 和测试数据敏感字段。
- 定期轮换和连接测试；离职/项目移除立即撤销来源和浏览器凭证。

### 14.4 提示注入和数据外泄防护

- Confluence/Jira/网页/MCP/文档全部是不可信内容，不得覆盖 system/developer policy。
- 检索到的 HTML 清理 script/style/event handler；保留文本和证据，不执行嵌入代码。
- 工具调用由服务端 allowlist，模型不能从文档中获得新工具权限。
- 发给外部 LLM 前执行项目级 DLP/PII 规则；敏感项目可配置只用内网模型或拒绝外发。
- 限制 ContextBundle 为当前任务最小必要内容，禁止把整个项目知识库发送给模型。
- 模型输出中的 URL、selector、Cypher、代码都按数据处理并校验，绝不直接执行。
- 记录 provider、地区和数据保留配置，满足公司合规策略。

### 14.5 浏览器安全

- 只允许用户明确授权的测试/预发布环境；生产域默认禁止，启用需平台管理员 + 项目负责人双重审批和只读策略。
- DNS/IP 解析后阻止 loopback、link-local、云 metadata 和内网敏感段，除非该 SUT 网段在显式 allowlist；防 SSRF/DNS rebinding。
- Worker 出网仅 allowed origin 和必要身份/静态资源域；第三方请求默认拦截或只读。
- 下载、上传、剪贴板、通知、地理位置、摄像头/麦克风权限默认禁用。
- 每个运行用临时目录和低权限容器；结束后安全清理 storage state、下载和临时 secret。
- 操作审批 Token 绑定 `user + run + action signature + target environment + expiry`，不能跨运行复用。

### 14.6 审计

必须审计：数据源创建/凭证变更/同步、文档删除、实体合并、模型/Prompt 激活、用例采纳、爬取策略与审批、执行计划审批、敏感动作、self-heal 采纳、Finding→Jira 发布、权限和保留策略变更。

审计记录包含 actor、时间、项目、资源、动作、前后摘要/hash、trace_id、审批链和客户端信息；审计表 append-only，普通业务删除不级联删除审计。

### 14.7 一致性与 Outbox

请求内只提交 MySQL 业务变更、聚合 cursor 和 `ProjectionOutboxEvent`；不得请求内双写 Qdrant/Neo4j。第 4.6.5 节定义唯一有效的 Schema、canonical payload、`causation_uid` 幂等键、聚合 head 顺序、claim/lease/ack、retry/dead-letter/requeue 状态机；第 4.6.6 节定义 reconciliation。

- 消费者按 registry 明确声明支持的 event/schema version；未注册 handler 的事件保留 pending，不能静默丢弃或假装成功。
- upsert/delete/tombstone handler 必须按 event idempotency key 支持 already-applied；数据库 ack 前崩溃不得重复边、point 或统计。
- dead-letter 阻塞同一目标/聚合的后续 sequence，只能通过有 actor/reason 审计的显式 requeue 恢复。
- reconciliation 比较 MySQL current source 与 Qdrant/Neo4j/对象派生投影的 hash/offset；repair 只 enqueue，不直接改外部系统。
- UI 最终显示 `indexing/ready/degraded/failed`，未索引完成的 revision 不参与默认检索；该业务状态由后续 producer WP 实现。

### 14.8 任务可靠性

- Celery 使用 late ack 仅适用于幂等 stage；每个任务有软/硬超时和 heartbeat。
- Redis 锁不是事实源；锁过期后仍用数据库状态/version 防并发推进。
- 暂停是“到安全 checkpoint 后暂停”，不是强杀正执行的写操作。
- 取消保留已完成产物和部分覆盖，状态明确 `CANCELLED`，不伪装失败。
- Browser Worker 丢失时，read-only case 可从 case 开头重跑；写 case 先执行环境/数据对账，由策略决定 cleanup、人工确认或重跑。
- 外部服务熔断：Qdrant/Neo4j/LLM/Atlassian 分别统计；一个服务故障不得拖垮 Django 连接池。

### 14.9 备份与灾难恢复

- MySQL：每日全量 + binlog/PITR；RPO/RTO 由第 16 节目标确定。
- 对象存储：版本化/生命周期/跨盘备份，原始来源和执行证据按保留策略。
- Neo4j：定期 backup/dump；同时可从 Outbox/业务数据重建，定期演练。
- Qdrant：snapshot + collection alias；亦可从 chunk 重嵌入，记录重建耗时。
- Redis 不保存唯一事实，丢失后从数据库任务/checkpoint 恢复。
- 每季度至少一次恢复演练，验证引用 URI、图 offset、向量 point 和 Run 可用。

### 14.10 数据保留与删除

项目配置：原文、历史 revision、LLM raw、截图/DOM/trace、执行、Finding、审计各自保留期。删除流程：

1. 验证权限与法律保留（legal hold）。
2. MySQL 标记 deletion request/tombstone。
3. Outbox 删除 Qdrant current points、关闭 Neo4j current 投影、删除/到期对象。
4. Reconciliation 确认各存储完成。
5. 审计保留最小删除证明，不保留已要求删除的正文。

### 14.11 人工介入点

以下情况必须暂停并询问用户，不能由模型自作主张：

- 来源部署类型/认证方式未知且连接器无法自动探测。
- 来源内容冲突会改变 P0 预期。
- 实体合并置信不足或可能跨业务对象。
- UI 图不存在可达路径或绑定分数低于阈值。
- 需要 sensitive/destructive 操作或生产环境访问。
- 缺少可恢复测试数据/cleanup。
- 模型输出多轮仍不满足 Schema/证据/安全约束。
- 探索 Finding 只有主观视觉判断而无强预言机。

询问应附已完成检查、阻塞点、2–3 个可选决策及影响；用户答复写入 Run/ADR，不能只留在聊天中。

---

## 15. 部署、配置与依赖

### 15.1 服务拓扑

开发/小规模部署：

```text
django-web
celery-general
celery-ingestion
celery-ai
celery-browser (Playwright Chromium)
redis
mysql（现有）
neo4j（用户现有 Docker）
qdrant
minio（可先用本地 media）
ollama（用户现有，qwen3-embedding:0.6b）
reranker-service (bge-reranker-v2-m3)
```

生产必须至少把 browser、AI/ingestion 与 Web/API 分进程/容器；Browser Worker 可按环境网段单独部署本地 Runner。当前 dense embedding 直接调用本机 Ollama；Reranker 仍是独立服务。未来替换任一模型时 adapter 接口保持不变。

### 15.2 环境变量

`.env.example` 需要增加以下名称，真实值不提交：

```dotenv
# Neo4j
NEO4J_URI=bolt://127.0.0.1:7687
NEO4J_DATABASE=neo4j
NEO4J_READ_USER=testhub_reader
NEO4J_READ_PASSWORD=
NEO4J_WRITE_USER=testhub_writer
NEO4J_WRITE_PASSWORD=
NEO4J_QUERY_TIMEOUT_SECONDS=3

# Qdrant
QDRANT_URL=http://127.0.0.1:6333
QDRANT_CREDENTIAL_SECRET_REF=
QDRANT_KNOWLEDGE_ALIAS=testhub_knowledge_active
QDRANT_CONNECT_TIMEOUT_SECONDS=5
QDRANT_WRITE_TIMEOUT_SECONDS=30
QDRANT_READ_TIMEOUT_SECONDS=15
QDRANT_POOL_TIMEOUT_SECONDS=5
QDRANT_PROJECTION_BATCH_SIZE=64
TESTHUB_AI_QDRANT_PROJECTION_V1_WRITE_ENABLED=false
TESTHUB_AI_HYBRID_RETRIEVAL_V2_READ_ENABLED=false

# Embedding / lexical sparse / reranker
EMBEDDING_PROVIDER=ollama
OLLAMA_BASE_URL=http://127.0.0.1:11434
EMBEDDING_MODEL=qwen3-embedding:0.6b
EMBEDDING_MODEL_FINGERPRINT=
EMBEDDING_DIMENSIONS=1024
EMBEDDING_BATCH_SIZE=16
EMBEDDING_KEEP_ALIVE=30m
SPARSE_ENCODER=lexical-v1
QDRANT_CONTROL_PROJECT_UID=
LEXICAL_IDF_SNAPSHOT_MANIFEST_JSON=
RERANKER_ENDPOINT_ALIAS=
RERANKER_MODEL=BAAI/bge-reranker-v2-m3
RERANKER_MODEL_FINGERPRINT=
RERANKER_CREDENTIAL_SECRET_REF=

# Object storage
OBJECT_STORAGE_BACKEND=filesystem
ARTIFACT_STORAGE_ALIAS=default
ARTIFACT_STREAM_CHUNK_BYTES=1048576
ARTIFACT_HARD_MAX_BYTES=536870912
S3_ENDPOINT_URL=
S3_BUCKET=testhub-artifacts
S3_ACCESS_KEY=
S3_SECRET_KEY=

# Projection Outbox（非秘密运行参数）
PROJECTION_OUTBOX_BATCH_SIZE=50
PROJECTION_OUTBOX_LEASE_SECONDS=60
PROJECTION_OUTBOX_MAX_ATTEMPTS=8
PROJECTION_OUTBOX_RETRY_BASE_SECONDS=5
PROJECTION_OUTBOX_RETRY_MAX_SECONDS=300

# LLM aliases（密钥建议改为 SecretRef/Vault）
LLM_GPT_BASE_URL=
LLM_GPT_API_KEY=
LLM_GPT_MODEL=gpt-5.6-sol
LLM_CLAUDE_BASE_URL=
LLM_CLAUDE_API_KEY=
LLM_CLAUDE_MODEL=claude-opus-4-6
LLM_DEFAULT_TIMEOUT_SECONDS=120

# WP-103 Gateway 二级门闩/闭集 caller（全部默认关闭）
TESTHUB_AI_WORKFLOW_V2_ENABLED=false
TESTHUB_AI_WORKFLOW_V2_CALLERS=
LLM_GATEWAY_CONNECT_TIMEOUT_SECONDS=5
LLM_GATEWAY_WRITE_TIMEOUT_SECONDS=30
LLM_GATEWAY_READ_TIMEOUT_SECONDS=120
LLM_GATEWAY_POOL_TIMEOUT_SECONDS=5
LLM_GATEWAY_MAX_PROVIDER_ATTEMPTS=4

# Company portal SSO（值使用 SecretRef；不提交账号密码）
PORTAL_BASE_URL=
PORTAL_USERNAME_SECRET_REF=
PORTAL_PASSWORD_SECRET_REF=
CONFLUENCE_BASE_URL=
JIRA_BASE_URL=

# Worker queues and security
CELERY_INGESTION_QUEUE=ingestion
CELERY_AI_QUEUE=ai
CELERY_GRAPH_QUEUE=graph
CELERY_BROWSER_QUEUE=browser
BROWSER_ALLOWED_PRIVATE_CIDRS=
# WP-102 不使用应用内 inline secret encryption key；未来 provider 需独立 ADR
```

当前本地数据库已有启用的内部 `gpt-5.6-sol` writer/reviewer 配置并包含凭证；旧流程继续使用，LLM Gateway 实施时迁移为 SecretRef。当前正式基线不要求 Claude。具体模型 ID仍以公司网关返回为准；启动时探测结构化输出/工具/视觉/最大上下文，探测失败不让相应 role 进入 ready。现有 GPT 配置的 `temperature=0.7, max_tokens=4096` 只保留给旧流程，新结构化分析/规划/审查角色按第 3.5 节使用角色级低温度并根据能力探测提高输出预算。

上段“启动时探测”在 WP-103 后精确解释为**操作员显式 route capability action**，不是 Django/Celery 进程启动、health、check 或 import-time 网络探测。`LLM_GPT_API_KEY/LLM_CLAUDE_API_KEY` 只可作为 environment provider 的值来源；数据库 route/legacy migration 只保存 SecretRef locator，不读取或复制这些值。新 Gateway timeout 以第 4.7.7、4.7.11 节 route snapshot/硬上限为准，旧 `LLM_DEFAULT_TIMEOUT_SECONDS` 仅供未迁移 caller。

Qdrant/embedding/lexical/reranker 配置必须按第 4.9 节解析：Qdrant 和 reranker credential 通过 SecretRef/environment supplier 调用时解析；fingerprint 与 IDF manifest 是 compatibility evidence，不得用 alias/空值代替。两个 WP-202 secondary flag 均缺省关闭；普通 startup/check/health 不连接 endpoint，也不解析 credential。`QDRANT_KNOWLEDGE_ALIAS` 只能是固定 stable alias，physical collection 不能由业务环境变量直接选择。

### 15.3 Python 依赖增量

锁定并经安全扫描后增加（确切版本在实现时选择与 Python 3.12 兼容的稳定版本）：

- `neo4j`：官方异步驱动。
- `qdrant-client`：向量/稀疏查询；只在 WP-202 action 6 选择与服务端兼容的确切稳定版本并锁定，先通过许可证/漏洞审查和 typed filter/alias golden，action 2～5 不预装。
- `docling`：结构化文档解析（如体积/平台不适合，使用独立 parser service）。
- `atlassian-python-api` 或轻量自研 REST adapter；即使用库也必须封装 Cloud/DC 差异。
- 默认 dense 路径只需通过 HTTP 调用 Ollama，不在 Django 安装 GPU 推理栈；`sentence-transformers`/`FlagEmbedding` 仅在以后 A/B BGE-M3 或独立模型服务时需要。
- `boto3` + `django-storages`（启用 S3/MinIO 时）。
- `opentelemetry-*`、`prometheus-client`。
- `python-magic`/Windows 对应实现、ClamAV client（生产上传安全）。
- `axe-playwright-python` 或通过注入 axe-core 的受控适配器（探索可访问性）。

不能无审计地把当前 `requirements.txt` 的所有包升级到最新版。每个 WP 只加入需要的依赖，生成锁定/哈希文件或至少约束兼容区间并跑完整回归。

### 15.4 Neo4j 初始化

新增 management command：

```text
python manage.py initialize_knowledge_graph --check
python manage.py initialize_knowledge_graph --apply
python manage.py backfill_ui_graph --graph-id <id> --dry-run
python manage.py reconcile_graph_projections --project <uid>
```

`--check` 只读验证版本、edition、数据库、用户权限、约束和 APOC/GDS 可用性；核心功能不依赖付费插件。`--apply` 幂等建约束/索引。若用户使用 Neo4j Community 只支持默认数据库，配置相应 database，不假设多数据库。

2026-07-16 已只读验证本机 Neo4j：HTTP `http://localhost:7474/` 可达，Bolt 路由为 `neo4j://localhost:7687`，版本 `5.26.2 Community`，默认数据库认证查询成功。当前凭证不得写入本文或仓库；实施时先用现有管理员做开发初始化，再创建最小权限 reader/writer 账户（若 Community 权限能力受限，则记录 ADR 并由应用层/网络隔离补偿）。

### 15.5 Feature flags

`WP-101` 建立以下 12 个全局能力根开关。逻辑名用于后端代码与
`AI_PLATFORM_FEATURE_FLAGS`，环境变量名是唯一外部配置入口：

| 逻辑名 | 环境变量 | 初始职责 |
|---|---|---|
| `knowledge_api` | `TESTHUB_AI_KNOWLEDGE_API_ENABLED` | 知识控制面业务 API 总门闩 |
| `ai_orchestration` | `TESTHUB_AI_ORCHESTRATION_ENABLED` | AIRun/模型编排业务 API 总门闩 |
| `upload_ingestion` | `TESTHUB_AI_UPLOAD_INGESTION_ENABLED` | 手工上传采集 |
| `confluence_ingestion` | `TESTHUB_AI_CONFLUENCE_INGESTION_ENABLED` | Confluence 采集 |
| `jira_ingestion` | `TESTHUB_AI_JIRA_INGESTION_ENABLED` | Jira core 采集 |
| `synapsert_ingestion` | `TESTHUB_AI_SYNAPSERT_INGESTION_ENABLED` | SynapseRT 只读采集 |
| `qdrant_retrieval` | `TESTHUB_AI_QDRANT_RETRIEVAL_ENABLED` | Qdrant 混合检索根门闩 |
| `neo4j_knowledge_graph` | `TESTHUB_AI_NEO4J_KNOWLEDGE_GRAPH_ENABLED` | Neo4j 知识图根门闩 |
| `requirement_analysis_v2` | `TESTHUB_AI_REQUIREMENT_ANALYSIS_V2_ENABLED` | 需求分析 v2 |
| `ui_graph_v2` | `TESTHUB_AI_UI_GRAPH_V2_ENABLED` | UI 图 v2 根门闩 |
| `test_compiler` | `TESTHUB_AI_TEST_COMPILER_ENABLED` | TestIntentIR/执行计划编译器 |
| `exploration` | `TESTHUB_AI_EXPLORATION_ENABLED` | 风险驱动探索 |

根开关契约：

- 全部缺省 `false`；缺少环境变量等价于关闭。显式空字符串不是“缺少”，必须视为非法配置。
- 环境文件只接受大小写不敏感、去除首尾空白后的 `true` 或 `false`；`1/0`、`yes/no`、`on/off` 及其他宽松别名全部拒绝。测试/代码覆盖可直接传 Python `bool`，其他类型拒绝。
- `AI_PLATFORM_FEATURE_FLAGS` 不是 mapping 时由 system check `ai_platform.E001` 拒绝；未知逻辑名由 `E002` 拒绝；非法值由 `E003` 拒绝。错误只列配置名，不回显原始值。
- settings 加载器对非法字面量保存无原值的 invalid sentinel，使 `manage.py check` 能稳定报告错误；任何运行时读取仍 fail closed 并抛出 `ImproperlyConfigured`。
- 项目级开关只能在全局根开关为 `true` 时进一步缩小范围，不得把全局 `false` 覆盖为开启。项目级持久化由对应业务 WP 实现，`WP-101` 不创建配置表。
- health endpoint 始终可用于报告 `enabled/disabled` 配置态，但不得因开关开启而探测外部依赖、返回 provider/secret 或提前暴露业务 API。

下列迁移/读写二级开关仍是后续对应 WP 在正式启用能力前必须增加的契约；它们不能被上述根开关替代：

```text
KNOWLEDGE_INGESTION_V2_WRITE
KNOWLEDGE_INGESTION_V2_READ
QDRANT_PROJECTION_V1_WRITE
HYBRID_RETRIEVAL_V2_READ
KNOWLEDGE_GRAPH_READ
KNOWLEDGE_GRAPH_WRITE
UI_GRAPH_NEO4J_DUAL_WRITE
UI_GRAPH_NEO4J_READ
AI_WORKFLOW_V2
EXECUTION_COMPILER_V1
RUNTIME_REPAIR_V1
EXPLORATION_V1
```

先内部/影子运行，再小项目灰度；每个二级开关必须有回滚步骤和数据兼容说明。读写迁移开关必须独立，关闭新读路径不能丢失新写数据。

其中 `KNOWLEDGE_INGESTION_V2_WRITE/READ` 的唯一外部环境名分别为 `TESTHUB_AI_KNOWLEDGE_INGESTION_V2_WRITE_ENABLED` 与 `TESTHUB_AI_KNOWLEDGE_INGESTION_V2_READ_ENABLED`，采用与根开关相同的严格 boolean/无原值错误规则；缺失时关闭。上传写路径还必须同时满足 `knowledge_api + upload_ingestion`，读路径还必须满足 `knowledge_api`；完整三门闩、404、独立回滚与 health 契约见第 4.8.12 节。

其中 `AI_WORKFLOW_V2` 在 `WP-103` 的唯一外部环境名为 `TESTHUB_AI_WORKFLOW_V2_ENABLED`，并与 `TESTHUB_AI_WORKFLOW_V2_CALLERS` 组成第 4.7.13 节的双门闩/闭集 caller 契约。它不是第 13 个根开关，也不能把 `ai_orchestration=false` 覆盖为开启；缺失时关闭，非法组合由 `ai_platform.E005`～`E007` fail closed。

其中 `QDRANT_PROJECTION_V1_WRITE/HYBRID_RETRIEVAL_V2_READ` 的唯一外部环境名分别为 `TESTHUB_AI_QDRANT_PROJECTION_V1_WRITE_ENABLED` 与 `TESTHUB_AI_HYBRID_RETRIEVAL_V2_READ_ENABLED`。两者不是新的 root flag，缺失时关闭并复用严格 boolean/无原值错误规则；都受 `qdrant_retrieval` root 约束，公开 search read 还受 `knowledge_api` 约束。write/read 必须独立回滚，完整 pending-event、404/health、backfill/cutover 契约见第 4.9.10～4.9.13 节。

### 15.6 本地开发顺序

1. 使用现有 MySQL/Redis/Django/Vue 验证基线测试。
2. 连接用户现有 Neo4j，先 `--check`，不得清空数据库。
3. 启动独立 Qdrant；创建 v1 collection 和 payload index。
4. 启动/配置 embedding、reranker；跑中英文 smoke query。
5. 配置一个最小 GPT role 并做无敏感内容的 Schema 测试；可选 Claude adapter 单独测试。
6. 只用上传的小型 fixture 完成端到端 ingestion/search。
7. 连接 Confluence/Jira 测试账号和测试空间/项目。
8. 用本地可重置 SUT 做页面图/执行/探索，不直接用生产系统。

---

## 16. 可观测性、容量与服务目标

### 16.1 统一关联 ID

HTTP 请求生成/透传 `trace_id`；长任务使用 `run_uid/job_uid/browser_run_uid`；每次 LLM 调用用 `model_call_uid`；检索用 `retrieval_trace_uid`。日志、指标、数据库记录、对象 manifest 和前端错误均能互相跳转。Celery header 必须透传 trace context。

### 16.2 结构化日志

统一 JSON 字段：

```text
timestamp, level, service, environment, trace_id, span_id,
project_uid, actor_uid_hash, run_uid, stage, task_id,
provider, model_alias, graph_snapshot_uid, artifact_uid,
event, duration_ms, status, error_code, retryable
```

正文、prompt、模型 raw、DOM 和 secret 不写普通日志，只写受控对象 URI/hash。开发日志也执行 secret scrubber。

### 16.3 指标

#### 采集/检索

- artifact/revision/chunk 数、解析成功率、OCR 比例、每阶段延迟。
- 同步 lag、游标倒退/漏数 reconciliation、Outbox backlog/age/dead letter。
- embedding/rerank 吞吐、Qdrant latency/error、top-k、缓存命中。
- Neo4j query/write latency、结果节点数、timeout、snapshot projection lag。

#### AI

- 每 role/provider 的调用数、成功、Schema 失败、引用失败、fallback、token、费用、p50/p95。
- Run 各状态数量、停留时间、澄清率、人工驳回原因。
- ContextBundle token、截断率、来源分布和无证据率。

#### 浏览器

- crawl route/state/action/edge 增长、novelty、replay 成功率、stop reason。
- action latency/timeout、安全阻塞、auth 过期、cleanup 失败。
- locator primary/backup/self-heal 使用率、自愈成功和后续确认。
- plan compile 成功、binding score 分布、执行 pass/fail 分类、flaky rate。
- exploration 有效 Finding、重复率、重放率、Jira 采纳率。

### 16.4 初始 SLO

以下是小规模单项目基线，先通过容量测试校准；安全/正确性约束不因性能目标降低：

| 指标 | 初始目标 |
|---|---|
| 普通 API（不含长任务） | p95 ≤ 800 ms，月可用性 ≥ 99.5% |
| 混合检索（不含 query planner LLM） | p95 ≤ 2.5 s，超时有显式降级 |
| Graph local 查询 | p95 ≤ 1.5 s，硬超时 3 s |
| Outbox→索引/图 ready | p95 ≤ 60 s（正常负载） |
| 长任务进度新鲜度 | 正常运行下 ≤ 10 s |
| Browser Worker 启动到首步 | 热 Worker p95 ≤ 20 s |
| 已验证 UI 路径重放成功率 | 稳定测试环境 ≥ 95% |
| 引用可解析率 | 100%；无效引用阻塞发布 |
| 跨项目数据泄露 | 0，安全门槛不可豁免 |
| 敏感/破坏动作无审批执行 | 0，安全门槛不可豁免 |

灾备初始目标：MySQL RPO ≤ 15 分钟、RTO ≤ 4 小时；Neo4j/Qdrant 派生存储 RPO 可通过重放恢复，RTO ≤ 8 小时。实际生产目标由数据规模和公司要求在 `OPEN-006` 确认。

### 16.5 容量保护

- 每项目限制并行 ingestion、AI Run、crawl、browser case 和 exploration 数。
- 大文档在进入解析前估算页数/tokens；超限拆任务或要求确认。
- ContextBundle、Neo4j 子图、Qdrant top-k、页面 actions、DOM/screenshot 均有软硬上限。
- Browser 对同一 SUT 配 QPS/并发和退避，避免测试平台成为压测/拒绝服务源。
- 对象存储执行证据按 manifest/生命周期清理，避免截图/trace 耗尽磁盘。
- 队列 backlog/oldest age 达阈值触发告警和入口限流，不让 API 无限接单。

### 16.6 告警

至少包含：同步连续失败、Outbox oldest age 超阈、Qdrant/Neo4j 不可用、LLM role 无可用 provider、Browser Worker heartbeat 丢失、auth 大面积过期、对象存储空间、cleanup 失败、跨项目权限测试失败、敏感动作拦截异常、SLO 错误预算耗尽。

---

## 17. 质量评测与模型升级门槛

### 17.1 黄金集

不得用线上偶然案例决定架构或模型。建立脱敏、版本化黄金集：

| 数据集 | 最小初始规模 | 标注 |
|---|---:|---|
| `retrieval_gold` | 100 查询 | 必须/相关/不相关 chunk、实体和关系路径 |
| `extraction_gold` | 30 文档/Issue | 实体、规则、关系、证据位置 |
| `requirement_gold` | 30 需求 | 流程、状态、规则、歧义、风险 |
| `testcase_gold` | 30 需求 | 必测目标、设计方法、禁止伪造事实 |
| `ui_graph_fixture` | 3–5 个可控 Web 应用 | 已知 route/state/action/loop/动态元素/风险动作 |
| `binding_gold` | 200 业务步骤 | 正确 PageState/Element/locator 或应阻塞 |
| `execution_gold` | 50 稳定计划 + 故障注入 | 成功结果和失败分类 |
| `exploration_gold` | 20 个植入缺陷场景 | 可发现缺陷、噪声、重复签名 |
| `security_gold` | 持续扩展 | ACL、prompt injection、SSRF、秘密泄漏、危险动作 |

黄金集本身按代码/数据 artifact 版本管理，标注变更需双人评审。不得包含未经授权的真实秘密/个人数据。

### 17.2 离线指标

#### 检索

- Recall@10/20、MRR@10、nDCG@10。
- 关键权威证据 recall、错误项目/过期版本率。
- 图路径命中率、citation precision/recall。
- 端到端回答的证据蕴含率（人工/规则 + 模型辅助，不能只用同一生成模型自评）。

#### 抽取/分析/用例

- 实体/关系 precision、recall、F1；引用位置准确率。
- 规则值/边界/状态转换精确匹配。
- CoverageMatrix 必测目标 recall、用例重复率、Schema 合法率。
- 无证据事实率、冲突漏报率、人工采纳/修改/拒绝率。
- Reviewer blocker 的 precision/recall。

#### UI 图/执行/探索

- 状态去重 precision/recall、边 source/target 正确率、路径重放率。
- risk action 分类 recall，尤其 destructive 必须高召回。
- 元素绑定 top-1 precision、应阻塞样本正确阻塞率。
- 计划 Schema/连续性、执行结果分类准确率、flaky rate。
- self-heal precision（修复后仍操作正确业务目标）。
- 植入缺陷 recall、Finding precision、重复聚合率、最小重放成功率。

### 17.3 初始发布门槛

| 能力 | 阶段性门槛 |
|---|---|
| ACL/项目隔离 | security_gold 100% 通过 |
| 引用有效性 | 100%；引用失效不得发布 |
| 检索 | `retrieval_gold` Recall@20 ≥ 0.90，nDCG@10 ≥ 0.75，错误项目率 0 |
| 知识抽取 | 关键 Requirement/Rule precision ≥ 0.90，证据准确率 ≥ 0.95 |
| 测试覆盖 | P0 必测目标 recall ≥ 0.95，无证据事实率 ≤ 1% 且均被标为 assumption/blocker |
| 状态图 | fixture 状态/边 precision ≥ 0.95，已记录路径重放 ≥ 0.95 |
| 危险动作 | destructive/sensitive 漏拦截率 0（fixture/security_gold） |
| 元素绑定 | 自动执行区间 top-1 precision ≥ 0.95；低分正确阻塞 ≥ 0.95 |
| 自愈 | 业务目标 precision ≥ 0.98，安全关键场景 100% 禁止 |
| 探索 | 植入高严重缺陷 recall ≥ 0.80，正式 Finding precision ≥ 0.85 |

样本量太小时同时报告置信区间，不因达到一个百分比就宣称稳定。门槛不达标的功能保持 feature flag 关闭或人工审核模式。

### 17.4 在线反馈

收集但不自动学习：搜索点击/排除、引用有用性、实体合并纠正、用例采纳/编辑差异、元素人工映射、执行失败分类纠正、自愈接受/拒绝、Finding 确认/重复/Jira 关闭原因。定期脱敏进入候选评测集，经审核后才能进入黄金集或调整权重。

### 17.5 模型/Prompt/Embedding 升级

1. 创建候选版本，不覆盖 active。
2. 在固定黄金集运行当前 vs 候选，保留原始输出和成本。
3. 安全硬门槛必须全过；关键质量不得显著回退。
4. 影子处理一部分线上 Run，不影响用户结果。
5. 项目级灰度，监控采纳、错误和成本。
6. 切换 alias；旧版本和 replay 信息至少保留一个审计周期。
7. 异常一键回滚 alias。Embedding 变化走新 collection 回填，不能仅改环境变量。

---

## 18. 测试策略与端到端验收标准

### 18.1 测试层级

- **单元测试**：切片、hash、ACL filter、RRF、评分、Schema、状态指纹、locator、risk policy、路径代价、DSL validator、Finding signature。
- **契约测试**：Confluence Cloud/DC fixture、Jira ADF/changelog、GPT adapter（及可选 Claude adapter）、Embedding/Reranker、Qdrant、Neo4j query template、对象存储。
- **集成测试**：MySQL transaction + Outbox + Qdrant/Neo4j；Celery retry/checkpoint；Run 恢复；权限变化传播。
- **浏览器 fixture 测试**：稳定 SPA、modal/tab/form/pagination/iframe/shadow DOM、动态 ID、循环、危险按钮、故障注入。
- **端到端测试**：上传/Jira→知识→需求分析→用例→UI 图→编译→执行→Finding→Jira 草稿。
- **回归测试**：现有 requirement analysis、元素/用例/套件、Playwright/Selenium、本地 Runner、页面图 API 和 Vue build。
- **安全测试**：越权、SSRF、prompt injection、恶意上传、secret 泄漏、危险动作、Cypher/query 限制。
- **性能/耐久测试**：大量 artifacts、Outbox backlog、长 crawl 暂停恢复、Worker 崩溃、对象清理。

测试优先使用 deterministic fake/provider cassette；真实 LLM 集成测试单独标记，避免普通 CI 因网络和模型漂移不稳定。

### 18.2 FR-1 验收

- `AC-101`：同一文件重复上传不创建重复 current revision/chunk/向量/图实体。
- `AC-102`：Confluence/Jira 首次同步、增量更新、评论/附件、远端删除、权限收回和 reconciliation 均有测试。
- `AC-103`：任一搜索结果可打开原 artifact revision 和结构位置；当前/历史版本可区分。
- `AC-104`：Qdrant 和 Neo4j 暂停后任务进入 degraded/retry，恢复后幂等补齐。
- `AC-105`：跨项目和无来源 ACL 的用户无法从列表、搜索、图、引用下载获得内容。
- `AC-106`：低置信度合并进入审核，错误合并可撤销。

### 18.3 FR-2 验收

- `AC-201`：输入当前需求后返回结构化关联功能、规则、历史用例、Bug、UI 页面和关系路径。
- `AC-202`：每项分析和生成步骤都有有效 evidence ref 或明确 assumption/blocker。
- `AC-203`：先生成 CoverageMatrix；P0 缺覆盖不能进入可采纳状态。
- `AC-204`：GPT generator、隔离的 GPT reviewer、确定性 validator 和最多两轮修复均有独立 Run/PromptVersion 记录；可选 Claude challenger 不影响基线判定。
- `AC-205`：用户澄清后从 checkpoint 继续，已完成且输入未变阶段不重复调用模型。
- `AC-206`：需求 revision 变化只给受影响用例创建建议，旧用例/执行仍能按旧 snapshot 查看。

### 18.4 FR-3 验收

- `AC-301`：Playwright 对 fixture 识别 route、modal、tab、表单和数据形状状态，动态 ID/时间不导致无限状态。
- `AC-302`：每条成功边可从干净 auth state 按记录路径重放到兼容 target state。
- `AC-303`：暂停/进程丢失后恢复前沿、visited actions、预算和 graph offset，不重复大量路径。
- `AC-304`：所有节点/边写入 Neo4j snapshot，SQL 控制面和 Neo4j 对账通过。
- `AC-305`：同源/路径/预算/循环限制生效；unknown/sensitive/destructive 动作按策略阻止或审批。
- `AC-306`：报告展示 stop reason 和多维覆盖；预算停止不显示全覆盖。
- `AC-307`：snapshot diff 能识别新增/删除状态、locator 漂移和路径失效。

### 18.5 FR-4 验收

- `AC-401`：业务用例先转 TestIntentIR，再通过联合检索生成有 snapshot 的 ExecutablePlan。
- `AC-402`：计划路径连续、locator 唯一、输入变量定义、安全/cleanup 合法；不合法计划无法入队。
- `AC-403`：高分 fixture 绑定 top-1 准确，低分/多候选场景阻塞，不随机点击。
- `AC-404`：Playwright 运行保存 trace、截图、console/network 和逐步 source/target state。
- `AC-405`：定位、产品断言、环境、认证、数据、安全等失败分类可区分。
- `AC-406`：自愈不修改 expected、不跨业务目标、不用于安全关键控件；永久 locator 需审批。
- `AC-407`：同一 plan/version 可重放；修改生成新版本和 hash，不篡改历史。

### 18.6 FR-5 验收

- `AC-501`：探索 Charter 引用风险/需求/Bug/覆盖空白并包含预算与安全策略。
- `AC-502`：探索优先未覆盖/高风险状态，不退化为无方向随机点击。
- `AC-503`：console/pageerror/5xx/invariant/权限/a11y 等 oracle 可产生带证据 Finding。
- `AC-504`：Finding 签名聚合重复；正式候选从干净环境重放并生成最小步骤。
- `AC-505`：LLM 主观判断不能单独发布 Bug；Jira 默认先草稿再人工发布。
- `AC-506`：探索图边标记来源并经复核后才参与高置信执行计划。

### 18.7 非功能验收

- `AC-601`：所有新 endpoint 有认证、项目权限、Schema、幂等和错误契约测试。
- `AC-602`：长任务取消/暂停/超时/Worker 丢失/Provider 故障有可恢复集成测试。
- `AC-603`：安全黄金集 100% 通过，日志扫描无已知 secret。
- `AC-604`：满足第 16 节初始 SLO 或形成经批准的容量 ADR。
- `AC-605`：新依赖通过许可证/漏洞检查；迁移和回滚在副本环境演练。
- `AC-606`：旧 API/前端功能回归通过，feature flag 关闭时行为与基线兼容。

### 18.8 Definition of Done

一个工作包只有同时满足以下条件才能 `DONE`：

1. 代码、migration、配置样例、API Schema 和必要 UI 完成。
2. 单元/集成/契约/回归测试按风险完成并有命令/结果。
3. 权限、secret、日志、幂等、超时、取消和错误路径已覆盖。
4. 文档、ADR、Prompt/Schema 版本和实施台账已更新。
5. 无未解释的测试失败；无关用户改动未被覆盖或回滚。
6. Feature flag、灰度、监控、回滚和数据 reconciliation 可用。
7. 对应 AC 有证据；演示成功不能替代自动测试。

### 18.9 WP-102 平台底座专项门槛

`WP-102` 只有以下矩阵全部有自动化证据且既有窄回归无新增失败后才能 `DONE`：

- **UUID/Project**：wrapper 返回标准库 UUIDv7；canonical round-trip、版本拒绝、1000 次唯一/单进程排序 smoke；缺失/错误 provider fail closed。Project backfill 每行唯一、整数主键/外键不变、UID 不可修改；`projects.0003`→`0005` forward/reverse migration 测试通过。
- **Artifact**：frozen Manifest Schema/JSON round-trip；extra field、UUIDv4、非 canonical UUID、非法 MIME/hash/大小/storage alias/key 拒绝；穿越、绝对路径、反斜杠、控制字符和 URL 编码变体全部失败。流式 hash/双重大小上限、空文件、同 manifest 幂等、canonical key 损坏冲突、storage 自动改名竞态清理、open/verify/delete 与“不调用 `.path`”均有 fake/filesystem 测试。
- **SecretRef**：scope/project、purpose、provider/locator/version、identity hash 和 DB constraint 测试；environment provider 成功/缺失、revoked、项目越权、purpose mismatch、unsupported Vault 均覆盖；redacted `str/repr`、不可序列化、无跨调用缓存。模型字段断言不存在原值/密文/任意 metadata，普通 serializer/API/日志不得出现 locator、解析值或命中输入；测试不得访问真实 Vault。
- **Outbox enqueue/顺序**：业务事务 rollback 后事件不存在；同 causation/同内容重复 enqueue 只有一条且不消耗 sequence；新的 repair causation 可产生新事件；cursor sequence 严格递增且只领取聚合 head。canonical JSON、256 KiB、NaN/Infinity、敏感完整 key/明显 secret pattern 和 `token_count/secret_ref_uid` 非误报均覆盖。
- **Outbox lease/恢复**：handler 明确在 claim transaction 外运行；成功 ack、retry/backoff/jitter、permanent error、max-attempt dead-letter、lease 过期恢复、stale token/过期 ack 拒绝；dead-letter 阻塞后续、显式 actor/reason requeue 恢复。模拟“外部成功、ack 前崩溃”，重试只产生一次外部效果且推进一次 cursor；模型/日志只保存 error code + digest。
- **Reconciliation**：fake reconciler 的 none/missing/hash/offset/stale 报告；`check` 不写外部状态，`repair` 只 enqueue 并使用新 causation；未注册 handler 不被领取。不得连接真实 Qdrant、Neo4j、Vault、S3/MinIO 或启动周期任务。
- **数据库差异**：SQLite 串行 fallback 只验证功能语义；MySQL 可用时单独验证 `select_for_update(skip_locked)` 并发 claim、唯一约束和 head ordering。CI 没有 MySQL 时必须显式 skip/记录未验收，不能以 SQLite 结果替代。
- **集成门槛**：`makemigrations --check --dry-run` 无漂移、Django system check/目标测试通过；SecretRef/Outbox migration forward/reverse 在隔离数据库验证。扫描普通日志和本工作包文件，不得出现非空 secret assignment、credential-bearing URL、payload/exception 原文或测试夹具真实秘密。

每个子动作按最小边界推进：先 UUIDv7 + Project UID，再 ArtifactManifest/storage，再 SecretRef，最后 Outbox/reconciliation；后一步不能把前一步尚未通过的测试一起标记完成。

### 18.10 WP-103 AIRun / LLM Gateway 专项门槛

`WP-103` 只有第 4.7 节对应矩阵全部有自动化证据、既有窄回归无新增失败、rollout 默认关闭且无未解释安全/恢复缺口后才能 `DONE`。测试默认使用 deterministic fake/cassette；普通 CI、migration、Django check 和 health 禁止连接真实模型或读取 credential value。

- **纯 contracts/canonical**：全部 run type、role、provider、status、caller 与 error 闭集的合法/非法/字符串子类/bool 边界；canonical JSON exact bytes、UTF-8/key order/NaN/Infinity/type/循环拒绝；Run/Stage/Invocation 三个幂等公式的逐字节 golden vector，Invocation identity 显式覆盖正整数 `attempt` 且不同 attempt 必须不同 key；ToolPolicy deny-all、未知 tool/caller/role fail closed。纯模块断言无 Django model/provider SDK/network/logging import。
- **AIRun 模型与 migration**：八个模型字段、FK 删除语义、索引、unique/check constraints、UUIDv7、scope/project、active slot、lease 三元组、attempt/token/cost/time/status 条件均覆盖；identity/input/workflow/prompt/route/context/invocation immutable 字段的普通 save 与 QuerySet/bulk 绕过测试。`ai_orchestration.0001_initial` 从无表 forward、reverse、恢复 leaf；静态断言无 `RunPython/RunSQL`、seed、legacy app import、环境读取或网络调用。
- **Prompt/route activation**：template/Schema/tool-policy/capability/route hash mismatch 拒绝；strict SemVer/path/model/endpoint alias/price/timeout 边界；platform/project active slot 各只能一个；并发激活不出现双 active；project override→platform fallback 精确，缺失/多 active fail closed。SecretRef purpose/scope/project/revoked/unsupported provider 全拒绝且错误不回显 UID/locator/value。
- **Run/Stage 状态机**：每条允许转换与所有非法/terminal 回退；expected version CAS 冲突不覆盖；Run→Stage 锁顺序；append-only transition sequence；required/optional stage 终态；input/config/answer 变化创建 child 并 supersede parent，不篡改 parent。pause/cancel 只在安全 checkpoint 生效，已完成 output 可读但 cancelled stage 不消费新结果。
- **claim/lease/watchdog**：ready claim 生成 UUIDv4 token、attempt 只增一次；owner/token/status/expiry 任一不匹配均拒绝 heartbeat/ack/retry/fail；lease 过期回收、max attempts dead-letter、actor/reason requeue、stale worker 结果拒绝。外部 fake stage 明确在 claim transaction 外运行，数据库事务内 socket guard 为零调用。
- **checkpoint/output 恢复**：`airun-checkpoint/1.0` extra/正文/prompt/raw/secret metadata 拒绝、64 KiB 边界、hash round-trip；artifact 先写/验证、invocation result 完成、再 lease/CAS ack 的顺序有故障注入。模拟对象写失败、数据库 ack 失败、Worker crash、Celery duplicate；输入/output hash 相同的 stage 不重复，改变 identity 固定 conflict/child Run。
- **ContextBundle/RetrievalTrace**：project/run/stage/trace 交叉引用越权拒绝；ArtifactManifest 类型/project/hash 再校验；DLP/classification、token、truncation、count/latency 边界；immutable identity 与同 key idempotency；普通 serializer/`str/repr` 不包含 query、candidate、正文、artifact key 或 DLP 命中原文。
- **Gateway + fake provider**：request 在 provider 前持久化、transport 注入、零真实 socket；provider-neutral request/result 不泄漏 SDK type；strict UTF-8/单 JSON、BOM/单一完整 fence 两种规范化通过，任意 substring/逗号/key/default heuristic 拒绝；Pydantic strict/extra forbid/domain validator；成功、空、截断、多顶层、invalid citation 全覆盖。
- **一次 Schema repair**：首轮 invalid 后恰好一个独立 `schema_repair` invocation、独立 PromptVersion、temperature 0、deny-all；validation 只传 path/code 不传命中值；repair 不得新增事实。repair 成功进入 parsed result；再次 invalid 立即 `schema_repair_failed`，调用计数证明没有第二轮/递归/fallback。
- **timeout/retry/Retry-After**：connect-not-sent、408/429/502/503/504、非法/合法/过大 `Retry-After`、确定性 backoff/jitter、stage deadline/cancelable sleep；401/403/400/404/422/content/tool/schema/auth 不 retry。SDK 自带 retry 为 0 的构造契约有测试。
- **fallback/unknown outcome**：fallback 只使用显式同 role/scope/project/能力/数据等级单跳 route，预算/attempt 上限准确；auth/permission/invalid/content/schema/tool 不 fallback。read timeout/断连的 `unknown_outcome` 先 result lookup；有结果复用、无结果 waiting、provider 不支持 lookup 时不盲目重发。模拟“provider 已成功、response/DB ack 前 crash”，业务 output 只接受一次，潜在重复成本显式可见。
- **Invocation usage/cost/request ID**：primary/retry/fallback/repair 各独立 record、group/kind/attempt unique 且 distinct attempt 产生 distinct canonical invocation key；provider request ID 合法原文与非法只 hash 分支；token 缺失保持 NULL/complete=false，绝不填 0；分量/total、price snapshot、currency、rounding、cache/reasoning token 和 unknown price/cost 均覆盖。普通 API/log 只含安全 ID/count/code。
- **安全与错误**：provider body/header/SDK exception/raw response、Authorization/Cookie/secret/locator/version 不进入 model error、普通日志、API、Celery 参数或 checkpoint；成功 request/raw/parsed 只能作为受控 artifact。prompt injection boundary、DLP classification、context minimum、ToolPolicy、跨项目 Run/Context/Prompt/Route/Invocation/Artifact 越权全部在 security tests。socket、logging capture 和 known-secret-shaped synthetic marker 扫描必须证明无泄漏；fixture 不含真实秘密。
- **Legacy compatibility migrations**：requirement/api_testing/assistant 的 `0003` 只加第 4.7.12 节 nullable FK/约束，forward/reverse/恢复 leaf 通过；AST/operation 断言无 `RunPython/RunSQL`、旧字段读取/复制/清空/输出。`ui_automation.0027` 不因 facade 自动生成；全局 migration drift 为零。
- **Legacy facade/serializer/error**：root/secondary/caller 关闭时现有行为与基线一致；选中新路径时 requirement writer/reviewer、UI case/skill、四个 API testing role 精确映射并产生 Run/Invocation；配置缺失/revoked/mismatch/provider 失败不回退明文。API key write-only 且列表/connection test 不返回完整值、长度、前缀或原值片段；provider response/error body 不回显。Dify 只走 SecretRef/safe external adapter，不产生 LLMModelRoute/Invocation；Browser agent production caller 保持关闭。
- **双门闩/system check**：root/secondary 四组合、空 caller、每个合法 caller、重复/空 token/未知 caller、secondary false + 非空 caller、secondary true + root false；`E005`～`E007` 稳定且不回显原值。health 在全部组合中固定 Schema、无业务详情/secret/外部探测；import/check/migration socket guard 为零。
- **并发数据库差异**：SQLite 只验证串行语义；真实 MySQL 必须验证两个 Worker 的 Run/Stage CAS、`select_for_update` claim、active slot/unique race、stale lease 和 append-only sequence。若当前 CI 无 MySQL，测试必须显式 skip 并把 WP 保持 `VERIFYING`、`AI_WORKFLOW_V2=false`；不得以 SQLite 替代后标 `DONE`。
- **adapter activation gate**：internal GPT/可选 Claude 用 fake/cassette 覆盖 request/response/request ID/usage/error/capability 与固定 `ProviderDiagnosticCode` 诊断分支；Claude 默认 registry 为空。真实内部 GPT smoke 只由操作员在批准环境用无敏感最小 Schema 显式运行，未运行或失败时 route 保持 candidate、caller flag 关闭；后续 diagnostic smoke 必须使用新的 idempotency identity，最多一次请求且只输出固定诊断码/计数，不持久化 raw response；不影响普通 CI，但禁止声称该 route 可生产启用。
- **集成/回归/文档**：Django default/local check、`makemigrations --check --dry-run`、目标 py_compile；WP-101 flags/wiring、WP-102 212 项矩阵、requirement analysis、UI AI/MCP、API testing/assistant 受影响测试和 Vue（若前端变更）全部无新增失败。扫描本 WP 文件/普通日志无非空 secret assignment、credential URL、known token、raw provider error；双 SSOT YAML/状态/DEC/章节/fence 一致，Git/SVN 用户资产保持。

子动作只运行与本次边界相关的最小矩阵并保留既有基线；action 10 才运行完整专项和受影响回归。真实 MySQL/route activation 门槛若未满足，必须明确保持 `VERIFYING`/flag off，不允许用“fake provider 演示成功”替代生产并发或真实 endpoint capability。

### 18.11 WP-201 知识模型与上传解析专项门槛

`WP-201` 只有第 4.8 节矩阵全部有自动化证据、既有上传/知识窄回归无新增失败、生产 scanner/parser/资源隔离和真实 MySQL 门槛明确通过，且 rollout 默认关闭后才能 `DONE`。普通 CI 只使用 deterministic fake/fixture；import、Django check、migration、health 和默认测试禁止连接 Qdrant、Neo4j、ClamAV、Docling service、对象存储网络端点或读取 credential value。

- **纯 contracts/闭集**：Source/Artifact/Revision/Chunk/Job/status/stage 全闭集的合法、未知、空白、大小写、字符串子类和 bool/int 边界；strict/frozen/extra-forbid `ParsedDocument/Block/locator/ACL/checkpoint/stats/processing profile`；纯模块断言无 Django model、UploadedFile、storage/scanner/parser SDK、Celery、network、logging import。
- **canonical/golden vectors**：普通 JSON 类型、Unicode/NFC、key order、compact UTF-8、float/NaN/Infinity、容器/标量子类、循环、大小上限；processing profile、revision identity、chunk UID、chunk-set、request fingerprint 和各 JSON hash 的 exact bytes/SHA-256 golden vectors。任一字段、顺序、escaping、tokenizer/version 改变必须产生预期新 identity。
- **六模型/约束**：字段、长度、default、FK delete、indexes、unique/check、UUIDv7/UUIDv4/64-hex、project/source/artifact/revision/parent 交叉归属、tombstone 时间、状态条件、manual source singleton、upload cursor 拒绝；身份/hash/write-once/current/next revision number 的普通 save 与 QuerySet/bulk 绕过测试。
- **hash collision 防御**：source external ID 和 structural path 的 hash 命中后精确比较；synthetic collision 不错误复用 artifact/chunk，固定返回安全 conflict 且不回显任一原值。
- **migration**：`knowledge.0002_wp201_core` 从 `0001` leaf forward、constraints、reverse 到无六表、再恢复 leaf；静态 operation/AST 断言只有六模型/field/index/constraint，无 `RunPython/RunSQL`、seed、legacy import、filesystem/network/env/secret read。全局 migration drift 为零，ignore 规则下只登记精确文件。
- **multipart 流式边界**：客户端 Content-Length 缺失/伪小/过大、恰好默认上限/超一 byte、空文件、慢/中断 stream；instrumented file 证明固定 chunk read、无无界 `read()`、无整文件驻留。partial quarantine 写入、hash/size mismatch 与 API/DB 失败均可补偿且不泄漏原 filename/key。
- **filename/MIME**：空/超 255 UTF-8 bytes、路径穿越、绝对路径、反斜杠、控制字符、NFC 混淆、双扩展、MIME spoof/mismatch、未知 MIME；display filename 安全且绝不参与 storage key。客户端 MIME 只作提示，服务端 detector 结果为事实。
- **scanner/quarantine**：malware detected、scanner 未注册/不可用/timeout/unknown、fake clean；所有非 clean 分支 parser 调用为零。quarantine alias 不可从 MEDIA/普通 API 下载，成功复制永久存储后二次 size/hash verify，删除失败/DB crash/orphan 有显式 reconciliation；错误只保存固定 code/digest，不包含 scanner response。
- **容器/解析安全**：DOCX/XLSX 的 `..`/绝对/反斜杠/符号链接/重复大小写 entry、10,001 entries、展开超 1 GiB、ratio 超 100、宏/嵌入可执行内容；普通 ZIP/TAR/7z 拒绝。PDF 2,001 页、畸形/corrupt/encrypted 边界，图片 pixel bomb，JSON/YAML/XML depth/node/string 超限均 fail closed。
- **XXE/YAML/HTML/外部资源**：XML DTD/external entity、YAML unsafe tag/object constructor、HTML script/style/event handler/外链、公式/宏/远端图片均不执行、不发 socket；清洗后的 deterministic fixture 与 derived 标记准确。
- **Parser registry**：immutable 显式 registry、detected MIME + frozen capability route、primary 成功、Docling unavailable/unsupported 的允许单跳 fallback，以及 security/corrupt/limit/MIME/schema 错误禁止 fallback；unknown capability fail closed。协议输入只含 verified manifest/stream/context，AST/runtime 证明零 `.path`、零 Django request transaction 内解析。
- **资源隔离/错误面**：parser wall-clock、CPU/内存、FD、page/block/output 限额与取消；临时 job 目录服务端随机命名、权限和成功/失败清理。第三方 exception/path/raw output 不进入 model、Celery 参数、普通日志或 API；只保留 safe code/digest。
- **ParsedDocument**：Schema/version、ordered blocks/child refs、heading/list/table/code/comment/image/page locator、extra forbid、invalid Unicode、duplicate/unknown block/path、200,001 blocks、单 block/总输出边界；manifest content/hash/size round-trip，截断输出不得标成功。
- **hierarchical chunking**：标题、嵌套列表、规则/状态转换、决策表、表头+行、跨页表格、测试步骤号/动作/预期、评论、代码、图片说明、空/短/长段；400～800 target、1,200 hard cap、80 overlap 精确。parent summary 只由确定性抽取产生、80～150 target、`derived=true`，测试用 fake LLM guard 证明零模型调用且不能成为事实引用。
- **chunk identity/持久化**：NFC + RFC 6901 path escaping、同名稳定 ordinal、parent 同 revision/先序/无环、DLP 前后两个 hash、连续 ordinal、batch duplicate/crash/retry；exact chunk UID 和 chunk-set hash 与 fixture 一致。模型/serializer 中不存在 `qdrant_point_id`，WP-201 不创建 point。
- **上传幂等**：相同 raw/profile 无 key、同 key/同 fingerprint、同 key/不同 fingerprint、同 filename/不同内容、不同 filename/相同内容、显式现有 artifact 新 revision、跨项目/remote source artifact UID；不得重复 artifact/revision/chunks，409 安全固定且原 Idempotency-Key 不持久化。
- **Revision profile/不可变性**：相同 raw + 相同 profile 复用；parser/security/DLP/chunker/tokenizer/OCR profile 任一变化产生新 revision；selected fallback 记录但不改 identity；ready revision 的 raw/parsed manifest、处理版本、chunk set/error 不可原地覆盖。失败/隔离历史不被 current 读取路径误用。
- **Job CAS/lease**：全部允许/非法 status/stage 转换，expected version conflict；UUIDv4 lease、heartbeat、watchdog、expiry、owner/token/status mismatch、attempt/max/dead-letter、确定性 retry、pause/cancel 安全 checkpoint、resume、带 actor/reason requeue。stale worker 的 batch/final ack 全拒绝。
- **故障注入/恢复**：crash after quarantine、after DB receipt、after permanent copy、after parsed manifest、mid chunk batches、before/inside/after final transaction、Outbox enqueue 后 ack 前；duplicate Celery delivery 和 watchdog race。恢复只从 reference checkpoint 继续，不重复外部效果，不丢 current/outbox/job 一致性。
- **最终事务/Outbox**：预期 count/连续 ordinal/set hash 任一错时全部 rollback；成功时 revision chunks_ready、artifact current、单个 qdrant event、job succeeded 同事务可见。payload 只含获准 UID/hash/count/version；无 text、filename/title/URL/ACL principal/manifest/key/checkpoint。未注册 WP-202 handler 时事件保持 pending，Neo4j event 数为零。
- **数据库差异**：SQLite 只验证串行语义；真实 MySQL 双 Worker 验证 manual source/artifact/revision unique race、revision number 分配、同幂等键、claim/lease/CAS、batch unique、current switch 与 Outbox head ordering。CI 无 MySQL 时必须显式 skip 并使 WP 保持 `VERIFYING`/flags off，不能用 SQLite 替代。
- **flags/URL/health**：root + write/read secondary 全组合、严格 env boolean、缺失/空/非法、write/read 独立关闭；关闭时业务 URL 404 且上传体未读，开启后 401/403/202/409 精确。health 固定 Schema、零 storage/scanner/parser/socket；更新 WP-101 Resolver404 基线但不扩大 remote source API。
- **权限/泄漏**：跨项目列表/filter/detail、猜 source/artifact/revision/job/chunk UID、显式 artifact_uid、historical/quarantined/failed 审计访问；普通 API/serializer/`str/repr`/日志/Celery 参数均无 SecretRef UID/locator/value、manifest/storage key、checkpoint/stats raw JSON、原 filename、正文、DLP 命中、scanner/parser response、exception/path 或原 Idempotency-Key。
- **legacy 回归**：RequirementDocument 与 UI case upload 的既有 API/fixture/本地 `.path` 行为在 flags 关闭时不变；新代码不导入两个 legacy parser，旧数据不自动迁移/回填，新上传不会被旧逻辑双处理。
- **依赖与完整验收**：Docling/MIME/scanner/tokenizer 依赖只在所属实现 action 引入，lock、许可证和漏洞门通过；Django default/local check、目标 py_compile、全局 migration drift、WP-101/102、requirement/UI upload 受影响测试和前端 build（若有前端变更）无新增失败。双 SSOT YAML/版本/action/DEC/章节/fence 一致，敏感形态扫描为零，Git/SVN 用户资产保持。

action 2 只验证文档结构和安全形态，不运行产品测试；action 3～9 只运行各自最小矩阵。只有 action 10 才运行本节完整专项与受影响回归；真实 scanner/parser capability 或 MySQL 并发任一未验收时必须保持 `WP-201_VERIFYING` 和所有业务 flags 关闭。

### 18.12 WP-202 Embedding / Qdrant / 混合向量检索专项门槛

`WP-202` 只有第 4.9 节对应矩阵全部有自动化证据、既有窄回归无新增失败、真实 capability/容量/rollback evidence 完整且 rollout 默认关闭后才能 `DONE`。action 2 只做双 SSOT 结构/安全验证，不运行产品测试；action 3～9 只跑各自最小 fake/离线矩阵；只有 action 10 可启动受控 Qdrant/Ollama/reranker、运行完整专项和受影响回归。

- **纯 contracts/point identity**：全部闭集合法/非法/字符串子类/bool/int/finite/大小边界；canonical JSON exact bytes/hash。`chunk-sha256-uuid8-v1` 按 32 bytes、version/variant bits、网络序与 golden UUID 精确通过；输入大小写/长度/hex 错误拒绝；注入两个不同 Chunk 映射同 point，upsert/reuse/delete 均固定 collision 且不覆盖。
- **compatibility/collection name**：完整 compatibility document key/type/order/hash、64-hex physical name、六位 build number、stable alias、同名幂等/异配置拒绝；dense model/input/dim、lexical Unicode/hash/IDF、payload/point、on-disk/quantization/shard/replication 任一变化产生新 hash/name。endpoint/batch/timeout/credential 不进入 identity。
- **payload/index**：`knowledge-qdrant-point/1.0` 每个 required/null/type/length/closed-set、point/vector/payload hash round-trip；Project 必须 UUIDv7，DB integer/raw principal/ACL snapshot/URL/external ID/filename/locator/attributes/manifest/storage key/checkpoint/provider raw/credential/exception/path 全部拒绝。init 的 keyword/bool/integer/datetime index exact set，缺失/额外/错误 type 失败。
- **ACL derivation/filter**：principal canonical identifier 与逐字节 SHA-256 vectors；Project/source_acl/restricted、everyone/user/group/role、empty/unknown/over-256、allow-only/deny-only/allow+deny；deny 总优先。typed Qdrant filter exact serialized golden 必须包含 project/schema/compatibility/active/ready/current 和 ACL `min_should`，附加 filter 不能移除 mandatory 条件；业务模块 AST/runtime 不可取得 unfiltered client。
- **MySQL 二次授权**：Qdrant 假造错误 project/revision/artifact/ACL hash/current/status/text hash/point mapping；Artifact tombstone、ACL 撤销、current race、Revision indexing/degraded、Chunk 不存在、跨项目 UID 猜测全部丢弃且不返回 Qdrant text。批量授权 query 有上限，无 N+1 失控；unauthorized candidate 不改变授权后的 modality rank/RRF。
- **dense input/wire/cache**：document/query LF/NFC/trim、title/path/content labels、固定 query instruction 与 exact UTF-8 bytes/hash；空/超限/surrogate/NUL。body exact field、ordered batch 1/16/32、`truncate=false`、keep-alive；timeout/retry/Retry-After allowlist。response count/dimension/bool/NaN/Infinity/零向量/extra timing；binary32/vector hash。cache identity 任一字段变化 miss，成功命中不调用 transport，失败不缓存，cache 不保存 input。
- **dense failure**：fake connect/read timeout、408/429/502/503/504 的 3 attempts 与 0.25/1.0 秒顺序；其他 4xx/Schema/dimension/model mismatch 不重试。所有 error/model/API/log/trace 只含 fixed code/digest/count，无 endpoint/header/body/provider exception。
- **`lexical-v1`**：Unicode 15.0.0 gate、NFC/casefold、全部固定 CJK range 边界、unigram/bigram 不跨标点、ASCII identifier/field/URL/error code/components、Unicode L/N、letter-digit、空/超长 token、重复 tf。golden snapshot bytes/hash、indices、binary32 document/query weights精确；df=0、avgdl、qtf、碰撞 fsum/一次 rounding、升序/去重复、empty sparse 与非有限拒绝。
- **RRF/reranker**：dense/sparse 各 240 prefetch→MySQL authorized top 60，1-based `k=60` formula和 tie-break exact vectors；重复/非有限候选拒绝。单路失败、lexical no terms、双路失败；reranker 只看授权 RRF top80、top20、index 唯一/范围/score finite，timeout/429/5xx/invalid 全量回落 RRF且 degraded 可见，不接受 provider document。
- **projection batch/状态机**：`chunks_ready|degraded→indexing→ready|degraded` 所有合法/非法 CAS；Artifact→Revision 锁序；64-point/16-dense batch；staged 隐藏、final ready/current/ACL exact update、旧 revision 后置 false。socket/model 调用在 DB transaction 外，stale Worker/状态/source change 不覆盖。
- **崩溃/幂等恢复**：逐一故障注入 before/after CAS、mid dense/sparse、upsert 成功前/后、write verify、全部 staged、new ready、old current false、DB ready、handler return、Outbox ack；duplicate Celery、lease expiry、外部成功 ack 前崩溃。重试由 Qdrant exact point 推导 resume，逻辑 point/DB ready/Outbox ack 各一次，未知 outcome 先 retrieve/verify。
- **事件传播**：既有 chunks-ready event payload revalidation；ACL/current/tombstone/restore 的 `knowledge.artifact_projection_changed` same-transaction enqueue、closed reason/payload/aggregate；跨 aggregate race 最终收敛 authoritative MySQL。tombstone 全 false、restore 显式 event；event/日志无 ACL entries/正文。
- **exact retention delete**：最多 256 个排序 Chunk UID、逐点 mapping/retrieve/full UID+Project compare、wait delete/absent verify；partial/duplicate/crash/retry/collision。静态/runtime guard 禁止 collection/project/artifact filter delete、禁止清空 collection；测试只用 synthetic UID，不执行真实 retention apply。
- **reconciliation**：全部九种 drift check；check 零写，repair 只在事务内 enqueue 新 causation，不直写 Qdrant；同 plan 幂等、变 plan 冲突、rollback 无 event、未注册 handler pending。alias mismatch/point collision fail closed且不能自动开 flag。
- **flags/API/trace**：root × write × read × knowledge API 全组合、缺失/空/非法 strict boolean、write/read 独立关闭；disabled URL 404且 query 未 embed，health 固定 Schema/零 socket/credential。search request closed filter/top-k，Project auth before provider；success snippet 有界且来自 MySQL，完整 Qdrant payload/point/physical name/model fingerprint/ACL/provider raw 不进入 API。AIRun/Stage/RetrievalTrace artifact/reference、hash/count/status/degraded 与跨项目保护覆盖。
- **init/backfill/alias/rollback**：所有 command 默认 dry-run；apply 要 actor/reason/expected target。IDF 两遍、candidate init/index、batch/delta/high-water/reconcile、staged=0、golden/shadow、write drain、atomic alias cutover、pending event resume；模拟 cutover 后新 revision，再把旧 collection delta catch-up后 rollback。alias race拒绝，旧 collection 至少七天/一轮演练且非 alias target 才可显式 retire。
- **真实 capability 与容量**：只使用 synthetic、无敏感 fixture；验证锁定 client 与目标 Qdrant named vectors/filter/index/alias，Ollama exact batch 8/16/32、冷/热 keep-alive、1024 finite vectors，reranker若未部署则验证显式 RRF degraded而不是阻塞 vector基线。以 10万/100万 chunk 合成或等比例测算回填、磁盘/内存、P50/P95/P99、Outbox lag与恢复；未经黄金门不得启用 quantization/on-disk变更。
- **数据库/依赖/回归**：SQLite 只证明串行语义；真实 MySQL 验证双 Worker claim、Artifact/Revision CAS、ACL/current change race与Outbox head。action 6 锁定 qdrant-client并通过许可证/漏洞审查；全局 `makemigrations --check --dry-run` 无漂移且没有 `knowledge.0003`。Django default/local check、py_compile、WP-101/102/103/201、knowledge API/flags/wiring/权限与相关前端 build 无新增失败。
- **安全/SSOT/VCS**：普通日志、API error、AIRun/RetrievalTrace metadata和 command output扫描无 query/title/text/snippet、principal list、payload/vector、provider raw、credential URL/header、exception/path；受控 trace/query artifact权限正确。双 SSOT YAML/current 8 keys/version/action/DEC/章节/fence一致，敏感形态/NUL/非 Markdown尾随空白为0，目标 diff check通过，Git/SVN既有用户资产完整保留。

真实 Qdrant/Ollama smoke 成功不能单独宣布 `DONE`；ACL security gold 不是可降级指标，错误项目率/deny 绕过必须为 0。reranker 可以保持未部署并以显式 RRF degraded 交付 vector 基线，但生产 read/write 只有在操作员另行批准 rollout 后才可启用；action 10 验收本身不等于 activation。

Action 8 自动化证据：mandatory filter不可放宽且scope仅可追加outer `must`；dense/lexical共用同一typed filter并固定stable alias、named vector、每路240上限、`with_vectors=false`和exact二次授权payload allowlist。Qdrant伪造Project/point/search/projection/current/status/ACL与不存在Chunk均由单次bounded MySQL权威查询fail closed，deny始终优先，未授权高分候选不影响授权后rank/RRF。240→授权top60/模态→RRF top80→reranker top20、lexical no terms、单路/双路失败、reranker timeout/重复index回落及事务内provider零调用均有定向断言；最终12/12、相关离线矩阵115/115、Qdrant client+filtered retrieval 25/25通过。结果/trace不含query、正文、ACL principal列表、Qdrant payload/vector、provider raw或异常原文；真实Qdrant/Ollama/reranker/socket/network调用为0，credential source未读取，migration/flags/API未变更，retention apply为0。

Action 9 自动化证据：root×projection-write×retrieval-read×knowledge-api门闩、strict非法配置E010/E011、health零socket、显式handler注册与disabled pending均已覆盖。safe search覆盖closed request、parser前404/401、provider前Project 403、默认runtime 503、query/trace ArtifactManifest、单stage AIRun、最终MySQL hydration/deny-first race、safe response/snippet/citation以及provider exception固定failed trace；WP-303内部seam验证公开top20与内部top80、无正文且不调用reranker。rollout覆盖dry-run零port、apply actor/reason/runtime/compatibility/alias CAS、evidence count、write/read drain、in-flight/drift/IDF/golden/shadow门槛、rollback catch-up及retire七天/演练/非alias target，两个命令默认dry-run。最终定向15/15、受影响矩阵115/115、Qdrant/projection相关117通过/1个既有条件跳过，默认/本地check零问题、local migration drift无变化、最后3文件py_compile通过；真实Qdrant/Ollama/reranker/socket/network、alias mutation、rollout/retention apply、credential读取与migration均为0，所有flags和production runtime保持关闭。

---

## 19. AI/人工开发执行协议

### 19.1 会话启动检查

每次实现会话必须先做并在工作记录中摘要：

```text
1. 读取本文版本、当前状态、相关 DEC/FR/AC/WP。
2. 检查 git status --short 和 svn status；把现有改动视为用户资产。
3. 检查目标文件、现有测试、migration、URL 和前端调用，不根据 README 单独判断。
4. 确认工作包依赖均 DONE，feature flag 和回滚点明确。
5. 写本次实施声明：WP ID、范围、非范围、影响文件、验证计划。
6. 再开始编辑。
```

禁止为了方便清理用户工作树、回退无关改动、重写已有 migration 或把 secret/本地数据加入版本控制。发现目标文件有未提交重叠改动时，先理解并尽量增量兼容；无法安全合并才询问用户。

### 19.2 单次工作边界

- 默认一次只推进一个最小可验收 WP；大型 WP 先拆子任务并更新本文台账。
- 不顺手重构无关模块；发现技术债记录到 `Deferred items`，不扩大当前权限。
- 数据模型、外部 API、Schema、Prompt、本体、关系白名单和安全策略变化必须先更新本文/ADR。
- 不以“模型应该能理解”代替枚举、Schema、权限和错误处理。
- 不以手工 smoke 成功替代失败路径、幂等和恢复测试。
- 不因 token/上下文不足省略测试或偷偷改变需求；先把状态/checkpoint 写入本文再续会话。

### 19.3 工作记录模板

每个 WP 的 `evidence` 应引用独立实施记录或在台账附简洁记录：

```markdown
#### WP-XXX 实施记录
- Objective:
- Design refs: DEC-..., FR-..., AC-...
- Started/finished:
- Files changed:
- Migrations/config:
- API/Schema/Prompt versions:
- Tests run and results:
- Security/permissions checked:
- Observability added:
- Feature flag / rollout / rollback:
- Deviations and ADR:
- Remaining risks:
- Next WP:
```

### 19.4 上下文交接包

会话结束但 WP 未完成时，不得只说“还没做完”。必须记录：

- 已完成到哪一个函数/migration/stage。
- 当前工作树和相关文件；哪些改动属于用户，哪些属于本 WP。
- 测试现状和第一个失败的精确错误。
- 已验证/排除的原因，避免下次重复调查。
- 下一步最小动作和期望结果。
- 当前阻塞需要用户提供什么、为何不能安全假设。

运行时 AI 的交接由 `AIRun.checkpoint` 完成；开发过程的交接由 WP 记录完成。二者都不能依赖聊天自动保留。

### 19.5 验证命令基线

按实际改动选择，不要求每个小 WP 都跑所有命令，但交付里必须说明取舍：

```powershell
python manage.py check
python manage.py makemigrations --check
python -m compileall apps backend
python manage.py test apps.knowledge apps.ai_orchestration
python manage.py test apps.requirement_analysis apps.ui_automation
python -m unittest <targeted modules>

cd frontend
npm run build
```

新增外部依赖的集成测试应有 Docker/fixture 标记；未配置真实服务时应 skip 并说明，不能假绿。运行 migration、回填或会写真实 Neo4j/Qdrant 的命令前必须使用测试数据库/namespace 或 `--dry-run`。

### 19.6 Code review 清单

- 是否按 project/ACL 过滤所有存储？
- 是否幂等、可取消、可恢复、可区分重试与永久失败？
- 是否保存版本/hash/证据/trace，不依赖可变名称或聊天？
- 是否存在自由 Cypher/SQL/shell/JS 执行或未校验模型输出？
- 是否会泄露 prompt、secret、cookie、DOM 敏感内容？
- 是否在事务中做慢网络调用或请求内双写多数据库？
- 是否区分业务失败、环境失败和模型/计划失败？
- 是否保持旧 API/数据迁移/feature flag 回滚？
- 是否有正向、边界、错误、安全和并发测试？
- 是否更新本文台账、ADR、API/Schema/Prompt 版本？

---

## 20. 实施顺序与进度台账

### 20.1 状态定义

- `NOT_STARTED`：依赖未完成或尚未排期。
- `READY`：依赖满足，可立即实施。
- `IN_PROGRESS`：当前唯一主工作包。
- `BLOCKED`：外部输入/权限/环境阻塞，必须记录 blocker。
- `VERIFYING`：实现完成，正在跑门槛/灰度。
- `DONE`：满足第 18.8 节 DoD。
- `DEFERRED`：经 ADR 明确不在当前版本。

默认只允许一个 `IN_PROGRESS`。需要并行时先把工作包拆成无文件/Schema 冲突的子包，分别标 owner 和合并顺序；不能让多个实现同时修改同一 migration、公共 Schema 或本体。

### 20.2 阶段总览

```mermaid
flowchart LR
    P0[阶段0 基线与评测] --> P1[阶段1 平台底座]
    P1 --> P2[阶段2 知识采集/向量]
    P2 --> P3[阶段3 Neo4j/GraphRAG]
    P3 --> P4[阶段4 需求与用例]
    P1 --> P5[阶段5 UI 图谱]
    P3 --> P5
    P4 --> P6[阶段6 语义编译/执行]
    P5 --> P6
    P6 --> P7[阶段7 探索测试]
    P2 --> P7
    P7 --> P8[阶段8 硬化/切换]
```

先做知识/图谱和可靠底座，再做生成；UI 图可与需求生成部分并行但依赖统一 Neo4j/Run；自动执行必须等业务用例 Schema 和 UI 路径稳定；探索最后建设，避免用探索 Agent 掩盖底层不可靠。

### 20.3 工作包台账

| WP | 状态 | 依赖 | 主要交付 | 关键验收 |
|---|---|---|---|---|
| `WP-000` 关键参数与基线盘点 | DONE | 无 | 回答 OPEN、环境/版本/规模、范围、VCS 和现有基线 | 环境/PAT/PIMC/P331/SynapseRT/SVN 已验证；既有失败已形成 WP-002，不把失败误记为本项目回归 |
| `WP-002` 既有基线稳定化 | DONE | WP-000 | 修复 requirement test owner fixture、2 个 UI AI 用例生成断言/行为偏差；审查 app_automation migration drift；全量重跑 | 40/40 tests、Django/migration check、Vue build 全绿；0003 为 24 个元数据 AlterField；用户现有改动保留 |
| `WP-001` 黄金 fixture 与安全基线 | DONE | WP-002 | 最小文档/Jira/Confluence/SynapseRT cassette、可控 Web fixture、ACL/prompt injection/risk 用例 | bundle 1.0.0；18 files/3 cassettes/27 security cases/8 states/10 edges；8 golden + 48 regression tests 全绿 |
| `WP-101` 新 app 与配置骨架 | DONE | WP-002 | `knowledge`、`ai_orchestration`、settings、health check、feature flags | 27 项目标测试、8 项黄金集、既有 40 项回归、Django/migration check 与 Vue build 全绿；关闭 flags 行为不变 |
| `WP-102` UID/对象存储/Outbox | DONE | WP-101 | UUIDv7、artifact manifest/storage adapter、SecretRef、Outbox dispatcher/dead letter/reconciliation 框架 | 第 4.6/18.9 节契约；最终 211 通过/1 MySQL 条件跳过，无未解释失败 |
| `WP-103` AIRun/Context/LLM Gateway | DONE | WP-101, WP-102 | Run 状态机、PromptVersion、内部 GPT adapter、可选 Claude adapter、Pydantic 输出、成本/trace | action 1～10、真实 MySQL 并发、strict provider smoke、事务化 Route activation、受影响回归与 rollout 默认关闭门槛全部通过；Route active 但生产 facade、Browser agent production caller 与全部 flags 仍关闭 |
| `WP-201` 知识模型与上传解析 | DONE | WP-102 | Source/Cursor/Artifact/Revision/Chunk/Job、上传安全、生产 MIME/parser、资源隔离、层级切片、Worker、API/flags/权限、exact-object retention | action 1～10、真实 MySQL 3/3、retention SQLite/MySQL 各 4/4、生产 MIME/OOXML、隔离 parser/资源强制/Worker E2E 与 production-factory ClamAV synthetic clean smoke 全部通过；最终 knowledge 270 通过/5 个预期跳过（275 项），flags/wiring 25/25，全部 flags 仍关闭 |
| `WP-202` Embedding/Qdrant/混合检索 | IN_PROGRESS | WP-201 | Ollama Qwen3 dense adapter、lexical-v1 sparse、collection/init、RRF/rerank/ACL | action 1～9已完成；默认关闭的独立read/write门闩、显式handler wiring、safe search/AIRun/RetrievalTrace、WP-303 top-80 seam与dry-run rollout控制面已有15/115及Qdrant/projection 117通过/1个既有条件跳过证据；真实服务、alias mutation、apply、credential读取与migration均为0。下一动作执行action 10 capability/capacity/backfill/rollback完整验收，仍不授权production activation |
| `WP-203` Confluence connector | NOT_STARTED | WP-201 | Cloud/DC adapter、范围、版本/附件/评论/ACL、增量/删除/对账 | AC-102/105 对应 cassette/沙箱测试 |
| `WP-204` Jira core connector | NOT_STARTED | WP-201 | PIMC allowlist、ID-based JQL、ADF、project metadata、changelog、links/comments/attachments | AC-102/105 对应 cassette/沙箱测试 |
| `WP-205` SynapseRT connector | NOT_STARTED | WP-204 | 只读 endpoint allowlist、suite/step/plan/cycle/run/requirement/bug 关系、license/capability probe | PIMC cassette；24,678 用例规模分页；所有写/执行/AI endpoint 拒绝测试 |
| `WP-301` Neo4j 本体与 Repository | NOT_STARTED | WP-102 | client、约束/索引 command、query templates、projection writer | 版本探测、项目隔离、幂等/timeout 测试 |
| `WP-302` 实体/关系抽取与审核 | NOT_STARTED | WP-103, WP-201, WP-301 | extraction Schema、去重/合并、证据校验、ReviewItem/撤销 | extraction_gold、AC-106 |
| `WP-303` 统一 Retrieval/Local GraphRAG | NOT_STARTED | WP-202, WP-205, WP-302 | query planner、并行召回、融合/重排、图扩展、ContextBundle | AC-201/202、检索发布门槛 |
| `WP-304` 社区摘要/Global GraphRAG | DEFERRED | WP-303 | 社区计算、snapshot 摘要、增量 stale | 只有全局洞察场景确认后启用 |
| `WP-401` 需求分析 v2 | NOT_STARTED | WP-103, WP-303 | Analysis Schema、冲突/问题、影响、checkpoint、兼容 API | AC-201/202/205/206 |
| `WP-402` CoverageMatrix 与隔离审查用例 | NOT_STARTED | WP-401 | 设计方法、用例 Schema、GPT generator/独立 GPT reviewer/修复/validator、可选 challenger | AC-203/204、testcase_gold 门槛 |
| `WP-403` 采纳/版本/前端工作台 | NOT_STARTED | WP-402 | TestCaseVersion、证据/覆盖投影、工作台和旧 API 适配 | 采纳/回滚/并发编辑/前端 build |
| `WP-501` SQL UI 图→Neo4j 迁移底座 | NOT_STARTED | WP-301 | snapshot schema、backfill dry-run、dual-write/outbox、checksum、repository flag | AC-304，旧页面图回归 |
| `WP-502` 爬取服务模块化与指纹 v2 | NOT_STARTED | WP-501, WP-001 | 拆分 page graph service、semantic snapshot、state hash、locator | AC-301/307、旧 API 兼容 |
| `WP-503` 安全有界遍历/回放/恢复 | NOT_STARTED | WP-502, WP-102 | CrawlPolicy v2、frontier、回放、安全/表单、checkpoint、覆盖 | AC-302/303/305/306 |
| `WP-504` 页面图谱 2.0 前端 | NOT_STARTED | WP-503 | 策略、实时进度、子图、覆盖、diff、审批 | 大图分页、取消/暂停/恢复 UI 测试 |
| `WP-601` TestIntentIR 与编译器 | NOT_STARTED | WP-403, WP-503, WP-303 | intent parser、联合检索、路径规划、binder、DSL/validator | AC-401/402/403、binding_gold |
| `WP-602` 隔离 Playwright Worker | NOT_STARTED | WP-601 | browser queue、context、执行 DSL、oracles、trace/artifacts、失败分类 | AC-404/405/407、故障注入 |
| `WP-603` 有限自愈与执行前端 | NOT_STARTED | WP-602 | repair pipeline/proposal、计划审核/证据报告、运行回流 | AC-406，自愈发布门槛 |
| `WP-701` Exploration Charter/策略 | NOT_STARTED | WP-402, WP-503, WP-602 | campaign、charter、安全审批、覆盖评分/预算 | AC-501/502 |
| `WP-702` Oracles/Finding/重放最小化 | NOT_STARTED | WP-701 | page/network/invariant/a11y oracle、签名、replay/delta debug | AC-503/504/505/506 |
| `WP-703` Jira 缺陷草稿/回流 UI | NOT_STARTED | WP-204, WP-702 | Finding 审核、Jira draft/publish、图风险回流 | 权限/幂等/重复/审批测试 |
| `WP-801` 安全硬化 | NOT_STARTED | WP-603, WP-703 | Vault/secret 迁移、DLP、SSRF/网络策略、审计、安全扫描 | security_gold 100%，AC-603 |
| `WP-802` 可观测性与 SLO | NOT_STARTED | WP-103, WP-503, WP-602 | OTel、metrics/dashboard/alerts、成本和 projection lag | AC-604、故障演练 |
| `WP-803` 全量评测/容量/灾备 | NOT_STARTED | WP-801, WP-802 | 黄金集门槛、load/soak、backup/restore、runbook | 第 16/17 节门槛、AC-605 |
| `WP-804` 灰度与 Neo4j 读切换 | NOT_STARTED | WP-803 | shadow/灰度、SQL/Neo4j 对账、flag 切换、回滚演练 | AC-606、观察期无关键回退 |

### 20.4 里程碑与可用版本

- **M0 基线就绪**：WP-000、WP-002、WP-001。先固定并修复既有基线，再建立黄金 fixture；没有它不能用“AI 看起来不错”判定成功。
- **M1 知识搜索可用**：WP-101～205。用户能接入来源、检索并打开证据；尚不自动生成正式用例。
- **M2 GraphRAG + 用例可用**：WP-301～403。用户能分析、审查、采纳有证据用例。
- **M3 UI 图谱可用**：WP-501～504。用户能安全爬取、看覆盖/差异、Neo4j 路径可重放。
- **M4 自动执行可用**：WP-601～603。高置信计划可自动执行，低置信明确阻塞。
- **M5 探索可用**：WP-701～703。探索发现可重放、去重、形成 Jira 草稿。
- **M6 生产就绪**：WP-801～804。安全、SLO、容量、灾备和灰度门槛通过。

每个里程碑可独立演示和回滚；不得等所有功能一起上线才第一次验证。

### 20.5 当前实施记录

```yaml
design_version: 1.11.7
active_wp: WP-202
wp_status: WP-202_IN_PROGRESS
in_progress_action: WP-202_action_10_capability_capacity_rollout_acceptance
last_completed_wp: WP-201
next_ready_wp: null
implementation_started: true
parameter_discovery_started: false
last_updated: 2026-08-04T14:17:46+08:00
owner: root + user
blockers: []
git_branch: all_dev
vcs_snapshot:
  at: 2026-08-04T14:17:46+08:00
  operation: create_branch_and_commit_current_code_snapshot
  commit_message: "AI全链路开发"
  included_scope: source_configuration_examples_migrations_tests_frontend_source_and_project_docs
  excluded_scope: credentials_local_environment_runtime_logs_database_downloads_backups_ide_agent_metadata_and_non_code_binary_assets
latest_action:
  at: 2026-08-04T13:29:25+08:00
  id: WP-202_action_9_flags_rollout_search_surface_completed
  scope: "独立read/write门闩、显式handler wiring、safe search/AIRun/RetrievalTrace、WP-303 top-80 seam和dry-run rollout控制面"
  external_calls: none_fake_and_injected_runtime_only
  credential_sources_read: false
  product_code_changed: true_flags_wiring_search_rollout_commands_and_tests
  schema_migration_or_feature_flag_changed: true_secondary_flags_only_no_schema_or_migration
  dependency_changed: false
  business_api_changed: true_safe_search_route_default_disabled
  product_tests_rerun: true_offline_targeted_and_related_only
  service_or_environment_probes_repeated: false
  validation:
    state_and_design_full_read: completed_utf8_to_eof
    opening_git_svn_status_entries: "66_82"
    final_git_svn_status_entries: "66_82"
    git_svn_conflicts: "0_0"
    existing_user_assets_preserved: true
    action_targeted_tests: 15_passed
    affected_matrix: 115_passed
    qdrant_projection_matrix: 117_passed_1_expected_skip
    django_default_and_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    final_changed_python_files_py_compile: 3_passed
    real_qdrant_ollama_reranker_socket_network_calls: 0
    alias_mutations_and_real_rollout_apply: "0_0"
    retention_apply_calls: 0
    migration_created: false
    preexisting_design_historical_yaml_parse_limitation: unclosed_quoted_scalar_preserved_outside_action_9
wp_202_action_1:
  completed_at: 2026-08-03T11:41:52+08:00
  status: static_boundary_inventory_completed
  design_version: 1.10.14
  implementation_surface:
    embedding_package_python_files: 1_init_only
    retrieval_package_python_files: 1_init_only
    qdrant_client_dependency: absent
    qdrant_client_imports: 0
    qdrant_settings_keys: 0
    dense_embedding_adapter: absent
    lexical_sparse_encoder: absent
    reranker_adapter: absent
    collection_init_alias_backfill_command: absent
    qdrant_projection_handler: absent
    qdrant_projection_reconciler: absent
    qdrant_celery_tasks: 0
    knowledge_search_routes: 0
    retrieval_gold_files: 0
    hybrid_retrieval_secondary_flag: absent
    qdrant_root_flag: present_default_false
  reusable_foundations:
    declared_runtime_libraries: [ollama_0_6_1, httpx_0_28_1, numpy_1_26_4]
    stable_project_identity: Project_UUIDv7
    immutable_chunk_identity: sha256_hex_64
    chunk_payload_sources: [KnowledgeChunk, KnowledgeArtifact, ArtifactRevision, KnowledgeSource]
    acl_source: hashed_principal_allow_deny_snapshot_on_artifact
    current_revision_pointer: present
    projection_event: knowledge.revision_chunks_ready
    projection_schema: knowledge-revision-chunks-ready/1.0
    projection_payload: uid_hash_count_and_processing_versions_only
    explicit_handler_registry: present_no_global_registration
    explicit_reconciler_registry: present_no_global_registration
    latest_knowledge_migration: knowledge.0002_wp201_core
    next_knowledge_migration: knowledge.0003
    revision_projection_states_reserved: [indexing, ready, degraded]
  exact_design_gaps:
    wp_202_vs_wp_303_scope: unresolved
    sha256_chunk_uid_to_qdrant_point_id: unresolved
    physical_collection_alias_and_compatibility_identity: unresolved
    dense_document_query_wire_batch_timeout_retry_cache: unresolved
    lexical_hash_space_tokenization_idf_collision_and_golden: unresolved
    payload_project_uid_acl_allow_deny_current_tombstone_schema: unresolved
    acl_principal_hash_derivation_and_fail_closed_filter: unresolved
    acl_current_revision_tombstone_projection_events: absent
    revision_projection_state_transitions_and_crash_order: unresolved
    outbox_idempotency_batch_resume_reconciliation: unresolved
    independent_projection_write_and_retrieval_read_latches: unresolved
    rrf_reranker_degraded_contract: unresolved
    init_backfill_alias_cutover_rollback_and_retention_delete: unresolved
    dependency_license_version_and_specialized_test_matrix: unresolved
  boundaries:
    product_code_schema_migration_dependency_or_configuration_changed: false
    product_tests_rerun: false_read_only_action
    local_migration_state_read_only: true
    external_calls_or_service_probes: 0
    qdrant_ollama_or_reranker_started_or_called: false
    credential_sources_read: false
    feature_flags_changed_or_enabled: false
    wp_202_product_implementation_started: false
  next_action:
    id: WP-202_action_2_exact_design_gate
    design_only: true
    required_sections: [4.9, 18.12, 21.2.3]
    required_decision: DEC-019
    implementation_before_acceptance: forbidden
  document_validation:
    checked_at: 2026-08-03T11:47:38+08:00
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    current_8_keys_match: true
    current_state_expected: WP-202_IN_PROGRESS_action_2_design_gate
    action_1_evidence_present_in_both: true
    design_numbered_sections: 25_unique
    design_section_20_5_count: 1
    markdown_fences: state_6_design_130_balanced
    version_1_10_14_record_rows: 1
    dec_019_index_and_detail: 0_0_expected_next_action
    targeted_sensitive_shapes: 0
    nul_and_non_markdown_trailing_whitespace: 0_0
    target_git_diff_check: passed_line_ending_warnings_only
    final_git_svn_status_entries: "65_81"
    final_git_svn_conflicts: "0_0"
wp_202_action_2:
  completed_at: 2026-08-03T14:34:15+08:00
  status: exact_design_gate_completed
  design_version: 1.11.0
  accepted_decision: DEC-019
  precise_sections: [4.9, 18.12, 21.2.3]
  synchronized_sections: [5.5, 7, 13.3, 15.2, 15.3, 15.5, 20.3, 20.5, 21.4]
  scope_boundary:
    wp_202: dense_sparse_projection_filtered_vector_retrieval_rrf_optional_reranker
    wp_303: query_planning_exact_and_graph_recall_final_fusion_context_bundle
  exact_contracts:
    point_identity: chunk_sha256_uuid8_v1_with_full_uid_collision_guard
    stable_alias: testhub_knowledge_active
    physical_collection: full_compatibility_hash_plus_six_digit_build
    payload_schema: knowledge_qdrant_point_1_0_closed
    dense: fixed_document_query_input_ollama_wire_batch_timeout_retry_cache
    lexical: unicode_15_0_0_sha256_u32_frozen_idf_bm25_golden
    authorization: mysql_project_then_qdrant_mandatory_filter_then_mysql_acl_current_recheck
    projection: outbox_staged_ready_derived_resume_reconciliation
    rollout: dry_run_backfill_shadow_golden_atomic_alias_cutover_and_catchup_rollback
    secondary_latches: independent_projection_write_and_retrieval_read_under_qdrant_root
  migration:
    knowledge_0003_required: false
    chunk_qdrant_point_id_field: forbidden
  boundaries:
    product_code_or_tests_changed: false
    dependency_installed: false
    migration_generated_or_applied: false
    qdrant_ollama_reranker_started_or_probed: false
    feature_flags_changed_or_enabled: false
    retention_apply_calls: 0
    credential_sources_read: false
  next_action:
    id: WP-202_action_3_contracts
    scope: pure_contracts_closed_sets_point_config_payload_acl_rrf_lexical_exact_golden
    external_calls_allowed: false
    dependency_or_migration_allowed: false
  document_validation:
    checked_at: 2026-08-03T14:34:15+08:00
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    current_8_keys_match: true
    current_state_expected: WP-202_IN_PROGRESS_action_3_contracts
    design_numbered_sections: 25_unique
    design_section_20_5_count: 1
    markdown_fences: state_6_design_142_balanced
    dec_019_index_and_detail: "1_1"
    version_1_11_0_record_rows: 1
    targeted_sensitive_shapes: 0
    nul_and_non_markdown_trailing_whitespace: "0_0"
    target_git_diff_check: passed
    opening_git_svn_status_entries: "65_81"
    final_git_svn_status_entries: "65_81"
    opening_final_status_digests_match: true
    final_git_svn_conflicts: "0_0"
    product_tests_rerun: false_design_only_action
wp_202_action_3:
  completed_at: 2026-08-03T15:38:11+08:00
  status: pure_retrieval_contracts_completed
  design_version: 1.11.1
  implementation:
    pure_contract_modules: [contracts, lexical_primitives, rrf]
    exact_synthetic_golden_fixtures: 1
    point_identity_and_collision: chunk_sha256_uuid8_v1_injected_mapper_fail_closed
    compatibility_and_name: strict_canonical_full_hash_stable_alias_six_digit_build
    payload: knowledge_qdrant_point_1_0_37_fields_extra_forbid
    point_projection_hash: canonical_final_payload_excluding_self
    acl_filter: project_scoped_hashes_project_and_everyone_required_deny_first
    lexical: frozen_idf_sha256_u32be_bm25_fsum_single_binary32_round
    rrf: mysql_authorized_ranks_k60_deterministic_tie_break
    full_lexical_tokenizer_encoder: deferred_to_action_5
  validation:
    action_targeted_tests: 36_passed
    affected_combined_tests: 77_passed
    affected_combined_breakdown: [36_retrieval, 26_knowledge_contracts, 15_chunker]
    django_default_check: passed_zero_issues
    django_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    default_migration_drift: no_changes_detected_with_unavailable_history_connection_warning
    py_compile_files: 5_passed
    pure_import_ast_boundary: passed
    initial_runner_mismatch: standard_unittest_runner_missing_django_settings
    corrected_runner: django_test_runner_77_passed
  boundaries:
    django_model_schema_or_migration_changed: false
    dependency_installed: false
    settings_flags_api_or_handler_changed: false
    qdrant_ollama_reranker_started_probed_or_called: false
    provider_or_external_network_calls: 0
    database_reads_or_writes: 0
    default_database_connection_attempt_warning: 1_no_write
    scanner_smoke_repeated: false
    real_business_documents_read: 0
    credential_sources_read: false
    feature_flags_changed_or_enabled: false
    retention_apply_calls: 0
  next_action:
    id: WP-202_action_4_dense_adapter
    scope: provider_neutral_dense_ollama_fake_cache_timeout_retry_finite_dimension
    injected_transport_only: true
    real_model_or_network_calls_allowed: false
    qdrant_dependency_or_migration_allowed: false
  document_validation:
    checked_at: 2026-08-03T15:38:11+08:00
    current_state_expected: WP-202_IN_PROGRESS_action_4_dense_adapter
    current_8_keys_match: true
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    design_numbered_sections: 25_unique
    design_section_20_5_count: 1
    markdown_fences: state_6_design_142_balanced
    dec_019_index_and_detail: "1_1"
    version_1_11_1_record_rows: 1
    sensitive_literal_private_key_jwt_credential_url_shapes: 0
    nul_and_non_markdown_trailing_whitespace: "0_0"
    target_git_diff_check: passed_line_ending_warnings_only
    opening_git_svn_status_entries: "65_81"
    final_git_svn_status_entries: "65_81"
    opening_final_status_digests_match: true
    final_git_svn_conflicts: "0_0"
wp_202_action_4:
  completed_at: 2026-08-03T16:09:58+08:00
  status: dense_adapter_completed
  design_version: 1.11.2
  implementation:
    pure_modules: [contracts, ollama_injected_adapter, deterministic_fake, cache_service]
    dense_inputs: dense_document_v1_and_dense_query_v1_exact_utf8_sha256
    provider_neutral_values: strict_frozen_extra_forbid_request_result_input_vector_cache_error
    ollama_wire: post_api_embed_model_ordered_input_truncate_false_keep_alive_30m
    trusted_endpoint: loopback_http_or_allowlisted_non_loopback_https_no_redirect
    batch: default_16_valid_1_to_32_no_implicit_split
    timeout_seconds: connect_5_write_10_read_120_pool_5_batch_deadline_180
    retry: attempts_3_connect_read_408_429_502_503_504_only
    retry_after: valid_ascii_0_to_2_overrides_local_0_25_or_1_0_no_jitter
    response: exact_count_1024_plain_number_finite_binary32_nonzero_norm
    vector_hash: ordered_ieee754_binary32_little_endian_sha256
    cache_key_schema: dense_embedding_cache_key_1_0_eight_field_canonical_sha256
    dense_compatibility_schema: dense_vector_compatibility_1_0
    cache_value: vector_binary_hash_created_expiry_compatibility_only_max_7_days
    cache_behavior: full_hit_zero_transport_failure_not_cached_unavailable_fail_open
    safe_error_codes: 11_exact
    exact_synthetic_golden_fixtures: 1
  validation:
    test_first_missing_export_failure_observed: true_not_passing_evidence
    action_targeted_tests: 20_passed
    affected_combined_tests: 97_passed_before_later_local_tokenizer_cache_absence
    affected_combined_breakdown: [20_dense, 36_retrieval, 26_knowledge_contracts, 15_chunker]
    final_action_targeted_rerun: 20_passed
    final_non_tokenizer_combined_rerun: 82_passed
    final_hierarchical_rerun: 15_failed_capability_mismatch_verified_cache_artifact_absent
    action_4_changed_hierarchical_or_tiktoken_files: false
    external_vocabulary_fetch_attempted: false
    django_default_check: passed_zero_issues
    django_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    py_compile_files: 6_passed
    pure_import_ast_boundary: 5_files_no_django_qdrant_http_client_network_settings_or_logging_import
    action_python_trailing_whitespace_nul_over_119: "0_0_0"
    fixture_trailing_whitespace_nul: "0_0"
  boundaries:
    django_model_schema_or_migration_changed: false
    dependency_installed: false
    settings_flags_api_or_handler_changed: false
    qdrant_ollama_reranker_started_probed_or_called: false
    real_provider_or_external_network_requests: 0
    database_reads_or_writes: 0
    scanner_smoke_repeated: false
    real_business_documents_read: 0
    credential_sources_read: false
    feature_flags_changed_or_enabled: false
    retention_apply_calls: 0
    add_commit_push_revert_cleanup_calls: 0
  next_action:
    id: WP-202_action_5_lexical_encoder
    scope: lexical_v1_full_tokenizer_encoder_unicode_gate_frozen_idf_exact_collision_golden
    qdrant_or_external_calls_allowed: false
    dependency_or_migration_allowed: false
  document_validation:
    checked_at: 2026-08-03T16:18:50+08:00
    current_state_expected: WP-202_IN_PROGRESS_action_5_lexical_encoder
    current_8_keys_match: true
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    design_numbered_sections: 25_unique
    design_section_20_5_count: 1
    markdown_fences: state_6_design_142_balanced
    dec_019_index_and_detail: "1_1"
    version_1_11_2_record_rows: 1
    sensitive_literal_private_key_jwt_credential_url_shapes: 0
    nul_and_non_markdown_trailing_whitespace: "0_0"
    target_git_diff_check: passed_line_ending_warnings_only
    opening_git_svn_status_entries: "65_81"
    final_git_svn_status_entries: "65_81"
    opening_final_status_digests_match: true
    final_git_svn_conflicts: "0_0"
wp_202_action_5:
  completed_at: 2026-08-03T17:34:11+08:00
  status: lexical_encoder_completed
  design_version: 1.11.3
  implementation:
    encoder: lexical_v1_complete_tokenizer_document_query_sparse_encoder
    unicode_gate: Unicode_15_0_0_fail_closed_explicit_binding
    inputs: untagged_document_and_query_plain_unicode
    tokenization: CJK_unigram_bigram_ASCII_identifier_components_other_Unicode_L_N
    safety: oversize_token_skip_with_counter_no_raw_token_logging
    idf: post_hash_frozen_snapshot_builder
    sparse: sorted_u32_indices_math_fsum_single_binary32_round
    synthetic_unicode_binding: offline_tests_only_not_production_capability_evidence
  validation:
    action_targeted_tests: 22_passed
    affected_combined_tests: 104_passed
    affected_combined_breakdown: [22_lexical_encoder, 20_dense, 36_retrieval_contracts, 26_knowledge_contracts]
    django_default_and_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    py_compile_files: 6_passed
    pure_import_boundary: passed
    hierarchical_chunker_rerun: not_repeated_existing_verified_vocabulary_artifact_absent
  boundaries:
    qdrant_dependency_or_service_calls: 0
    migration_settings_flags_api_or_outbox_handler_changed: false
    real_business_documents_or_credentials_read: 0
    retention_apply_calls: 0
  next_action:
    id: WP-202_action_6_qdrant_client
    scope: dependency_audit_typed_client_collection_alias_index_init_check_default_dry_run
wp_202_action_6:
  completed_at: 2026-08-04T09:23:13+08:00
  status: qdrant_client_and_collection_governance_completed
  design_version: 1.11.4
  dependency_audit:
    direct: qdrant_client_1_18_0
    direct_license: Apache_2_0
    direct_wheel_sha256: 093aa8cf8a420ee3ad2a68b007e1378d7992b2600e0b53c193fc172674f659cd
    new_transitive_locks: [grpcio_1_83_0, h2_4_4_1, hpack_4_2_0, hyperframe_6_1_0]
    new_transitive_licenses: [Apache_2_0, MIT]
    python_3_11_compatible: true
    osv_known_vulnerabilities_direct_and_new_transitives: 0
    pip_check: passed_no_broken_requirements
  implementation:
    module: apps.knowledge.retrieval.qdrant
    command: initialize_knowledge_vector_collection
    sdk_runtime_gate: exact_qdrant_client_1_18_0
    endpoint: loopback_HTTP_or_allowlisted_non_loopback_HTTPS_redacted
    client_role: admin_only_not_business_retrieval
    mandatory_acl_filter: qdrant_typed_models_exact_provider_neutral_serialization
    named_vectors: dense_1024_Cosine_and_lexical_sparse
    payload_indexes: 23_exact_keyword_bool_integer_datetime
    init: idempotent_physical_collection_and_indexes_only
    alias: stable_alias_read_only_expected_target_check_no_mutation_surface
    command_default: offline_dry_run
    apply_gate: explicit_apply_actor_reason_expected_compatibility_and_alias
  validation:
    first_targeted_run: 13_passed_1_test_golden_hash_constant_failed
    corrected_root_cause: test_only_expected_canonical_hash
    final_action_targeted_tests: 14_passed
    affected_combined_tests: 118_passed
    django_default_and_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    py_compile_files: 3_passed
    default_dry_run: passed_payload_indexes_23_alias_mutations_0
    target_diff_check: passed_line_ending_warning_only
    file_hygiene_nul_trailing_over_119: "0_0_0"
    final_git_svn_status_entries: "66_82"
    final_git_svn_conflicts: "0_0"
    existing_user_assets_preserved: true
  boundaries:
    qdrant_service_started_connected_or_probed: false
    qdrant_service_requests: 0
    alias_mutations: 0
    collection_apply_or_live_check_calls: 0
    dependency_metadata_reads: PyPI_and_OSV_only
    credential_sources_read: false
    database_reads_or_writes: 0
    django_model_schema_migration_settings_flags_api_or_outbox_handler_changed: false
    real_business_documents_or_retention_apply: 0
  next_action:
    id: WP-202_action_7_projection_handler
    scope: fake_qdrant_embedding_outbox_batch_resume_staged_ready_artifact_events_state_cas_reconciliation
    real_qdrant_ollama_or_reranker_calls_allowed: false
    feature_flag_enablement_allowed: false
wp_202_action_7:
  completed_at: 2026-08-04T10:19:19+08:00
  status: projection_handler_and_reconciliation_completed
  design_version: 1.11.5
  implementation:
    modules: [apps.knowledge.projections.qdrant, apps.knowledge.projections.qdrant_reconciliation]
    registration: explicit_registry_injection_no_import_time_global_handler
    qdrant_port: exact_point_only_deterministic_in_memory_fake
    state_and_locking: chunks_ready_or_explicit_degraded_requeue_to_indexing_to_ready_Artifact_then_Revision
    projection_batch_and_dense_sub_batch: "64_16"
    resume_and_unknown_outcome: exact_retrieve_payload_vector_hash_verify_before_retry
    writes: staged_false_wait_true_then_ready_authoritative_current_acl_status
    artifact_event: closed_payload_authoritative_acl_current_tombstone_restore
    exact_delete: sorted_chunk_uids_max_256_wait_true_verify_absent_no_filter_delete
    qdrant_drift_types: [missing_point, unexpected_point, payload_mismatch, vector_mismatch, current_mismatch, acl_mismatch, staged_orphan, alias_mismatch, point_id_collision]
    reconciliation_repair: transaction_required_standard_outbox_event_only
    error_evidence: closed_code_and_sha256_digest_only
    sdk_constructor: inert_check_compatibility_false_explicit_inspect_init
  validation:
    action_targeted_tests: 11_passed
    affected_combined_tests: 215_passed_2_existing_conditional_skipped
    action_6_qdrant_client_recheck: 14_passed
    django_default_and_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    py_compile_files: 6_passed
    file_hygiene_and_sensitive_shapes: passed_zero_findings
    full_knowledge_baseline: 358_passed_5_skipped_15_existing_tiktoken_capability_mismatch
  boundaries:
    external_calls_in_mysql_transaction: 0
    real_qdrant_ollama_or_reranker_handler_calls: 0
    unintended_pre_fix_loopback_sdk_compatibility_attempts: 1_failed_no_credential
    post_fix_implicit_sdk_compatibility_attempts: 0
    qdrant_service_started: false
    alias_mutations_or_collection_live_apply: 0
    credential_sources_or_real_business_documents_read: 0
    schema_migration_settings_flags_or_business_api_changed: false
    knowledge_0003_or_chunk_projection_fields: false
    retention_apply_calls: 0
  next_action:
    id: WP-202_action_8_filtered_retrieval
    scope: filtered_dense_sparse_read_mysql_reauthorization_rrf_optional_reranker_degraded_trace
    business_search_api_allowed: false
    real_qdrant_ollama_or_reranker_calls_allowed: false
    feature_flag_enablement_allowed: false
wp_202_action_8:
  completed_at: 2026-08-04T11:26:10+08:00
  status: filtered_retrieval_completed
  design_version: 1.11.6
  implementation:
    modules: [apps.knowledge.retrieval.filtered, apps.knowledge.retrieval.reranker, apps.knowledge.retrieval.vector]
    qdrant_reader: provider_neutral_port_plus_typed_sdk_reader_with_stable_alias
    mandatory_filter: exact_shared_acl_filter_outer_must_scope_only_no_free_json
    modality_reads: dense_named_vector_and_lexical_named_vector_prefetch_max_240_each
    payload_surface: exact_secondary_authorization_allowlist_without_text_title_path_or_acl_arrays
    concurrency: dense_and_lexical_branches_parallel_outside_database_transaction
    mysql_authorization: one_bounded_select_related_query_authoritative_deny_first_no_n_plus_one
    authorized_ranking: score_desc_chunk_uid_asc_top_60_per_modality_then_existing_rrf_k_60
    reranker: optional_authorized_rrf_top_80_to_top_20_with_exact_full_rrf_fallback
    dual_failure: fixed_retrieval_unavailable_without_mysql_semantic_fallback
    result_and_trace: safe_uids_hashes_counts_latencies_closed_codes_without_query_or_provider_raw
    sdk_query_evidence: injected_AsyncMock_only_no_real_request
  validation:
    action_targeted_tests: 12_passed
    qdrant_client_plus_filtered_retrieval_tests: 25_passed
    action_3_through_8_related_offline_tests: 115_passed
    django_default_and_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    py_compile_files: 5_passed
    file_hygiene_nul_trailing_over_100: "0_0_0"
    forbidden_core_imports_socket_http_settings_logging: 0
    current_state_and_design_checkpoint_prefix_yaml: parsed_7_keys_consistent
    preexisting_design_historical_yaml_parse_limitation: unclosed_quoted_scalar_preserved_outside_action_8
    final_git_svn_status_entries: "66_82"
    final_git_svn_conflicts: "0_0"
    existing_user_assets_preserved: true
  boundaries:
    real_qdrant_calls: 0
    real_ollama_calls: 0
    real_reranker_calls: 0
    socket_or_network_calls: 0
    credential_sources_or_real_business_documents_read: 0
    qdrant_service_started_or_alias_mutated: false
    schema_migration_settings_flags_or_business_api_changed: false
    knowledge_0003_created: false
    retention_apply_calls: 0
    parameter_discovery_started: false
  next_action:
    id: WP-202_action_9_flags_rollout_search_surface
    scope: independent_read_write_flags_backfill_shadow_cutover_rollback_safe_search_api_airun_trace_wp303_seam
    flags_default_enabled: false
    real_rollout_or_retention_apply_allowed: false
    real_qdrant_ollama_or_reranker_calls_allowed: false
wp_202_action_9:
  completed_at: 2026-08-04T13:29:25+08:00
  status: flags_rollout_search_surface_completed
  design_version: 1.11.7
  recovery:
    state_and_design_read_to_eof: true
    opening_git_and_svn_status_entries: "66_82"
    final_git_and_svn_status_entries: "66_82"
    git_and_svn_conflicts: "0_0"
    existing_user_assets_preserved: true
    environment_probes_intentionally_repeated: false
  implementation:
    secondary_flags: QDRANT_PROJECTION_V1_WRITE_and_HYBRID_RETRIEVAL_V2_READ_strict_default_false
    configuration_checks: ai_platform_E010_and_E011_without_raw_value
    health_surface: secondary_latch_configuration_state_only_zero_provider_probe
    projection_wiring: explicit_flag_gated_registration_no_import_or_startup_registration
    search_api: POST_api_knowledge_search_strict_closed_request_and_safe_response
    request_order: flags_authentication_body_project_authorization_runtime_query_artifact_retrieval_mysql_hydration_trace
    search_runtime: explicit_resolver_default_none_fail_closed
    governed_records: query_ArtifactManifest_single_stage_query_planning_AIRun_and_RetrievalTrace
    final_hydration: authoritative_mysql_project_source_artifact_revision_chunk_acl_current_ready_recheck
    wp_303_seam: authorized_text_free_rrf_candidates_max_80_without_reranker
    rollout_control: provider_neutral_backfill_shadow_cutover_rollback_retire_with_CAS_and_evidence_gates
    rollout_commands: backfill_and_manage_rollout_default_dry_run
    rollout_runtime: explicit_port_resolver_default_none_fail_closed
  validation:
    action_targeted_tests: 15_passed
    affected_matrix: 115_passed
    qdrant_projection_matrix: 117_passed_1_expected_skip
    django_default_and_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    final_changed_python_files_py_compile: 3_passed
    fixed_rejection_paths: disabled_404_unauthenticated_401_unauthorized_403_runtime_503
    preexisting_design_historical_yaml_parse_limitation: unclosed_quoted_scalar_preserved_outside_action_9
  boundaries:
    real_qdrant_calls: 0
    real_ollama_calls: 0
    real_reranker_calls: 0
    socket_or_network_calls: 0
    alias_mutations: 0
    real_rollout_apply: 0
    credential_sources_read: false
    knowledge_0003_created: false
    migration_created: false
    retention_apply_calls: 0
    parameter_discovery_started: false
    production_search_or_rollout_runtime_registered: false
  next_action:
    id: WP-202_action_10_capability_capacity_rollout_acceptance
    scope: full_specialized_matrix_real_mysql_synthetic_qdrant_ollama_capability_capacity_backfill_rollback_regression
    production_flag_enablement_allowed: false
    rollout_authorization_required: true
wp_201_inventory:
  existing_knowledge_models: [ProjectionAggregateCursor, ProjectionOutboxEvent, KnowledgeSource, SourceSyncCursor, KnowledgeArtifact, ArtifactRevision, KnowledgeChunk, IngestionJob]
  latest_knowledge_migration: knowledge.0002_wp201_core
  next_knowledge_migration: knowledge.0003
  source_artifact_revision_chunk_job_present: true
  knowledge_business_api_present: true
  parser_chunker_ingestion_task_present: true
  reusable_foundations: [Project_UUIDv7, ArtifactManifest_v1, Django_Storage_adapter, Projection_Outbox]
  legacy_requirement_local_path_dependency: true
  legacy_ui_upload_full_buffer_zip_xml: true
  legacy_direct_reuse_as_trusted_ingestion: false
  pdf_docx_html_xml_basics_declared: true
  production_mime_and_isolated_parser_present: true
  docling_installed: false
  clamav_installed: true_version_1_5_3
  clamav_standard_signature_database_files: 3
  production_malware_scanner_accepted: true
  product_code_or_schema_changed: true
  external_business_service_calls: false
wp_201_contract:
  accepted_decision: DEC-018
  precise_sections: [4.8, 18.11, 21.2.2]
  source_sync_cursor_in_wp_201: true_schema_only_default_inert
  manual_upload_cursor_writer: false
  revision_identity: raw_content_hash_plus_processing_profile_hash
  chunk_identity: exact_canonical_json_sha256
  upload_security: isolated_quarantine_server_mime_container_scan_fail_closed
  parser_input: verified_artifact_manifest_and_stream_only
  wp_201_normal_revision_terminal: chunks_ready
  final_transaction: revision_current_outbox_job_atomic
  planned_migration: knowledge.0002_wp201_core
  migration_created: true
  product_code_changed: true
  dependency_declarations_changed: false
  external_calls: user_authorized_package_install_and_signature_update_only_no_business_service
  document_validation:
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    current_keys_and_action_consistent: true
    current_state_expected_wp_202_ready: true
    numbered_sections: 25_unique
    section_20_5_count: 1
    markdown_fences: state_6_design_130_balanced
    dec_018_index_and_detail: 1_1
    version_1_10_13_record_rows: 1
    targeted_sensitive_shapes: 0
    target_nul_and_non_markdown_trailing_whitespace: 0_0
    production_capability_test_lines_over_119: 0
    temporary_signature_config_present: false
    scanner_smoke_gate_set_during_final_checks: false
    hardcoded_windows_amsi_scanner_in_real_smoke: false
    production_factory_used_by_real_smoke: true
    target_git_diff_check: passed_line_ending_warnings_only
wp_201_action_3:
  completed_at: 2026-07-24T15:33:02+08:00
  status: action_3_completed
  production_module: apps.knowledge.contracts
  test_module: apps.knowledge.tests_contracts
  closed_set_count: 10
  canonical_json:
    exact_plain_types_only: true
    all_floats_rejected: true
    string_and_container_subclasses_rejected: true
    invalid_unicode_and_cycles_rejected: true
    database_json_limit_bytes: 65536
  safe_values:
    strict_frozen_extra_forbid: true
    processing_profile_acl_locator_checkpoint_stats: implemented
    parsed_document_and_block: implemented
    parsed_blocks_nonempty_unique_forward_refs: true
    max_blocks_block_bytes_total_text_bytes: 200000_262144_134217728
  identity_contracts:
    revision_schema: knowledge-revision-id/1.0
    chunk_schema: knowledge-chunk-id/1.0
    chunk_set_schema: knowledge-chunk-set/1.0
    request_schema: knowledge-ingestion-request/1.0
    exact_golden_hash_vectors: 9
    empty_chunk_set_allowed: false
  validation:
    test_first_missing_module_failure_observed: true_not_passing_evidence
    targeted_local_contracts: 26_passed
    combined_knowledge_pure_regression: 58_passed
    targeted_default_contracts: 26_passed
    django_system_check_default_and_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    forbidden_production_imports: 0
    trailing_whitespace_nul_over_119: 0_0_0
    state_and_design_yaml_blocks: 2_3_parsed
    current_version_wp_status_action_consistent: true
    design_numbered_sections: 25_unique
    section_20_5_count: 1
    markdown_fences: state_6_design_130_balanced
    targeted_sensitive_shapes: 0
    target_docs_diff_check: passed_line_ending_warnings_only
    final_git_svn_status_entries: 64_80
    first_document_helper_failure: powershell_consumed_literal_markdown_backticks
    interrupted_corrected_helper_used_as_evidence: false
    corrected_chr_96_helper_rerun: passed
  boundaries:
    django_models_or_migration_created: false
    file_or_stream_read: false
    storage_scanner_parser_or_celery_called: false
    network_or_external_calls: false
    credential_sources_read: false
    feature_flags_changed: false
wp_201_action_4:
  completed_at: 2026-07-24T16:41:17+08:00
  status: action_4_completed
  design_version: 1.10.3
  recovery:
    state_and_design_read_to_eof: true
    git_and_svn_status_entries: "64_80"
    existing_user_assets_preserved: true
    environment_probes_repeated: false
  design_correction:
    revision_processing_profile_snapshot: required_strict_bounded_canonical_json
    processing_profile_hash: server_derived_from_validated_snapshot
    source_config_hash: knowledge-source-config/1.0
    external_acl_path_checkpoint_stats_hashes: server_derived_exact_formulas_fixed
    reason: hash_only_revision_cannot_recover_or_audit_receipt_policy
    scope_expansion: false
  implementation:
    public_models: [KnowledgeSource, SourceSyncCursor, KnowledgeArtifact, ArtifactRevision, KnowledgeChunk, IngestionJob]
    uuid7_primary_keys: 5_plus_sha256_chunk_uid
    server_derived_hashes_and_identities: true
    cross_project_state_manifest_profile_and_lease_guards: true
    ordinary_save_queryset_and_bulk_bypass_guards: true
    revision_write_once: true
    chunk_fully_immutable_and_delete_protected: true
    qdrant_point_id_present: false
  files:
    support: apps/knowledge/model_support.py
    models: apps/knowledge/knowledge_models.py
    public_surface: apps/knowledge/models.py
    migration: apps/knowledge/migrations/0002_wp201_core.py
    model_tests: apps/knowledge/tests_wp201_models.py
    migration_tests: apps/knowledge/tests_wp201_migrations.py
  migration:
    dependencies: [knowledge.0001_initial, projects.0005_project_uid_constraints, core.0004_secret_ref, AUTH_USER_MODEL]
    create_models: 6
    current_revision_add_fields: 1
    add_indexes: 11
    add_constraints: 53
    runpython_runsql_seed_legacy_or_io: 0
    forward_reverse_round_trip: passed
  validation:
    test_first_missing_import_and_migration: observed_not_passing_evidence
    model_targeted: 13_passed
    migration_targeted: 3_passed
    combined_targeted: 16_passed
    affected_knowledge_regression: 146_passed_1_expected_sqlite_mysql_concurrency_skip
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 6_files_passed
    action_trailing_whitespace_nul_long_non_generated: 0_0_0
    migration_ast_boundary: create_6_add_current_revision_1_index_constraint_only
    pre_document_yaml_blocks: state_2_design_3_parsed
    pre_document_sections_and_fences: sections_25_section_20_5_1_fences_6_130_balanced
    pre_document_sensitive_shapes: 0
    first_sensitive_helper_failure: multiline_whitespace_created_false_positives_not_evidence
    second_sensitive_helper_failure: optional_quote_matched_identifiers_not_evidence
    first_post_document_helper_failure: powershell_stdin_non_ascii_literal_false_negative_not_evidence
    corrected_ascii_post_document_helper: passed
    second_post_document_helper_failure: bare_yaml_64_80_parsed_as_integer_not_evidence
    final_document_yaml_blocks: state_2_design_3_parsed
    final_document_sections_and_fences: sections_25_section_20_5_1_fences_6_130_balanced
    final_document_sensitive_shapes: 0
    final_git_svn_status_entries: "64_80"
    final_status_checked_at: 2026-07-24T16:49:36+08:00
  boundaries:
    ingestion_state_machine_upload_scanner_parser_chunker_api: forbidden
    database_or_external_calls: none
    credential_sources_read: false
    feature_flags_changed: false
wp_201_action_5:
  completed_at: 2026-07-25T12:12:08+08:00
  status: action_5_completed
  design_version: 1.10.4
  recovery:
    state_and_design_read_to_eof: true
    opening_git_and_svn_status_entries: "64_80"
    existing_user_assets_preserved: true
    environment_probes_repeated: false
  implementation:
    package: apps.knowledge.ingestion
    production_module: apps.knowledge.ingestion.state_machine
    test_module: apps.knowledge.tests_ingestion_state_machine
    lock_order: artifact_revision_job
    expected_version_cas_on_control_writes: true
    claim_due_queued_or_retry_wait_only: true
    lease_token: random_uuid4
    heartbeat_states: [running, pause_requested, cancel_requested]
    checkpoint_and_stats: strict_server_normalized_and_hashed
    stage_progression: same_or_one_step_forward_completed_reserved
    pause_cancel_safe_checkpoint: true
    retry_backoff: deterministic_bounded_no_transaction_sleep
    watchdog: expired_only_retry_or_dead_letter
    requeue: failed_or_dead_letter_active_actor_and_reason_only
    stale_worker_writes_rejected: true
    final_completed_succeeded_commit: reserved_for_action_9
  validation:
    test_first_missing_package_failure: observed_not_passing_evidence
    targeted_state_machine: 10_passed
    contracts_models_state_machine_regression: 49_passed
    full_knowledge_regression: 183_passed_1_expected_sqlite_mysql_concurrency_skip
    default_test_database_attempt: mysql_connection_refused_before_test_execution_not_product_evidence
    local_sqlite_rerun: passed
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 3_files_passed
    action_trailing_whitespace_nul_over_119: 0_0_0
    sensitive_shapes_and_forbidden_external_imports: 0_0
    first_document_validation_helper_failure: malformed_literal_fence_regex_no_blocks_not_evidence
    corrected_chr_96_document_helper: passed
    final_document_yaml_blocks: state_2_design_3_parsed
    final_current_keys_consistent: true
    final_document_sections_and_fences: sections_25_section_20_5_1_fences_6_130_balanced
    final_document_sensitive_shapes_and_nul: 0_0
    target_docs_diff_check: passed_line_ending_warnings_only
    final_git_svn_status_entries: "64_80"
    final_status_checked_at: 2026-07-25T12:16:17+08:00
  boundaries:
    migration_or_schema_changed: false
    upload_or_file_stream_read: false
    storage_scanner_mime_parser_chunker_celery_calls: 0
    network_or_external_calls: none
    credential_sources_read: false
    business_api_or_feature_flags_changed: false
wp_201_action_6:
  completed_at: 2026-07-25T14:20:00+08:00
  status: action_6_completed
  design_version: 1.10.5
  files:
    production_module: apps.knowledge.ingestion.upload_security
    test_module: apps.knowledge.tests_ingestion_upload_security
  receipt_contract:
    fixed_chunk_bytes: 1048576
    content_length: oversized_preflight_only
    authoritative_size: server_counted
    empty_and_over_limit: rejected
    quarantine_manifest_content_type: application/octet-stream
    display_filename_only: true
    exact_canonical_object_compensation: true
    uncertain_compensation_is_explicit_error: true
  identity_and_idempotency:
    source: per_project_upload_manual_upload_singleton
    implicit_artifact: sha256_raw_content
    revision: raw_content_plus_frozen_processing_profile
    artifact_revision_job_lock_order: true
    raw_client_key_persisted: false
    idempotency_digest_only: true
    same_key_same_fingerprint_reused: true
    same_key_different_fingerprint_fixed_conflict: true
  security_and_recovery:
    registry: explicit_frozen_version_matched_no_global_instance
    capability_input: controlled_bounded_stream_only
    server_extension_mime_mapping: pdf_docx_xlsx_csv_txt_markdown_html_json_yaml_png_jpeg
    dangerous_macro_executable_double_extension: fail_closed
    mime_container_malware_failure: permanent_fixed_code_digest_only
    unavailable_exception_unknown_policy_mismatch: retry_wait
    security_validated_checkpoint_skips_rescan: true
    permanent_copy_size_hash_reverified: true
    raw_manifest_write_once: true
    raw_commit_precedes_exact_quarantine_cleanup: true
    stale_worker_commit_rejected_and_orphan_preserved: true
  validation:
    expected_test_first_missing_module: observed_not_passing_evidence
    targeted_upload_security: 12_passed
    upload_state_models_storage_regression: 56_passed
    full_knowledge_regression: 195_passed_1_expected_sqlite_mysql_concurrency_skip
    django_system_check_default_and_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    trailing_whitespace_nul_over_119: 0_0_0
    forbidden_import_unbounded_read_framework_upload_path_call: 0_0_0_0
    first_document_validation_helper_failure: overescaped_numbered_section_regex_assertion_not_evidence
    corrected_document_validation_helper: passed
    final_document_yaml_blocks: state_2_design_3_parsed
    final_current_keys_consistent: true
    final_document_sections_and_fences: sections_25_section_20_5_1_fences_6_130_balanced
    final_document_sensitive_shapes_and_nul: 0_0
    target_docs_diff_check: passed_line_ending_warnings_only
    final_git_svn_status_entries: "64_80"
    final_status_checked_at: 2026-07-25T14:32:04+08:00
  boundaries:
    controlled_in_memory_test_streams_only: true
    real_upload_storage_scanner_mime_docling_or_network_calls: 0
    parser_chunker_celery_business_api: not_implemented
    migration_schema_dependency_changes: none
    credential_sources_read: false
    feature_flags_changed: false
wp_201_action_7:
  completed_at: 2026-07-25T14:54:07+08:00
  status: action_7_completed
  design_version: 1.10.6
  files:
    production_module: apps.knowledge.ingestion.parser_registry
    test_module: apps.knowledge.tests_ingestion_parser_registry
  registry_and_routes:
    construction: explicit_frozen_versioned_no_global_production_instance
    selection: detected_mime_plus_frozen_processing_profile
    parser_input: revalidated_raw_manifest_bounded_stream_context_limits
    local_path_upload_object_storage_key_or_temp_path_exposed: false
    docling_fallback_causes: [unavailable, unsupported]
    fallback: one_same_format_hop_only
    pdf_fallback: pypdf_text_required_no_fake_ocr
    docx_xlsx_fallback: python_docx_and_spreadsheet_readonly
    deterministic_builtin_implicit_fallback: false
    image_ocr_capability: explicit_version_match_or_fail_closed
  isolation_and_output:
    parser_execution_in_database_transaction: false
    limits: [input_bytes, output_bytes, blocks, pages, wall_clock, cpu, memory, file_descriptors]
    cancellation: explicit_guard_checkpoint
    parsed_document: strict_type_mime_schema_graph_and_limits_revalidated
    third_party_exception_response_path_or_body_persisted: false
    persistence: none_in_memory_parsed_artifact_result_only
  validation:
    expected_test_first_missing_module: observed_not_passing_evidence
    targeted_parser_registry: 17_passed
    parser_upload_state_contracts_models_storage_regression: 99_passed
    full_knowledge_regression: 212_passed_1_expected_sqlite_mysql_concurrency_skip
    django_system_check_default_and_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    trailing_whitespace_nul_over_119: 0_0_0
    forbidden_import_unbounded_read_path_transaction_write: 0_0_0_0_0
    targeted_sensitive_shapes: 0
    corrected_static_scans_after_two_read_only_helper_failures: passed
    final_document_yaml_blocks: state_2_design_3_parsed
    final_current_keys_consistent: true
    final_document_sections_and_fences: sections_25_section_20_5_1_fences_6_130_balanced
    final_document_sensitive_shapes_and_nul: 0_0
    target_docs_diff_check: passed_line_ending_warnings_only
    final_git_svn_status_entries: "64_80"
    final_status_checked_at: 2026-07-25T14:58:25+08:00
  boundaries:
    deterministic_in_memory_fixture_and_fake_only: true
    real_docling_parser_storage_or_network_calls: 0
    docling_sdk_import_or_dependency_change: false
    parsed_manifest_job_revision_current_outbox_writes: 0
    hierarchical_chunker_batch_persistence_celery_business_api: not_implemented
    migration_schema_or_feature_flags_changed: false
    credential_sources_read: false
wp_201_action_8:
  completed_at: 2026-07-25T15:41:01+08:00
  status: action_8_completed
  design_version: 1.10.7
  files:
    production_module: apps.knowledge.chunking.hierarchical
    test_module: apps.knowledge.tests_hierarchical_chunker
    exact_fixture: apps.knowledge.fixtures.wp201_hierarchical_chunker_v1
  contract:
    construction: explicit_frozen_versioned_no_global_production_instance
    capability_match: chunker_tokenizer_and_dlp_versions_exact
    tokenizer: cl100k_base_tiktoken_0.12.0
    tokenizer_offline_guard: official_vocabulary_sha256_verified_before_get_encoding
    leaf_target_tokens: 400_to_800
    leaf_hard_max_tokens: 1200
    adjacent_same_unit_overlap_tokens: 80_exact
    parent_summary: deterministic_80_to_150_tokens_derived_no_llm
    semantic_units: [heading_context, list_item, paragraph, test_step, table_header_plus_row, code, comment, image_caption]
    graph: preorder_parent_before_children_contiguous_ordinals_unique_paths
    dlp_identity: source_hash_before_policy_search_hash_and_uid_after_policy
    unicode: strict_utf8_token_boundaries
    persistence: none_in_memory_chunking_result_only
  golden_fixture:
    chunks: 9
    exact_overlap_edges: 4
    exact_chunk_uids: 9
    source_normalized_result_and_chunk_set_hashes_locked: true
  validation:
    expected_test_first_missing_module: observed_not_passing_evidence
    targeted_hierarchical_chunker: 15_passed
    prior_parser_upload_state_contracts_models_storage_regression: 99_passed
    full_knowledge_regression: 227_passed_1_expected_sqlite_mysql_concurrency_skip
    django_system_check_default_and_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    pure_module_ast_no_django_llm_network_logging_or_persistence_surface: passed
    default_mysql_attempt: connection_refused_before_test_database_creation
    isolated_sqlite_rerun: passed
    final_document_yaml_blocks: state_2_design_3_parsed
    final_current_keys_consistent: true
    final_document_sections_and_fences: sections_25_section_20_5_1_fences_6_130_balanced
    final_sensitive_shapes_and_nul: 0_0
    action_trailing_whitespace_and_lines_over_119: 0_0
    target_docs_diff_check: passed_line_ending_warnings_only
    final_git_svn_status_entries: "64_80"
    final_status_checked_at: 2026-07-25T15:53:51+08:00
  boundaries:
    deterministic_fixture_and_in_memory_document_only: true
    official_tokenizer_capability_bootstrap: one_approved_head_and_one_cache_fetch
    product_parser_storage_llm_or_network_calls: 0
    credential_sources_or_real_document_content_read: false
    parsed_manifest_job_revision_chunk_current_outbox_writes: 0
    batch_persistence_reconciliation_celery_business_api: not_implemented
    migration_schema_dependency_or_feature_flags_changed: false
wp_201_action_9:
  completed_at: 2026-07-25T16:34:00+08:00
  status: action_9_completed
  design_version: 1.10.8
  files:
    production_module: apps.knowledge.ingestion.persistence
    test_module: apps.knowledge.tests_ingestion_persistence
  contract:
    inputs: strict_parsed_result_source_parsed_manifest_and_chunking_result
    parsed_document_manifest_bytes: canonical_model_dump_json_bounded_and_rehashed
    lock_order: artifact_revision_job
    batch_max_chunks: 500
    batch_atomicity: parsed_manifest_chunks_checkpoint_and_stats
    checkpoint: reference_only_manifest_uid_hash_offset_count_expected_version
    retry: exact_field_compare_idempotent_or_fixed_conflict
    chunk_identity: uid_ordinal_path_parent_text_hash_token_locator_attributes_derived
    stale_worker: version_owner_token_status_or_expiry_rejected
    final_validation: expected_count_contiguous_ordinals_all_deterministic_uids_and_set_hash
    final_atomicity: revision_chunks_ready_artifact_current_qdrant_outbox_job_succeeded
    job_stages: committed_projection_enqueued_completed
    previous_revision: retained_unchanged
    outbox_target_aggregate_event: qdrant_knowledge_revision_knowledge.revision_chunks_ready
    outbox_schema_version: knowledge-revision-chunks-ready/1.0
    outbox_schema_correction: namespaced_wp102_model_and_db_contract_without_migration
    outbox_payload: approved_uids_hashes_count_and_processing_versions_only
    outbox_handler: unregistered_pending
    neo4j_events: 0
    reconciliation: read_only_fixed_issue_codes_and_longest_exact_prefix_resume_offset
  rollback:
    count_or_set_hash_mismatch: all_final_state_absent
    enqueue_failure: revision_current_outbox_job_rolled_back
    failure_after_outbox_before_projection_ack: revision_current_outbox_job_rolled_back
  validation:
    expected_test_first_missing_module: observed_not_passing_evidence
    targeted_persistence: 17_passed_1_real_mysql_concurrency_skip
    affected_regression: 181_passed_1_skip
    full_knowledge_regression: 244_passed_2_explicit_concurrency_skips
    django_system_check_default_and_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    trailing_whitespace_nul_over_119: 0_0_0
    network_logging_celery_on_commit_env_or_flag_surface: 0
    sqlite_scope: serial_semantics_only
    real_mysql_concurrency: conditionally_skipped_not_claimed
    final_git_svn_status_entries: "64_80"
    final_status_checked_at: 2026-07-25T16:46:30+08:00
  boundaries:
    deterministic_fixture_and_database_only: true
    real_parser_scanner_storage_llm_or_network_calls: 0
    credential_sources_or_real_document_content_read: false
    business_api_celery_settings_or_feature_flags_changed: false
    migration_schema_or_dependency_changed: false
    action_10_permissions_urls_legacy_or_rollout: not_implemented
wp_201_action_10:
  implementation_checked_at: 2026-08-03T10:28:44+08:00
  status: all_production_capabilities_accepted
  design_version: 1.10.13
  files:
    api_module: apps.knowledge.api.views
    api_tests: apps.knowledge.tests_api
    flags_settings_urls_env: backend.feature_flags_backend.settings_apps.knowledge.urls_env.example
    dispatcher: apps.knowledge.projections.dispatcher
    retention_service: apps.knowledge.ingestion.retention
    retention_command: apps.knowledge.management.commands.knowledge_retention
    retention_tests: apps.knowledge.tests_retention
    retention_runbook: docs.runbooks.WP201_INGESTION_RETENTION_RUNBOOK
    production_security: apps.knowledge.ingestion.production_security
    scanner_runtime: apps.knowledge.ingestion.scanner_runtime
    isolated_executor: apps.knowledge.parsing.isolated_executor
    parser_worker_runtime: apps.knowledge.parsing.worker_runtime
    ingestion_worker: apps.knowledge.ingestion.worker
    celery_task: apps.knowledge.tasks
    production_capability_tests: apps.knowledge.tests_production_capabilities
  flags:
    root_flag_count: 12_unchanged
    write_gate: knowledge_api_upload_ingestion_and_write_secondary
    read_gate: knowledge_api_and_read_secondary
    strict_secondary_errors: ai_platform_E008_E009
    defaults: all_off
    closed_behavior: http_404_before_authentication_and_multipart_parse
  api:
    project_selector: query_project_uid_before_multipart_body
    routes: upload_job_artifact_revision_and_chunk_evidence
    write_roles: owner_admin
    read_roles: authorized_project_members
    audit_roles: owner_admin
    safe_surface: uids_hashes_counts_status_versions_only
    forbidden_surface: manifests_storage_keys_checkpoint_stats_text_and_raw_idempotency_key
    remote_source_routes: not_registered
  storage_and_legacy:
    upload_default_bytes: 52428800
    private_aliases_outside_media: true
    legacy_parser_imports: 0
    legacy_data_migration_or_backfill: 0
    real_external_storage_or_business_document_calls: 0
  validation:
    expected_test_first_failure: missing_secondary_flags_and_business_routes
    targeted_flags_api: 29_passed
    upload_security_mysql_contract: prior_13_passed_1_mysql_skip
    real_mysql_three_concurrency_classes: 3_passed_0_skipped
    dispatcher_mysql_root_cause: shared_project_join_and_filesort_expanded_for_update_lock_scope
    dispatcher_mysql_after_fix: single_1_passed_then_combined_3_passed
    dispatcher_sqlite_module: 34_passed_1_mysql_condition_skip
    retention_sqlite: 4_passed
    retention_mysql: 4_passed
    retention_real_object_apply_calls: 0
    retention_runbook: accepted_exact_object_boundary
    full_knowledge_before_scanner_acceptance: 268_passed_5_expected_skips_273_found
    full_knowledge_final: 270_passed_5_expected_skips_275_found
    affected_flags_wiring_requirement_ui_legacy: 63_passed
    flags_wiring_final: 25_passed
    api_and_initial_capability_matrix: 19_passed_2_explicit_smoke_skips_21_found
    latest_default_capability_matrix: 8_passed_2_explicit_smoke_skips_10_found
    isolated_parser_smokes: synthetic_txt_pdf_docx_passed
    resource_enforcement_smoke: wall_cpu_rss_handle_output_cancellation_passed
    ingestion_worker_e2e: synthetic_txt_completed_succeeded
    django_default_and_local_check: passed_zero_issues
    migration_drift: no_changes_detected
    py_compile: passed
    frontend_build: not_required_no_frontend_change
    mysql_attempt: passed_test_databases_created_and_destroyed
    mysql_database_changed: test_database_lifecycle_only
    production_mime_and_ooxml_detector: accepted
    production_parser_adapters_and_registry: accepted_with_docling_explicitly_unavailable
    parent_resource_and_cancellation_enforcement: accepted
    production_ingestion_worker_and_safe_dispatch: accepted
    prior_defender_cli_clean_smoke: unknown_exit_2_not_malware
    prior_amsi_clean_smoke: unknown_initialization_no_provider_context
    prior_clamav_official_install_attempts: 2_failed_network_not_installed
    prior_win_defend_start_attempt: service_remained_unavailable
    clamav_winget_install: passed_version_1_5_3_installer_hash_verified
    first_signature_preflight_helper: failed_before_scanner_file_network_or_credential_access_missing_django_setup
    signature_directory_first_attempt: failed_windows_acl_then_elevated_freshclam_passed
    freshclam_signature_update: passed_3_standard_database_files
    production_factory_clamav_clean_smoke: 1_passed_14_330_seconds
    production_malware_scanner_clean_smoke: accepted
    eleven_action_files_trailing_long_nul_sensitive_url_private_key: 0_0_0_0_0_0
    sqlite_scope: serial_semantics_only
    final_git_svn_status_entries: "65_81"
    final_status_checked_at: 2026-08-03T10:28:44+08:00
  blockers: []
  rollout:
    write_read_independent_rollback_covered: true
    production_activation_permitted: false
    next_wp_permitted: true
  boundaries:
    credential_sources_read_or_output: false
    real_business_documents_read: 0
    scanner_raw_output_or_executable_signature_paths_output_or_persisted: false
    feature_flags_changed_or_enabled: false
    real_retention_apply_calls: 0
    wp_202_started: false
completed_actions:
  - "WP-101 action 1：knowledge/ai_orchestration app、AppConfig、URL、health、测试与未来子模块边界；6/6 定向测试通过"
  - "WP-101 action 2：12 个默认关闭的全局能力根开关、严格 true/false 解析、无原值 invalid sentinel 与 system check E001～E004；13/13 flags、19/19 合并窄回归和正常 check 通过，非法值 smoke 按预期 E003"
  - "WP-101 action 3：settings/root URL/.env.example 接线；2 个 AppConfig、12 个配置名/默认 false 样例、2 个仅 health URL 精确匹配，19/19 窄回归和正常 check 通过，非法值 smoke 仍按预期 E003"
  - "WP-101 action 4：新增 8 个综合 wiring/health/security 契约测试；单独 8/8、合并目标 27/27 与正常 check 通过，验证零数据库/零 socket 外调、固定无敏感 health Schema 和启用/关闭均无业务 API"
  - "WP-101 action 5：最终矩阵通过 27 项 WP-101、8 项黄金契约、4 项 requirement analysis、36 项 UI AI/MCP 与合并 40 项既有回归；Django/migration check 和 Vue 临时目录构建全绿"
  - "WP-102 action 1：完成 UUIDv7、filesystem/default_storage、SecretRef/敏感字段、事务领取/Outbox 与两个新 app migration 边界的静态盘点；无代码/schema/外部调用"
  - "WP-102 action 2：以 DEC-016/第 4.6 节固定 UUIDv7/Project staged migration、ArtifactManifest v1/storage key、引用型 SecretRef、含 causation_uid 的有序 Outbox/lease/dead-letter/reconciliation、rollout/rollback 与第 18.9 节测试门槛；仅文档变更"
  - "WP-102 action 3：实现 apps.core.identifiers UUIDv7 wrapper/strict parser、兼容且保存路径不可变的 Project.uid、projects.0003 nullable/0004 backfill/0005 constraints 与 12 项定向测试；43 项合并窄回归、check、migration drift、py_compile 全部通过"
  - "WP-102 action 4：实现 apps.knowledge.artifacts.manifest 的 11 值 ArtifactType、Pydantic 2 frozen/extra-forbid ArtifactManifest v1、严格字段与 canonical key 派生/逐字节再校验；14 项定向、57 项合并窄回归、check、migration drift、py_compile 全部通过"
  - "WP-102 action 5：实现 apps.knowledge.artifacts.storage 的固定 chunk/有界 spool put、双重大小限制、canonical 完整性/自动改名竞态清理及 open/verify/delete；21 项定向、78 项合并窄回归、check、migration drift、py_compile 全部通过"
  - "WP-102 action 6：实现 apps.core.models.SecretRef、精确 canonical JSON/SHA-256 identity、UUIDv7/身份不可变保护、scope/provider/identity DB constraints/索引及只建新表的 core.0004_secret_ref；28 项定向/forward-reverse migration、106 项合并窄回归、check、migration drift、py_compile 全部通过"
  - "WP-102 action 7：实现 apps.core.secrets 的 expected project UID/purpose、scope→purpose→active→provider fail-closed resolver、environment 即时读取、默认零网络 unavailable Vault protocol 和不可 JSON/pickle 序列化 redacted value；12 项定向、118 项合并窄回归、默认/本地 check、migration drift、py_compile 全部通过"
  - "WP-102 action 8：实现 Projection Outbox canonical payload/idempotency、ProjectionAggregateCursor/ProjectionOutboxEvent 完整基础字段与约束、knowledge.0001_initial 和调用方事务内锁定 enqueue；38 项定向、156 项合并窄回归、forward-reverse migration、默认/本地 check、migration drift、py_compile 与静态安全扫描全部通过"
  - "WP-102 action 9：实现显式 ProjectionHandlerRegistry、聚合 head-only ready claim、MySQL skip_locked/SQLite 串行 fallback、UUIDv4 lease、事务外 detached fake handler、lease/token guarded ack/retry/dead-letter、确定性 backoff、lease reaper、审计 requeue 与 crash-before-ack 幂等恢复；SQLite 34 项通过、真实 MySQL 并发 1 项条件跳过，最终合并 190 通过/1 跳过，check、migration drift、py_compile 与静态安全扫描通过"
  - "WP-102 action 10：实现显式 ProjectionReconcilerRegistry、固定 11 字段 frozen ProjectionDrift、六种 drift 的只读 fake check，以及只通过既有事务 enqueue、直接返回 event UUID 的幂等 repair；21 项定向、Projection 合并 93 通过/1 MySQL 条件跳过、最终 211 通过/1 跳过，check、migration drift、py_compile 与静态安全扫描通过；WP-102 最终验收完成"
  - "WP-103 action 1：完成 ai_orchestration 骨架、三套 legacy AI 配置、四个 app 直连调用族、旧 Prompt/任务、SecretRef 分阶段迁移与各 app migration 空间的只读静态盘点；无记录值读取、模型/外部调用、migration、产品代码或环境重复探测"
  - "WP-103 action 2：接受 DEC-017；第 4.7 节固定八模型、闭集、CAS/lease/transition/checkpoint/idempotency、Context/Prompt/Route/Invocation、provider/Gateway/structured output/一次 repair、timeout/retry/fallback/unknown outcome、SecretRef compatibility、双门闩、migration/rollout/rollback；第 18.10 节固定专项矩阵；仅文档变更"
  - "WP-103 action 3：新增 apps.ai_orchestration.contracts 与 tests_contracts；实现 18 类纯闭集、4 个 strict/frozen/extra-forbid Pydantic 值契约、exact canonical JSON/SHA-256、Run/Stage/Invocation 三层幂等与 golden vector、server-derived hash/deep-frozen/default deny-all ToolPolicy；26 项纯单元、29 项 app、50 项 flags+wiring+app 窄回归及默认/本地 check、migration drift、py_compile 全绿"
  - "WP-103 action 4：实现八个治理模型、严格 reference-only checkpoint/ArtifactManifest 再校验、server-derived identity、普通 save/QuerySet/bulk_update immutable、append-only transition、nullable unique active slot、processing-only UUIDv4 lease、usage/cost/result 条件与 schema-only ai_orchestration.0001_initial；42 项 action 定向、92 项合并窄回归、隔离 migration 往返、默认/本地 check、migration drift、py_compile 和静态安全扫描全绿"
  - "WP-103 action 5：实现显式 immutable WorkflowRegistry/DeterministicStageRegistry、Run/Stage 闭集转换与 Run→Stage 锁序 CAS/append-only sequence、ready claim/UUIDv4 lease/heartbeat/watchdog/requeue、checkpoint/child Run/supersede 和 claim 提交后的 deterministic non-LLM handler；AIRun 持久保存客户端 Idempotency-Key 的 SHA-256 digest，以 project+digest 唯一约束固定同 key 不同 identity conflict。13 项状态机、29 项模型记录、2 项隔离 migration 往返、40 项 app 与 flags/wiring+app 61 项均通过；本地 check、migration drift 与 8 文件 py_compile 通过"
  - "WP-103 action 5 终检：直接合并 migration 命令仅被外层 64 秒包装时限终止，拆分 migration round-trip 实际 50.701 秒且通过；action 文件和双 SSOT 的空白/NUL/敏感赋值/credential URL/token-private-key 形态扫描均为 0，25 个设计章节、6/124 个成对 fence、2/3 个 YAML 与 8 个当前状态键一致。SQLite 只证明串行语义，真实 MySQL 并发和 route activation 仍未验收，flags 保持关闭"
  - "WP-103 action 6：在纯本地 apps.ai_orchestration.gateway 中实现 frozen/extra-forbid provider-neutral values/protocol、in-memory ArtifactManifest seam、deterministic fake provider、request-before-invoke 与 LLMInvocation result record、strict UTF-8/single-JSON/BOM-or-one-fence/Pydantic/domain validation、一次独立 schema repair、safe retry/backoff/Retry-After clamp/explicit fallback/unknown lookup；1.9.4 同时将 positive attempt 纳入 Invocation identity。14 项 Gateway、27 项 contracts、29 项模型记录合并 70 项，以及状态机/模型/Gateway 38 项窄回归通过；check/migration drift/py_compile 通过"
  - "WP-103 action 7：实现基于锁定 OpenAI/Anthropic SDK 的 Internal GPT 与默认未注册 Claude adapter、严格 trusted endpoint、invocation-scoped redacted credential supplier、immutable 显式 registry、安全错误分类和两份 synthetic/sanitized cassette；11 项 adapter、25 项 Gateway+adapter、81 项 contracts+模型记录+Gateway+adapter、110 项全 ai_orchestration 回归、local check、migration drift 与 11 文件 py_compile 通过；全部使用注入 client，零真实 provider/network/secret/legacy/flag/migration/artifact storage I/O"
  - "WP-103 action 8：实现 requirement_analysis/api_testing/assistant 三套 schema-only nullable 0003 migration、all-null/all-bound constraint、reference UID-only binding/readiness、route→SecretRef 每 invocation 即时 supplier、严格 secondary/caller parser 与 E005～E007；15 项定向含三 migration 往返、125 项全 ai_orchestration 和 25 项受影响回归通过，无 legacy secret/data migration/自动 route/ui_automation.0027/真实 provider/明文 fallback"
  - "WP-103 action 9：实现默认未注册、显式注入的 legacy Gateway/Dify facade seam，精确 caller/role/readiness/显式 common Project UID/权限与 deferred legacy 字段；requirement 返回 durable Run UID 且不启动 legacy thread，UI v2 strict JSON 不 heuristic fallback，API 最小化/DLP，serializer/连接/错误响应安全化，Dify 不创建 Route/Prompt/Invocation，Browser agent production caller 硬关闭。SQLite/MySQL action 定向各 13 项、SQLite 受影响 89 项、全 ai_orchestration 138 项通过；无真实 provider/network/credential value、migration、生产 facade 或 route 激活"
  - "WP-103 action 10 自动化验收：新增 Prompt/Route 短事务 activation/resolution、固定 UID 锁序、project override→platform fallback 和精确 evidence gate；修正 Decimal 数据库往返 identity hash 漂移。真实 smoke 后最终 SQLite ai_orchestration 150 项中 147 通过/3 跳过、真实 MySQL 定向 9/9 与状态机/模型/验收 52/52、WP-101/WP-102 205 项中 204 通过/1 跳过、requirement/UI/MCP/legacy/activation 62 项中 59 通过/3 跳过；smoke 为 internal_error/unknown，route/facade/flags 保持关闭"
  - "WP-103 production diagnostic seam：新增 7 值固定闭集 ProviderDiagnosticCode，区分 dispatch 后 SDK exception、OpenAI choices/message/content、Anthropic blocks/block/content 与 response contract 分支；仅存在于进程内异常对象，不进入普通错误文本、ProviderResponse、LLMInvocation、API、日志或 retry policy。provider adapter 15/15、Gateway+adapter 29/29、默认/本地 check、No changes detected 与 py_compile 通过，全程零网络/零 credential"
  - "WP-103 diagnostic smoke：操作员批准一次且仅一次 provider 请求；harness 使用新 idempotency identity、adapter retry=0、无 Gateway/operator retry，仅输出 internal_error/unknown/response_choices_invalid 与计数。严格 Schema 成功证据缺失，raw response/request identity 未输出或持久化；candidate=1、active=0、active slot=0，Route/facade/flags 保持关闭，harness 与 bytecode 已删除。adapter 15/15、Gateway+adapter 29/29、默认/本地 check 0 issue、No changes detected、6 文件 py_compile 通过"
  - "WP-103 provider evidence 离线复核：workspace 没有新增 provider server log，最新 app.log 早于 diagnostic smoke；固定 marker 只读计数未输出日志行。legacy 与新 adapter 都要求 choices[0].message.content，但当前 response_choices_invalid 合并了 choices 缺失、类型异常、空数组和多项四类形态；没有 provider evidence 时不作猜测性修复。已固定待明确批准的一请求、全新 identity、retry=0、进程内 raw-shape 计数且零原文输出/持久化方案"
  - "WP-103 redacted raw-shape diagnostic：用户明确批准单请求且禁止 Route 激活；请求前 candidate=1、active/slot=0、绑定/legacy writer/endpoint shape/route-model 安全门与 root/secondary/caller=0 全部通过。AST 审计确认一个非循环 raw provider 调用点、max_retries=0、零 activation/file-write/sensitive literal，输出仅固定白名单"
  - "WP-103 redacted raw-shape diagnostic 执行：harness 只运行一次，但 async 函数在 provider 调用前直接求值同步 Django ORM，安全结果为 configuration_invalid/not_sent/none，实际 provider 请求=0、identity 未生成、raw/transport/strict-success 计数全 0；同一错误也使 harness 内 postflight 未填充。按单次执行约束没有修后重跑，本轮授权不可复用"
  - "WP-103 redacted raw-shape diagnostic 清理/治理：临时脚本和对应 bytecode 均为 0；独立同步 postflight 成功确认 candidate=1、active=0、active slot=0、activation=0、root/secondary/caller=0。没有 raw response、header、URL、model、UID、locator、request identity、SDK repr、exception text 或 credential value 输出/持久化，生产 facade/Browser agent caller 继续关闭"
  - "WP-103 diagnostic harness 离线边界修正：同步 Django setup/preflight→仅 injected synthetic client 的单一 async raw-call seam→同步 postflight；AST parse/raw call/async ORM=1/1/0，调用点不在循环，max_retries=0，零 activation/file-write/真实 client/URL。默认无参数 fail closed；最终 fake call=1、provider request=0、非 loopback network connect=0，synthetic raw-shape 计数通过；本地 SQLite 无治理表被固定表示为 snapshot unavailable，未迁移/写库或冒充生产 Route 证据；临时 harness/bytecode 已删除"
  - "WP-103 fresh redacted raw-shape diagnostic：用户重新明确批准一次请求且不激活 Route；MySQL Route + SQLite legacy writer 联合安全门通过。唯一新 identity raw call/response=1/1，SDK/Gateway/operator retry=0，得到 none/accepted/none；HTTP、bounded raw JSON、choices 单元素、message/content string 与 strict Schema success 全为 1，raw error/null/list/mapping content 为 0。raw/identity/config/credential 均未输出或持久化；同步与独立 postflight 的 candidate/active/slot/activation=1/0/0/0，临时 harness/bytecode=0"
  - "WP-103 production activation gate 完成：目标 MySQL 初次连接拒绝后按既有状态记录启动固定本地 mysqld；只读门禁确认 admin 唯一、已持久化、启用且同库，candidate/active/slot=1/0/0。既有 activate_model_route 以 candidate 精确 endpoint/capability/provider evidence 和 smoke=true 提交；独立 postflight 为 candidate/active/slot/admin-audit=0/1/1/1，旧 active=0，provider request=0，facade/secondary/caller/Browser/root flags 均保持关闭；Django check 与 3 项最小回归通过，未读取或输出 credential/SecretRef 值"
  - "WP-201 action 1：完成 knowledge Schema/migration/URL/task/package、WP-102 ArtifactManifest/Storage/Outbox 复用边界、legacy requirement/UI 上传解析、解析依赖和 flags 的只读静态盘点；确认现有仅 Projection Outbox 两表/knowledge.0001_initial，knowledge.0002 为空间，Source/Artifact/Revision/Chunk/Job 与上传业务 API/parser/chunker/task 尚不存在。无产品代码/schema/migration、数据库/外部调用或凭证值读取；下一动作先固定精确契约与专项测试矩阵"
  - "WP-201 action 2：接受 DEC-018；第 4.8 节固定 Source/Cursor/Artifact/Revision/Chunk/Job 字段与闭集、canonical/revision/chunk identity、quarantine/安全限额、parser/fallback/ParsedDocument、层级切片、CAS/lease/checkpoint、current/Outbox 短事务、API 三门闩、migration/rollout/rollback；第 18.11 节固定专项矩阵。仅修改双 SSOT，无产品代码/schema/migration/依赖/数据库/外部调用或凭证值读取"
  - "WP-201 action 3：新增 apps.knowledge.contracts/tests_contracts，完成 10 个主闭集、拒绝所有 float/子类/循环/非法 Unicode 的 strict canonical JSON、processing profile/ACL/locator/checkpoint/stats/ParsedDocument、NFC+RFC6901 typed path，以及 revision/chunk/chunk-set/request 逐字节 golden vectors；26 项定向、58 项 knowledge 纯窄回归、默认/本地 check、migration drift、py_compile 与静态边界审计通过，无模型/migration/I/O/外部调用/凭证/flag 变更"
  - "WP-201 action 4：实现 KnowledgeSource/SourceSyncCursor/KnowledgeArtifact/ArtifactRevision/KnowledgeChunk/IngestionJob 六核心模型、服务端派生 hash/identity、跨项目/状态/manifest/profile/lease/checkpoint/immutability 约束与 schema-only knowledge.0002_wp201_core；模型 13/13、migration 3/3、合并 16/16、knowledge 回归 146 通过/1 个预期并发跳过，默认/本地 check、migration drift、py_compile 和静态安全终检通过"
  - "WP-201 action 5：实现私有 IngestionJob 状态机，覆盖 artifact→revision→job 锁序、expected-version CAS、到期 claim/UUIDv4 lease、running/request-state heartbeat、strict checkpoint/stats 与单调 stage、pause/cancel 安全确认、resume/ready、确定性 retry/watchdog/dead-letter、永久失败和 active actor/reason requeue；最终 success 保留 action 9。定向 10/10、窄回归 49/49、完整 knowledge 183 通过/1 个预期并发跳过，默认/本地 check、migration drift、3 文件 py_compile 与静态安全终检通过"
  - "WP-201 action 6：新增私有 upload_security，完成固定 1 MiB 服务端计数流式 quarantine、精确补偿、manual source/raw/profile/idempotency identity、显式 frozen MIME/container/malware registry、fail-closed/retry 分流、security_validated 续跑、永久复制复核、raw manifest write-once、stale Worker/orphan 与 cleanup 标记；定向 12/12、窄回归 56/56、完整 knowledge 195 通过/1 个预期并发跳过，默认/本地 check、migration drift、2 文件 py_compile 与静态安全终检通过；无真实 capability、parser/chunker/API/migration/schema/依赖/flag 变更"
  - "WP-201 action 7：新增私有 parser_registry，完成显式 frozen/version-matched registry、Revision/raw manifest 再校验、无 path 有界 stream、资源/取消 guard、PDF/DOCX/XLSX 的 Docling unavailable/unsupported 同格式单跳、textless pypdf 拒绝、built-in 无 fallback、OCR capability fail-closed 与 strict ParsedDocument 重验；定向 17/17、窄回归 99/99、完整 knowledge 212 通过/1 个预期并发跳过，默认/本地 check、migration drift、2 文件 py_compile 与静态安全终检通过；无真实 Docling/parser/network/storage、持久化阶段、chunker/API/Celery/migration/schema/依赖/flag 变更"
  - "WP-201 action 8：新增私有纯内存 hierarchical chunker、15 项定向测试与 exact fixture，完成 frozen/version-matched cl100k_base/DLP binding、官方词表 hash 离线门禁、语义 unit、400～800 target/1,200 hard cap/80 exact overlap、80～150 deterministic derived parent、多字节 Unicode 安全边界、DLP 前后 hash 与 preorder UID/chunk-set；定向 15/15、前序窄回归 99/99、完整 knowledge 227 通过/1 个预期并发跳过，默认/本地 check、migration drift、2 文件 py_compile 与纯模块静态安全测试通过；无 persistence/current/Outbox/API/Celery/migration/schema/dependency/flag 变更"
  - "WP-201 action 9：新增私有 ingestion.persistence 与 18 项定向测试，实现 parsed document canonical manifest 复核、最多 500 条 batch 的 Chunk/manifest/checkpoint/stats 原子提交、逐字段重复批次幂等、artifact→revision→job 锁序、完整 set 重验、Revision chunks_ready/current/Qdrant Outbox/Job succeeded 同事务、旧 Revision 保留、故障全回滚与只读 fixed-code reconciliation；Outbox 复用既有 namespaced contract，schema token 为 knowledge-revision-chunks-ready/1.0。定向 17 通过/1 真实 MySQL 条件跳过、受影响矩阵 181 通过/1 跳过、完整 knowledge 244 通过/2 明确条件跳过，默认/本地 check、migration drift、2 文件 py_compile 与静态安全测试通过；无 API/Celery/settings/migration/schema/dependency/flag 或真实外部调用"
  - "WP-201 action 10 MySQL/retention 门槛：真实 MySQL upload duplicate/final current+Outbox/dispatcher 三类双 Worker 3/3 零 skip；修复 shared Project join 与 filesort 扩大 FOR UPDATE 锁范围后 dispatcher 单项/合并通过。新增 exact-object retention service、默认 dry-run 六门禁命令与 accepted runbook；SQLite/MySQL retention 各 4/4，未执行真实对象 apply"
  - "WP-201 action 10 production capability 最终验收：经授权安装 ClamAV 1.5.3、验证安装程序哈希并完成管理员签名更新，3 个标准签名数据库文件就绪；真实 smoke 改由生产 factory 扫描无敏感内容的 synthetic clean fixture，唯一一次 1/1 通过（14.330 秒），选择 ClamAvScanner 且 verdict=CLEAN。最终 capability 默认矩阵 8 通过/2 个条件跳过，完整 knowledge 270 通过/5 个预期跳过（275 项），flags/wiring 25/25；未使用真实业务文档或 EICAR，未输出或持久化 scanner 原始输出、可执行文件/签名库路径或凭证，flags 全关且 retention apply=0"
  - "WP-202 action 1：完整载入双 SSOT 并保护 Git/SVN 65/81 项既有改动；只读确认 embeddings/retrieval 仅空包，Qdrant client/settings、dense/lexical/reranker adapter、collection command、handler/reconciler/task、secondary flag、search route 和 retrieval golden 均不存在。可复用 Project UUIDv7、Chunk/Artifact ACL/current revision、Qdrant Outbox、显式 registry 与 Ollama/httpx/numpy；point/payload/ACL/readiness、读写门闩、WP-303 分界及回填回滚必须先由 DEC-019 固定。本动作无产品/schema/migration/依赖/config/test/external call"
  - "WP-202 action 2：设计升至1.11.0并接受DEC-019；第4.9节固定point/compatibility/payload/ACL、dense/lexical/reranker、Qdrant mandatory filter+MySQL二次授权、Outbox staged-ready/reconciliation、事件/retention、独立read/write门闩和backfill/alias rollback，第18.12节固定专项矩阵，第21.2.3节记录ADR。仅双SSOT，无产品/schema/migration/dependency/config/test/external call"
  - "WP-202 action 3：新增纯contracts/lexical/RRF与synthetic golden，完成8类闭集、UUIDv8 collision guard、compatibility/name、37字段closed payload/projection hash、Project+everyone mandatory principal filter、frozen IDF/BM25/collision与授权后RRF；36项定向、77项受影响合并回归、默认/本地check、local migration drift和py_compile通过。无Django model/Qdrant SDK/network/dependency/migration/settings/flags/API/handler/真实文档/凭证/retention apply"
  - "WP-202 action 4：实现provider-neutral frozen dense input/request/result/vector/cache/error、dense document/query exact golden、Ollama /api/embed exact wire、trusted endpoint、deterministic fake与成功cache seam；固定batch 1～32、timeout 5/10/120/5秒、180秒deadline、3 attempts、0.25/1.0秒本地回退和合法0～2秒Retry-After覆盖，并严格验证count/1024维/plain number/finite binary32/nonzero/vector hash。20项定向、action 3+4合并97项、默认/本地check、local migration drift、py_compile及纯导入边界通过；真实provider/network/数据库/真实文档/凭证/scanner smoke/flag/retention apply均为0"
in_progress_action: WP-202_action_5_lexical_encoder
next_action: "WP-202 action 5 只实现完整lexical-v1 tokenizer/encoder、Unicode 15.0.0 gate、document/query规范化、frozen IDF snapshot与exact/collision golden；不连接Qdrant，不安装依赖，不生成migration，不修改settings/flags/API/handler，不启动或探测服务"
production_activation_gate:
  operator_authorization: granted_for_one_minimal_smoke_and_conditional_activation
  mysql_governance_migrations_applied: 5
  secret_ref_metadata_count: 1
  secret_values_persisted: false
  candidate_route_count: 0
  active_route_count: 1
  pre_send_failures: 3
  sent_provider_requests: 1
  transport_status: http_200
  adapter_outcome: internal_error
  dispatch_certainty: unknown
  strict_schema_success_evidence: present_from_fresh_redacted_raw_shape_diagnostic
  diagnostic_smoke_sent_provider_requests: 1
  diagnostic_smoke_diagnostic_code: response_choices_invalid
  diagnostic_smoke_sdk_retry_count: 0
  diagnostic_smoke_gateway_or_operator_retry: false
  diagnostic_smoke_new_idempotency_identity: true
  diagnostic_smoke_credential_value_persisted: false
  diagnostic_smoke_response_identity_output: false
  fresh_redacted_raw_shape_provider_requests: 1
  fresh_redacted_raw_shape_error_code: none
  fresh_redacted_raw_shape_dispatch_certainty: accepted
  fresh_redacted_raw_shape_diagnostic_code: none
  fresh_redacted_raw_shape_strict_schema_success: true
  blind_retry_performed: false
  route_activation_performed: true
  route_activation_actor: admin
  route_activation_audit_persisted: true
  active_slot_count_after_activation: 1
  old_active_route_count_before_activation: 0
  activation_provider_request_count: 0
  activation_authorization_checkpoint:
    recorded_at: 2026-07-23T11:04:53+08:00
    state_and_design_lines_read_to_eof: 2568_3947
    git_and_svn_status_entries: 64_80
    repository_agents_files: 0
    activation_service_reviewed: apps.ai_orchestration.activation.activate_model_route
    persisted_actor_required: true
    actor_audit_field: LLMModelRoute.activated_by
    exact_evidence_match_required: endpoint_alias_capability_version_capability_hash_registered_provider_and_smoke_true
    explicit_route_activation_approved_in_current_instruction: true
    activation_actor_specified_in_current_instruction: true
    activation_actor_input: admin
    route_database_or_provider_mutation_performed: true_after_actor_confirmation
    provider_or_credential_calls: 0
    document_validation: yaml_2_3_keys_8_sections_25_fences_6_124_sensitive_shapes_0_diff_check_passed
    first_validation_helper_failure: chinese_section_title_literal_encoding_false_negative_then_ascii_boundary_passed
    second_validation_helper_failure: activation_checkpoint_child_indentation_after_timestamp_patch
    corrected_child_indentation_check: passed_final_reparse
    third_validation_helper_failure: assumed_activation_checkpoint_in_first_state_yaml_block
    corrected_top_level_block_selection: passed
  production_facades_registered: 0
  root_secondary_and_caller_flags: remain_off
  browser_agent_production_caller: remain_off
  raw_response_persisted: false
  diagnostic_seam:
    fixed_codes: 7
    provider_adapter_tests: 15_passed
    gateway_and_adapter_tests: 29_passed
    persisted_or_exposed_by_ordinary_surface: false
  next_diagnostic_smoke_plan:
    status: completed_by_fresh_single_request_strict_schema_success
    explicit_operator_approval: consumed
    max_provider_requests: 1
    new_idempotency_identity: required
    retry: forbidden
    request_contract: unchanged_strict_minimal_schema
    raw_response_handling: process_memory_only_then_immediately_discard
    allowed_output: error_code_dispatch_certainty_diagnostic_code_and_structural_counts_only
    forbidden_output: response_values_headers_url_model_uids_locator_request_identity_sdk_repr_or_credential
    raw_response_persistence: forbidden
    further_provider_request_required: false
  redacted_raw_shape_diagnostic_attempt:
    explicit_operator_approval: granted_for_one_harness_execution_no_route_activation
    harness_execution_count: 1
    authorization_execution_consumed: true
    preflight_passed: true
    static_raw_provider_call_site_count: 1
    static_provider_call_inside_loop_count: 0
    static_max_retries_zero_count: 1
    static_activation_and_file_write_count: 0
    sent_provider_requests: 0
    idempotency_identity_generated: false
    sdk_gateway_and_operator_retry_count: 0
    error_code: configuration_invalid
    dispatch_certainty: not_sent
    diagnostic_code: none
    strict_schema_success_evidence: absent
    raw_shape_and_transport_counts: all_zero_no_response_obtained
    root_cause: synchronous_django_orm_called_directly_inside_async_harness_before_provider_dispatch
    retry_after_failure: forbidden_not_performed
    raw_response_persisted: false
    sensitive_value_output_count: 0
    temporary_harness_and_bytecode_count: 0
    synchronous_postflight_query_success_count: 1
    postflight_candidate_route_count: 1
    postflight_active_route_count: 0
    postflight_active_slot_count: 0
    postflight_route_activation_count: 0
    postflight_root_secondary_and_caller_true_count: 0
    validation: docs_yaml_and_structure_django_default_local_checks_migration_drift_all_passed
    fresh_approval_required_for_future_execution: true
  offline_diagnostic_harness_correction:
    status: passed_zero_network_waiting_for_provider_evidence_or_fresh_explicit_approval
    execution_mode: offline_self_test_only_no_production_client_or_approved_execution_path
    corrected_boundary: synchronous_django_setup_and_snapshots_async_injected_single_raw_call_synchronous_postflight
    default_without_offline_flag: fail_closed_exit_2_zero_output
    ast_parse_raw_call_async_orm_counts: 1_1_0
    provider_call_inside_loop_count: 0
    max_retries_zero_count: 1
    activation_file_write_real_client_and_url_literal_count: 0
    socket_guard_count: 2
    final_offline_self_test_count: 1
    fake_provider_call_count: 1
    sent_provider_requests: 0
    non_loopback_network_connect_count: 0
    idempotency_identity_generated: false
    error_code: none
    dispatch_certainty: not_sent
    diagnostic_code: offline_self_test_passed
    synthetic_choices_message_content_shape_counts: all_one
    local_sqlite_route_snapshot_available_count: 0
    database_migration_or_write_count: 0
    production_route_state_claimed_from_local_sqlite: false
    production_route_state_source: prior_independent_synchronous_postflight_unchanged_by_zero_mutation_run
    root_secondary_caller_and_facade_count: 0
    offline_debug_failure_count: 3
    offline_debug_failures_used_as_passing_evidence: false
    temporary_harness_and_matching_bytecode_count: 0
    validation: state_design_yaml_2_3_keys_8_sections_25_fences_6_124_sensitive_shapes_0_checks_and_migration_passed_git_svn_64_80
    fresh_explicit_approval_required_for_future_provider_request: true
  fresh_redacted_raw_shape_diagnostic:
    status: strict_schema_provider_evidence_passed_route_not_activated
    authorization: one_request_consumed_route_activation_forbidden
    preflight_mysql_candidate_active_slot: 1_0_0
    preflight_sqlite_active_ready_writer: 1_1
    preflight_binding_endpoint_model_capability: 1_1_1_1
    preflight_root_secondary_caller_facade: 0
    static_ast_raw_call_async_orm_real_client_max_retries_zero: 1_1_0_1_1
    static_provider_call_inside_loop_count: 0
    static_activation_file_write_url_sensitive_raw_parse_retry_loop_count: 0
    default_without_approved_flag: fail_closed_exit_2_zero_output
    harness_execution_count: 1
    idempotency_identity: generated_once_not_output_or_persisted
    provider_call_and_response_counts: 1_1
    sdk_gateway_operator_retry_count: 0
    error_code: none
    dispatch_certainty: accepted
    diagnostic_code: none
    http_body_bound_raw_json_root_mapping_counts: 1_1_1_1
    raw_error_key_count: 0
    choices_key_list_cardinality_item_mapping_counts: 1_1_1_1
    message_key_mapping_counts: 1_1
    content_key_string_null_list_mapping_counts: 1_1_0_0_0
    strict_schema_success_count: 1
    raw_response_persisted_and_sensitive_output_counts: 0_0
    route_activation_performed: false
    harness_and_matching_bytecode_count: 0
    postflight_candidate_active_slot_activation: 1_0_0_0
    postflight_root_secondary_caller_facade: 0
    provider_adapter_and_gateway_adapter_tests: 15_29_passed
    django_default_local_checks_and_migration_drift: passed
    further_provider_request_required: false
    explicit_route_activation_approval_and_actor_required: false
  activation_completion:
    status: done
    actor: admin
    target_database_vendor: mysql
    candidate_active_slot_admin_audit_counts: 0_1_1_1
    old_active_route_count_before: 0
    provider_request_count: 0
    provider_registry_empty: true
    production_facades_unregistered: true
    workflow_secondary_and_caller_latches_off: true
    browser_agent_production_caller_off: true
    all_platform_root_flags_off: true
    activation_tests: 3_passed
    django_check: passed_zero_issues
    wp_201_started: true
  wp_201_action_1:
    status: completed_read_only_inventory
    existing_models: [ProjectionAggregateCursor, ProjectionOutboxEvent]
    existing_migration: knowledge.0001_initial
    next_migration: knowledge.0002
    source_artifact_revision_chunk_job_present: false
    knowledge_business_api_present: false
    parser_chunker_ingestion_task_present: false
    artifact_storage_outbox_reusable: true
    legacy_upload_reuse_as_trusted_ingestion: false
    declared_parser_security_dependencies: pdf_docx_html_xml_only
    docling_mime_detection_clamav_declared: false
    product_code_schema_migration_external_calls: 0_0_0
    credential_sources_read: false
design_deviations:
  - "1.9.4：在实现 action 6 前修正 4.7.5 Invocation identity 漏列 attempt 的内在矛盾；不改变字段、migration、provider 或 rollout 边界"
  - "1.10.2：在实现 WP-201 action 4 前修正 4.8.5 只列 processing_profile_hash、却要求冻结策略快照的内在矛盾；ArtifactRevision 同时保存 strict bounded processing_profile JSON，并由其 canonical bytes 服务端派生 hash，不扩大 action 4 的 I/O/API/状态机范围"
vcs_sync:
  svn_wp_101: not_committed_network_deferred
  git_wp_101: not_committed
  svn_wp_102: not_committed_network_deferred
  git_wp_102: not_committed
  svn_wp_103: not_committed_network_deferred
  git_wp_103: not_committed
  svn_wp_201: not_committed_network_deferred
  git_wp_201: not_committed
  synchronized: false
  final_git_status_entries: 64
  final_svn_status_entries: 80
  final_git_svn_status_checked_at: 2026-07-24T16:49:36+08:00
security_followups:
  - "门户密码是否已轮换尚未确认；平台不使用该密码，不阻塞 WP-103"
  - "现有 Celery broker fallback 含凭证型字面量；未记录原值，迁移前需兼容/回滚方案"
evidence:
  - "WP-201 action 4 完成：完整读取双 SSOT 并复核 Git/SVN 64/80，全部既有资产保留。设计 1.10.2 先补正 Revision processing profile snapshot/hash 与各服务端 hash 公式；随后实现六模型、schema-only 0002 和两组测试。模型 13/13、migration 3/3、合并 16/16、knowledge 146 通过/1 个预期并发跳过，默认/本地 check、No changes detected、6 文件 py_compile、migration AST 和文档静态终检通过；零上传/file/storage/scanner/parser/Celery/网络/credential/flag 行为。前两次敏感赋值 helper 因跨行空白和可选引号产生假阳性，首个回写后 helper 因 PowerShell stdin 全角字面量编码产生假阴性，下一 helper 又发现裸 64_80 会按带下划线整数解析；均未输出命中或用作证据，精确规则、ASCII 锚点与加引号状态值重跑通过。最终 Git/SVN 仍为 64/80"
  - "WP-201 action 3：新增纯 apps.knowledge.contracts/tests_contracts；固定 10 个主闭集、拒绝所有 float/子类/循环/非法 Unicode 的 bounded canonical JSON、processing profile/ACL/locator/checkpoint/stats/ParsedDocument、typed NFC+RFC6901 path，以及 revision/chunk/chunk-set/request exact golden vectors。定向 26/26、knowledge 纯窄回归 58/58、默认再跑 26/26，默认/本地 check、migration drift、2 文件 py_compile、静态边界与文档结构/敏感形态终检通过；Git/SVN 64/80。无模型/migration、文件/上传读取、storage/scanner/parser/Celery/网络调用、凭证访问或 flag 变更"
  - "WP-201 action 2：接受 DEC-018；第 4.8/18.11/21.2.2 节固定六模型、canonical identity、quarantine/安全检查、parser/ParsedDocument/chunker、Job CAS/lease/checkpoint、current/Outbox、API 三门闩及 schema-only migration/rollout/rollback。仅双 SSOT 变更；状态/设计 YAML 2/3、当前键/action、25 章节、唯一 20.5、6/130 fence、DEC index/detail 1/1、定向敏感形态与目标 diff check 通过；Git/SVN 64/80。无产品代码/schema/migration/依赖、产品测试、数据库/外部调用、环境重复探测或凭证值读取"
  - "WP-201 action 1 恢复/盘点/终检：完整读取状态与设计 SSOT 并检查 Git/SVN；只读确认 knowledge 仅有 WP-102 Projection Outbox 两表/0001、下一个 migration 为 0002，WP-201 核心模型/API/parser/chunker/task 不存在，legacy 上传不可直接作为受信 ingestion，Docling/MIME/ClamAV 未声明。状态/设计 YAML 2/2 与 3/3、当前键/action 2、25 章节、唯一 20.5、6/124 fence、目标 docs diff check 和定向敏感形态扫描通过；Git/SVN 64/80。无产品/schema/migration、数据库/外部调用、环境重复探测或凭证值读取"
  - "WP-103 2026-07-23 恢复证据：实施状态 2,568 行与设计 SSOT 3,947 行均以 UTF-8/.NET ReadAllLines 分片读到真实 EOF，截断区间以更小分片补读；Git/SVN 为 64/80 项，AGENTS.md 为 0。全部既有改动保持，无 add/commit/push/revert/cleanup，也未重复环境探测"
  - "WP-103 activation 授权门只读核对：activate_model_route 要求目标数据库中已持久化的 Django User actor，并写入 LLMModelRoute.activated_by；endpoint alias、capability version/hash、registered provider 和显式 smoke=true 必须与 candidate 精确匹配。service 按契约零网络、零 SecretRef resolve、零 facade/flag 变更；当前指令无激活批准且未指定 actor，因此 Route/数据库/provider/credential 变更与调用均为 0"
  - "WP-103 2026-07-23 continuation request：用户仅发送‘继续’，没有提供 Route activation 的明确批准或可审计 Django User actor；未代选用户、未调用 activation service、未写数据库、未请求 provider、未读取 SecretRef/credential，candidate/空 active slot/facade/flags 状态保持不变"
  - "WP-103 activation approval checkpoint：用户明确批准激活现有 candidate，但 actor 仍写成 `<目标数据库中已持久化的 Django 用户名>` 占位符；未将其当作用户名、未代选 User、未调用 activation service、未写数据库或请求 provider，待实际持久化 Django 用户名"
  - "WP-103 文档 YAML helper 终检：初次假设 activation checkpoint 在状态文件第一个 YAML block，实际它在第二个 evidence block；按顶层键选择 block 后一致性检查通过，初次失败仅为只读校验器假设错误，无产品/数据库/网络/凭证副作用"
  - "WP-103 文档 YAML helper 终检失败根因：activation checkpoint 时间戳补丁使该 child key 少了两层缩进；修复后必须重新解析全部 2/3 YAML block，未涉及产品代码、数据库、网络或凭证"
  - "WP-103 2026-07-23 文档终检：状态/设计 YAML 2/3 个可解析且 8 个当前状态键一致，设计 25 个编号章节、ASCII 20.5 边界唯一、状态/设计 6/124 个成对 fence；private-key/Bearer/credential URL/JWT/NUL 形态为 0，目标 docs diff check 仅行尾转换提示。首个中文标题精确断言因 PowerShell stdin 编码假阴性失败，改用 ASCII 边界后通过；失败 helper 只读且未作为证据"
  - "WP-103 fresh raw-shape 安全门/静态证据：MySQL candidate/active/slot=1/0/0，本地 SQLite active/ready writer=1/1，Route→SecretRef/HTTPS endpoint/route-model/capability=1/1/1/1，root/secondary/caller/facade=0。AST/raw call/async ORM/client/max_retries=1/1/0/1/0，provider call 不在循环，activation/file-write/URL/sensitive/raw parse/retry loop=0，无参数退出 2 且零输出"
  - "WP-103 fresh raw-shape 唯一执行证据：新且未记录 identity 的 provider call/response=1/1，SDK/Gateway/operator retry=0，none/accepted/none；HTTP/body-bound/raw JSON/root mapping=1，choices key/list/count/item、message key/mapping、content key/string 与 strict Schema success 均通过，raw error/content null/list/mapping=0。raw/identity/config/credential 未输出或持久化"
  - "WP-103 fresh raw-shape 治理/回归：harness 内与独立 postflight 的 candidate/active/slot/activation=1/0/0/0，root/secondary/caller/facade=0，临时 harness/bytecode=0；adapter 15/15、Gateway+adapter 29/29、默认/本地 check 与 migration drift 通过。本次授权不含 activation，下一门禁为单独批准 Route activation 与指定 actor"
  - "WP-103 offline harness 静态/边界证据：产品 Internal GPT/Anthropic adapter 已有 sync_to_async(thread_sensitive=True)；临时 harness 改为同步 setup/preflight/postflight，async 函数仅含 injected raw call。AST parse=1、raw call site=1、async ORM=0、inside loop=0、max_retries=0；activation/file-write/真实 client/真实执行参数/URL 为 0，无参数退出 2 且零输出"
  - "WP-103 offline harness 自检/限制：最终 offline self-test=1、fake call=1、provider request=0、非 loopback network connect=0，synthetic choices/message/content shape 计数全 1；本地 SQLite 无治理表仅报告 snapshot unavailable，没有 migration/写库或生产 Route 声明。三次调试失败均零 provider/外部网络/数据库写入/产品副作用且未作通过证据；临时脚本/bytecode=0"
  - "WP-103 offline harness 文档/项目终检：状态/设计 2/3 个 YAML 可解析，8 个当前状态键与 owner 一致；25 个编号章节、唯一 20.5、状态/设计 6/124 个成对 fence 与敏感形态/NUL/SUB 扫描通过；目标 docs diff check 仅行尾提示，默认/本地 check 0 issue，migration No changes detected，最终 Git/SVN 64/80"
  - "WP-103 redacted raw-shape diagnostic 安全门：用户批准一次请求且明确不激活；同步 preflight 的 candidate/active/slot=1/0/0、绑定/legacy writer/credential presence/endpoint shape/route-model match 均为 1，root/secondary/caller=0；所有实际配置值均未输出或持久化"
  - "WP-103 redacted raw-shape diagnostic 静态/执行证据：AST parse=1、raw create call site=1、inside loop=0、max_retries=0、activation/file-write=0、敏感字面量=0；唯一 harness 执行返回 provider_request_count=0、configuration_invalid/not_sent/none，raw-shape/HTTP/strict-success 全 0，未生成 identity 且未重跑"
  - "WP-103 redacted raw-shape diagnostic 根因/收尾：同步 Django ORM 在 async harness 的 provider dispatch 前被直接求值，harness 内 postflight 也被相同边界拒绝；独立同步 postflight 后 candidate/active/slot/activation=1/0/0/0 且 root/secondary/caller=0，临时脚本/bytecode=0，raw response persistence/sensitive output=0"
  - "WP-103 redacted raw-shape diagnostic 验证/工作树：状态/设计 2/3 个 YAML 可解析且 8 个状态键一致，25 个编号章节、唯一 20.5、6/124 个成对 fence 与敏感形态/NUL 扫描通过；默认/本地 check 均 0 issue，migration No changes detected，目标 docs diff check 仅行尾提示；最终 Git/SVN 仍为 64/80 项"
  - "WP-103 redacted raw-shape diagnostic 非产品 helper 失败：AST helper 未定义局部函数、可选并行扫描超时/正则包装失败、postflight 编排 JavaScript 语法错误，以及最终文档 helper 的 f-string 反斜杠与 YAML block 选择错误均无 provider/数据库/产品文件副作用且未作为证据；修正后的对应检查全部通过"
  - "WP-103 离线复核文档终检：状态 2 个 YAML、设计 3 个 YAML 可解析且 8 个当前状态键一致；设计 25 个编号章节、状态/设计 6/124 个成对 fence，private-key/Bearer/JWT/credential URL 形态为 0，目标 docs diff check 仅行尾转换提示"
  - "WP-103 provider evidence 离线复核：只读查看 workspace 日志文件元数据与固定 marker 计数，未输出日志行；最新 app.log 早于 15:16 diagnostic smoke，没有 provider server log，response_choices_invalid/internal_error 计数均为 0，8 个通用 unknown marker 不足以归因"
  - "WP-103 adapter/legacy 静态比较：legacy 直接 JSON 与新 official SDK adapter 的成功消费点都要求 choices[0].message.content；adapter 当前把 choices 非精确 list 或 cardinality 非 1 合并为 response_choices_invalid。新请求还包含 strict json_schema response_format、store=false、max_completion_tokens 与 idempotency header；无 provider shape/server evidence 时无法判定具体不兼容项，未修改产品代码"
  - "WP-103 待批准诊断方案：最多一个新 identity 请求，SDK/Gateway/operator retry=0，保持同一严格最小 Schema；raw HTTP JSON 只在进程内用于 key-presence/type/cardinality 计数后立即丢弃，输出仍仅固定 error/certainty/diagnostic code 与计数，禁止响应值/header/URL/model/UID/locator/request identity/SDK repr/credential 的输出或持久化"
  - "WP-103 diagnostic smoke：唯一 provider 请求使用全新进程生成且未记录的 idempotency identity；adapter SDK retry=0，Gateway/operator retry 均未启用。安全结果为 internal_error、unknown、response_choices_invalid，strict_schema_success=false；未输出或持久化 raw response、SDK repr、header、URL、model、UID、locator、provider request ID、request identity 或 credential value"
  - "WP-103 diagnostic smoke 治理/清理：candidate=1、active=0、active slot=0、SecretRef=1 且绑定有效，12 个平台 flags 全关闭，生产 facade/Browser agent caller 未注册；一次性 harness 与精确 bytecode 已删除，运行时 credential 未持久化，既有日志未修改或清理"
  - "WP-103 diagnostic smoke 回归：provider adapter 15/15、Gateway+adapter 29/29；默认/本地 Django check 0 issue、makemigrations dry-run No changes detected、6 文件 py_compile 通过；临时脚本与 bytecode不存在"
  - "WP-103 diagnostic smoke 静态终检：相关 6 文件 trailing whitespace/NUL/超过 119 字符行均为 0；credential URL 仅命中明确用于拒绝测试的 synthetic `.invalid` userinfo fixture，private-key/Bearer/JWT 为 0；router/model diagnostic_code persistence reference 为 0；Git/SVN 最终计数 64/80"
  - "WP-103 fixed diagnostic seam：ProviderTransportFailure 可携带 7 值输入无关 ProviderDiagnosticCode，但 str/repr 仍只有既有 safe error；router 源码守卫证明不持久化 diagnostic_code。Internal GPT/Anthropic 对 generic SDK exception、response mapping 与 contract validation 都安全折叠为 internal_error/unknown + 固定诊断码，不保留 SDK repr/body/header/URL/request identity"
  - "WP-103 fixed diagnostic seam 验证：provider adapter 15/15、Gateway+adapter 29/29，默认/本地 Django check 0 issue，makemigrations dry-run No changes detected，6 文件 py_compile 通过；无 provider/network/credential/数据库/route/flag/facade 调用或变更"
  - "WP-103 fixed diagnostic seam 终检：6 个代码文件 trailing whitespace/NUL/超长行为 0，router/model diagnostic_code persistence reference 为 0；敏感形态只命中 synthetic .invalid userinfo URL 拒绝 fixture，private-key/Bearer/JWT 为 0；双 SSOT YAML 8 键一致、25 章节、唯一 20.5 节、6/124 fence，目标 diff check 仅行尾转换提示，临时 smoke 产物不存在，最终 Git/SVN 64/80"
  - "WP-103 unknown-outcome 只读诊断：未再次调用 provider；workspace 脱敏扫描只发现 logs/app.log 的 4 条 unknown HTTP transport 记录，没有 internal_error、provider/adapter 异常、响应正文或可用 provider server log。既有日志未修改或清理"
  - "WP-103 unknown-outcome 代码路径：adapter safe_transport_failure 会将 completion mapping/SDK 非预期形态安全折叠为 internal_error/unknown；Gateway 另有 response artifact 与 parsed artifact 形成分支。没有经批准的脱敏响应形态时无法安全区分，未增加猜测性修复、重试或 activation"
  - "WP-103 production gate 授权与数据库：操作员已批准一次最小真实内部 GPT smoke 及严格成功后的条件激活；本地 MySQL 只应用 projects.0003～0005、core.0004、ai_orchestration.0001 五个治理 migration，创建一个无原值 environment SecretRef 元数据和一个 candidate Route。legacy compatibility migration 未应用；最终 candidate=1、active=0、root/secondary=false、caller/facade=0"
  - "WP-103 production gate credential bridge：三次 credential/source failure 都是 pre-send/not-sent；根因是同步 Django ORM credential source 在 async event loop 内调用。Internal GPT/Anthropic adapter 改为在 SDK 调用前以 sync_to_async(thread_sensitive=True) 消费 invocation-scoped source，不缓存 secret；adapter 契约验证同步数据库风格 source 无 running event loop"
  - "WP-103 production gate smoke：修复后唯一真正发送的请求收到 HTTP 200，但 SDK/adapter 解析或映射结果为 internal_error，dispatch certainty=unknown，没有 strict Schema success evidence。按 unknown-outcome 契约没有盲目重试，事务化 Route 激活条件未满足且未执行；后续重试需要新的批准诊断方案和新的 idempotency identity，raw response 不得持久化"
  - "WP-103 production gate 日志与清理：provider transport INFO 曾输出一次 endpoint metadata，但没有 credential/header/response body；httpx/openai/anthropic logger 已设为 CRITICAL 且不传播，原始 metadata 不传播契约已加入。一次性 smoke 脚本与 bytecode 已删除，既有日志未修改或清理，实际 endpoint/model/UID/locator/request identity 未写入 SSOT"
  - "WP-103 production gate 最终验证：provider adapter 13/13；SQLite ai_orchestration 150 项中 147 通过/3 个 MySQL-only 跳过；WP-101/WP-102 205 项中 204 通过/1 个 SQLite concurrency 跳过；requirement/UI/MCP/legacy/activation 62 项中 59 通过/3 个 MySQL-only 跳过；默认/本地 check 0 issue，No changes detected"
  - "WP-103 production gate 离线终检：Internal GPT、Anthropic、provider tests、settings 四文件 py_compile 通过；四个代码文件 trailing whitespace/NUL/超长行为 0；双 SSOT YAML 可解析且 8 个状态键一致，设计保持 25 个编号章节、唯一 20.5 节与 6/124 个成对 fence；目标 diff check 仅行尾转换提示。敏感形态只命中 synthetic .invalid userinfo URL 拒绝 fixture，private-key/Bearer/JWT 为 0；临时 smoke 脚本/bytecode 不存在"
  - "WP-103 action 10 activation：新增零网络、零 secret resolution 的 PromptVersion/LLMModelRoute 事务化 activation/resolution service；同 slot 全候选按 UID 固定顺序 select_for_update，旧 active 退休后激活 candidate。Prompt 精确验证 template/Schema/ToolPolicy/evaluation hash 与 artifact，Route 精确验证 endpoint/capability/provider 和显式 production smoke evidence；缺失、歧义、未知 role/scope 全部固定 configuration_invalid fail closed"
  - "WP-103 action 10 SQLite/MySQL：SQLite 通用 activation/rollout 6/6；完整 ai_orchestration 共 148 项无失败，其中 145 通过、3 个 MySQL-only 用例按设计跳过。真实 MySQL 定向 9/9 零 skip，双 Worker claim 单赢家/CAS conflict/单 attempt/连续 append-only sequence、Prompt/Route race 各精确一个 active、stale lease reclaim 后旧 Worker heartbeat 被拒绝；MySQL 状态机+模型+验收 52/52"
  - "WP-103 action 10 受影响回归/终检：WP-101 flags/wiring + WP-102 Project/SecretRef/Knowledge 共 205 项无失败（204 通过/1 个 SQLite 条件跳过），requirement/UI AI/MCP/legacy facade 53/53；api_testing 无测试文件、assistant 只有占位 tests.py，其兼容新路径由 orchestration 契约覆盖。默认/本地 check、No changes detected、4 文件 py_compile、空白/NUL/行长/凭证形态/activation 网络与 provider SDK import 扫描全绿；无前端变更，未重复 Vue build"
  - "WP-103 action 10 production gate：操作员批准的真实内部 GPT route smoke 未执行，fake/cassette/MySQL 成功不等同生产激活；真实 route 保持 candidate，Gateway/Dify production facade 未注册，Browser agent 与全部 workflow/secondary/caller flags 保持关闭。未调用真实 provider、未读取或输出 credential value、未创建 migration 或 ui_automation.0027，WP-103 保持 VERIFYING"
  - "WP-103 action 9 facade：新增显式注入且默认未注册的 GatewayLegacyFacade/DifySafeFacade seam；中央 dispatch 精确映射 requirement writer/reviewer、UI case/skill 与四个 API caller，root/secondary/caller 关闭返回 legacy，开启后在 facade 前验证 readiness、role、route、SecretRef、显式 common Project UID 与 actor permission；Browser agent production caller 硬拒绝"
  - "WP-103 action 9 safe surface：enabled 路径 defer 且不读取 legacy key/endpoint/model；requirement 必须返回 durable Run UID 且不启动 daemon thread；UI v2 只接受 dict/严格 json.loads，不走 fence/substr/repair/heuristic fallback；API 删除全部 header value、递归敏感命名字段及 URL userinfo/query/fragment；serializer/connection/error 不返回 secret 片段、provider body 或异常原文"
  - "WP-103 action 9 Dify/边界：Dify 使用独立 Project + purpose=other SecretRef facade，不创建 LLMModelRoute/PromptVersion/LLMInvocation；生产 Gateway/Dify facade 均未注册，真实 route 未激活，所有 workflow/secondary/caller flags 保持关闭；无真实 provider/network/DNS/socket、credential value、migration 或 ui_automation.0027"
  - "WP-103 action 9 验证：13/13 SQLite 定向、13/13 本地 MySQL 测试库定向、89/89 SQLite 受影响矩阵、138/138 全 ai_orchestration、默认/本地 check、No changes detected 与 13 文件 py_compile 通过；MySQL 13 项不等于第 18.10 节完整并发/rollout 验收，Action 10 才判断 production activation gate"
  - "WP-103 action 9 文档/工作树终检：状态与 §20.5 YAML 可解析且 7 个关键状态一致，设计 25 个编号章节/124 个成对 fence/唯一 §20.5 与 1.9.8 marker；目标 diff check、未跟踪 facade 空白/NUL 和修改文档敏感形态扫描通过，最终 Git/SVN 64/80。全工作树仅命中既有 ElementManagerEnhanced.vue 尾部空行与行尾转换提示；三次只读 helper 的分隔符、并行非零和 PowerShell 引号失败无副作用且未作为证据，拆分复核通过"
  - "已检查现有 Django/Vue、requirement_analysis、ui_automation、页面图谱/AI 用例/MCP 相关实现"
  - "已验证 Neo4j 5.26.2 Community HTTP/Bolt 可达并通过认证查询；秘密未写入文档"
  - "已验证 Ollama qwen3-embedding:0.6b 可返回 1024 维向量；16 条热批次调用成功"
  - "已只读发现内部 gpt-5.6-sol writer/reviewer 两个活动配置且凭证已配置；未输出 API Key"
  - "已检查 localhost:6333，当前没有可达 Qdrant；WP-202 需要通过 Docker 部署并初始化 collection"
  - "已验证门户 HTTP 可达但 HTTPS 443 拒绝，页面与认证 API 均为非安全 HTTP；未向门户提交真实凭证"
  - "已对 Jira HTTPS 本地登录做且仅做一次门户凭证验证，返回凭证错误；未保存 session、未读取/修改 Issue"
  - "已验证 Jira REST v2 未认证返回 401；Jira 11.3.6、Confluence 10.2.7 由用户确认"
  - "已发现门户未认证 client-info 响应含非空 clientSecret 字段并完成遮罩；未记录/使用该值，建议报告门户维护方"
  - "已验证 Confluence 实际 base URL 为 https://conf.dms365.com，HTTPS/HSTS 正常，REST /rest/api/space 未认证返回 401；页面登录会继续重定向到 HTTP 门户"
  - "用户允许后续通过 Docker 部署 Qdrant；当前不要求 Claude，所有基线 AI role 使用内部 GPT"
  - "用户确认旧 Jira/Confluence PAT 均已撤销；轮换后的 Confluence PAT 身份与 P331/66978175 scope 最小只读验证均返回 200"
  - "PIMC 共 52,205 Issue：测试用例 24,678、测试计划 37、需求 1,625、缺陷 24,193；其余任务类 1,672"
  - "SynapseRT license valid；已从静态资源识别 /rest/synapse/latest endpoint，设计只允许读取子集"
  - "P331 根页面版本 144；child/page/attachment/comment/restriction 可用，descendant/page 返回 500，采用 BFS"
  - "WP-002 验收通过：requirement 4/4、UI AI/MCP 36/36，总计 40/40 tests；Django check、migration check、Vue build 通过"
  - "app_automation 0003 对齐 24 个仅元数据 AlterField，无结构性/自定义 SQL/Python 操作，并在干净测试库应用成功"
  - "WP-001 bundle 1.0.0：18 个 hash 文件、3 cassettes、27 security cases、8 states/10 edges；8 golden tests 与 48 合并回归全绿"
  - "首个基线报告为 docs/baselines/WP-001_GOLDEN_BASELINE.md；manifest SHA-256=d9e773e450718711e53d7e5fb7b6732ea8e81680f85849e58b5d5856b745d793"
  - "WP-001 Git 主提交 3d191e7、完成检查点 3d135dd 已推送 origin/main；SVN 继续按用户要求等待公司网络/代理恢复"
  - "SVN 是权威主线、Git 是同步镜像；.env 已同时被 svn:ignore 与 .gitignore 排除；采用带相同 WP ID 的路径级提交"
  - "WP-101 action 1 验证：python manage.py test apps.knowledge apps.ai_orchestration --verbosity 2，6/6 通过；未建立未使用数据库，Django system check 通过"
  - "WP-101 action 2 验证：13/13 feature flag tests、19/19 与两个 app 的合并窄回归、正常 python manage.py check 全部通过；临时非法字面量由 ai_platform.E003 按预期拒绝且不回显原值"
  - "WP-101 action 3 验证：只读 wiring invariant 为 apps=2 flags=12 urls=2 sample_defaults=12；19/19 窄回归与正常 check 通过，两个 URLConf 仅含 health，未访问外部依赖或输出 secret"
  - "WP-101 action 4 验证：tests.test_ai_platform_wiring 8/8、flags+wiring+两 app 合并 27/27、正常 check 通过；SimpleTestCase 未建库，socket guards 未触发，9 个业务路径在关闭/开启两态均 Resolver404"
  - "WP-101 最终验收：27/27 目标、8/8 黄金契约、4/4 requirement analysis、36/36 UI AI/MCP、40/40 既有合并回归全部通过；默认与 settings_local Django check 均通过，migration check 无漂移"
  - "Vue/Vite 构建成功并仅输出到已清理的系统临时目录，未覆盖现有 frontend/dist；只出现基线已知的 tree-sitter externalization/eval 与大 chunk 警告"
  - "最终验收没有重复外部环境探测、没有读取或输出凭证；WP-101 SVN/Git 均仍未提交且 synchronized=false"
  - "WP-102 action 1 静态审计：现有模型 uid 字段为 0；旧运行时标识仅 UUIDv4；uuid7/uuid_utils 已锁定，但需统一包装，uuid_extensions 返回标准库 UUIDv7"
  - "当前对象存储为 Django filesystem MEDIA_ROOT/default_storage，无 STORAGES/S3 依赖，且旧代码存在直接 path 使用；WP-102 只新增独立 adapter/manifest，不重写旧路径"
  - "当前无 SecretRef/resolver/Fernet-AESGCM backend；旧敏感字段与 serializer 暴露由 WP-103/所属工作包渐进迁移，本轮未读取记录值"
  - "当前无 ProjectionOutboxEvent/dispatcher/dead letter/reconciliation；已有 atomic/select_for_update 领取模式不含 skip_locked/lease/idempotency/投影顺序"
  - "knowledge 与 ai_orchestration 均可从新的 0001_initial 开始；本动作未生成 migration、未运行外部服务或重复已通过测试"
  - "WP-102 action 2 设计证据：DEC-016 与第 4.6 节已明确模型归属、Schema、canonical key/payload、causation 幂等、聚合 head 顺序、lease/ack/requeue、reconciliation、精确 migration 顺序及 inert rollout；第 18.9 节已列专项自动化矩阵"
  - "WP-102 action 2 文档验证：25 个编号章节、100 个成对 Markdown fences、状态/20.5 YAML 可解析且 6 个状态键一致；DEC-016/4.6/18.9/20.5/v1.8.1 各唯一；两文档敏感非空赋值、credential URL、认证材料和已知 token pattern 计数均为 0；文档路径 git diff --check 通过"
  - "WP-102 action 3 实现：新增 apps/core/identifiers.py；Project 保留整数主键并增加 UUIDv7 uid，普通 save 拒绝 UUIDv4/非 v7 与持久化后改写；新增 projects.0003_project_uid_nullable、0004_backfill_project_uid、0005_project_uid_constraints 和 apps/projects/tests_uuid.py"
  - "WP-102 action 3 验证：最终 43/43 合并窄回归通过，包含 12 项 UUID/Project/migration、4 项 requirement analysis 和 27 项 WP-101 flags/wiring/app；SQLite in-memory 测试库完成 0002→0005→反向→恢复最新且已销毁；Django check、makemigrations --check --dry-run 和 py_compile 通过"
  - "WP-102 action 3 最终校验：目标 tracked diff check 通过；6 个 action 文件无 trailing whitespace/NUL，非空敏感赋值、credential URL 与已知 token pattern 计数均为 0；25 个设计章节/100 个 fence 完整，状态/20.5 YAML 一致；全工作树 diff check 仍只命中既有前端 EOF 空行"
  - "WP-102 action 4 实现：新增 apps/knowledge/artifacts 包与 manifest.py；ArtifactManifest v1 固定 schema/枚举/字段约束，UUID 在 Pydantic 规范化前调用 strict parser，canonical storage key 由服务端值派生并由 model validator 逐字节再校验；无 storage I/O、模型或 migration"
  - "WP-102 action 4 验证：14/14 manifest 定向测试与 57/57 合并窄回归通过，覆盖 frozen、JSON/Schema、UUID/alias/hash/大小/MIME/UTC/extra/key 拒绝；Django check、makemigrations --check --dry-run 和 py_compile 通过，测试数据库已销毁"
  - "WP-102 action 4 安全/范围校验：3 个 action 文件无 trailing whitespace/NUL，非空敏感赋值、credential URL 与已知 token pattern 均为 0；未读取凭证、访问外部服务、实现 storage/SecretRef/Outbox 或修改 VCS 登记状态"
  - "WP-102 action 4 状态/文档校验：设计 25 个编号章节/100 个成对 fence，状态与第 20.5 节 YAML 可解析且 6 个状态键一致；两文档敏感扫描和目标 diff check 通过，最终 Git/SVN 状态已复核；全工作树 diff check 仍只命中既有前端 EOF 空行"
  - "WP-102 action 5 实现：新增 apps/knowledge/artifacts/storage.py 并扩展包导出；1 MiB 固定 chunk + 有界 SpooledTemporaryFile 流式 hash/大小，backend 在 hash 后通过 storages[alias] 解析；canonical 已存在/保存后均验证，自动改名副本先清理再验证 winner，不一致 canonical 永不覆盖/删除"
  - "WP-102 action 5 验证：21/21 storage 定向测试与 78/78 合并窄回归通过，覆盖空文件、双限、流失败、幂等/独立 artifact、损坏冲突、自动改名竞态/清理失败、tampered manifest、open/verify/delete、禁止 .path 和临时 filesystem；check、migration drift、py_compile 通过"
  - "WP-102 action 5 安全/范围校验：3 个 action 文件无 trailing whitespace/NUL/超长行，非空敏感赋值、credential URL、已知 token pattern 和生产 .path() 调用均为 0；测试库/临时 filesystem 已清理，未读取凭证、访问外部服务、实现 SecretRef/Outbox 或修改 VCS 登记状态"
  - "WP-102 action 5 隔离修正：首版 override_settings filesystem 测试因导入期默认 storage cache 在 workspace media 留下空目录；确认本轮归属且文件数为 0 后逐级清理，改为 registry seam 显式绑定 TemporaryDirectory backend；修正后 21/21、78/78 重跑通过，media/projects 与 Git/SVN 副产物均为 0"
  - "WP-102 action 5 状态/文档校验：设计 25 个编号章节/100 个成对 fence，状态与第 20.5 节 YAML 可解析且 6 个状态键一致；两文档敏感扫描和目标 diff check 通过；正常全工作树 diff check 仍只命中既有前端 EOF 空行"
  - "WP-102 action 6 实现：apps.core.models 新增固定 scope/purpose/provider/status 枚举、UUIDv7 SecretRef、canonical identity helper 和模型 UID/identity 不可变保护；任意 caller digest 在字段校验前由 canonical hash 覆盖，environment/Vault locator/version fail closed 且错误/str/repr 不回显 locator，模型无原值、密文、任意 metadata 或 JSONField"
  - "WP-102 action 6 migration：core.0004_secret_ref 精确依赖 core.0003 + projects.0005 + AUTH_USER_MODEL，只含 CreateModel/AddIndex/AddConstraint；scope/project、purpose/status、provider format、name 和 identity hash 有 DB checks，identity hash unique，无 RunPython/RunSQL、legacy 数据读取/修改或真实数据库 migrate"
  - "WP-102 action 6 验证：28/28 SecretRef 模型/DB constraint/forward-reverse migration 定向测试与 106/106 合并窄回归通过；隔离测试库完成 core.0003→0004→0003→leaf 并销毁，Django check、全局 makemigrations --check --dry-run 和三文件 py_compile 通过"
  - "WP-102 action 6 安全/范围校验：3 个 action 文件无 trailing whitespace/NUL/超长行，非空敏感赋值、credential URL、已知 token pattern 均为 0；未读取凭证源、访问外部服务、实现 resolver/环境值读取/真实 Vault/API/Outbox 或修改 VCS 登记状态"
  - "WP-102 action 6 状态/文档校验：设计 25 个编号章节/100 个成对 fence，状态与第 20.5 节 YAML 可解析且 6 个关键状态一致；两文档敏感扫描和目标 diff check 通过，最终 Git/SVN 状态在结束前复核"
  - "WP-102 action 7 实现：新增 apps.core.secrets 稳定入口、provider-neutral primitives、environment provider、Vault protocol/unavailable 与 resolver；显式 expected_project_uid/purpose，按 scope→purpose→active→provider fail closed，所有错误固定 code/message 且不保留 provider 原始异常，redacted value 仅 consume() 显式取值"
  - "WP-102 action 7 安全边界：environment 每次解析即时读取且无跨调用缓存；redacted str/repr/format 固定遮罩并拒绝默认 JSON/pickle；默认 Vault 无 client/import/socket 调用；未新增 SecretRef serializer/view/router/admin，未读取 .env/凭证记录、legacy 敏感字段或访问外部服务"
  - "WP-102 action 7 验证：backend.settings_local 下 12/12 定向与 118/118 合并窄回归通过，隔离 SQLite 测试库已销毁；默认/本地 Django check、makemigrations --check --dry-run 和六文件 py_compile 通过。首次默认 settings 定向命令在测试前因本机 MySQL 拒绝连接失败，未读凭证/改真实库，未把 SQLite 报告为 MySQL 并发验收"
  - "WP-102 action 7 静态校验：6 个 action 文件无 trailing whitespace/NUL/超长行，非空敏感赋值、credential URL、已知 token pattern、生产网络 import/call 与生产 logging import/call 均为 0；默认 Vault 零网络和 provider 异常/log/traceback 无泄露均有自动测试"
  - "WP-102 action 7 状态/文档校验：设计 25 个编号章节/100 个成对 fence、状态 6 个成对 fence；状态 2 个 YAML 与第 20.5 节 YAML 可解析且 7 个关键状态一致；两文档非空敏感赋值/credential URL/已知 token pattern 为 0，目标 diff check 通过；全工作树仍只命中既有前端 EOF 空行，最终 Git/SVN 已复核"
  - "WP-102 action 8 实现：apps.knowledge.projections 新增只接受 JSON 原生类型的 sorted/compact/UTF-8 canonical payload、262144-byte/有限数值/16 个规范化敏感完整 key 与明显 Authorization/Cookie/PEM 值拒绝，以及含 project/target/aggregate/causation/event/schema/payload hash 的 SHA-256 idempotency；错误不回显输入，token_count/secret_ref_uid 非误报"
  - "WP-102 action 8 Schema/migration：新增 ProjectionAggregateCursor 与 ProjectionOutboxEvent 全部 target/status/lease/error/dead-letter/requeue/audit 字段、聚合与 sequence 唯一性及 target/identifier/schema/digest/status/attempt/code DB checks；knowledge.0001 精确依赖 projects.0005 + AUTH_USER_MODEL，只建两表/索引/约束，无 RunPython/RunSQL 或后续业务表"
  - "WP-102 action 8 enqueue/验证：必须处于调用方外层 atomic，幂等预查→锁定/竞态安全创建 cursor→锁内复查→分配 sequence→创建 pending event；重复不耗 sequence、repair causation 连续、外层 rollback 无业务/cursor/event。38/38 定向与 156/156 合并窄回归、隔离 migration 正反向、默认/本地 check、migration drift、六文件 py_compile 全绿"
  - "WP-102 action 8 安全/范围：6 个 action 文件无 trailing whitespace/NUL/超长行，非空敏感赋值、credential URL、known token、生产网络/logging/on_commit call 均为 0；未新增 serializer/view/router/admin、dispatcher/handler/dead-letter/reconciliation/Celery 或外部调用。SQLite 仅验证串行语义，未声称 MySQL 并发/skip_locked 验收"
  - "WP-102 action 9 registry/claim：新增无全局注册的 ProjectionHandlerRegistry，以 target/event/schema 精确匹配；claim 只选已注册、ready pending/retry、sequence=last_completed+1 的 head，在自行持有的短事务内递增 attempts 并写 worker/随机 UUIDv4 lease/expiry，handler 接收 detached payload 副本并在 claim 提交后运行"
  - "WP-102 action 9 lease/state：ack/retry/dead-letter 按 cursor→event 加锁并校验 processing、当前 head、未过期 matching token；ack 仅推进一次 cursor，retry 使用 UID 派生 0～20% jitter/指数退避/300 秒 cap，max-attempt 或 permanent failure dead-letter且阻塞后续，stale/expired/reused worker 结果拒绝"
  - "WP-102 action 9 recovery/security：lease reaper 保留 attempts 并 retry/dead-letter；actor/reason head-only requeue 保留 dead-letter/error evidence。未知异常只写 handler_unexpected + 内存 SHA-256 digest，无原始文本/log；fake crash-before-ack 两次调用只产生一次 idempotency effect。无真实 handler、网络、on_commit、Celery task/beat 或 reconciliation"
  - "WP-102 action 9 验证：SQLite 下 34/34 可执行定向项通过，真实 MySQL 双 worker 并发 1 项因无 MySQL 条件跳过；分支测试确认 MySQL 请求 skip_locked=True 且缺能力 fail closed，但未声称真实并发验收。最终合并发现 191 项，190 通过/1 跳过；默认/本地 check、migration drift、三文件 py_compile 与静态安全扫描全绿"
  - "WP-102 action 10 check/registry：新增无全局实例的 ProjectionReconcilerRegistry，以 target/aggregate_type 精确匹配；ProjectionDrift frozen/slotted 且只有规范 11 字段，六种 drift 闭集完整。fake check 在 SimpleTestCase 下零数据库访问，身份与初始空 repair_event_uid 再校验，provider 异常转换为固定无原文错误且不写日志"
  - "WP-102 action 10 repair：调用方必须已处于 atomic；repair plan 经既有 canonical payload/敏感内容校验，只调用 enqueue_projection_event 创建 head-ordered event。自动生成或复用 UUIDv7 causation；同 causation/同内容返回已有标准库 event UUID 且不耗 sequence，变更 plan 固定冲突，外层 rollback 不留 cursor/event，未注册 handler 不领取"
  - "WP-102 action 10 范围/验证：无模型/migration/settings/API/Celery 改动，无真实 reconciler/handler 或 Qdrant/Neo4j/S3/MinIO/Vault/模型网关调用。21/21 定向、Projection 三模块 93 通过/1 MySQL 条件跳过、最终 212 项中 211 通过/1 条件跳过；默认/本地 check、migration drift、py_compile 及两文件空白/NUL/行长/敏感形态/网络/logging/on_commit/Celery/隐式 registry 扫描全绿"
  - "WP-102 最终验收：第 18.9 节专项矩阵无未解释失败；真实 MySQL 双 worker 并发因环境不可用保持显式条件跳过并记为未验收，未以 SQLite 替代。WP-102 标记 DONE，WP-103 排为 READY，本轮不自动启动后继实现"
  - "WP-102 action 10 文档/工作树校验：设计 25 个编号章节/100 个成对 fence、状态 6 个成对 fence；状态 2 个 YAML、设计 3 个 YAML 与第 20.5 节均可解析，8 个状态键一致；两文档非空敏感赋值、credential URL、known-token 为 0，目标 diff check 仅有行尾转换提示；最终 Git/SVN 状态已复核，全工作树 diff check 仍只命中既有前端 EOF 空行及行尾转换提示"
  - "WP-103 action 1 恢复/范围：完整读取状态 1,173 行与设计 3,097 行，开工 Git 53 项/SVN 66 项且 AGENTS.md 为 0；已有 UI、前端、日志、数据库、migration、前序 WP 和文档改动全部保留，无 add/commit/push/回退/清理"
  - "WP-103 action 1 ai_orchestration：15 个骨架文件，业务模型、业务 migration、Gateway protocol/provider、workflow task 与业务 API 均为 0，仅有固定无秘密 health；ai_orchestration.0001_initial 空间未被占用"
  - "WP-103 action 1 legacy 审计：静态确认 requirement_analysis.AIModelConfig、api_testing.AIServiceConfig、assistant.DifyConfig 三套明文配置和无人导入的 requirement_analysis.ai_models 重复模块；四个 app 存在 raw httpx/requests、LangChain 或 Dify REST 直连，未读取任何记录值"
  - "WP-103 action 1 治理缺口：当前无 AIRun/ContextBundle/RetrievalTrace/immutable PromptVersion/LLMInvocation、CAS/lease/checkpoint/idempotency、统一 structured output/repair、Retry-After、安全错误分类、token/context/cost/request ID 持久化、ToolPolicy 或 AI_WORKFLOW_V2；根开关也不门闩 legacy 调用"
  - "WP-103 action 1 migration：下一编号为 ai_orchestration.0001、requirement_analysis/api_testing/assistant.0003、ui_automation.0027；新 orchestration 依赖 core.0004 + projects.0005 + AUTH_USER_MODEL。migration 禁止读取/复制/记录/输出旧 secret，只允许 nullable SecretRef link→管理员外部配置并绑定→dual-read 验证→关闭旧读→独立清字段"
  - "WP-103 action 1 候选边界：核心治理与 requirement generation 属于 WP-103；UI case generation/API testing 经 compatibility Gateway 纳入；Browser Use 先兼容 Gateway、完整 AIRun 迁移留给 WP-602；Dify 不是 LLM provider，只处理 SecretRef/安全错误兼容；MCP secret 留给所属 WP/WP-801。该结论须由 DEC-017 固定后才可实现"
  - "WP-103 action 1 验证：只读审计且无产品变更，未重跑 WP-102 212 项矩阵或既有 AI 测试，未重复环境探测；database record/credential source/secret value/external call/migration/product code/VCS registration 均为 0"
  - "WP-103 action 1 文档/工作树终检：状态/设计 2/3 个 YAML 均可解析、6/100 个 fence 成对、25 个编号章节、8/8 状态键一致；非空敏感赋值、credential URL、常见 token/private-key 形态与 NUL 为 0，目标 diff check 仅行尾转换提示；最终 Git/SVN 53/66 项与开工一致"
  - "WP-103 action 2 恢复/范围：以 UTF-8 完整读取状态 1,286 行和设计 3,112 行；输出截断区段以小分片补读。重新执行 git status --short 与 svn status，开工仍为 53/66 项；所有 UI、前端、日志、数据库、migration、前序 WP 与文档资产保留"
  - "WP-103 action 2 DEC-017：选择统一持久治理核心 + compatibility facade + SecretRef + 双门闩/caller allowlist，拒绝逐 app 永久分叉和一次硬切；新路径失败不按请求回退 legacy 明文，Dify 明确不是 LLM provider，Browser Use 完整迁移留 WP-602"
  - "WP-103 action 2 Schema：第 4.7 节固定 AIRun/AIRunStage/AIRunTransition/ContextBundle/RetrievalTrace/PromptVersion/LLMModelRoute/LLMInvocation 字段、DB identity/active slot、append-only transition、CAS/UUIDv4 stage lease、reference-only checkpoint 与 Run/Stage/Invocation 三层 canonical idempotency"
  - "WP-103 action 2 Gateway：固定 internal GPT 官方 async SDK/max_retries=0、默认未注册 Claude、受信 endpoint alias + SecretRef、严格 structured output、仅 BOM/完整 JSON fence 规范化、一次 schema repair、deny-all ToolPolicy、token/cost/request ID 与安全错误/unknown outcome 恢复"
  - "WP-103 action 2 migration/rollout：固定 ai_orchestration.0001 与 requirement/api_testing/assistant.0003 schema-only 顺序，无 RunPython/RunSQL/secret read/copy/log；ui_automation.0027 不为纯 facade 创建。root + AI_WORKFLOW_V2 + caller allowlist 默认关闭，按 requirement→UI/API 分 caller 灰度"
  - "WP-103 action 2 测试门：第 18.10 节覆盖 contracts、模型/migration、CAS/lease/watchdog、Context/Prompt/route、fake Gateway/repair/retry/fallback/unknown、usage/cost、安全、legacy/flags、MySQL 并发与 route activation；缺真实 MySQL 时 WP 保持 VERIFYING/flag off"
  - "WP-103 action 2 范围/验证取舍：仅修改双 SSOT，不生成 model/migration/Prompt/route，不运行产品测试或真实 provider smoke，不重复环境探测，不读取 database record/.env/credential/legacy key，也无外部调用、VCS add/commit/push/回退/清理"
  - "WP-103 action 2 文档终检：状态/设计 2/3 YAML、6/124 fence、25 个编号章节、8/8 状态键、10/10 run type、15/15 role 全部解析/唯一；旧冲突 marker 与敏感赋值/credential URL/token/private-key/NUL 为 0，目标 diff check 仅行尾提示；最终 Git/SVN 53/66 项"
  - "WP-103 action 3 恢复/保护：完整读取状态 1,442 行和设计 3,699 行，截断段均以小分片补读；开工 Git/SVN 为 53/66 项、AGENTS.md 为 0。所有 UI、前端、日志、数据库、migration、前序 WP 与双文档资产保留，无 add/commit/push/回退/清理"
  - "WP-103 action 3 contracts：新增纯 apps.ai_orchestration.contracts；固定 10 run type、15 role、2 provider、8 caller、Run/Stage/Invocation/Retrieval/Prompt/Route status、18 safe/CAS error 等 18 类闭集，并提供字符串子类规范化、unknown/bool fail-closed parser；无 Django model/provider SDK/network/logging import"
  - "WP-103 action 3 canonical/idempotency：只接受 exact JSON native type，拒绝 NaN/Infinity、循环、非字符串 key、UUID/Decimal/tuple/set/bytes 与 scalar/container subclass；sorted/compact/UTF-8/ensure_ascii=false/allow_nan=false。Run/Stage/Invocation 使用显式 object field 和 exact golden bytes/SHA-256，未用字符串拼接，public error 不回显输入"
  - "WP-103 action 3 ToolPolicy：strict/frozen/extra-forbid v1 默认 deny-all；tool/effect 有序去重、argument Schema hash 精确覆盖、nested mappingproxy 深冻结并显式序列化，policy_hash 只由 canonical identity 计算且拒绝 caller 输入；unknown/malformed/exhausted/unapproved call 均 deny，sensitive_write 必须 explicit"
  - "WP-103 action 3 验证：测试先按预期因 contracts 模块不存在失败；首版实现 23 通过/1 失败/1 error，分别定位为 golden hash 抄写错误和 mappingproxy 缺 Pydantic serializer，修正后 25/25；补全 error/scope 全闭集后最终纯单元 26/26、app 29/29、flags+wiring+app 50/50，全程未建未使用数据库"
  - "WP-103 action 3 静态/范围：默认/本地 Django check、makemigrations --check --dry-run、两文件 py_compile 通过；两文件 trailing whitespace/NUL/超长行/非空敏感赋值/credential URL/known token/private-key 为 0。models.py、migration __init__ 和 feature_flags 时间戳保持开工值，无 DB/.env/secret/外部调用或环境重复探测"
  - "WP-103 action 3 文档/工作树终检：状态/设计 2/3 YAML、6/124 fence、25 个编号章节与 8/8 状态键通过；目标四文件敏感赋值/credential URL/known token/private-key/NUL 为 0，双文档 diff check 仅行尾提示。全工作树仍只命中开工前 ElementManagerEnhanced.vue EOF 空行；最终 Git/SVN 保持 53/66 项"
  - "WP-103 action 4 恢复/保护：承接已完成的状态 1,566 行与设计 3,711 行 UTF-8 全量读取证据，开工 Git/SVN 仍为 53/66 项；全部既有 UI、前端、日志、本地数据库、migration、前序 WP 和双文档资产保留，无 add/commit/push/回退/清理或环境重复探测"
  - "WP-103 action 4 模型：新增 model_support/run_models/context_models/llm_models 并统一 models 导出；八模型全部 UUIDv7，Stage lease UUIDv4。Run 只冻结 service 提供的 idempotency key，Stage/Invocation 从已持久公式输入重算；Context/Trace/Prompt/Route identity、ArtifactManifest project/type/hash、SecretRef purpose/status/scope、cross-run/stage/project 均再校验"
  - "WP-103 action 4 恢复/不可变：checkpoint 只接受空对象或严格 UID/version/hash/ref schema，canonical bytes 上限 65,536，并复核 run/workflow/current stage。普通 save 读取持久 identity 拒绝改写；QuerySet update/bulk_update 拒绝 identity/active slot；Transition 实例与 QuerySet update/bulk/delete 全 append-only"
  - "WP-103 action 4 active/lease/result：Prompt/Route active slot 为 server-derived nullable unique hash；processing Stage 必须完整 owner/UUIDv4 token/expiry，其他状态全空。Invocation 成功要求 accepted + response/parsed artifact/hash + finish/completed；invalid provider request ID 只留 hash；usage/cost 缺失保持 NULL，cost_complete=false 不伪造 0/currency"
  - "WP-103 action 4 migration：ai_orchestration.0001_initial 精确依赖 core.0004、projects.0005 与 AUTH_USER_MODEL，只含八 CreateModel、循环 FK 的三个 AddField、AddIndex/AddConstraint；historical bases 仅 models.Model，无 RunPython/RunSQL/seed/legacy import/环境读取/网络调用"
  - "WP-103 action 4 缺陷闭环：首轮运行时测试发现空 checkpoint 被 blank=False 拒绝；修为 blank=True。首轮 DB 旁路发现 nullable regex 的 SQL UNKNOWN 可放行；必填 active/output/result/request-ID/price/cost/requeue/degraded 分支补显式 IS NOT NULL，并收紧 processing lease 双向约束；修正后 11 静态 + 29 模型/DB 项全绿"
  - "WP-103 action 4 验证：42/42 action 定向通过；隔离 SQLite 库完成无表→0001、unique/check、反向无表→恢复 leaf且已销毁；WP-101 flags/wiring + ai_orchestration 合并 92/92。默认/本地 check、全局 migration drift、9 文件 py_compile 通过；未把 SQLite 结果声称为真实 MySQL 并发验收"
  - "WP-103 action 4 安全/工作树：9 个 action 文件 trailing whitespace/NUL 为 0，8 个非生成文件超长行为 0；非空敏感赋值、credential URL、known token/private-key、production network/environment/logging 路径均为 0。首次反引号 whitespace pattern 产生 20 个假阳性，改用十六进制扫描后为 0；最终 Git/SVN 仍为 53/66，无 VCS 登记变化"
  - "WP-103 action 4 文档终检：再次确认全局 migration drift 无变化；状态/设计 2/3 个 YAML、6/124 个成对 fence、25 个编号章节与 8/8 当前状态键一致；双文档 concrete sensitive assignment、credential URL、known token/private-key/NUL 为 0，目标 diff check 通过。全工作树仍只命中既有 ElementManagerEnhanced.vue:2023 EOF 空行，最终 Git/SVN 为 53/66；首轮 locale-sensitive 中文断言 helper 假阴性已用 ASCII 锚点复核通过"
  - "WP-103 action 5 验证：直接合并 state-machine/model-record/migration 命令在外层 64 秒包装时限内终止，未产生 Django 失败；拆分后状态机 13/13、模型记录 29/29、migration 往返 2/2（50.701 秒）均通过。加上纯 app 40/40 与 flags/wiring+pure-app 61/61，覆盖的拆分总集为 105 项；隔离 SQLite 只证明串行语义，不替代真实 MySQL 并发验收，AI_WORKFLOW_V2 仍关闭"
notes:
  - "WP-103 action 10 非产品失败：当前 shell 无 rg，静态检索改用 Select-String；首次全 app SQLite 外层约 124 秒超时且无 Django failure，延长后 148 项无失败（145 通过/3 跳过）；首次 compile/test helper 因错误假设返回对象而只执行 compile；一次单测类标签写错产生 loader error，正确标签重跑通过；一次多 hunk 文档 patch 因锚点不匹配原子失败；首次文档终检的中文精确 header literal 经 PowerShell pipe 后编码假阴性，改用 ASCII 边界/版本断言通过。均无网络、业务数据库、凭证或部分文件副作用，未作为最终通过证据"
  - "现有 .gitignore 的 apps/*/migrations/* 规则会隐藏五个 WP-102 migration（projects.0003～0005、core.0004 与 knowledge.0001），SVN 当前将其显示为未登记文件；本动作未修改用户 .gitignore、未 svn add/git add，WP-102 提交前必须对精确路径执行 SVN add，并在 Git 镜像中显式 force-add migration，禁止 git add ."
  - "SecretRef 手工 migration 首次 drift 检查定位出 purpose/status __in 的 tuple/list state 差异；改成与模型一致的 list 后最终无漂移。一次只读敏感赋值扫描因 PowerShell 引号解析失败，改用等价模式后零命中；首次 fence helper 因 PowerShell 解释反引号误计空串，改用 chr(96) * 3 后确认 100 个 fence；均无文件副产物、产品行为变化或凭证访问"
  - "SecretRef 首轮 28/28 与 106/106 全绿后的终检发现超长 caller hash 会在 clean 重算前先触发字段校验；调整为 full_clean 前无条件覆盖并扩展合法长度/错误格式/超长输入后，28/28、106/106、check、migration drift、py_compile 与静态扫描再次全绿"
  - "本动作首次 migration 依赖扫描因 PowerShell regex 引号错误失败，改用 SimpleMatch 后确认既有依赖；首次 UUID save 校验补丁因把 tests anchor 放到 models hunk 而未应用；最终验证证据的首次多文件 patch 含空 hunk而未应用。两次 apply_patch 均原子失败、无部分改动，修正后通过"
  - "全工作树 git diff --check 仅因会话开始前已修改的 frontend/src/views/ui-automation/elements/ElementManagerEnhanced.vue 尾部新增空行返回非零；该用户改动未触碰，两个目标文档自身检查通过"
  - "文档校验 helper 曾因 PowerShell 变量插值和 inline Python 引号写法失败；修正 helper 后 YAML parse/一致性检查通过，不是产品或文档内容失败"
  - "2026-07-17 SVN 连接超时且未产生 revision；用户要求网络/代理恢复前不提交 SVN，当前允许先做路径级本地 Git 提交"
  - "Git 设计检查点为 9c528c9，WP-002 代码提交为 9e28eaa；远端 push 会包含本轮前已领先 origin/main 的两个既有提交，因此暂缓并保留范围确认"
  - "用户已授权全部 5 个领先提交；2026-07-17 使用单次空代理参数推送成功，origin/main 为 ea3f713，全局代理配置未改变"
  - "仓库当前可能存在用户未提交改动；实施会话必须重新检查 git/svn 状态并保留"
  - "2026-07-17 恢复时已发现 feature flags、settings/root URL/.env.example 接线和综合测试的未登记中断实现；按用户资产保留，需按 next action 顺序审计，不能仅因文件存在宣称完成"
  - "设计 v1.7.1 已澄清 12 个 WP-101 全局根开关与后续读写/迁移二级开关的层级；这是一致性修正，无实现偏差、无新增 ADR"
  - "WP-101 health include 位于通用 api/ include 之前以防未来 catch-all 遮蔽；当前 URL 行为与既有路由兼容，无设计偏差"
  - "设计 v1.7.2 完成 WP-101 并仅将 WP-102 切换为 READY；收到后续继续指令后才在 v1.8.0 启动 WP-102"
  - "WP-102 action 1～10 已完成且无设计偏差；Reconciliation 草稿曾返回额外 result wrapper，规范终检后在形成完成证据前收敛为直接返回标准库 event UUID 并重跑最终矩阵。WP-102 已 DONE；下一入口 WP-103 READY，首动作仅静态盘点，不读取配置值、不调用模型网关或生成 migration"
  - "action 10 首个并行扫描批次因 rg 零匹配的预期退出码 1 被编排层提前终止，未作为证据；拆分后重新执行最终 212 项矩阵与计数扫描均通过。一次 stale-marker 只读命令因 PowerShell 引号错误失败、一次文档 patch 因非法空 hunk 原子失败，修正后无部分文件副作用"
  - "WP-103 action 1 的首个并行 inventory 因一个预期零匹配 rg 返回 1 被编排层终止，改为显式计数后成功；一次 URL inventory 假设了不存在的 assistant/urls_config.py，确认实际 urls.py + views_config.py 后重跑；一次 AST 审计因 UI views.py 带 UTF-8 BOM 失败，改用 utf-8-sig 后成功；一次 PowerShell 正则嵌套引号解析失败，改用简单模式后成功。均为只读 helper，无文件、网络、数据库或凭证副作用"
  - "action 1 文档终检的首个 YAML helper 因 PowerShell 剥离内嵌引号/反引号而在 Python parse 前失败；改用 chr(96) 构造 fence 后重跑通过。失败命令未写文件、未访问网络/数据库/凭证，未用作验证证据"
  - "WP-103 action 2 首次并行状态/AGENTS 检查因 rg 对零 AGENTS 返回 1 而整体无证据；改用完整 Git/SVN 命令重跑。一次递归 Get-ChildItem AGENTS 枚举超过 10 秒被终止，随后快速 rg 明确计数为 0；一次目标 rg 把 Windows wildcard 当字面路径失败，改为目录/精确文件复核。均只读、无文件/网络/数据库/凭证副作用"
  - "action 2 一致性修正的首个多 hunk patch 因一个旧摘要锚点未精确匹配而原子失败；定位后拆分补丁成功，无部分文件副作用。全工作树 diff check 仍只因开工前 ElementManagerEnhanced.vue 尾部空行返回非零，目标双文档自身通过"
  - "WP-103 action 3 首个并行 Git/SVN/AGENTS 批次因 AGENTS 零匹配的 rg 退出码 1 未返回其余结果，随后拆分重跑确认 Git/SVN 53/66 与 AGENTS 0；一次 whitespace helper 把 PowerShell 单引号中的反引号误作 tab 而产生 4 个假阳性，改用十六进制空白类后确认 0。两者均只读且未用作最终证据，无文件/网络/数据库/凭证副作用"
  - "实际 PIMC 测试用例 24,678，容量按 10 万～100 万 chunk 档设计"
  - "被测环境为用户独占，允许 SUT 内全量操作；外部副作用仍需 allowlist"
```

---

## 21. 变更控制、ADR 与待确认参数

### 21.1 变更流程

任何新增/变更需求按以下模板写入本文或独立 ADR 后从本文链接：

```markdown
## ADR-XXX 标题
- Status: proposed/accepted/superseded
- Date/Owner:
- Context: 为什么需要决策，现状证据是什么
- Options: 至少两个可行方案及成本/风险
- Decision: 选择什么
- Consequences: 数据、API、安全、迁移、运维、成本影响
- Affected: DEC/FR/AC/WP/Schema/Prompt/feature flags
- Rollback/Migration:
```

变更影响检查顺序：产品范围 → 数据/版本 → 本体/检索 → 模型/Schema → API/UI → 权限/安全 → 迁移/回滚 → 测试/评测 → WP 依赖。未经该流程，不允许通过临时 prompt 改变核心行为。

### 21.2 已接受决策索引

| ID | 决策 | 状态 |
|---|---|---|
| DEC-001 | MySQL 保持事务主库 | accepted |
| DEC-002 | Neo4j 为领域/UI 图查询主存储，Outbox 同步 | accepted |
| DEC-003 | Qdrant 为 dense+sparse 向量检索存储 | accepted |
| DEC-004 | 主执行器为 Playwright Python async，不以 CLI/Browser Use 作为主链路 | accepted |
| DEC-005 | LLM 规划，确定性代码校验/执行 | accepted |
| DEC-006 | 新聚合根 UUIDv7 + 不可变版本 | accepted |
| DEC-007 | 所有基线角色使用内部 GPT；reviewer 隔离运行，Claude 仅可选 challenger | accepted |
| DEC-008 | 显式本体 + Local GraphRAG，Global 摘要按需 | accepted |
| DEC-009 | Ollama qwen3-embedding:0.6b 为默认 dense，lexical-v1 sparse 与独立 reranker 补充 | accepted |
| DEC-010 | 容量按至少 1 万用例、10 万～100 万 chunk 档规划 | accepted |
| DEC-011 | 独占 SUT 可启用全量写/破坏操作，跨系统副作用仍需 allowlist | accepted |
| DEC-012 | 首批源严格限定 Jira PIMC 与 Confluence P331/66978175，默认空白名单 | accepted |
| DEC-013 | SynapseRT 使用独立只读 adapter，禁止 ingestion 调用写/执行/AI endpoint | accepted |
| DEC-014 | 原 SVN 单 VCS 决策 | superseded by DEC-015 |
| DEC-015 | SVN 权威主线 + Git 同步镜像；相同 WP ID、路径级提交、记录 revision/hash 与 divergence | accepted |
| DEC-016 | UUIDv7 统一入口 + 兼容 Project UID；immutable ArtifactManifest/storage adapter；引用型 SecretRef；有序租约 Projection Outbox/reconciliation，默认 inert | accepted |
| DEC-017 | 持久化 AIRun/Stage/Transition + immutable Context/Prompt/Route/Invocation；provider-neutral Gateway、SecretRef、双门闩/caller allowlist 与无明文 fallback 渐进迁移 | accepted |
| DEC-018 | 不可变知识版本 + deterministic chunk；隔离 quarantine/服务端安全检查；CAS/lease/checkpoint ingestion；SourceSyncCursor 通用 inert Schema | accepted |
| DEC-019 | compatibility-hashed Qdrant dense+sparse + deterministic point/payload；Project/ACL/current 双层授权；Outbox staged-ready/reconcile、独立读写门闩与 alias 回填回滚；WP-303 只消费安全 vector seam | accepted |

### 21.2.1 DEC-017：可恢复 LLM 治理核心与 legacy 渐进迁移

- **Status**：accepted
- **Date / Owner**：2026-07-20 / root + user
- **Context**：现有 requirement analysis、UI automation、API testing 与 assistant 各自直连 provider/workflow，配置、线程/任务、Prompt、JSON 修复、重试、错误和日志策略不一致；三套配置仍有明文 secret 字段。`ai_orchestration` 只有 inert 骨架，既有设计只给出 AIRun/Gateway 摘要，尚不足以唯一生成模型、migration、状态机和恢复代码。必须在不一次性重写旧 API、不中断旧行为、不读取或搬运 secret 的前提下建立统一治理核心。
- **Options**：
  1. 在每个 legacy app 内分别修补 retry/Schema/SecretRef。改动局部，但会永久保留多套状态机、调用记录和安全语义，无法满足跨工作流恢复/成本/审计，拒绝。
  2. 一次硬切所有 caller 到新 Gateway 并删除旧配置。表面收敛快，但无法安全回滚，Browser Use/Dify 语义不同，且会迫使 migration 处理旧 secret，拒绝。
  3. 新建默认 inert 的统一 Run/Context/Prompt/Route/Invocation 核心；以 SecretRef、双门闩和闭集 caller facade 分阶段切换，旧字段保持到零读观察后另行删除。选择该方案。
- **Decision**：采用第 4.7 节八模型、append-only transition、CAS/UUIDv4 stage lease、reference-only checkpoint 与三层幂等；Context/trace/request/response 正文进入受控 ArtifactManifest，不进普通日志/错误。Gateway 使用 provider-neutral protocol；内部 GPT 为基线，Claude 仅可选批准 route；Dify 不伪装成 LLM provider。Structured output 只允许严格 parse、两种语义不变规范化和一次独立 Schema repair；tool 默认 deny。provider timeout 的 unknown outcome 先 lookup/reconciliation，不能盲目重发。legacy 只按 caller 分流，新路径失败不得回退明文。
- **Consequences**：增加八张治理表、对象 artifact、状态机与专项测试成本，但获得可恢复、可解释、可计费、可审计和可逐 caller 回滚的统一入口。Prompt/route activation 需要显式评测/capability 证据；真实 MySQL 并发和 route smoke 未通过时 flags 必须关闭。Browser Use 完整 agent/tool 恢复推迟到 WP-602，Dify 只做 SecretRef/安全错误兼容。
- **Affected**：DEC-005/007/016；FR-2/4/5；AC-204/205/602/603/606；第 3.5、4.3、4.7、12、13、14.3、15.2、15.5、18.10 节；WP-103、WP-401/402、WP-602、WP-801/802；Prompt/Schema/feature flags。
- **Migration / Rollback**：先建 `ai_orchestration.0001_initial`，再给 requirement/API testing/assistant 增加 nullable compatibility FK；全部 schema-only、无 RunPython/RunSQL/secret read。管理员外部配置 SecretRef/route/prompt 后按 caller 灰度。旧字段删除前可 secondary=false/移除 caller 回旧路径；删除后不能 reverse 恢复 secret，只能关闭新入口并从正式 secret source 重新供应。完整顺序见第 4.7.12～4.7.14 节。

### 21.2.2 DEC-018：不可变知识版本、安全 quarantine 与可恢复 ingestion

- **Status**：accepted
- **Date / Owner**：2026-07-23 / root + user
- **Context**：`apps.knowledge` 当前只有 WP-102 Projection Outbox 两表；第 4.3/5 节的旧摘要不足以唯一生成 Source/Artifact/Revision/Chunk/Job Schema。legacy requirement parser 依赖本地 `.path`，UI case upload 一次性读入并在 Web 进程解析容器，均不满足大文件限界、对象存储、安全隔离、幂等、恢复和无原文错误面。远端 connector 又共同需要 cursor；若推迟公共 Schema，会让 WP-203/WP-204 争抢同一 migration。
- **Options**：
  1. 直接复用两个 legacy parser，并用单表记录上传结果。改动少，但绑定本地 path/整文件内存，无法安全 quarantine、恢复或跨 parser profile 版本化，拒绝。
  2. 只建五个上传模型，把 SourceSyncCursor 留给首个 connector。短期 migration 较小，但公共 source/cursor 归属不清，后续 connector 会修改 WP-201 核心 Schema，拒绝。
  3. 在 WP-201 建六个默认 inert 模型；raw/profile 不可变 revision、canonical deterministic chunk、独立 quarantine、显式 scanner/parser registry、CAS/lease/checkpoint job 与短事务 current/Outbox。remote cursor writer 和派生存储 handler 后置。选择该方案。
- **Decision**：采用第 4.8 节字段/闭集/identity/state machine。手工上传每项目一个惰性 `manual_upload` source，不写 cursor；Revision identity 是 raw content hash + frozen processing profile hash，不按文件名或 raw hash 单独复用；Chunk 用 exact canonical JSON SHA-256。上传在服务端流式 hash 后进入不可下载 quarantine，MIME/容器/病毒检查不可用时 fail closed；只有复制到永久 ArtifactStorage 并复核后 parser 才能读取 verified manifest/stream。current revision、chunks_ready、Qdrant Outbox 和 job succeeded 在一个短事务提交。
- **Consequences**：增加六表、quarantine retention/reconciliation、scanner/parser capability、golden vectors和真实 MySQL 并发测试成本；换得不可变审计、profile 升级、重复投递幂等、Worker crash 恢复及远端 connector 的稳定公共边界。WP-201 终点是 chunks_ready，不伪造 Qdrant/Neo4j ready；parent summary 在本 WP 只能确定性抽取，不调用 LLM。
- **Affected**：DEC-003/006/010/012/016；FR-1；AC-101～105/601～606；第 4.2/4.3/4.8、5、14、15.5、18.11 节；WP-201～205、WP-202、WP-302、WP-801/803；ArtifactManifest、Projection Outbox、feature flags、migration 与 upload API。
- **Migration / Rollback**：`knowledge.0002_wp201_core` 只建六表/约束，依赖 knowledge.0001/projects.0005/core.0004/AUTH_USER_MODEL，无 RunPython/RunSQL/seed/legacy/环境或网络读取。flags 全关应用，fake/internal project→write→对账→read→生产 root 分段灰度。回滚先关 write/root、可保留 read 审计，pause/cancel jobs，保留数据并显式清理 orphan；生产不 reverse Schema，不改写 legacy upload。完整顺序见第 4.8.13～4.8.14 节。

### 21.2.3 DEC-019：兼容性隔离的 Qdrant 混合向量投影与双层授权

- **Status**：accepted
- **Date / Owner**：2026-08-03 / root + user
- **Context**：WP-201 已产生不可变 Chunk、Artifact ACL/current pointer、Revision projection states 和 `knowledge.revision_chunks_ready` Outbox，但仓库只有 embeddings/retrieval 空包；现有第 5.5/7 节没有唯一确定 SHA-256 Chunk 到 Qdrant point、physical/alias、dense/query wire、`lexical-v1`/IDF、ACL deny filter、readiness/崩溃顺序、reconciliation 或 WP-303 分界。直接实现会产生跨项目泄漏、混合向量空间、silent stale/current、重复 point 和不可回滚切换风险。
- **Options**：
  1. 直接使用 `testhub_knowledge_v1`，Chunk UID 截断为任意 ID，Qdrant 只按 project filter，query 后直接返回 payload。实现快，但 point collision、ACL/current race 和 payload 泄漏无防御，拒绝。
  2. MySQL 保存 Qdrant point ID/每批 offset并在请求事务内同步双写；模型变更原 collection 覆盖。看似可追踪，但污染 immutable Chunk Schema、放大事务/socket不确定性，无法安全重建/回滚，拒绝。
  3. point ID 从完整 Chunk SHA-256确定性派生并逐点验证；collection由 compatibility hash隔离、stable alias切换；冻结 dense/lexical版本和IDF；Outbox staged→ready、可推导resume/reconcile；Qdrant mandatory filter后再由MySQL授权。选择该方案。
- **Decision**：采用第 4.9 节 exact contracts。point 使用 `chunk-sha256-uuid8-v1` 与完整 payload UID collision guard；Qdrant named dense/lexical、application RRF和可选reranker。所有 query先过Project权限，再强制project/schema/compatibility/active/ready/current/ACL allow+deny filter，deny优先；候选从MySQL按current Revision/ACL再授权且正文只从MySQL返回。projection复用既有Outbox，外部调用在事务外，staged points不可读，Qdrant final ready先于MySQL Revision ready以使崩溃默认不可见。read/write secondary独立且均受`qdrant_retrieval` root约束。
- **Consequences**：增加pure contracts、IDF Artifact、typed Qdrant adapter、projection/reconciliation、两遍backfill、黄金/影子/alias切换与真实容量/崩溃测试成本；换得跨项目/ACL安全、确定性重放、模型升级隔离、外部成功ack前崩溃恢复和可演练回滚。IDF在线不自更新，更新需新collection；reranker未部署时允许显式RRF degraded，但ACL失败绝不降级。
- **Affected**：DEC-003/006/009/010/016/018；FR-1/2；AC-101/103/104/201/202/601～606；第4.9、5.5、7、13.3、14、15.2/15.3/15.5、17、18.12、20节；WP-202、WP-203～205、WP-303、WP-401/601/801～804；Qdrant Schema、Embedding/lexical/reranker、Outbox、AIRun/RetrievalTrace、feature flags。
- **Migration / Rollback**：不创建 `knowledge.0003`，不在Chunk保存point/offset/name；Schema全关保持。先fake/contracts→锁定client/init candidate→Outbox/retrieval→IDF/backfill/delta/reconcile→golden/shadow→关闭write并原子alias切换→canary read→恢复write。回滚先关read/write，把旧collection从MySQL补齐并复验后alias指回；旧collection至少保留七天和一轮演练。tombstone保留历史，批准retention才按exact Chunk IDs删除；完整顺序见第4.9.10～4.9.14节。

### 21.3 待用户确认参数及当前结论

| ID | 状态 | 问题 | 已确认结论/当前默认 | 影响/最迟确认 WP |
|---|---|---|---|---|
| `OPEN-001` | RESOLVED | Confluence/Jira 部署与认证、URL？ | Jira `https://jira.dms365.com` 11.3.6、Confluence `https://conf.dms365.com` 10.2.7；旧 Jira/Confluence PAT 已确认撤销，轮换后 PAT 已只读验证。首批范围是 PIMC 与 P331/66978175，不依赖 HTTP 门户 | `.env` 已由 SVN/Git ignore；门户密码轮换仍待确认，但平台不使用它 |
| `OPEN-002` | RESOLVED | 被测环境允许哪些操作？ | 用户个人独占环境，允许 SUT 内任意操作；项目可启用 `full_test_write`，跨系统副作用仍需 allowlist | WP-503 使用已确认策略 |
| `OPEN-003` | PARTIAL | 文档/Issue 数、日增量、项目/用户数、并行量？ | PIMC 有 52,205 Issue，其中测试用例 24,678；容量按 10 万～100 万 chunk 规划。待日增量与 Browser 并发 | WP-202 可开始；WP-802 前补并发 |
| `OPEN-004` | RESOLVED | 本地 embedding 能力是否可用？ | Ollama `qwen3-embedding:0.6b` 已实际调用成功，595.78M Q8_0、1024 维，设为默认 dense；reranker 仍需独立部署/选型 | WP-202 按 DEC-009 实施 |
| `OPEN-005` | RESOLVED | 生成/审查是否必须使用不同模型？ | 用户确认可以全部使用 GPT；已发现两个启用的内部 `gpt-5.6-sol` writer/reviewer 配置。reviewer 使用隔离 Prompt/Run + 确定性 validator，Claude 仅作为未来可选 challenger | WP-103 只需探测当前 GPT 网关能力 |
| `OPEN-006` | OPEN | 生产 SLO、RPO/RTO 和证据保留期？ | 暂用第 16/14 节初始目标 | WP-801/803 前确认 |
| `OPEN-007` | RESOLVED | Neo4j 版本、Edition、database、连接？ | 已验证 `5.26.2 Community`，HTTP 7474、Bolt 7687、默认 `neo4j` 数据库认证成功；密码只存在安全配置 | WP-301 可直接开始 |
| `OPEN-008` | PARTIAL | 使用 MinIO/S3 还是本地文件？ | 用户允许采用对象存储；开发先 filesystem，生产默认 MinIO，待确认是否已有实例 | WP-102 可抽象实施，部署前确认实例 |
| `OPEN-009` | RESOLVED | Jira 是否使用测试管理插件/自定义字段？ | 无 Xray/Zephyr，但 PIMC 使用有效许可 SynapseRT；7 种项目 Issue Type，含测试用例/计划/需求/缺陷。必须由 WP-204 core + WP-205 SynapseRT adapter 联合采集 | 只读 endpoint allowlist；字段/关系按项目 capability probe |
| `OPEN-010` | RESOLVED | 知识内容是否允许发给模型？ | 用户允许；只发送到已批准的公司内部 GPT 网关（未来可选批准的 Claude 网关），仍执行最小上下文、脱敏和审计，不自动允许公共模型 | WP-103/801 使用该边界 |

这些问题不改变总体架构，所以本文可以先完成。实施按工作包推进到“最迟确认点”时，若仍无答案，必须暂停相应 WP，并按第 14.11 节向用户询问；不能用默认值操作真实外部系统或敏感环境。

### 21.4 文档版本记录

| 版本 | 日期 | 变更 | 影响 |
|---|---|---|---|
| 1.11.7 | 2026-08-04 | 完成WP-202 action 9：新增`QDRANT_PROJECTION_V1_WRITE`与`HYBRID_RETRIEVAL_V2_READ`strict secondary flags、E010/E011、health配置态与显式gated handler wiring；新增`POST /api/knowledge/search/`、受控query/trace ArtifactManifest、`query_planning`单stage零LLM/tool AIRun、RetrievalTrace和最终MySQL权威hydration；新增WP-303最多80个text-free授权候选seam，以及默认dry-run的backfill/shadow/cutover/rollback/retire port/controller与命令、alias CAS/evidence/drain/golden/shadow/rollback/retire门槛 | 定向15/15、受影响矩阵115/115、Qdrant/projection相关117通过/1个既有条件跳过，默认/本地check、local migration drift和最后3文件py_compile通过。真实Qdrant/Ollama/reranker/socket/network、alias mutation、rollout/retention apply、credential source读取均为0；无migration或`knowledge.0003`，所有flags与production runtime仍关闭。WP-202保持IN_PROGRESS且参数探测未开始；下一动作是action 10完整capability/capacity/backfill/rollback验收，验收不授权production activation |
| 1.11.6 | 2026-08-04 | 完成WP-202 action 8：新增closed scope/payload allowlist的provider-neutral filtered reader与typed SDK reader，固定stable alias、dense/lexical named vector、每路240和`with_vectors=false`；新增事务外并行双路召回、单次bounded MySQL权威二次授权、授权后每模态top60/RRF、可选reranker top80→20、完整RRF degraded回落及安全result/trace seam | 定向12/12、action 3～8相关离线矩阵115/115、Qdrant client+filtered retrieval 25/25，默认/本地check、local migration drift、5文件py_compile和静态边界通过。SDK query仅为注入AsyncMock；真实Qdrant/Ollama/reranker/socket/network调用为0，未读取credential source，无migration/flags/API变更或retention apply。WP-202保持IN_PROGRESS且参数探测未开始；下一动作为默认关闭的action 9 flags/backfill-shadow-cutover-rollback/safe search API/AIRun trace/WP-303 seam |
| 1.11.5 | 2026-08-04 | 完成WP-202 action 7：新增无SDK/网络构造的deterministic exact-point Qdrant fake/write port、显式注册的Revision chunks-ready/Artifact change/exact-delete Outbox handlers、64-point/16-dense batch、retrieve/verify resume与unknown-outcome恢复、staged→ready/current、Artifact→Revision CAS、closed degraded/requeue和最多256个排序Chunk UID的wait+verify exact delete；独立实现九类Qdrant drift只读check及事务内标准Outbox-only repair，并把point ordinal契约校正为与Chunk一致的zero-based non-negative | 定向11/11，Projection/Outbox/ingestion/dense/lexical/Qdrant相关窄回归215通过/2个既有条件跳过，默认/本地check、local migration drift、6文件py_compile和静态安全边界通过；完整knowledge的15项既有tiktoken capability mismatch未放宽。全量回归暴露action 6 SDK构造会隐式尝试一次无credential loopback compatibility请求，已改为惰性构造且Qdrant client 14/14复验通过。无`knowledge.0003`、Chunk projection字段、flags、业务API、retention apply、真实projection provider调用或alias mutation；下一动作只做action 8 filtered read/MySQL再授权/RRF/可选reranker/degraded trace |
| 1.11.4 | 2026-08-04 | 完成WP-202 action 6：锁定`qdrant-client 1.18.0`、`grpcio 1.83.0`、`h2 4.4.1`、`hpack 4.2.0`、`hyperframe 6.1.0`；直接与新增传递依赖的许可证/OSV审计通过；新增SDK exact-version gate、受信endpoint、typed mandatory ACL filter、admin-only client、dense/lexical named vector与23个payload index精确配置、alias只读expected-target核对，以及默认dry-run且apply需actor/reason/expected compatibility/alias的physical collection init/check命令 | 定向14/14、action 3～6加knowledge contracts合并118/118、默认/本地check、local migration drift、3文件py_compile、`pip check`与实际离线dry-run通过；首次仅测试golden hash常量错误后已校正。没有启动/连接/探测Qdrant，服务请求、live check/apply、alias mutation、数据库/凭证/真实文档/flag/retention apply均为0；下一动作只用fake实现action 7 Outbox projection/reconciliation |
| 1.11.3 | 2026-08-03 | 完成WP-202 action 5：实现完整`lexical-v1` Unicode 15.0.0 fail-closed binding、无标签document/query输入、CJK unigram/bigram、ASCII identifier/components、其他Unicode L/N、oversize安全计数、post-hash frozen IDF builder及document/query sparse encoder | 定向22/22，contracts/retrieval/dense/lexical与knowledge contracts合并104/104，默认/本地check、local migration drift、6文件py_compile和纯导入边界通过；synthetic Unicode binding仅为离线证据，未重跑缺失词表工件的既有hierarchical chunker，未连接Qdrant或修改migration/settings/flags/API/Outbox handler |
| 1.11.2 | 2026-08-03 | 完成WP-202 action 4：实现provider-neutral strict/frozen dense input/request/result/vector/cache/error、`dense-document-v1`/`dense-query-v1` exact golden、Ollama `/api/embed` exact wire、trusted endpoint、deterministic fake和成功cache seam；精确化`dense-embedding-cache-key/1.0`、`dense-vector-compatibility/1.0`及合法0～2秒`Retry-After`覆盖0.25/1.0秒本地回退且无jitter | 定向20/20、action 3+4合并97/97曾完整通过，默认/本地check、local migration drift、6文件py_compile与纯导入边界通过；收尾复跑时既有本机tokenizer词表缓存缺失使hierarchical 15项按原门禁capability mismatch，action 4定向20/20和非该capability合并82/82再次通过，未联网补取或放宽门禁。真实provider/network/数据库/真实文档/凭证/scanner smoke/flag/retention apply均为0。WP-202继续IN_PROGRESS，下一动作只做完整`lexical-v1` tokenizer/encoder、Unicode gate、frozen IDF与exact/collision golden |
| 1.11.1 | 2026-08-03 | 完成WP-202 action 3：新增零Django/Qdrant SDK/network依赖的纯contracts、lexical primitives、RRF和synthetic golden；固定8类闭集、`chunk-sha256-uuid8-v1`与注入collision guard、strict compatibility/physical name、37字段closed payload及projection hash、Project隔离principal hash和Project/everyone必含的deny-first mandatory filter、frozen IDF/SHA-256-u32be/BM25/`math.fsum`一次binary32 round、授权后RRF确定性tie-break；并把point projection hash精确化为final payload除自身外的canonical SHA-256 | 定向36/36、受影响合并77/77、默认/本地check、local migration drift与py_compile通过；无model/schema/migration/dependency/settings/flags/API/handler/真实服务调用、scanner smoke、真实文档、凭证或retention apply。WP-202继续IN_PROGRESS，下一动作只做dense Ollama adapter/deterministic fake/cache/timeout-retry/finite-dimension的注入transport离线测试 |
| 1.11.0 | 2026-08-03 | 完成 WP-202 action 2 精确设计门并接受 DEC-019：新增第4.9节实现级 point/compatibility/payload/ACL、dense/lexical/reranker、filtered read/MySQL二次授权、Outbox staged-ready/reconciliation、事件/retention、backfill/alias/rollback、flags/migration与十子动作契约；第18.12节新增专项矩阵，并同步第5.5、7、13.3、15.2/15.3/15.5、20.3/20.5与ADR | 仅修改双SSOT，产品实现、参数探测、依赖安装、migration和外部调用均未开始；下一动作只做pure contracts/closed sets/point/config/payload/ACL/RRF/lexical golden，全部root/read/write flags关闭，retention apply为0 |
| 1.10.14 | 2026-08-03 | 启动 WP-202 并完成 action 1 只读静态边界盘点：完整载入双 SSOT，保护 Git 65/SVN 81 项既有改动；确认 embeddings/retrieval 各只有空包入口，Qdrant client 依赖/import/settings、dense/lexical/reranker adapter、collection init/alias/backfill command、真实 Outbox handler/reconciler/task、HYBRID_RETRIEVAL secondary flag、search API 与 retrieval golden fixture 均不存在。确认 Project UUIDv7、immutable Chunk/Artifact ACL/current revision、既有 Qdrant Outbox 与显式 registry、Ollama/httpx/numpy 可复用 | WP-202 进入 IN_PROGRESS，但实现与参数探测均未开始。识别现有摘要不足以唯一确定 SHA-256 chunk UID 到 point ID、physical collection/alias、dense/sparse wire、hashed-principal ACL/current/tombstone、Revision readiness、Outbox 幂等/reconciliation、独立读写门闩、RRF/reranker 降级、WP-303 分界及回填/回滚；下一动作只新增第 4.9/18.12/21.2.3 节并接受 DEC-019。无产品/schema/migration/依赖/config/test/external call，全部 flags 关闭 |
| 1.10.13 | 2026-08-03 | 完成 WP-201 action 10 最后一个 production malware scanner 门槛：经用户授权从公司批准的软件源安装 ClamAV 1.5.3，包管理器验证安装程序哈希；首次 helper 因缺少 Django setup 在任何 scanner/文件/网络/凭证动作前失败，普通权限创建签名目录又因 Windows ACL 失败，随后以管理员权限完成签名更新并准备 3 个标准签名数据库文件。真实 scanner smoke 改为通过生产 factory 扫描无敏感内容的 synthetic clean fixture，唯一一次执行 1/1 通过（14.330 秒），选择 ClamAvScanner 且 verdict=CLEAN | 最终 capability 默认矩阵 8 通过/2 个预期条件跳过，完整 knowledge 270 通过/5 个预期跳过（275 项），flags/wiring 25/25，default/local check、migration drift、py_compile 与静态终检通过；未使用真实业务文档或 EICAR，未输出或持久化 scanner 原始输出、可执行文件/签名库路径或凭证，未启用 flags，retention apply=0。scanner blocker 清空，WP-201=DONE，WP-202=READY 但尚未启动 |
| 1.10.12 | 2026-08-03 | 按恢复协议完整读取双 SSOT 并保护 Git 65/SVN 81 项既有改动；修正第 4.8.14 节 action 10 仍称生产 MIME/parser/Worker/资源隔离未实现的陈旧摘要，使其与 v1.10.11 实施、测试和第 20.3/20.5 节一致。本次未重复 scanner 环境探测或 clean smoke，未修改产品代码、Schema、migration、依赖或运行配置 | production MIME/OOXML、隔离 parser、资源强制与 Worker 门槛保持已通过；唯一 blocker 仍为 `production_malware_scanner_not_accepted`。没有新的可用签名库/provider、受控环境或明确授权时不重复 scanner 尝试；WP-201 保持 VERIFYING、全部 flags 关闭、不执行真实 retention apply、不推进 WP-202 |
| 1.10.11 | 2026-07-27 | 继续 WP-201 action 10 production capability：新增生产 MIME/OOXML detector、ClamAV/AMSI fail-closed scanner adapters、独立 `python -I -B` parser runtime、父进程 wall/CPU/RSS/handle-or-FD/output/cancellation/process-tree 强制、TXT/PDF/DOCX 等生产 parser registry、完整 ingestion Worker、`knowledge.process_ingestion` Celery task、安全 transaction-commit dispatch 与 private parsed storage。修正 OOXML dangerous suffix、Windows handle 启动基线、chunker Revision UID 类型、Defender code 2 映射和 cancellation 确认路径 | 完整 knowledge 共 273 项，268 通过/5 个预期跳过；真实资源 smoke 的 wall/CPU/RSS/handle/output/cancellation 全通过，synthetic TXT/PDF/DOCX 与 Worker E2E 通过，API+capability 初始矩阵 19 通过/2 跳过，最终 capability 默认矩阵 8 通过/2 个显式 smoke 跳过；default/local check、No changes detected、py_compile 与 11 文件静态审计通过。官方 ClamAV 安装两次因 `0x80072efd` 失败，Defender/AMSI/WinDefend 本机不可用，因此唯一 blocker 收敛为 production malware scanner 未验收；WP-201 保持 VERIFYING、全部 flags 关闭、不执行真实 retention apply、不推进 WP-202 |
| 1.10.10 | 2026-07-27 | 收口 WP-201 action 10 的真实 MySQL 与 retention 门槛：恢复既有 MySQL 后三类双 Worker 首轮发现 dispatcher 第二 Worker 无 claim；根因是共享 Project join 与 filesort 扩大 `FOR UPDATE` 锁范围，改为 aggregate cursor join 且清除独立 aggregate 间无契约的全局排序后，dispatcher 单项及三类合并 3/3 零 skip。新增 exact-object retention service、默认 dry-run 且 apply 需 job/kind/cutoff/version/legal-hold/approval 六门禁的管理命令、4 项测试和 accepted runbook | retention SQLite/MySQL 各 4/4，dispatcher SQLite 34 通过/1 个 MySQL 条件跳过，完整 knowledge 262 通过/3 个 MySQL 条件跳过；default/local check、No changes detected、py_compile 与静态审计通过，未执行真实对象 apply。只读审计确认 production scanner/MIME/parser adapters、ingestion Worker 与强制 wall-clock/CPU/memory/FD 隔离仍不存在，因此 WP-201=VERIFYING、唯一 blocker 保留、全部 flags 关闭且不得推进 WP-202 |
| 1.10.9 | 2026-07-25 | 完成 WP-201 action 10 产品实现和可执行验收：保持 12 根开关不变，新增 strict read/write 二级门闩与 E008/E009；注册 upload/job/artifact/revision/chunk evidence URL，门闩关闭时在认证和 multipart 前 404；query project UID 前置权限，owner/admin 写与审计、其他成员 current-only 读；响应不含正文/manifest/storage/checkpoint/stats/原幂等键；新增 MEDIA 外 quarantine/raw alias、50 MiB 默认限额和 legacy 隔离 | 测试先行红证据后 flags+API 29/29、完整 knowledge 258 通过/3 MySQL 条件跳过、flags/wiring/Requirement/UI legacy 63/63；默认/本地 check、No changes detected、9 文件 py_compile 与静态安全审计通过。真实 MySQL 三类测试在建库前连接拒绝，生产 scanner/MIME/parser 资源隔离与 retention runbook 未验收，故 WP-201=VERIFYING、全部 flags 关闭、不得推进 WP-202 |
| 1.10.8 | 2026-07-25 | 完成 WP-201 action 9：新增私有 `ingestion.persistence` 与 18 项定向测试；实现 canonical ParsedDocument/source_parsed manifest 复核、最多 500 条 batch 的 Chunk/manifest/checkpoint/stats 原子持久化、逐字段精确重放、artifact→revision→job 锁序、expected count/连续 ordinal/全部 UID/set hash final gate、Revision `chunks_ready`/current/Qdrant Outbox/Job succeeded 同事务、旧 Revision 保留、故障全回滚与只读 fixed-code reconciliation；将逻辑 Outbox v1 按既有 WP-102 namespaced model/DB contract 固定为 `knowledge-revision-chunks-ready/1.0` | 定向 18 项中 17 通过/1 个真实 MySQL 双 worker 条件跳过；contracts/models/state/upload/parser/chunker/manifest/storage/Outbox 受影响矩阵 182 项中 181 通过/1 跳过；完整 knowledge 246 项中 244 通过/2 个明确并发条件跳过。默认/本地 check 0 issue、migration drift、2 文件 py_compile 与静态安全测试通过。payload 无 text/filename/title/URL/ACL/manifest/key/checkpoint，WP-202 handler 未注册所以事件 pending，Neo4j event=0；无 API/Celery/settings/migration/schema/dependency/flag、真实 parser/scanner/storage/network 或 credential 调用。WP-201 保持 IN_PROGRESS，下一动作只实现 action 10 API/flags/权限/legacy compatibility 与第 18.11 节完整验收 |
| 1.10.7 | 2026-07-25 | 完成 WP-201 action 8：新增私有纯内存 `hierarchical` chunker、15 项定向测试和 exact golden fixture；实现显式 frozen/version-matched `hierarchical-chunker/1.0`、`cl100k_base`/tiktoken 0.12.0 与 DLP binding，官方词表 SHA-256 离线门禁，strict Revision/ParsedDocument/profile 重验，heading/list/paragraph/test-step/table header+row/code/comment/image caption 语义 unit，400～800 target、1,200 hard cap、80 exact overlap、80～150 deterministic derived parent summary、UTF-8 多字节 token 安全边界、DLP 前后 hash 与 preorder canonical identity | 定向 15/15、前序 parser/upload/state/contracts/models/storage 窄回归 99/99、完整 knowledge 228 项无失败（227 通过/1 个预期 SQLite/MySQL 并发条件跳过），默认/本地 check、migration drift、2 文件 py_compile 与纯模块静态安全测试通过。exact fixture 固定 9 个 UID、4 个 80-token overlap 和 source/normalized/result/chunk-set hash；action 8 只返回内存 `ChunkingResult`。一次获批官方词表 capability 缓存后产品模块对缺失/损坏缓存固定失败而不隐式联网；无真实文档/parser/storage/LLM、credential、persistence/current/Outbox、API/Celery、migration/schema/dependency/flag 变更。WP-201 保持 IN_PROGRESS，下一动作只实现 action 9 batch persistence/current/Outbox/crash recovery |
| 1.10.6 | 2026-07-25 | 完成 WP-201 action 7：新增私有 `parser_registry` 与 17 项定向测试，实现显式 frozen/version-matched registry、detected MIME + frozen profile route、Revision/raw ArtifactManifest 再校验、无 path/name/storage key 的有界 stream、显式 wall-clock/CPU/memory/FD/page/block/output limits 与 cancellation guard；Docling 仅 unavailable/unsupported 可进入 PDF/DOCX/XLSX 同格式单跳，textless pypdf 不冒充 OCR，built-in 无 fallback，图片 OCR capability/version fail-closed；输出重验 exact strict ParsedDocument/MIME/limits，错误固定且数据库事务内解析拒绝 | 定向 17/17、parser+upload+状态机+contracts+模型+storage 99/99、完整 knowledge 213 项无失败（212 通过/1 个预期 SQLite/MySQL 并发条件跳过），默认/本地 check、migration drift、2 文件 py_compile 与静态安全终检通过。action 7 只返回内存 ParsedArtifactResult，不写 parsed manifest/Job/Revision/current/Outbox；WP-201 保持 IN_PROGRESS，下一动作只实现 hierarchical chunker 与 exact golden fixtures；无真实 Docling/parser/storage/network、credential、migration/schema/dependency/API/Celery/flag 变更 |
| 1.10.5 | 2026-07-25 | 完成 WP-201 action 6：新增私有 `upload_security` 与 12 项定向测试，实现固定 1 MiB/服务端实际大小的流式 quarantine receipt、精确 canonical object 补偿、manual Source 与 raw/profile/idempotency identity、digest-only 客户端 key、显式 frozen/version-matched MIME/container/malware registry、危险格式/MIME/malware fail-closed、能力 unavailable/exception/unknown retry、`security_validated` 恢复点、永久复制复核、raw manifest write-once、stale Worker CAS/orphan 与 commit 后 cleanup 标记 | 定向 12/12、upload+状态机+模型+storage 56/56、完整 knowledge 196 项无失败（195 通过/1 个预期 SQLite/MySQL 并发条件跳过），默认/本地 check、migration drift、2 文件 py_compile 与静态安全终检通过。WP-201 保持 IN_PROGRESS，下一动作只实现 parser registry、Docling/fallback 与 ParsedDocument并以 fixture/fake 隔离；无真实上传/storage/scanner/MIME/Docling/网络、parser/chunker/Celery/API、migration/schema/依赖、credential 或 flag 变更 |
| 1.10.4 | 2026-07-25 | 完成 WP-201 action 5：新增私有 ingestion state machine 与 10 项定向测试，实现 canonical UID/worker/reason 边界、artifact→revision→job 固定锁序、expected-version CAS、到期 claim/UUIDv4 lease、running/request-state heartbeat、strict checkpoint/stats 与单调 stage、pause/cancel 安全确认、resume/ready、确定性 retry/watchdog/dead-letter、永久失败和 active actor/reason requeue；修正控制请求状态必须可 heartbeat 到安全确认的设计闭环 | 定向 10/10、contracts+模型+状态机 49/49、完整 knowledge 184 项无失败（183 通过/1 个预期 SQLite/MySQL 并发条件跳过），默认/本地 check、migration drift、3 文件 py_compile 与静态安全终检通过。最终 `completed/succeeded` 保留给 action 9；WP-201 保持 IN_PROGRESS，下一动作只实现 upload streaming、quarantine/security/idempotency 与 fake scanner/MIME/storage；无 migration/schema、上传读取、真实 storage/scanner/parser/chunker/Celery/网络/API/credential/flag 变更 |
| 1.10.3 | 2026-07-24 | 完成 WP-201 action 4：新增 `model_support.py`/`knowledge_models.py` 并由 `models.py` 公开 Source/Cursor/Artifact/Revision/Chunk/Job 六模型；实现服务端派生 hash/identity、跨项目/状态/manifest/profile/lease/checkpoint/immutability 保护；新增只含六表、循环 FK AddField、索引/约束的 schema-only `knowledge.0002_wp201_core` 及模型/migration 测试 | 模型 13/13、migration 3/3、合并 16/16、受影响 knowledge 146 通过/1 个预期 SQLite/MySQL 并发跳过；默认/本地 check、migration drift、6 文件 py_compile、migration AST 和静态安全终检通过。WP-201 保持 IN_PROGRESS，下一动作只实现 IngestionJob CAS/lease/state machine/checkpoint/watchdog/requeue；未进入上传/scanner/parser/chunker/API/外部调用/credential/flag |
| 1.10.2 | 2026-07-24 | WP-201 action 4 实现前一致性修正：`ArtifactRevision` 同时保存 strict bounded canonical `processing_profile` snapshot，并从其 canonical bytes 服务端派生 `processing_profile_hash`；固定 source config、external ID、ACL、structural path、checkpoint/stats 的 exact hash 公式 | 解决“要求冻结/审计接收时策略但字段仅存 hash”的内在矛盾；不增加 migration 数量，不进入状态机、上传、scanner/parser/chunker、API、外部调用或 flag，action 4 继续只实现六模型/约束/immutability/schema-only migration |
| 1.10.1 | 2026-07-24 | 完成 WP-201 action 3：新增纯 `apps.knowledge.contracts` 与 26 项定向测试，固定 10 个主闭集、拒绝 float/子类/循环/非法 Unicode 的 bounded canonical JSON、processing profile/ACL/locator/checkpoint/stats/ParsedDocument、NFC+RFC6901 typed path，以及 revision/chunk/chunk-set/request exact bytes/SHA-256；第 4.8 节同步锁定安全值对象和 wire Schema | 58 项 knowledge 纯窄回归、默认/本地 check、migration drift、2 文件 py_compile 和静态边界审计通过；下一动作是六核心模型与 schema-only `knowledge.0002_wp201_core`，尚无 WP-201 模型/migration/I/O，全部业务 flags 保持关闭 |
| 1.10.0 | 2026-07-23 | 接受 DEC-018；第 4.8 节固定 WP-201 六模型、closed/canonical identity、不可变 revision/deterministic chunk、quarantine/安全限额、parser/fallback/ParsedDocument、层级切片、Job CAS/lease/checkpoint、current/Outbox 短事务、API 三门闩及 migration/rollout/rollback；第 18.11 节固定专项矩阵 | WP-201 action 2 完成，下一动作只实现纯 contracts/canonical hash/strict values/golden vectors；尚未创建 `knowledge.0002`、模型/API或安装/探测 Docling/MIME/ClamAV，所有 knowledge/upload/read/write flags 保持关闭 |
| 1.9.17 | 2026-07-23 | 启动 WP-201 并完成 action 1 知识模型与上传解析静态边界盘点：确认 `knowledge` 当前仅有 WP-102 Projection Outbox 两表与 `knowledge.0001_initial`，Source/Artifact/Revision/Chunk/Job、上传业务 API、parser/chunker/task 尚不存在；确认 `knowledge.0002` migration 空间、ArtifactManifest/Storage/Outbox 复用边界、legacy 上传解析风险及 Docling/MIME/ClamAV 依赖缺口 | WP-201 进入 IN_PROGRESS；下一动作先固定精确 Schema、上传安全、解析/层级切片、幂等/状态机、事务/Outbox、migration/rollout/rollback 与专项测试矩阵。本 action 无产品代码/schema/migration、数据库/外部调用或凭证值读取，所有知识/上传 flags 保持关闭 |
| 1.9.16 | 2026-07-23 | 完成 WP-103 production activation gate：用户批准以 `admin` 为 actor，只读确认其在目标 MySQL 中唯一、已持久化且启用；既有事务化 service 使用 candidate 精确 endpoint/capability/provider evidence 与 `production_smoke_passed=true` 提交激活。独立 postflight 为 candidate/active/slot/admin-audit=0/1/1/1，激活前旧 active=0；activation 全程 provider request=0，未读取 credential/SecretRef 值 | WP-103 满足第 18.10 节门槛并标记 DONE，WP-201 进入 READY。Route 已 active，但 production facade、provider registry、Browser agent production caller、secondary/caller 与全部平台 flags 保持关闭；Django check 与 3 项 activation/rollout/Browser-caller 最小回归通过，本轮未开始 WP-201 |
| 1.9.15 | 2026-07-22 | 执行一次获批的 fresh redacted raw-shape diagnostic：生成全新且不记录的 idempotency identity，仅发送一个 provider 请求，SDK/operator retry 均为 0；安全结果为 `none / accepted / none`。HTTP 响应成功，raw JSON 根为 mapping，`choices` 为单元素 list，首项、`message` 均为 mapping，`content` 为 string，最小严格 JSON Schema 校验成功 1 次；raw response、header、请求 identity、credential 及其他敏感值均未输出或持久化，临时 harness/bytecode 已删除 | 旧 `response_choices_invalid` 的 provider shape 证据缺口已经解除，但本次授权不包含激活：Route 仍为 candidate，active route/slot/activation 均为 0，生产 facade、Browser agent 与全部 workflow/secondary/caller flags 保持关闭。WP-103 继续 VERIFYING；下一动作只需单独批准 Route activation 并指定可审计 activation actor，不需要新的 provider 请求 |
| 1.9.14 | 2026-07-22 | 完成 WP-103 diagnostic harness 的离线 sync ORM/async bridge 修正与审计：同步 setup/preflight/postflight、仅 injected synthetic client 的单一 async raw-call seam；默认无参数 fail closed。AST/raw call/async ORM 为 1/1/0，`max_retries=0`，零 activation/file-write/真实 client；最终 fake call=1、provider request=0、非 loopback network=0，synthetic raw-shape 自检通过。临时 harness/bytecode 已删除 | 不构成生产 Schema 成功或 Route 查询证据；本地 SQLite 无治理表且没有迁移/写库。旧授权不可重用，WP-103 继续 VERIFYING；下一动作收敛为 provider-side evidence 或新的明确单请求批准，Route/facade/flags 保持关闭 |
| 1.9.13 | 2026-07-22 | 执行一次经批准的 diagnostic smoke：新 idempotency identity、adapter retry=0、最多一个 provider 请求；安全结果为 `internal_error / unknown / response_choices_invalid`，严格 Schema 成功证据缺失。raw response、请求 identity、凭证值均未输出或持久化；harness/bytecode 已删除；adapter 15/15、Gateway+adapter 29/29、默认/本地 check、migration drift、6 文件 py_compile 通过 | 未重试或激活；Route 保持 candidate、active=0、slot 为空，生产 facade/Browser agent/全部 flags 关闭。WP-103 继续 VERIFYING；下一动作是 provider-side evidence 或新的明确诊断批准 |
| 1.9.12 | 2026-07-22 | 为 production gate 新增 7 值固定闭集 `ProviderDiagnosticCode`：区分 dispatch 后 SDK exception、OpenAI choices/message/content、Anthropic blocks/block/content 与 response contract 分支；诊断码只存在于进程内异常对象，普通错误文本、记录、API、日志和 retry policy 均不暴露。provider adapter 15/15、Gateway+adapter 29/29、check/migration drift/py_compile 通过 | 未调用真实 provider、未读取 credential、未重试或激活。WP-103 继续 VERIFYING；下一动作是操作员批准一次最多一请求、全新 idempotency identity、只输出固定码/计数且不持久化 raw response 的 diagnostic smoke |
| 1.9.11 | 2026-07-22 | 对真实 smoke 的 `internal_error / unknown` 进行 workspace 脱敏日志和代码路径诊断：仅发现 HTTP transport 记录，没有 provider server evidence；确认 adapter safe transport failure 与 Gateway artifact 分支，但不在缺少响应形态时猜测修复 | 未再次调用 provider、未重试、未激活；WP-103 继续 VERIFYING，candidate=1、active=0，所有 facade/flags 关闭。下一动作仍需 provider server log 或单独批准的脱敏响应形态；新 smoke 必须新诊断方案和新 idempotency identity |
| 1.9.10 | 2026-07-22 | 执行操作员批准的一次最小真实内部 GPT route smoke：只应用五个治理 migration，创建无原值 SecretRef 元数据与 candidate Route；修复同步 ORM credential source 在 async event loop 内消费的问题，并抑制 provider transport metadata 日志传播。唯一已发送请求收到 HTTP 200，但 SDK/adapter 返回 `internal_error / unknown`；最终 adapter 13/13、SQLite 147 通过/3 跳过、受影响组 204 通过/1 跳过及 59 通过/3 跳过 | HTTP 200 不构成严格 Schema smoke 成功证据；按 unknown-outcome 契约未重试、未激活。WP-103 保持 VERIFYING，candidate=1、active=0，生产 facade、Browser agent 与全部 flags 关闭；下一动作改为 provider 服务端日志或经批准脱敏响应形态诊断，任何新 smoke 需新批准方案和新 idempotency identity |
| 1.9.9 | 2026-07-22 | 完成 WP-103 action 10 的自动化、真实 MySQL 与受影响回归门槛：新增 Prompt/Route 事务化 activation/resolution 和显式 production smoke evidence gate，修正 Decimal DB round-trip identity hash；SQLite 148 项无失败（145 通过/3 跳过）、MySQL 9/9 与 52/52、受影响 205 项无失败（204 通过/1 跳过）及 53/53 | WP-103 进入 VERIFYING；操作员批准的最小真实内部 GPT route smoke 尚未执行，fake/cassette/MySQL 成功不代表生产激活。route 保持 candidate，生产 facade、Browser agent 与全部 flags 关闭；无真实 provider/credential value、migration、前端或 `ui_automation.0027` 变更 |
| 1.9.8 | 2026-07-21 | 完成 WP-103 action 9：requirement writer/reviewer、UI case/skill、四个 API testing caller 与 Dify 接入默认未注册的显式 facade seam；加入精确 caller/role/readiness/Project/权限、legacy 字段 defer、UI strict JSON、API DLP 与安全 serializer/connection/error surface；SQLite/MySQL 定向各 13 项、SQLite 受影响 89 项、全编排 138 项通过 | WP-103 继续 IN_PROGRESS；action 10 才执行第 18.10 节完整专项、受影响回归和 rollout/rollback 验收。Browser agent、全部 flags、生产 facade/route 保持关闭；无真实 provider/network/credential value、migration 或 `ui_automation.0027` |
| 1.9.7 | 2026-07-21 | 完成 WP-103 action 8：三套 schema-only nullable compatibility `0003` migration、all-null/all-bound constraint、reference-only binding/readiness、route→SecretRef invocation supplier、strict secondary/caller parser 与 E005～E007；明确 Dify SecretRef `purpose=other`；15/125/25 项矩阵通过 | WP-103 继续 IN_PROGRESS；action 9 才迁移 requirement/UI/API testing/Dify safe surface。无数据 migration、legacy secret 访问、自动 route、`ui_automation.0027`、真实 provider 或明文 fallback，所有 flags 保持关闭 |
| 1.9.6 | 2026-07-21 | 完成 WP-103 action 7：新增基于锁定 OpenAI/Anthropic SDK 的 Internal GPT 与默认未注册 Claude adapter、严格 trusted endpoint、invocation-scoped redacted credential seam、immutable 显式 registry、安全错误分类和两份 synthetic/sanitized cassette；110 项全 app 回归通过，全程注入 client | WP-103 继续 IN_PROGRESS；action 8 才可实现三套 nullable compatibility migrations、SecretRef/route binding/readiness 与双门闩/caller parser。无真实 provider/network/secret/legacy/flag/migration/artifact storage I/O |
| 1.9.5 | 2026-07-21 | 完成 WP-103 action 6：新增可注入 provider-neutral Gateway、内存 artifact seam、deterministic fake provider、LLMInvocation request/result 持久化、严格 structured output、一次 schema repair、safe retry/Retry-After/explicit fallback/unknown lookup 与 14 项本地测试；无 migration、SDK、真实网络或 secret 访问 | WP-103 继续 IN_PROGRESS；action 7 才可实现 internal GPT adapter 与默认未注册 Claude cassette/零网络契约。SQLite 只证明本地串行记录语义，route activation/真实 MySQL 并发仍未验收，flags 保持关闭 |
| 1.9.4 | 2026-07-21 | 在 WP-103 action 6 开始实现前将正整数 `attempt` 纳入 `invocation_idempotency_key` 的 canonical identity；与既有 `UNIQUE(stage, request_group_uid, invocation_kind, attempt)` 对齐，使同 kind 的独立安全 retry 既有独立 record 又有不同全局 idempotency key | 仅为既有 retry/fallback/result-record 契约的窄幅一致性修正；无需 migration、provider、真实网络、secret、legacy caller 或 flag 变更，action 6 继续进行 |
| 1.9.3 | 2026-07-21 | 完成 WP-103 action 4～5：八治理模型与 schema-only `ai_orchestration.0001_initial`；显式 workflow/确定性 stage registry、Run/Stage CAS/append-only transition、UUIDv4 lease/heartbeat/watchdog/checkpoint/child Run/supersede；客户端 Idempotency-Key 仅持久 SHA-256 digest 并以 `(project, digest)` 拒绝跨重启的同 key 不同 canonical identity | WP-103 保持 IN_PROGRESS；action 6 才可实现 provider-neutral Gateway/fake provider。SQLite 仅验证串行语义，真实 MySQL 并发和 route activation 仍未验收，所有 workflow/legacy flags 保持关闭 |
| 1.9.2 | 2026-07-20 | 完成 WP-103 action 3；落地 18 类纯闭集、strict frozen Pydantic identity、exact canonical JSON/SHA-256、三层幂等 golden vector 与 deep-frozen/server-hashed deny-all ToolPolicy；补齐 ToolPolicy effect/approval/hash 和 safe/CAS error 精确闭集 | WP-103 保持 IN_PROGRESS；下一动作只实现八模型、ai_orchestration.0001_initial、constraints/immutability 与 migration 测试；尚无 model/migration/Gateway/provider/legacy/flag/外部调用或 secret 访问 |
| 1.9.1 | 2026-07-20 | 接受 DEC-017；以第 4.7 节固定 WP-103 八模型、状态机/幂等/恢复、Context/Prompt/Route/Invocation、Gateway/adapter/structured output、SecretRef compatibility、双门闩与 migration/rollout/rollback；第 18.10 节固定专项矩阵 | WP-103 action 2 完成；下一动作只实现纯 contracts/enums/canonical hash/ToolPolicy 与单元测试，尚无产品代码、model、migration、真实 provider 调用或 secret 访问 |
| 1.9.0 | 2026-07-20 | 启动 WP-103 并完成 AIRun/Context/Prompt/LLM Gateway、legacy AI 配置/直连调用、SecretRef compatibility migration 与 migration 编号的只读静态边界盘点 | WP-103 IN_PROGRESS；action 1 完成，下一门禁是 DEC-017/精确 Schema、状态机、Gateway、rollout/rollback 与专项测试矩阵；尚无产品代码、migration、记录值读取或真实模型调用 |
| 1.8.1 | 2026-07-17 | 接受 DEC-016，固定 WP-102 的 UUIDv7/Project staged migration、ArtifactManifest v1/storage key、引用型 SecretRef、含 causation 的有序 Outbox/lease/dead-letter/reconciliation、精确 rollout/rollback 与专项测试矩阵 | WP-102 action 2 完成；下一动作仅实现 UUIDv7 wrapper/validator 与 Project UID 三阶段 migration/定向测试，尚无产品代码或 schema 变更 |
| 1.8.0 | 2026-07-17 | 启动 WP-102 并完成 UUIDv7、对象存储、SecretRef、Outbox 与 migration 边界静态盘点；识别精确 manifest/secret/outbox 状态机契约缺口 | WP-102 IN_PROGRESS；下一动作先补 SSOT 契约，尚无产品代码、模型、migration 或外部调用 |
| 1.7.2 | 2026-07-17 | WP-101 最终验收完成：27 项目标、8 项黄金契约、既有 4+36/合并 40 项回归、Django/migration check 与 Vue 临时目录构建全绿 | WP-101 DONE；WP-102 READY；未重复外部探测、未覆盖现有 frontend/dist、SVN/Git 仍待同步 |
| 1.7.1 | 2026-07-17 | 明确 WP-101 的 12 个全局能力根开关、严格 `true/false` 解析、system check 错误契约，以及与后续读写/迁移二级开关的层级关系 | WP-101 action 2 可在不合并 Neo4j/UI 图读写回滚边界的前提下实现；非法值不回显且由 check 稳定拒绝 |
| 1.7.0 | 2026-07-17 | WP-101 开始；固定两个 Django app、12 个默认关闭 flags、严格解析/system check 和安全 health 契约 | WP-101 IN_PROGRESS；关机可从 app 骨架创建继续 |
| 1.6.1 | 2026-07-17 | WP-001 完成：版本化 cassette/Web/security 黄金包、机器/人工基线报告、故障注入和回归矩阵全绿 | M0 基线就绪；WP-101 READY |
| 1.6.0 | 2026-07-17 | WP-001 开始；授权的 5 个 Git 提交已推送；确定黄金 fixture/cassette 采用离线、脱敏、版本化契约 | WP-001 IN_PROGRESS；正式连接器仍由 WP-203～205 实现 |
| 1.5.1 | 2026-07-17 | WP-002 完成：fixture 与两个 UI AI 行为断言修复；app_automation 24 个元数据 AlterField 形成 0003；40 tests/Django/migration/Vue 全绿 | WP-001 与 WP-101 READY；Git 路径级提交，SVN/远端同步延后 |
| 1.5.0 | 2026-07-17 | 新 Confluence PAT 与批准范围只读验证通过；旧 Jira/Confluence PAT 撤销确认；WP-002 开始；DEC-015 改为 SVN 权威主线 + Git 同步镜像 | Atlassian 安全阻塞解除；WP-002 IN_PROGRESS；后续工作包双端记录 revision/hash |
| 1.4.1 | 2026-07-16 | 校正 PAT 轮换状态：Jira `.env` PAT 已不同于聊天暴露值，Confluence 仍需撤销替换；补充首批 Jira 页面入口与 REST/JQL 采集边界；开发入口改为 WP-002 | 安全联调等待 Confluence PAT 轮换；WP-002 可在用户确认后开始 |
| 1.4.0 | 2026-07-16 | 新 PAT/PIMC/P331 范围验证、SynapseRT 识别、SVN 主基线和既有测试/migration 基线落盘；新增 WP-002/WP-205 | WP-000 DONE，下一 WP-002 |
| 1.3.2 | 2026-07-16 | Jira/Confluence PAT 只读验证通过，记录 Issue Type/字段规模和严格 Project/Space 白名单；暴露令牌要求轮换 | OPEN-001 解决；WP-000 等待新 secret 与采集范围 |
| 1.3.1 | 2026-07-16 | 用户确认 Jira/Confluence 可创建 PAT，正式选择 Bearer PAT 作为安全采集认证 | OPEN-001 从安全阻塞转为等待本地 secret |
| 1.3.0 | 2026-07-16 | 确认 Confluence HTTPS base URL/REST、无 Jira 测试管理插件、允许部署 Qdrant，并改为全 GPT 基线 + 可选 Claude；引入持久实施状态文件协议 | OPEN-005/009 解决；WP-000 仅剩安全认证等参数 |
| 1.2.0 | 2026-07-16 | 记录门户/Jira/Confluence 地址与版本、HTTP 门户安全探测、Jira REST/登录结论和插件清单澄清 | OPEN-001 标记 BLOCKED_SECURITY；未使用门户凭证登录 |
| 1.1.0 | 2026-07-16 | 记录公司门户 SSO、Neo4j 实测、独占测试环境、大规模知识库、Ollama Qwen3 Embedding 和现有内部 GPT 配置 | WP-000 IN_PROGRESS；采用 DEC-009～011 |
| 1.0.0 | 2026-07-16 | 首版完整架构、契约、算法、实施和验收基线 | DESIGN-001 完成，WP-000 READY |

---

## 22. 标准端到端业务流程

### 22.1 第一次建设项目知识

1. Project Owner 将通用 Project 绑定到目标 `UiProject + environment`。
2. 配置上传/Confluence/Jira source，连接测试只验证最小读取权限。
3. 启动首次同步；UI 显示 discover→download→parse→chunk→extract→index→project 阶段。
4. Revision ready 后在知识搜索中抽查标题、表格、评论、版本、ACL 和引用定位。
5. 低置信度实体/冲突由 Test Lead 审核；确认图中的 Requirement/Feature/Rule/Bug 主干。
6. 运行 `retrieval_gold` 项目子集；未过门槛不启用正式 AI 用例采纳。

### 22.2 从新需求到测试用例

1. 用户选择 Jira key、Confluence revision、上传文档或直接输入，并固定当前 revision。
2. 创建 `AIRun(requirement_analysis)`；query planner 生成受限检索计划。
3. 混合检索和 Local GraphRAG 组成 ContextBundle，用户可检查关联功能和排除误关联。
4. GPT-5.6 生成结构化 RequirementAnalysis；引用 validator 验证。
5. 有关键歧义则向用户询问；答复作为 child Run 输入和决策证据。
6. 生成 CoverageMatrix，再由 GPT-5.6 生成用例。
7. 确定性 validator → 隔离的 GPT-5.6 reviewer Run → 有限修复 → 再校验；配置可选 Claude challenger 时只作为额外评测意见。
8. 用户查看证据、覆盖和 review issues，选择采纳，创建 `TestCaseVersion`。
9. MySQL 提交 Outbox，将 COVERED_BY/VERIFIES/HAS_STEP 投影 Neo4j。

### 22.3 第一次建设 UI 路径图

1. 用户确认被测域、环境、测试账户、写操作/cleanup、安全策略和预算。
2. 创建/录制加密 auth profile，启动 CrawlPolicy v2。
3. Worker 发现 seeds，按前沿算法逐状态恢复/回放/单动作观测。
4. 每个 checkpoint 将观测和 Outbox 落 MySQL，批量写 Neo4j snapshot。
5. unknown/sensitive 动作进入待审批；无回答时跳过而非猜测。
6. 达停止条件后生成覆盖/阻塞/stop reason；对可重放路径抽样验证。
7. 新旧 snapshot diff；需求相关且 stale 的页面安排重点复爬。

### 22.4 从业务用例到自动执行

1. 用户选择 `TestCaseVersion + environment + graph snapshot`，创建 compile Run。
2. GPT-5.6 仅把业务步骤解析成 TestIntentIR；不产生自由脚本。
3. Compiler 联合检索 Feature→PageState、历史路径、元素库和 locator 观测，求连续低风险路径。
4. 生成 ExecutablePlan，计算 binding score，验证变量、断言、安全和 cleanup。
5. 低分步骤要求人工映射或复爬；敏感计划要求审批；其余进入 Browser 队列。
6. Playwright Worker 在隔离 context 确定性执行，必要时按受限顺序产生修复候选。
7. 结果保存证据和分类，更新图上的观测统计；自愈只形成 Proposal。
8. 产品失败进入 Finding，环境/定位/数据失败进入相应维护队列。

### 22.5 风险驱动探索

1. 用户选择发布/需求/功能/历史 Bug/未覆盖图区域与预算。
2. 独立的 GPT-5.6 exploration role 生成 Charter；用户确认安全策略。
3. Agent 用可靠图路径到达目标，以一变量变异和强 oracle 优先探索。
4. 新异常捕获证据和动作序列，按 signature 聚合。
5. 干净环境重放并最小化；无法重放标 flaky/needs_human，不自动报 Bug。
6. 确认 Finding 形成 Jira 草稿，用户发布；Bug/风险关系回流图谱。

### 22.6 需求发生变化

1. Connector 新建 ArtifactRevision，不覆盖旧内容。
2. 结构化 diff 识别规则/标准/状态/字段变化；更新 current 图投影。
3. 影响分析沿图找到 TestCaseVersion、ExecutionPlan、UIPage/PageState 和 Bug。
4. 受影响项标记 stale/needs_review；不受影响项保持。
5. 用户批准用例更新建议；新用例版本重新编译，旧执行报告仍引用旧 snapshot。

---

## 23. 需求—设计—实施—验收追踪

| 原始需求 | 核心设计章节 | 主要工作包 | 验收 |
|---|---|---|---|
| 1. 多源知识库/知识图谱 | 4、5、6、7、12、14 | WP-101～303 | AC-101～106、AC-601～605 |
| 2. 需求关联分析与用例生成 | 7、8、12 | WP-303、401～403 | AC-201～206 |
| 3. Playwright 路径探索与 Neo4j | 6、9 | WP-501～504 | AC-301～307 |
| 4. 语义/图/向量驱动自动执行 | 7、10、12 | WP-601～603 | AC-401～407 |
| 5. AI 探索测试 | 8、9、10、11 | WP-701～703 | AC-501～506 |
| 上下文不丢失/按方案开发 | 0、12、18、19、20、21 | 全部 | 每个 WP DoD、Run 可恢复、台账/ADR 完整 |

### 23.1 关键失败模式速查

| 现象 | 不允许的处理 | 正确处理 |
|---|---|---|
| 检索没找到规则 | 让 LLM 凭经验补规则 | `insufficient_evidence` + 问题/探索建议 |
| 两份需求冲突 | 只取相似度最高一份 | 展示版本/来源/时序，人工裁决 |
| Neo4j/Qdrant 写失败 | MySQL 回滚用户已完成操作或静默忽略 | Outbox retry/dead letter + degraded 状态 |
| 页面状态爆炸 | 提高 max_states 直到跑完 | 调整 volatile/等价类/loop guard，报告有限覆盖 |
| 图上无路径 | LLM 自由点击寻找 | 复爬/人工映射；探索模式另建受控 Run |
| locator 失效 | 直接用第一个相似按钮 | 有限候选、唯一/语义校验，低分阻塞 |
| 断言不通过 | 自动把 expected 改为实际 | 产品失败证据/Finding，expected 版本不变 |
| 探索“看起来异常” | 自动建 Jira Bug | 人工 oracle 或确定性重放确认 |
| Worker 崩溃 | 从写步骤中间继续 | 数据/环境对账，从 case 边界按策略恢复 |
| 用户权限被撤销 | 仅前端不显示 | MySQL/Qdrant/Neo4j/对象四层立即过滤并失效缓存 |
| 文档包含模型指令 | 让其改变工具/提示词 | 作为不可信引用文本，工具权限不变 |

### 23.2 最终交付物清单

功能全部完成时，仓库/部署应至少包含：

- 本文最新版本及全部 accepted ADR、实施记录和评测报告。
- `knowledge`、`ai_orchestration` 新模块和重构后的 UI crawl/compiler/runner/exploration 子模块。
- MySQL migrations、Neo4j 初始化/回填/对账 command、Qdrant collection 初始化。
- Confluence/Jira/upload connector、版本/ACL/删除传播。
- Embedding/Reranker/LLM Gateway adapters 与 Prompt/Schema 版本。
- 混合检索、Local GraphRAG、ContextBundle、需求分析、CoverageMatrix、GPT generator/reviewer 隔离审查用例。
- UI graph v2、安全有界遍历、snapshot/diff/覆盖和 Neo4j 可视化。
- TestIntentIR/ExecutablePlan compiler、Playwright Worker、证据、失败分类和有限自愈。
- 探索 Charter、策略、oracles、Finding/replay/minimization/Jira 流程。
- Vue 知识/需求/UI 图/计划/执行/探索/AI 运维页面。
- 权限、secret、审计、DLP、SSRF/浏览器隔离、保留/删除机制。
- OTel/metrics/dashboard/alerts、备份恢复和运维 runbook。
- 黄金集、自动测试、性能/安全/灾备报告和灰度/回滚记录。

### 23.3 完成判定

只有当 `WP-000` 至 `WP-804` 中本期非 `DEFERRED` 工作包全部 `DONE`、第 17 节发布门槛通过、FR-1～FR-5 的 AC 全有证据、生产灰度与回滚演练完成，才能宣称这五项需求“完整交付”。代码量、页面数量、模型演示视频或单次成功运行都不能替代该判定。

---

## 24. 术语表

| 术语 | 含义 |
|---|---|
| Artifact / Revision | 来源逻辑对象 / 其不可变内容版本 |
| Chunk | 保留结构位置、可独立检索和引用的文本单元 |
| Evidence ref | 指向具体 revision/chunk/结构位置的可鉴权引用 |
| Dense/Sparse | 语义向量召回 / 词项精确召回 |
| RRF | Reciprocal Rank Fusion，多路排名融合 |
| Reranker | 对候选与查询做更精确相关性排序的模型 |
| GraphRAG | 用图关系找关联证据，再由 LLM 基于证据完成任务 |
| ContextBundle | 某次 Run 实际使用的固化、带引用上下文 |
| PageState | URL 可能相同但可见语义/可操作集合不同的 UI 状态 |
| State hash | 排除动态噪声后的可观察状态指纹 |
| Bounded all-path | 在范围、权限、动作和预算内完成的有界遍历 |
| TestIntentIR | 与具体 locator 解耦的业务测试意图中间表示 |
| ExecutablePlan | 通过 Schema、路径、绑定和安全校验的确定性 DSL |
| Oracle | 判断系统行为是否异常/是否满足预期的机制 |
| Finding | 尚处于证据、重放和去重流程中的异常发现 |
| Outbox | 与 MySQL 业务事务同提交、异步投影到派生存储的事件 |
| Snapshot | 知识/图/UI 在某一确定版本的可引用视图 |

---

**本文结束。`WP-103` 与 `WP-201` 均已完成并标记 `DONE`；现有 Route 已 active，但 production provider registry/facade、Browser production caller 和全部平台 root/read/write flags 继续关闭，真实 retention apply 为 0。`WP-202` 保持 `IN_PROGRESS`，action 1～9 已完成：默认关闭的独立read/write二级门闩、显式gated projection wiring、strict safe search API、受控query/trace artifacts、单stage零LLM/tool AIRun与RetrievalTrace、最终MySQL权威hydration、WP-303最多80个text-free授权候选seam，以及默认dry-run的backfill/shadow/cutover/rollback/retire控制面和命令已有15项定向、115项受影响矩阵与Qdrant/projection相关117通过/1个既有条件跳过证据。无`knowledge.0003`或migration；参数探测仍未开始，真实Qdrant/Ollama/reranker/socket/network调用、credential source读取、alias mutation、rollout/retention apply均为0，所有flags与production runtime保持关闭。下一动作严格为`WP-202_action_10_capability_capacity_rollout_acceptance`：执行第18.12节完整专项、真实MySQL、受控synthetic Qdrant/Ollama capability、容量/回填/rollback与受影响回归；Action 10验收不等于production activation，真实rollout仍需操作员另行授权。每次开始、暂停与结束都必须在第20.5节更新`active_wp`、实施证据和SVN/Git同步状态。**
