# TestHub AI 智能测试平台实施状态（可恢复检查点）

> 文件职责：记录“现在做到哪里、验证过什么、下一步是什么”的短期可变状态。  
> 规范来源：[AI_INTELLIGENT_TESTING_PLATFORM_DESIGN.md](./AI_INTELLIGENT_TESTING_PLATFORM_DESIGN.md) 是唯一设计 SSOT；本文件不得覆盖其 DEC/FR/AC/安全约束。  
> 更新规则：每次开始工作、上下文即将压缩、准备关机、长任务暂停和结束回复前都必须更新。  
> 安全规则：禁止写入密码、PAT、API Key、Cookie、storage state、client secret 或敏感原文。

---

## 1. 恢复启动协议

新的人工或 AI 会话必须按顺序执行：

1. 完整读取本文件。
2. 首次参与项目时完整读取设计 SSOT；后续至少读取 SSOT 第 0、14、18、19、20、21 节及当前 WP 引用章节。
3. 执行 `git status --short` 和 `svn status`，把已有改动视为用户资产，不回退、不覆盖。
4. 核对 `design_version`、`active_wp`、blocker 和 `next_actions`。
5. 只推进第一个未完成且未阻塞的 next action；完成后更新本文件和 SSOT 第 20.5 节。
6. 没有测试/探测证据不得把 WP 标记为 `DONE`。

---

## 2. 当前机器可恢复状态

```yaml
state_schema_version: 1.0.0
last_updated: 2026-08-04T14:17:46+08:00
design_version: 1.11.7
active_wp: WP-202
wp_status: WP-202_IN_PROGRESS
in_progress_action: WP-202_action_10_capability_capacity_rollout_acceptance
implementation_started: true
parameter_discovery_started: false
current_owner: root + user
last_completed_wp: WP-201
next_ready_wp: null
primary_vcs: svn
mirror_vcs: git
vcs_mode: svn_authoritative_git_mirror
git_branch: all_dev
vcs_snapshot:
  at: 2026-08-04T14:17:46+08:00
  operation: create_branch_and_commit_current_code_snapshot
  commit_message: "AI全链路开发"
  included_scope: source_configuration_examples_migrations_tests_frontend_source_and_project_docs
  excluded_scope: credentials_local_environment_runtime_logs_database_downloads_backups_ide_agent_metadata_and_non_code_binary_assets
```

时间戳由下次实施会话更新为真实保存时间；以上状态内容比聊天历史优先，但低于 SSOT。

### 当前目标

`WP-202` action 1～9 已完成，参数探测仍未开始。action 9 新增两个默认关闭的Qdrant read/write二级门闩、E010/E011与零探测health配置态、显式且受flag保护的projection handler wiring、strict safe search API、单stage零LLM/tool AIRun与RetrievalTrace、WP-303最多80个text-free授权候选seam，以及默认dry-run的backfill/shadow/cutover/rollback/retire控制面和命令。Action 9定向15/15、受影响矩阵115/115、Qdrant/projection相关117通过/1个既有条件跳过；默认/本地check零问题、local migration drift无变化，最后3个改动文件py_compile通过。全部root/secondary flags仍关闭，production search/rollout runtime仍未注册；真实Qdrant/Ollama/reranker/socket/network调用、alias mutation、rollout/retention apply和credential source读取均为0，未创建migration或`knowledge.0003`。唯一下一动作是action 10：执行完整专项、真实MySQL、受控synthetic capability、容量/回填/rollback与受影响回归验收；验收本身不授权生产flag启用或真实rollout。

### 已确认的环境

- Django 4.2 + Vue 3 现有平台，包含 requirement analysis、UI automation、Playwright、页面图谱、AI 用例 Skill 和 MCP 能力。
- Neo4j `5.26.2 Community`：HTTP 7474、Bolt 7687、默认数据库认证只读验证成功；秘密未写入文件。
- Ollama `qwen3-embedding:0.6b`：595.78M Q8_0、1024 维，2 条冷启动和 16 条热批次 embed 调用成功。
- Qdrant：localhost:6333 当前未运行；用户允许后续使用 Docker 部署。
- 内部 GPT：数据库已有活动 writer/reviewer 配置，模型别名 `gpt-5.6-sol` 且凭证存在；未输出/保存 API Key。
- 模型策略：全部基线 role 使用 GPT；reviewer 使用隔离 Prompt/Run，Claude 仅可选 challenger，不是依赖。
- 被测系统：用户独占环境，允许 SUT 内任意操作；跨系统邮件/短信/Webhook/支付仍需 allowlist。
- 知识规模：PIMC 共 52,205 Issue，其中测试用例 24,678；容量按 10 万～100 万 chunk 规划。
- Jira：`https://jira.dms365.com`，版本 11.3.6，HTTPS/HSTS 正常，REST v2 未认证返回 401；无 Xray/Zephyr 等测试管理插件。
- Confluence：`https://conf.dms365.com`，版本 10.2.7，HTTPS/HSTS 正常，`/rest/api/space` 未认证返回 401。
- Atlassian 凭证位于 `.env` 最后四行，变量名为 `CONFLUENCE_NAME/CONFLUENCE_TOKEN/JIRA_NAME/JIRA_TOKEN`，且 `.env` 已加入 SVN ignore；只允许检查变量存在性和执行只读认证，任何会话不得输出值。
- 用户已确认旧 Jira/Confluence PAT 均已撤销；`.env` 中轮换后的 Jira/Confluence PAT 均已通过不回显的只读认证。2026-07-17 新 Confluence PAT 的身份接口与批准范围 P331/66978175 均返回 200。
- 首批 Jira 范围严格限定 `PIMC`：需求 1,625、测试用例 24,678、测试计划 37、缺陷 24,193，另有任务/技术预研/分解任务。
- PIMC 安装有效许可 SynapseRT，REST 基址 `/rest/synapse/latest/`；只读 adapter 必须覆盖 suite/step/plan/cycle/run/requirement/bug 关系并拒绝写/执行/AI endpoint。
- 首批 Confluence 范围严格限定 `P331` 根页面 `66978175`（探测版本 144）；child/page、附件、评论、restriction 可用，descendant/page 返回 500，递归使用 BFS。
- 公司门户：HTTP-only，HTTPS 443 拒绝，页面和认证 API 都不安全；未向门户提交真实凭证。

### 已完成的安全探测

- Jira 本地 HTTPS 登录只使用门户凭证验证一次，返回凭证错误；未重试、未保存 session、未读取/修改 Issue。
- 门户未认证 `client-info` 响应出现非空 `clientSecret` 字段；实际值已遮罩且未保存/使用，建议报告公司门户维护方。
- 用户在聊天中发送过门户密码；应建议用户轮换，任何项目文件不得记录该值。

### 当前 blocker / 安全待办

1. 用户尚未确认聊天中暴露的门户密码是否已轮换；平台不使用该密码，此项不阻塞当前工作包，但仍应尽快完成。
2. 浏览器目标并发、生产对象存储实例和证据保留期尚未最终确认；这些参数不阻塞 `WP-202` 的精确设计门，真实容量/生产 rollout 前仍须确认。
3. 现有 Celery broker fallback 中存在凭证型字面量；本轮没有读取或记录其原值。迁移到环境/SecretRef 前必须先形成兼容与回滚方案，此项不阻塞 `WP-202` 的离线设计和 deterministic fake 实现。

### 下一步动作（严格按顺序）

已完成：

- 创建 `knowledge`、`ai_orchestration` app 目录、AppConfig、URL、health、测试和未来子模块边界；6/6 定向测试通过。
- 完成 12 个默认关闭的全局能力根开关、严格 `true/false` 解析、invalid sentinel 与 Django system check `E001`～`E004`；13/13 flags 测试、19/19 合并窄回归和正常 Django check 通过，临时非法值按预期由 `E003` 拒绝。
- 完成 settings、root URL 与 `.env.example` 接线：2 个 AppConfig、12 个配置名/样例默认值、2 个仅 health URL 精确匹配；19/19 窄回归和正常 Django check 通过，临时非法值仍按预期由 `E003` 拒绝。
- 新增 8 个综合 wiring/health/security 契约测试：覆盖默认关闭、12 项独立启用、flag 隔离、精确 URL、固定无敏感 Schema、零 socket 外调和启用/关闭时均无业务 API；单独 8/8、合并目标 27/27 与正常 Django check 通过。
- 完成最终验收矩阵：WP-101 目标 27/27、黄金集 8/8、requirement analysis 4/4、UI AI/MCP 36/36、既有合并回归 40/40；默认/本地 Django check、migration check 和 Vue 临时目录构建全绿，未覆盖现有 `frontend/dist`。
- 启动 `WP-102` 并完成 action 1 静态盘点：确认现有 UID、filesystem/default_storage、敏感配置、事务领取/Celery 以及两个新 app 的空 migration 边界；未读取秘密、未调用外部服务、未修改产品代码或 schema。
- 完成 `WP-102` action 2 精确契约：接受 DEC-016，以第 4.6 节固定 UUIDv7/Project staged migration、ArtifactManifest v1/storage key、引用型 SecretRef、含 `causation_uid` 的有序 Outbox/lease/dead-letter/reconciliation、rollout/rollback；第 18.9 节固定专项测试矩阵。仅修改 SSOT/状态文档，未实现代码或 migration。
- 完成 `WP-102` action 3 UUID/Project UID：实现统一 UUIDv7 wrapper/strict parser、Project 整数主键兼容 UID 与普通 save 的版本/不可变保护、`projects.0003`～`0005` staged migrations 和 12 项定向测试；最终 43/43 合并窄回归、Django check、migration check 与 py_compile 通过。
- 完成 `WP-102` action 4 ArtifactManifest Schema/key：实现闭集 `ArtifactType`、Pydantic 2 frozen/extra-forbid `ArtifactManifest v1`、严格 UUIDv7/字段校验、canonical storage key 派生与逐字节再校验；14/14 定向测试、57/57 合并窄回归、Django check、migration check 与 py_compile 通过。
- 完成 `WP-102` action 5 Django Storage adapter：实现固定 chunk/有界临时 spool 的 `put`、调用方/平台双重大小限制、canonical 完整性/自动改名竞态清理，以及只读 `open/verify` 和显式幂等 `delete`；21/21 定向测试、78/78 合并窄回归、Django check、migration check 与 py_compile 通过。
- 完成 `WP-102` action 6 SecretRef 模型/migration：实现 UUIDv7 主键、scope/project 与 provider locator/version 校验、精确 canonical JSON/SHA-256 identity、模型身份不可变保护、DB constraints/索引和只建新表的 `core.0004_secret_ref`；28/28 定向/forward-reverse migration 测试、106/106 合并窄回归、Django check、migration check 与 py_compile 通过。
- 完成 `WP-102` action 7 Secret resolver/provider：实现 `apps.core.secrets` 的显式 expected project UID/purpose 校验、environment 即时读取、默认不可用且零网络的 Vault protocol、固定遮罩且不可 JSON/pickle 序列化的 redacted value，以及安全错误码/异常隔离；12/12 定向、118/118 合并窄回归、默认/本地 Django check、migration check 与 py_compile 通过。
- 完成 `WP-102` action 8 Projection Outbox Schema/canonical/enqueue：实现固定 UTF-8 canonical JSON、256 KiB/有限数值/敏感完整 key 与明显敏感值拒绝、含 `causation_uid` 的 idempotency key、`ProjectionAggregateCursor`/`ProjectionOutboxEvent` 完整基础字段与 DB constraints、只建两表的 `knowledge.0001_initial`，以及必须位于调用方外层事务内的锁定 enqueue；38/38 定向与最终 156/156 合并窄回归、migration forward/reverse、默认/本地 check、migration drift、py_compile 和静态安全扫描通过。
- 完成 `WP-102` action 9 Projection Outbox dispatcher 状态机：实现无全局注册的显式 handler registry、聚合 head-only ready claim、MySQL `skip_locked`/SQLite 串行 fallback、UUIDv4 lease、事务外 detached fake handler、lease/token guarded ack/retry/permanent dead-letter、确定性 backoff、lease reaper、head-only actor/reason requeue 和 crash-before-ack 幂等恢复；SQLite 下 34/34 可执行定向测试通过，真实 MySQL 双 worker 并发 1 项条件跳过，最终合并 190 通过/1 跳过，check、migration drift、py_compile 与静态安全扫描通过。
- 完成 `WP-102` action 10 Projection Reconciliation：实现 `(target, aggregate_type)` 显式 registry、固定 11 字段的 frozen drift、六种闭集 drift、只读 fake check，以及仅在调用方事务内通过既有 enqueue 创建新 causation/head-ordered event 并直接返回标准库 event UUID 的 repair；同 causation 重试幂等、变更 plan 冲突、外层 rollback、未注册 handler 保持 pending 和零网络/日志/调度均有测试。21/21 定向、Projection 合并 93 通过/1 MySQL 条件跳过、最终 211 通过/1 跳过，默认/本地 check、migration drift、py_compile 与静态安全扫描通过。
- 完成 `WP-103` action 1 静态边界盘点：确认 `ai_orchestration` 只有 15 个骨架文件、没有业务模型/migration/Gateway；盘点三套 legacy AI 配置、四个 app 的直连调用族、旧 Prompt/生成任务兼容边界、SecretRef 分阶段迁移和各 app 下一 migration 空间；未读取记录值、调用模型/外部服务、生成 migration 或修改产品代码。
- 完成 `WP-103` action 2 SSOT/ADR 设计门：接受 `DEC-017`；以第 4.7 节固定八模型、状态机/恢复/幂等、Context/Prompt/Route/Invocation、Gateway/provider/Schema repair、SecretRef compatibility、flags/migration/rollout/rollback，以第 18.10 节固定专项矩阵；仅文档变更。
- 完成 `WP-103` action 3 纯 contracts：新增 `apps.ai_orchestration.contracts` 的 10 个 Run type、15 个 role、2 个 provider、8 个 caller、Run/Stage/Invocation/Prompt/Route/Retrieval 等闭集，4 个 strict/frozen/extra-forbid Pydantic 值对象，exact canonical JSON/SHA-256、三层幂等公式与逐字节 golden vector，以及 server-derived hash/deep-frozen/default deny-all `ToolPolicy v1`；26/26 纯单元、29/29 app、50/50 flags+wiring+app 窄回归、默认/本地 check、migration drift 与 py_compile 通过。
- 完成 `WP-103` action 4 八模型/migration：实现 `AIRun/AIRunStage/AIRunTransition/ContextBundle/RetrievalTrace/PromptVersion/LLMModelRoute/LLMInvocation`、严格 reference-only checkpoint/ArtifactManifest 再校验、server-derived identity、普通 save/QuerySet/bulk_update 不可变保护、append-only transition、active slot、lease/token、usage/cost/result 条件与 schema-only `ai_orchestration.0001_initial`；42/42 action 定向、92/92 合并窄回归、隔离 migration 往返、默认/本地 check、migration drift、py_compile 和静态安全扫描通过。
- 完成 `WP-103` action 5 workflow/state machine：实现显式 immutable WorkflowRegistry/DeterministicStageRegistry、Run/Stage CAS/闭集转换/append-only sequence、claim/UUIDv4 lease/heartbeat/watchdog/requeue、reference-only checkpoint、child Run/supersede 和 transaction-commit 后 deterministic handler；`AIRun` 持久客户端 Idempotency-Key SHA-256 digest，并以 project+digest 唯一性拒绝同 key 不同 identity。状态机 13/13、模型记录 29/29、隔离 migration 2/2、纯 app 40/40、flags/wiring+pure app 61/61、本地 check、migration drift 和 8 文件 py_compile 通过；SQLite 仅为串行语义，真实 MySQL 并发仍未验收。
- 完成 `WP-103` action 6 Gateway：设计 1.9.4 首先把 positive `attempt` 纳入 invocation canonical identity；新增 provider-neutral Gateway、in-memory artifact seam、deterministic fake provider、request/result `LLMInvocation` 记录、strict structured output/最多一次 repair、安全 retry/backoff/Retry-After clamp、explicit fallback 与 unknown lookup。14/14 Gateway、27/27 contracts、29/29 模型记录合并 70/70，状态机/模型/Gateway 38/38，local check/migration drift/py_compile 通过；无 migration、SDK/网络/secret/legacy/flags/真实 artifact I/O。
- 完成 `WP-103` action 7 provider adapter：实现 Internal GPT 与默认未注册 Claude extension、严格 trusted endpoint、invocation-scoped redacted credential supplier、immutable 显式 registry、SDK 安全错误分类以及两份 synthetic/sanitized cassette；11/11 adapter、25/25 Gateway+adapter、81/81 contracts+模型记录+Gateway+adapter、110/110 全 app 回归、local check、migration drift 与 py_compile 通过，全部使用注入 client 且零真实网络/secret/legacy/flag/migration/artifact storage I/O。
- 完成 `WP-103` action 8 compatibility/binding/latch：实现三套 schema-only nullable `0003` migration、all-null/all-bound 约束、reference-only binding/readiness、route→SecretRef invocation supplier、严格 secondary/caller parser 和 E005～E007；15/15 定向含 migration 往返、125/125 全 app 与 25/25 受影响回归通过，无 legacy secret/data migration/自动 route/`ui_automation.0027`/真实 provider/明文 fallback。
- 完成 `WP-103` action 9 caller facade/safe surface：实现默认未注册、显式注入的 Gateway/Dify facade，精确 caller/role、readiness、显式 common Project UID/权限和 deferred legacy 字段；requirement 返回 durable Run UID 且不启动 legacy thread，UI v2 strict JSON 不 heuristic fallback，API 做最小化/DLP，serializer/连接/错误响应安全化，Dify 不创建 Route/Prompt/Invocation，Browser agent production caller 硬关闭。SQLite/MySQL action 定向各 13/13、SQLite 受影响矩阵 89/89、全 `ai_orchestration` 138/138 通过；无真实 provider/network/credential value、migration、生产 facade 或 route 激活。
- 完成 `WP-103` action 10 自动化与真实 MySQL 门槛：新增 Prompt/Route 事务化 activation/resolution、固定锁序和 production smoke evidence gate；修正 Decimal 数据库往返造成的 route identity hash 漂移并补回归。真实 smoke 获批后只应用五个治理 migration，创建一个无原值 SecretRef 元数据和一个 candidate Route；三次 pre-send credential/source 失败定位并修复 async ORM bridge。首个 smoke 的唯一已发送请求收到 HTTP 200，但适配层为 `internal_error / unknown`；随后获批 diagnostic smoke 只发送一个新 identity 请求并得到 `internal_error / unknown / response_choices_invalid`，两次均未重试、未激活，route/facade/flags 仍关闭，WP 保持 VERIFYING。adapter 15/15、Gateway+adapter 29/29；默认/本地 check、migration drift 与 py_compile 全绿。
- 完成 `WP-103` diagnostic harness 离线边界修正：同步 Django setup/preflight → 仅 synthetic client 的单一 async raw-call seam → 同步 postflight；AST parse/raw call/async ORM 为 1/1/0，调用点不在循环，`max_retries=0`，无 activation、文件写入、真实 client、URL 或真实执行参数；默认无参数以退出码 2 且零输出 fail closed。最终 offline self-test 为 1，fake 调用 1、provider 请求 0、非 loopback 网络连接 0，synthetic choices/message/content 的 presence/type/cardinality 计数均为 1；本地 SQLite 治理表不可用被固定表示为 snapshot 0，没有迁移或写库。临时脚本/bytecode 已删除。
- 完成获批的一次 WP-103 redacted raw-shape diagnostic：使用全新且未记录的 idempotency identity，唯一 raw provider call/response=1/1，SDK/Gateway/operator retry=0。结果为 `error_code=none`、`dispatch_certainty=accepted`、`diagnostic_code=none`；HTTP success、body bound、raw JSON/root mapping、choices key/list/cardinality=1、choice/message mapping、content key/string 与 strict Schema success 均为 1，error key/null/list/mapping content 均为 0。未输出或持久化 response/header/identity/config/credential；Route、facade、flags 保持关闭，harness/bytecode 已删除。adapter 15/15、Gateway+adapter 29/29、默认/本地 check 与 migration drift 通过。
- 完成 `WP-201` action 1 静态边界盘点：确认 knowledge 当前只有 WP-102 Outbox 两表/`0001_initial`，WP-201 五类核心模型、上传 API、parser/chunker/task 均不存在；确认 `knowledge.0002` migration 空间、ArtifactManifest/storage/Outbox 复用边界、legacy requirement/UI 上传解析兼容风险与依赖缺口。未修改产品代码/schema、生成 migration、访问数据库/外部服务或读取凭证值。
- 完成 `WP-201` action 2 精确设计门：接受 `DEC-018`；以第 4.8 节固定六模型、canonical/revision/chunk identity、quarantine/上传安全、parser/fallback/ParsedDocument、层级切片、Job CAS/lease/checkpoint、current/Outbox 短事务、API 三门闩、migration/rollout/rollback，以第 18.11 节固定专项矩阵。仅修改双 SSOT，未创建产品代码/schema/migration 或引入/探测依赖。
- 完成 `WP-201` action 3 纯 contracts：新增 `apps.knowledge.contracts/tests_contracts`，实现 10 个主闭集、strict bounded canonical JSON、processing profile/ACL/locator/checkpoint/stats/ParsedDocument、typed structural path 与 revision/chunk/chunk-set/request exact golden vectors；26 项定向、58 项 knowledge 纯窄回归、默认/本地 check、migration drift、py_compile 与静态边界审计通过，无模型/migration/I/O/外部调用/凭证/flag 变更。
- 完成 `WP-201` action 4 六模型/migration：实现六个 UUIDv7 核心模型、严格归属/闭集/服务端派生 hash 与 identity、Revision write-once、Chunk 整体不可变、Job lease/checkpoint 条件和普通 save/QuerySet/bulk 防绕过；新增 schema-only `knowledge.0002_wp201_core` 与模型/migration 测试。模型 13/13、migration 3/3、合并 16/16、knowledge 回归 146 通过/1 个预期并发跳过，默认/本地 check、No changes detected、6 文件 py_compile 与静态安全扫描通过。
- 完成 `WP-201` action 5 IngestionJob 状态机：新增私有 `apps.knowledge.ingestion.state_machine`，实现规范 UUID/CAS、artifact→revision→job 锁序、queued/retry claim、UUIDv4 lease、running/request-state heartbeat、strict checkpoint/stats 与单调 stage、pause/cancel 安全确认、resume/ready、确定性 retry/watchdog/dead-letter、永久失败和 active actor/reason requeue；最终 `completed/succeeded` 保留给 action 9。定向 10/10、合并窄回归 49/49、完整 knowledge 184 项无失败（183 通过/1 个预期并发跳过），默认/本地 check、No changes detected、3 文件 py_compile 与静态安全扫描通过。
- 完成 `WP-201` action 6 upload/quarantine/security：新增私有 `apps.knowledge.ingestion.upload_security` 与 deterministic fake 测试，落实固定 chunk/服务端实际大小、quarantine 精确补偿、manual upload identity、raw/profile/idempotency 复用、immutable MIME/container/malware registry、fail-closed/retry 分流、`security_validated` 续跑、永久复制复核、raw manifest write-once、stale Worker/orphan 和 cleanup 标记。定向 12/12、合并窄回归 56/56、完整 knowledge 196 项无失败（195 通过/1 个预期并发跳过），默认/本地 check、No changes detected、2 文件 py_compile 与静态安全扫描通过；无真实上传或外部 capability、parser/chunker/API/migration/schema/依赖/flag 变更。
- 完成 `WP-201` action 7 parser registry/Docling fallback：新增私有 `apps.knowledge.ingestion.parser_registry` 与 deterministic fake 测试，落实 frozen/version-matched registry、Revision/raw manifest 再校验、无 path 有界 stream、显式资源/取消 guard、PDF/DOCX/XLSX 的 Docling `unavailable/unsupported` 同格式单跳 fallback、pypdf textless 拒绝、built-in 无 fallback、OCR capability fail-closed，以及 strict ParsedDocument/MIME/输出限额重验。定向 17/17、合并窄回归 99/99、完整 knowledge 213 项无失败（212 通过/1 个预期并发跳过），默认/本地 check、No changes detected、2 文件 py_compile 与静态安全扫描通过；无真实 Docling/parser/network/storage、持久化阶段、chunker/API/Celery/migration/schema/依赖/flag 变更。
- 完成 `WP-201` action 8 hierarchical chunker/golden fixtures：新增私有纯内存 `apps.knowledge.chunking.hierarchical`、15 项定向测试与 exact fixture，落实 frozen/version-matched tokenizer/DLP binding、官方词表 hash 离线门禁、语义 unit、400～800 target/1,200 hard cap/80 exact overlap、80～150 deterministic derived parent summary、table header+row/test-step 原子性、多字节 Unicode 安全边界、DLP 前后 hash 与 deterministic preorder UID/chunk-set。定向 15/15、前序窄回归 99/99、完整 knowledge 228 项无失败（227 通过/1 个预期并发跳过），默认/本地 check、No changes detected、2 文件 py_compile 与静态安全测试通过；无 persistence/current/Outbox/API/Celery/migration/schema/dependency/flag 变更。

- 完成 `WP-201` action 9 batch persistence/current/Outbox/recovery：新增私有 `apps.knowledge.ingestion.persistence` 与 18 项定向测试，实现 parsed document canonical manifest 复核、最多 500 条 batch 的 Chunk/manifest/checkpoint/stats 原子提交、逐字段重复批次幂等、artifact→revision→job 锁序、完整 set 重验、Revision `chunks_ready`/current/Qdrant Outbox/Job succeeded 同事务、旧 Revision 保留、故障全回滚与只读 fixed-code reconciliation；定向 17 通过/1 个真实 MySQL 条件跳过、受影响矩阵 181 通过/1 跳过、完整 knowledge 244 通过/2 个明确条件跳过，默认/本地 check、migration drift、py_compile 与静态安全测试通过。

- 完成 `WP-201` action 10 production capability 验收：在既有生产 MIME/OOXML、隔离 TXT/PDF/DOCX parser、wall/CPU/RSS/handle/output/cancellation、完整 ingestion Worker 与安全 Celery dispatch 证据上，经授权安装 ClamAV `1.5.3` 并由包管理器验证安装程序哈希，管理员签名更新成功且准备 3 个标准签名数据库文件；真实 smoke 改由生产 factory 扫描无敏感内容的 synthetic clean fixture，唯一一次执行 1/1 通过（14.330 秒），选择 `ClamAvScanner` 且 verdict 为 `CLEAN`。最终 capability 默认矩阵 8 通过/2 个条件跳过，完整 knowledge 270 通过/5 个预期跳过（275 项），flags/wiring 25/25；未使用真实业务文档或 EICAR，未输出或持久化 scanner 原始输出、可执行文件/签名库路径或凭证，未启用 flags，retention apply 为 0。`WP-201` 已 `DONE`，`WP-202` 仅转为 `READY`。
- 完成 `WP-202` action 1 只读静态边界盘点：完整载入双 SSOT，Git/SVN 仍为 65/81 且零冲突；确认 embeddings/retrieval 各只有一个空包入口，Qdrant client 依赖/import/settings、adapter、collection command、handler/reconciler/task、secondary flag、search route 和 retrieval golden fixture 均不存在。确认可复用 Project UUIDv7、Chunk/ACL/current revision、Qdrant Outbox 与显式 registry；识别 point identity、payload/ACL/currentness、projection readiness、版本化 dense/sparse、读写门闩、WP-202/WP-303 范围与回填/回滚必须先由 `DEC-019` 固定。本动作没有产品代码/schema/migration/依赖/配置/测试或外部调用。
- 完成 `WP-202` action 2 精确设计门：设计升至 1.11.0并接受`DEC-019`；新增第4.9节实现级point/collection/payload/ACL、dense/lexical/reranker、filtered read/MySQL再授权、Outbox staged-ready/reconciliation、事件/retention、backfill/alias/rollback、flags/migration与十子动作契约，第18.12节新增专项矩阵，第21.2.3节记录ADR，并同步第5.5、7、13.3、15.2/15.3/15.5、20.3/20.5、版本记录与结尾摘要。仅修改双SSOT；无产品代码、依赖、migration、settings、flags、测试或外部调用。
- 完成 `WP-202` action 3 纯 contracts：新增纯 retrieval contracts/lexical/RRF、exact synthetic golden与36项定向测试；实现精确闭集、strict canonical hash、`chunk-sha256-uuid8-v1`及注入 collision guard、compatibility/physical name、37字段 closed payload/projection hash、Project+everyone必含的principal hash mandatory filter、冻结IDF/BM25/binary32/collision和授权后RRF tie-break。定向36/36、受影响合并77/77、默认/本地check、local migration drift与py_compile通过；无Django model/Qdrant SDK/网络/依赖/migration/settings/flags/API/handler/真实文档/凭证/retention apply。
- 完成 `WP-202` action 4 dense adapter：新增 provider-neutral frozen request/result/input/vector/cache/error contracts、`dense-document-v1`/`dense-query-v1` exact golden、Ollama `/api/embed` 注入式 adapter、trusted endpoint、deterministic fake和fail-open成功cache；固定ordered batch 1～32、5/10/120/5秒timeout、180秒硬截止、3 attempts、0.25/1.0秒回退与0～2秒`Retry-After`覆盖规则，并严格验证response count、1024维、plain number、finite binary32、非零norm与little-endian vector hash。定向20/20、action 3+4合并97/97、默认/本地check、local migration drift、py_compile及静态边界通过；真实provider/network请求为0，无依赖/migration/settings/flags/API/handler/数据库/真实文档/凭证/scanner smoke/retention apply。

- 完成 `WP-202` action 5 lexical encoder：实现完整`lexical-v1` tokenizer/encoder、Unicode 15.0.0 gate、document/query规范化、frozen IDF snapshot builder及exact/collision golden；22/22定向、104/104受影响合并、默认/本地check、local migration drift、6文件py_compile和纯导入边界通过。
- 完成 `WP-202` action 6 Qdrant client/init：锁定并审计`qdrant-client 1.18.0`与4个新增传递依赖；实现SDK typed ACL filter、admin-only client、23个payload indexes、alias只读核对及默认dry-run collection init/check命令。14/14定向、118/118受影响合并、默认/本地check、local migration drift、3文件py_compile、`pip check`与离线dry-run通过；真实Qdrant调用和alias mutation为0。
- 完成 `WP-202` action 7 projection/reconciliation：新增deterministic fake Qdrant exact-point write port、显式Outbox registry注入、Revision staged-ready/CAS/batch/resume、Artifact authoritative ACL/current/tombstone/restore、最多256个Chunk UID的exact delete，以及九类独立drift check与Outbox-only repair。定向11/11、受影响窄回归215通过/2跳过、默认/本地check、local migration drift、6文件py_compile及静态安全边界通过；无migration/flags/API/retention apply，真实projection provider调用为0。

- 完成 `WP-202` action 8 filtered retrieval：新增closed scope和payload allowlist的provider-neutral/typed SDK filtered reader、单次bounded MySQL权威二次授权、授权后每模态top60与RRF、可选reranker top80→20及完整RRF降级、安全result/trace seam和12项定向测试；相关离线矩阵115/115、Qdrant client+filtered retrieval 25/25、默认/本地check、migration drift、py_compile和静态边界通过。SDK query仅由AsyncMock注入，真实Qdrant/Ollama/reranker/socket/network调用为0，无credential source读取、migration/flags/API变更或retention apply。

1. `WP-202` action 9 flags/rollout/search surface：实现独立read/write flags、backfill/shadow/cutover/rollback command、safe search API/AIRun trace和WP-303 seam；全部仍默认关闭，不执行真实rollout或retention apply，不在action 10前启动/探测真实Qdrant/Ollama/reranker。

---

## 3. 工作树保护

- 设计开始前仓库已经存在用户未提交的 `apps/ui_automation`、相关 frontend 页面和其他本地文件改动。
- 本项目新增/更新了：
  - `docs/AI_INTELLIGENT_TESTING_PLATFORM_DESIGN.md`
  - `docs/AI_IMPLEMENTATION_STATE.md`
- 任何恢复会话都必须重新执行 Git/SVN 状态检查；本节不是实时状态的替代。
- 未经用户明确授权，不自动 commit、push、svn commit、回退或清理工作树。
- 用户已选择 SVN 为权威主线，并于 2026-07-17 要求后续内容同步到 Git。每个本项目提交必须使用相同 WP ID，先提交 SVN、再提交 Git 镜像，并记录两边 revision/hash；任一侧失败时在本文件记录 divergence，修复前不得声称已同步。
- 禁止 `git add .` 或无目标的递归 SVN commit；只暂存/提交当前工作包明确归属的文件，保护两套工作树中的既有用户改动。
- 根目录 `svn:ignore` 已加入 `.env`，`svn status .env` 应显示 `I`；两份上下文文档已 `svn add`。根目录属性变更和文档尚未 commit。

---

## 4. 最近一次验证证据

```yaml
document_structure:
  design_sections: 25
  markdown_fences_balanced: true
neo4j:
  version: 5.26.2
  edition: community
  authenticated_read: passed
ollama_embedding:
  model: qwen3-embedding:0.6b
  dimensions: 1024
  batch_16: passed
qdrant:
  localhost_6333: not_running
jira:
  https: passed
  hsts: passed
  rest_api_v2_unauthenticated: 401_expected
  portal_credential_local_login: failed_once_no_retry
  pat_authenticated_read: passed
  env_pat_differs_from_chat_exposed_value: true
  old_pat_revocation_confirmed: true
  accessible_projects: 385
  issue_types: 23
  fields: 174
  selected_project: PIMC
  selected_project_total: 52205
  test_cases: 24678
  test_plans: 37
  requirements: 1625
  defects: 24193
  synapsert_license: valid
  synapsert_rest_discovery: passed_static_read_only
confluence:
  https: passed
  hsts: passed
  rest_api_space_unauthenticated: 401_expected
  pat_authenticated_read: passed_rotated_token
  old_pat_revocation_confirmed: true
  rotated_pat_identity_status: 200
  rotated_pat_scope_status: 200
  pagination: passed
  selected_space: P331
  root_page_id: 66978175
  root_page_version: 144
  child_page_bfs: required
baseline:
  django_check: passed
  migration_check: passed_no_changes_detected
  app_automation_migration_0003: 24_metadata_only_alterfield_applied_in_clean_test_db
  requirement_analysis_tests: 4_passed
  ui_ai_mcp_tests: 36_passed
  wp_002_target_tests: 40_passed
  frontend_build: passed_with_existing_bundle_warnings
wp_101_skeleton:
  apps: knowledge_and_ai_orchestration
  targeted_tests: 6_passed
  database_setup: skipped_unused
  django_system_check: passed
  business_models_created: false
  external_calls: none
wp_101_feature_flags:
  contract_count: 12
  default_enabled_count: 0
  strict_env_literals: ["true", "false"]
  invalid_value_raw_retained: false
  system_check_ids: [ai_platform.E001, ai_platform.E002, ai_platform.E003, ai_platform.E004]
  targeted_tests: 13_passed
  combined_skeleton_regression: 19_passed
  django_check: passed
  invalid_literal_smoke: expected_ai_platform_E003
  business_models_created: false
  external_calls: none
wp_101_wiring:
  installed_app_configs: 2_matched
  configured_flags: 12_typed
  env_example_flags: 12_default_false
  named_health_urls: 2_matched
  app_urlpatterns: health_only
  targeted_regression: 19_passed
  django_check: passed
  invalid_literal_smoke: expected_ai_platform_E003
  external_calls: none
  secret_values_output: false
wp_101_contract_tests:
  module: tests.test_ai_platform_wiring
  new_tests: 8_passed
  combined_target_tests: 27_passed
  database_setup: skipped_unused
  health_endpoints: 2_exact_schema
  independently_enabled_flags: 12_passed
  absent_business_paths: 9_checked_disabled_and_enabled
  socket_guards: getaddrinfo_and_create_connection_not_called
  forbidden_health_fields: absent
  django_check: passed
  external_calls: none
wp_101_acceptance:
  verified_at: 2026-07-17T13:43:28+08:00
  wp_101_target_tests: 27_passed
  golden_contract_tests: 8_passed
  requirement_analysis_tests: 4_passed
  ui_ai_mcp_tests: 36_passed
  existing_regression_tests: 40_passed
  django_check_default: passed
  django_check_local: passed
  migration_check: passed_no_changes_detected
  frontend_build: passed_with_existing_warnings
  frontend_build_output: temporary_directory_cleaned
  existing_frontend_dist_overwritten: false
  external_environment_probes_repeated: false
wp_101_vcs:
  svn: not_committed_network_deferred
  git: not_committed
  synchronized: false
wp_202_action_1:
  completed_at: 2026-08-03T11:41:52+08:00
  status: static_boundary_inventory_completed
  design_version: 1.10.14
  recovery:
    state_full_read: 3480_lines_240229_chars
    design_full_read: 4942_lines_310489_chars
    opening_git_svn_status_entries: "65_81"
    git_svn_conflicts: "0_0"
    repository_agents_files: 0
    existing_user_assets_preserved: true
    no_vcs_add_commit_push_revert_or_cleanup: true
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
  exact_contracts:
    wp_202_vs_wp_303_scope: fixed
    point_identity_and_collision_guard: chunk_sha256_uuid8_v1
    stable_alias_and_physical_compatibility_name: fixed
    closed_payload_and_indexes: knowledge_qdrant_point_1_0
    dense_document_query_wire_cache_errors: fixed
    lexical_unicode_hash_idf_bm25_golden: fixed
    acl_principal_hash_deny_filter_and_mysql_recheck: fixed
    revision_outbox_batch_resume_crash_reconciliation: fixed
    acl_current_tombstone_and_exact_retention_events: fixed
    independent_read_write_latches: fixed_default_false
    backfill_shadow_alias_cutover_and_rollback: fixed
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
    product_tests_rerun: false_design_only_action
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
    pure_contract_modules: 3
    exact_synthetic_golden_fixtures: 1
    closed_sets: 8_exact_enums
    point_identity: chunk_sha256_uuid8_v1_network_order
    point_collision_guard: injected_mapper_full_point_chunk_project_match_fail_closed
    collection_identity: strict_compatibility_hash_stable_alias_and_six_digit_build
    payload: knowledge_qdrant_point_1_0_37_fields_extra_forbid
    projection_hash: canonical_final_payload_excluding_self
    acl: project_scoped_principal_hash_project_and_everyone_required_deny_first_filter
    lexical: frozen_idf_snapshot_sha256_u32be_bm25_fsum_single_binary32_round
    rrf: authorized_ranks_k60_score_best_rank_chunk_uid_tie_break
    full_lexical_tokenizer_or_encoder: deferred_to_action_5
  validation:
    action_targeted_tests: 36_passed
    affected_combined_tests: 77_passed
    affected_combined_breakdown: [36_retrieval_contracts, 26_knowledge_contracts, 15_hierarchical_chunker]
    django_default_check: passed_zero_issues
    django_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    default_migration_drift: no_changes_detected_with_unavailable_history_connection_warning
    py_compile_files: 5_passed
    pure_import_ast_boundary: passed_no_django_qdrant_sdk_network_settings_or_logging_import
    initial_runner_mismatch: standard_unittest_runner_did_not_initialize_django_settings
    corrected_runner: django_test_runner_77_passed
  boundaries:
    django_model_or_schema_changed: false
    migration_generated_or_applied: false
    dependency_installed: false
    settings_flags_api_handler_changed: false
    qdrant_ollama_reranker_started_or_probed: false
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
    scope: dense_input_ollama_adapter_deterministic_fake_cache_retry_finite_dimension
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
    provider_neutral_contracts: frozen_strict_extra_forbid_request_result_input_vector_cache_error
    dense_inputs: dense_document_v1_and_dense_query_v1_exact_utf8_sha256
    provider_adapter: ollama_api_embed_injected_transport_only
    trusted_endpoint: loopback_http_or_allowlisted_non_loopback_https_no_redirect
    wire: exact_model_ordered_input_truncate_false_keep_alive_30m
    ordered_batch: default_16_valid_1_to_32_no_implicit_split
    timeout_seconds: connect_5_write_10_read_120_pool_5_batch_deadline_180
    retry: attempts_3_connect_read_408_429_502_503_504_only
    retry_delays: valid_retry_after_ascii_0_to_2_overrides_local_0_25_or_1_0_no_jitter
    response: exact_count_1024_plain_numbers_finite_binary32_nonzero_norm
    vector_identity: ieee754_binary32_little_endian_sha256
    deterministic_fake: sha256_input_identity_to_repeatable_nonzero_binary32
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
    affected_combined_breakdown: [20_dense, 36_retrieval_contracts, 26_knowledge_contracts, 15_hierarchical_chunker]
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
    settings_flags_api_outbox_handler_changed: false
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
  recovery:
    state_and_design_read_to_eof: true
    opening_git_and_svn_status_entries: "65_81"
    repository_agents_files: 0
    existing_user_assets_preserved: true
    environment_probes_repeated: false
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
    add_commit_push_revert_cleanup_calls: 0
  next_action:
    id: WP-202_action_7_projection_handler
    scope: fake_qdrant_embedding_outbox_batch_resume_staged_ready_artifact_events_state_cas_reconciliation
    real_qdrant_ollama_or_reranker_calls_allowed: false
    feature_flag_enablement_allowed: false
wp_202_action_7:
  completed_at: 2026-08-04T10:19:19+08:00
  status: projection_handler_and_reconciliation_completed
  design_version: 1.11.5
  recovery:
    state_and_design_read_to_eof: true
    opening_git_and_svn_status_entries: "66_82"
    final_git_and_svn_status_entries: "66_82"
    git_and_svn_conflicts: "0_0"
    existing_user_assets_preserved: true
    environment_probes_intentionally_repeated: false
  implementation:
    modules: [apps.knowledge.projections.qdrant, apps.knowledge.projections.qdrant_reconciliation]
    registration: explicit_registry_injection_no_import_time_global_handler
    qdrant_port: exact_point_only_deterministic_in_memory_fake
    revision_state: chunks_ready_or_explicit_degraded_requeue_to_indexing_to_ready
    lock_order: Artifact_then_Revision
    external_calls_in_mysql_transaction: 0
    projection_batch_and_dense_sub_batch: "64_16"
    resume: exact_identity_payload_and_vector_hash_retrieve_verify
    write_protocol: staged_false_wait_true_then_ready_authoritative_current_acl_status
    unknown_outcome: retrieve_verify_before_retry
    artifact_event: closed_authoritative_acl_current_tombstone_restore
    exact_delete: sorted_chunk_uids_max_256_wait_true_verify_absent_no_filter_delete
    error_evidence: closed_code_and_sha256_digest_only
    qdrant_drift_types: [missing_point, unexpected_point, payload_mismatch, vector_mismatch, current_mismatch, acl_mismatch, staged_orphan, alias_mismatch, point_id_collision]
    reconciliation_repair: transaction_required_standard_outbox_event_only
    point_payload_ordinal: zero_based_non_negative_matches_immutable_chunk
    sdk_constructor_compatibility: explicit_inspect_init_only_no_implicit_request
  validation:
    action_targeted_tests: 11_passed
    affected_combined_tests: 215_passed_2_existing_conditional_skipped
    action_6_qdrant_client_recheck: 14_passed
    django_default_and_local_check: passed_zero_issues
    local_migration_drift: no_changes_detected
    py_compile_files: 6_passed
    file_hygiene_nul_trailing_over_120: "0_0_0"
    sensitive_assignment_credential_url_bearer_shapes: 0
    full_knowledge_baseline: 358_passed_5_skipped_15_existing_tiktoken_capability_mismatch
    hierarchical_chunker_artifact_download_or_gate_relaxation: false
  boundaries:
    real_qdrant_ollama_or_reranker_handler_calls: 0
    unintended_pre_fix_loopback_sdk_compatibility_attempts: 1_failed_no_credential
    post_fix_implicit_sdk_compatibility_attempts: 0
    qdrant_service_started: false
    alias_mutations_or_collection_live_apply: 0
    credential_sources_or_real_business_documents_read: 0
    schema_migration_settings_flags_or_business_api_changed: false
    knowledge_0003_created: false
    chunk_point_offset_or_collection_fields_added: false
    retention_apply_calls: 0
    isolated_test_database_only: true
    add_commit_push_revert_cleanup_calls: 0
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
  recovery:
    state_and_design_read_to_eof: true
    opening_git_and_svn_status_entries: "66_82"
    final_git_and_svn_status_entries: "66_82"
    git_and_svn_conflicts: "0_0"
    existing_user_assets_preserved: true
    environment_probes_intentionally_repeated: false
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
    actual_qdrant_query_points_locations: SDKQdrantFilteredReader_only
    current_state_and_design_checkpoint_prefix_yaml: parsed_7_keys_consistent
    preexisting_design_historical_yaml_parse_limitation: unclosed_quoted_scalar_preserved_outside_action_8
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
    isolated_test_database_only: true
    add_commit_push_revert_cleanup_calls: 0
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
    action_8_filtered_retrieval_regression_in_affected_matrix: passed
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
    add_commit_push_revert_cleanup_calls: 0
  next_action:
    id: WP-202_action_10_capability_capacity_rollout_acceptance
    scope: full_specialized_matrix_real_mysql_synthetic_qdrant_ollama_capability_capacity_backfill_rollback_regression
    production_flag_enablement_allowed: false
    rollout_authorization_required: true
wp_201_audit:
  audited_at: 2026-07-23T16:10:24+08:00
  status: action_1_completed
  design_version: 1.9.17
  code_changes: none
  migration_changes: none
  tests_rerun: none_read_only_audit
  external_calls: none
  database_reads_or_writes: none
  credential_sources_read: false
  knowledge_schema:
    existing_models: [ProjectionAggregateCursor, ProjectionOutboxEvent]
    existing_migration: knowledge.0001_initial
    next_migration: knowledge.0002
    source_artifact_revision_chunk_job_present: false
  upload_surface:
    knowledge_business_urls_present: false
    knowledge_health_only: true
    parser_chunker_ingestion_task_present: false
    root_flags_enabled: false
  reusable_foundations:
    artifact_manifest_storage: present
    projection_outbox: present
    project_uuid7: present
  legacy_boundaries:
    requirement_document_uses_local_path: true
    ui_case_upload_reads_full_payload_and_archives_in_process: true
    direct_reuse_as_trusted_ingestion: false
  dependency_inventory:
    pdf_docx_html_xml_basics_declared: true
    docling_declared: false
    mime_detection_declared: false
    clamav_client_declared: false
wp_201_contract:
  completed_at: 2026-07-23T17:04:31+08:00
  status: action_2_completed
  design_version: 1.10.0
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
  product_tests_rerun: capability_full_knowledge_flags_wiring
  external_calls: user_authorized_package_install_and_signature_update_only_no_business_service
  credential_sources_read: false
  document_validation:
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    current_keys_and_action_consistent: true
    current_state_expected_wp_202_ready: true
    design_numbered_sections: 25_unique
    design_section_20_5_count: 1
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
  design_version: 1.10.1
  files:
    production: apps/knowledge/contracts.py
    tests: apps/knowledge/tests_contracts.py
  implementation:
    primary_closed_sets: 10
    exact_plain_json_types_only: true
    every_float_rejected: true
    scalar_and_container_subclasses_rejected: true
    invalid_unicode_and_cycles_rejected: true
    processing_profile_acl_locator_checkpoint_stats: strict_frozen_extra_forbid
    parsed_document_and_block: strict_frozen_extra_forbid
    structural_path: typed_nfc_source_ordinal_rfc6901
    identity_schemas: [knowledge-revision-id/1.0, knowledge-chunk-id/1.0, knowledge-chunk-set/1.0, knowledge-ingestion-request/1.0]
    exact_golden_hash_vectors: 9
    empty_chunk_set_allowed: false
  validation:
    test_first_missing_module_failure: observed_not_passing_evidence
    targeted_local_contracts: 26_passed
    combined_knowledge_pure_regression: 58_passed
    targeted_default_contracts: 26_passed
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    forbidden_production_imports: 0
    trailing_whitespace_nul_over_119: 0_0_0
    state_and_design_yaml_blocks: 2_3_parsed
    current_version_wp_status_action_consistent: true
    design_numbered_sections: 25_unique
    design_section_20_5_count: 1
    markdown_fences: state_6_design_130_balanced
    targeted_sensitive_shapes: 0
    target_docs_diff_check: passed_line_ending_warnings_only
    final_git_svn_status_entries: 64_80
    first_document_helper_failure: powershell_consumed_literal_markdown_backticks
    interrupted_corrected_helper_used_as_evidence: false
    corrected_chr_96_helper_rerun: passed
  scope_guard:
    django_models_created: false
    migration_created: false
    upload_or_file_stream_read: false
    storage_scanner_parser_celery_calls: 0
    database_or_external_calls: none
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
    reason: processing_profile_hash_without_snapshot_is_not_auditable
    revision_processing_profile_snapshot: required_strict_bounded_canonical_json
    processing_profile_hash: server_derived_from_validated_snapshot
    source_external_acl_path_checkpoint_stats_hash_formulas: fixed_in_section_4_8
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
  recovery:
    state_and_design_read_to_eof: true
    opening_git_and_svn_status_entries: "64_80"
    existing_user_assets_preserved: true
    environment_probes_repeated: false
  files:
    production_module: apps/knowledge/ingestion/upload_security.py
    test_module: apps/knowledge/tests_ingestion_upload_security.py
  receipt:
    stream_chunk_bytes: 1048576
    content_length_role: oversized_preflight_only
    authoritative_size: server_counted_stream_bytes
    empty_upload_rejected: true
    quarantine_content_type: application/octet-stream
    filename_use: sanitized_display_only_never_identity_or_storage_key
    exact_object_compensation: true
    compensation_failure_explicit: true
  identity_and_transaction:
    manual_source: per_project_upload_manual_upload_singleton
    implicit_artifact_identity: sha256_raw_content
    revision_identity: raw_content_plus_frozen_processing_profile
    revision_number_lock: artifact_select_for_update
    idempotency_key_persistence: sha256_digest_only
    same_key_same_fingerprint: existing_job
    same_key_different_fingerprint: fixed_conflict
    database_lock_order: artifact_revision_job
  security:
    registry: explicit_frozen_no_global_production_instance
    inputs: controlled_bounded_stream_safe_display_filename_detected_mime
    extension_mime_policy: pdf_docx_xlsx_csv_txt_markdown_html_json_yaml_png_jpeg
    dangerous_double_extension_macro_and_executable: fail_closed
    container_or_malware_rejection: fixed_code_and_digest_only
    unavailable_exception_unknown_or_policy_mismatch: retry_wait
    security_validated_checkpoint_skips_rescan: true
    permanent_copy_rehash_and_size_verify: true
    raw_manifest_write_once: true
    raw_commit_before_exact_quarantine_cleanup: true
    stale_worker_final_commit_rejected: true
    permanent_orphan_preserved_for_reconciliation: true
  validation:
    test_first_missing_module_failure: observed_not_passing_evidence
    targeted_upload_security: 12_passed
    upload_state_models_storage_regression: 56_passed
    full_knowledge_regression: 195_passed_1_expected_sqlite_mysql_concurrency_skip
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    action_trailing_whitespace_nul_over_119: 0_0_0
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
    real_external_upload_processed: false
    real_storage_mime_scanner_docling_or_network_calls: 0
    parser_chunker_celery_or_business_api_implemented: false
    migration_schema_or_dependency_changed: false
    credential_sources_read: false
    feature_flags_changed: false
wp_201_action_7:
  completed_at: 2026-07-25T14:54:07+08:00
  status: action_7_completed
  design_version: 1.10.6
  recovery:
    state_and_design_read_to_eof: true
    opening_git_and_svn_status_entries: "64_80"
    existing_user_assets_preserved: true
    environment_probes_repeated: false
  files:
    production_module: apps/knowledge/ingestion/parser_registry.py
    test_module: apps/knowledge/tests_ingestion_parser_registry.py
  registry_and_routes:
    construction: explicit_frozen_versioned_no_global_production_instance
    selection: detected_mime_plus_frozen_processing_profile
    registry_and_policy_version_match: exact
    parser_input: revalidated_raw_manifest_bounded_stream_context_limits
    local_path_upload_object_storage_key_or_temp_path_exposed: false
    docling_fallback_causes: [unavailable, unsupported]
    fallback: one_same_format_hop_only
    pdf_fallback: pypdf_text_required_no_fake_ocr
    docx_fallback: python_docx
    xlsx_fallback: spreadsheet_readonly
    deterministic_builtin_implicit_fallback: false
    image_ocr_capability: explicit_version_match_or_fail_closed
  isolation_and_output:
    transaction_wrapped_parser_execution: false
    transaction_boundary_runtime_guard: fail_closed
    limits: [input_bytes, output_bytes, blocks, pages, wall_clock, cpu, memory, file_descriptors]
    cancellation: explicit_guard_checkpoint
    parsed_document: strict_type_mime_schema_graph_and_limits_revalidated
    third_party_exception_response_path_or_body_persisted: false
    result_persistence: none_in_memory_parsed_artifact_result_only
  validation:
    expected_test_first_missing_module: observed_not_passing_evidence
    targeted_parser_registry: 17_passed
    parser_upload_state_contracts_models_storage_regression: 99_passed
    full_knowledge_regression: 212_passed_1_expected_sqlite_mysql_concurrency_skip
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    action_trailing_whitespace_nul_over_119: 0_0_0
    forbidden_import_unbounded_read_path_transaction_write: 0_0_0_0_0
    targeted_sensitive_shapes: 0
    first_nul_helper_failure: rg_binary_detection_without_text_mode_not_evidence
    corrected_nul_scan: passed_with_text_mode
    first_sensitive_helper_failure: powershell_quote_termination_not_evidence
    corrected_sensitive_scans: passed
    final_document_yaml_blocks: state_2_design_3_parsed
    final_current_keys_consistent: true
    final_document_sections_and_fences: sections_25_section_20_5_1_fences_6_130_balanced
    final_document_sensitive_shapes_and_nul: 0_0
    target_docs_diff_check: passed_line_ending_warnings_only
    final_git_svn_status_entries: "64_80"
    final_status_checked_at: 2026-07-25T14:58:25+08:00
  boundaries:
    controlled_in_memory_fixture_and_fake_only: true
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
  recovery:
    state_and_design_checkpoint_used: true
    existing_user_assets_preserved: true
    no_vcs_cleanup_or_revert: true
  files:
    production_module: apps/knowledge/chunking/hierarchical.py
    test_module: apps/knowledge/tests_hierarchical_chunker.py
    exact_fixture: apps/knowledge/fixtures/wp201_hierarchical_chunker_v1.json
  chunking_contract:
    construction: explicit_frozen_versioned_no_global_production_instance
    chunker_version: hierarchical-chunker/1.0
    tokenizer: cl100k_base_0.12.0_exact_version_match
    tokenizer_offline_guard: official_vocabulary_sha256_verified_before_get_encoding
    text_policy: explicit_version_match
    semantic_units: [heading_context, list_item, paragraph, test_step, table_header_plus_row, code, comment, image_caption]
    target_leaf_tokens: 400_to_800
    hard_leaf_tokens: 1200
    adjacent_same_unit_overlap_tokens: 80_exact
    parent_summary: deterministic_extract_80_to_150_derived_no_llm
    order: parent_before_children_preorder_contiguous_ordinals
    dlp_identity: source_hash_before_policy_search_hash_and_uid_after_policy
    unicode_boundaries: strict_utf8_round_trip_no_replacement_text
    failures: fixed_kind_code_and_message_without_input
  golden_fixture:
    chunks: 9
    exact_overlap_edges: 4
    chunk_uids_locked: 9
    normalized_blocks_result_source_and_chunk_set_hashes_locked: true
  validation:
    expected_test_first_missing_module: observed_not_passing_evidence
    targeted_hierarchical_chunker: 15_passed
    prior_parser_upload_state_contracts_models_storage_regression: 99_passed
    full_knowledge_regression: 227_passed_1_expected_sqlite_mysql_concurrency_skip
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    pure_module_ast_no_django_llm_network_logging_or_persistence_surface: passed
    default_mysql_regression_attempt: connection_refused_before_test_database_creation
    isolated_sqlite_rerun: passed
    full_worktree_diff_check: preexisting_frontend_vue_blank_line_at_eof_only
    final_document_yaml_blocks: state_2_design_3_parsed
    final_current_keys_consistent: true
    final_document_sections_and_fences: sections_25_section_20_5_1_fences_6_130_balanced
    final_sensitive_shapes_and_nul: 0_0
    action_trailing_whitespace_and_lines_over_119: 0_0
    target_docs_diff_check: passed_line_ending_warnings_only
    final_git_svn_status_entries: "64_80"
    final_status_checked_at: 2026-07-25T15:53:51+08:00
  boundaries:
    controlled_fixture_and_in_memory_document_only: true
    approved_official_tokenizer_capability_bootstrap: one_head_and_one_cl100k_base_cache_fetch
    product_parser_storage_llm_or_network_calls: 0
    credentials_or_real_document_content_read: false
    parsed_manifest_job_revision_chunk_current_outbox_writes: 0
    batch_persistence_reconciliation_celery_business_api: not_implemented
    migration_schema_dependency_or_feature_flags_changed: false
wp_201_action_9:
  completed_at: 2026-07-25T16:34:00+08:00
  status: action_9_completed
  design_version: 1.10.8
  recovery:
    state_and_design_checkpoint_used: true
    existing_user_assets_preserved: true
    no_vcs_add_commit_push_revert_or_cleanup: true
  files:
    production_module: apps/knowledge/ingestion/persistence.py
    test_module: apps/knowledge/tests_ingestion_persistence.py
  persistence:
    inputs: strict_parsed_result_parsed_manifest_and_chunking_result
    parsed_document_bytes: canonical_json_model_dump_mode_json_bounded
    batch_max_chunks: 500
    lock_order: artifact_revision_job
    batch_transaction: parsed_manifest_chunks_checkpoint_stats_atomic
    batch_identity: exact_uid_ordinal_path_parent_text_hash_locator_attributes
    duplicate_batch: exact_compare_idempotent_without_version_increment
    checkpoint: reference_only_manifest_uid_hash_offset_count_expected_version
    stale_version_owner_token_status_or_expiry: rejected
    final_chunk_validation: expected_count_contiguous_ordinals_all_uids_and_set_hash
    revision_commit: processing_to_chunks_ready_write_once_evidence
    current_switch: new_revision_only_previous_revision_unchanged
    job_final_stages: committed_projection_enqueued_completed_succeeded
    outbox_target: qdrant
    outbox_aggregate: knowledge_revision
    outbox_event_type: knowledge.revision_chunks_ready
    outbox_schema_version: knowledge-revision-chunks-ready/1.0
    outbox_schema_correction: existing_wp102_namespaced_contract_precludes_bare_1.0_without_migration
    outbox_handler_registered: false
    outbox_initial_status: pending
    neo4j_events_created: 0
    reconciliation: read_only_fixed_issue_codes_and_safe_resume_offset
  rollback:
    enqueue_failure: revision_current_outbox_job_all_rolled_back
    post_outbox_pre_job_ack_failure: revision_current_outbox_job_all_rolled_back
    count_or_set_hash_mismatch: no_final_state_visible
  validation:
    expected_test_first_missing_module: observed_not_passing_evidence
    targeted_persistence: 17_passed_1_real_mysql_concurrency_skip
    affected_contracts_models_state_upload_parser_chunker_storage_outbox: 181_passed_1_skip
    full_knowledge_regression: 244_passed_2_explicit_concurrency_skips
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: 2_files_passed
    action_trailing_whitespace_nul_and_lines_over_119: 0_0_0
    product_network_logging_celery_on_commit_env_or_feature_flag_surface: 0
    real_mysql_concurrency: not_available_conditionally_skipped
    sqlite_claim: serial_semantics_only
    final_git_svn_status_entries: "64_80"
    final_status_checked_at: 2026-07-25T16:46:30+08:00
  boundaries:
    deterministic_fixture_and_database_only: true
    real_parser_scanner_storage_llm_or_network_calls: 0
    credential_sources_or_real_document_content_read: false
    business_api_celery_settings_or_feature_flags_changed: false
    migration_schema_dependency_changed: false
    action_10_permissions_urls_legacy_or_rollout: not_implemented
wp_201_action_10:
  implementation_checked_at: 2026-08-03T10:28:44+08:00
  status: all_production_capabilities_accepted
  design_version: 1.10.13
  recovery:
    state_and_design_checkpoint_used: true
    opening_git_svn_status_entries: "64_80"
    continuation_opening_git_svn_status_entries: "65_81"
    existing_user_assets_preserved: true
    no_vcs_add_commit_push_revert_or_cleanup: true
  files:
    api_module: apps/knowledge/api/views.py
    api_tests: apps/knowledge/tests_api.py
    flags: backend/feature_flags.py
    settings: backend/settings.py
    urls: apps/knowledge/urls.py
    env_example: .env.example
    dispatcher: apps/knowledge/projections/dispatcher.py
    retention_service: apps/knowledge/ingestion/retention.py
    retention_command: apps/knowledge/management/commands/knowledge_retention.py
    retention_tests: apps/knowledge/tests_retention.py
    retention_runbook: docs/runbooks/WP201_INGESTION_RETENTION_RUNBOOK.md
    production_security: apps/knowledge/ingestion/production_security.py
    scanner_runtime: apps/knowledge/ingestion/scanner_runtime.py
    isolated_executor: apps/knowledge/parsing/isolated_executor.py
    parser_worker_runtime: apps/knowledge/parsing/worker_runtime.py
    ingestion_worker: apps/knowledge/ingestion/worker.py
    celery_task: apps/knowledge/tasks.py
    production_capability_tests: apps/knowledge/tests_production_capabilities.py
  flags:
    root_flag_count_changed: false
    write_gate: knowledge_api_upload_ingestion_and_write_secondary
    read_gate: knowledge_api_and_read_secondary
    secondary_envs: TESTHUB_AI_KNOWLEDGE_INGESTION_V2_WRITE_ENABLED_and_READ_ENABLED
    strict_invalid_checks: ai_platform_E008_E009
    default_state: all_root_and_secondary_flags_off
    closed_gate_behavior: http_404_before_authentication_and_multipart_parse
  api:
    registered_routes: upload_job_artifact_revision_and_chunk_evidence
    project_selector: query_project_uid_checked_before_upload_body_parse
    write_roles: project_owner_or_admin
    read_roles: all_project_members
    audit_roles: project_owner_or_admin
    exact_success_and_conflict: http_202_and_fixed_409
    response_surface: safe_uids_hashes_counts_status_and_versions_only
    forbidden_surface: manifests_storage_keys_checkpoint_stats_text_and_raw_idempotency_key
    remote_source_api_registered: false
  storage:
    default_upload_limit_bytes: 52428800
    quarantine_raw_and_parsed_aliases_outside_media: true
    real_external_storage_invoked_during_tests: false
  legacy:
    requirement_document_behavior_changed: false
    ui_case_upload_behavior_changed: false
    legacy_parser_imported_by_new_api: false
    legacy_data_migrated_or_backfilled: false
    duplicate_processing_path_added: false
  validation:
    expected_test_first_missing_flags_and_routes: observed_not_passing_evidence
    targeted_flags_and_api: 29_passed
    upload_security_with_mysql_contract: prior_13_passed_1_mysql_skip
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
    django_system_check_default_and_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: passed
    frontend_build: not_required_no_frontend_change
    real_mysql_attempt: passed_test_databases_created_and_destroyed
    real_mysql_database_changed: test_database_lifecycle_only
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
    sqlite_claim: serial_semantics_only
    final_git_svn_status_entries: "65_81"
    final_status_checked_at: 2026-08-03T10:28:44+08:00
  blockers: []
  rollout:
    schema_or_migration_changed: false
    write_read_independent_rollback_tested: true
    production_activation_permitted: false
    next_wp_permitted: true
  boundaries:
    credential_sources_read_or_output: false
    real_business_documents_read: 0
    scanner_raw_output_or_executable_signature_paths_output_or_persisted: false
    feature_flags_changed_or_enabled: false
    real_retention_apply_calls: 0
    wp_202_started: false
wp_102_audit:
  audited_at: 2026-07-17T14:01:56+08:00
  status: completed
  code_changes: none
  migration_changes: none
  tests_rerun: none_read_only_audit
  external_calls: none
  credential_records_queried: false
  credential_values_written_to_docs: false
  uuid:
    existing_model_uid_fields: 0
    existing_new_contract_usages: 0
    legacy_runtime_identifiers: uuid4_only
    locked_distributions: [uuid7_0_1_0, uuid_utils_0_12_0]
    stdlib_uuid_compatible_module: uuid_extensions
    project_wide_wrapper_present: false
  object_storage:
    django_storages_configured: false
    current_backend: django_default_filesystem_media_root
    s3_dependencies_present: false
    legacy_direct_path_usages_present: true
    exact_artifact_manifest_contract_present: false
  secret_ref:
    model_present: false
    resolver_present: false
    fernet_or_aesgcm_backend_present: false
    cryptography_dependency_present: true
    legacy_plaintext_sensitive_fields_present: true
    legacy_serializer_exposure_present: true
    raw_values_inspected: false
  outbox:
    model_present: false
    dispatcher_present: false
    dead_letter_present: false
    reconciliation_present: false
    reusable_atomic_claim_pattern_present: true
    skip_locked_lease_idempotency_present: false
  migration_boundary:
    knowledge_initial_migration_available: true
    ai_orchestration_initial_migration_available: true
    existing_project_uid_present: false
    projects_next_migration: 0003
    core_next_migration: 0004
wp_102_contract:
  designed_at: 2026-07-17T15:03:51+08:00
  status: completed
  design_version: 1.8.1
  decision: DEC-016
  normative_section: 4.6
  acceptance_section: 18.9
  code_changes: none
  migration_changes: none
  external_calls: none
  credential_sources_read: false
  key_resolution:
    uuid_entrypoint: apps.core.identifiers.generate_uuid7
    project_primary_key_preserved: true
    artifact_manifest_table: false
    secret_ref_stores_values_or_ciphertext: false
    outbox_content_only_idempotency_rejected: true
    outbox_causation_uid_required: true
    infrastructure_default_inert: true
  validation:
    numbered_sections: 25
    markdown_fences: 100_balanced
    state_ssot_yaml_parse: passed
    state_keys_consistent: 6_of_6
    contract_markers_unique: true
    nonempty_sensitive_assignments: 0
    credential_urls: 0
    auth_material_patterns: 0
    known_token_patterns: 0
    target_docs_git_diff_check: passed
    full_worktree_git_diff_check: failed_preexisting_user_file_blank_line_at_eof
    product_tests_rerun: false_document_only
wp_102_uuid_project:
  implemented_at: 2026-07-17T15:25:51+08:00
  status: completed
  files:
    identifier_module: apps/core/identifiers.py
    project_model: apps/projects/models.py
    tests: apps/projects/tests_uuid.py
  migrations:
    - projects.0003_project_uid_nullable
    - projects.0004_backfill_project_uid
    - projects.0005_project_uid_constraints
  contract:
    stdlib_uuid_returned: true
    uuid_version: 7
    canonical_parser: strict_lowercase_hyphenated
    uuid4_fallback: false
    project_integer_primary_key_preserved: true
    project_uid_unique: true
    project_uid_editable: false
    project_save_rejects_non_v7: true
    project_save_rejects_uid_change: true
    existing_serializers_changed: false
  validation:
    targeted_tests_initial: 10_passed
    final_combined_tests: 43_passed
    uuid_project_migration_tests: 12_passed
    requirement_analysis_tests: 4_passed
    wp_101_narrow_regression: 27_passed
    django_system_check: passed
    migration_check: passed_no_changes_detected
    py_compile: passed
    migration_database: sqlite_in_memory_destroyed
    target_tracked_diff_check: passed
    action_files_trailing_whitespace: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_patterns: 0
    full_worktree_diff_check: failed_only_preexisting_frontend_eof_blank_line
    external_calls: none
    credential_sources_read: false
  vcs_visibility:
    svn_new_files: unversioned_not_added
    git_identifier_and_tests: untracked
    git_migrations: ignored_by_existing_apps_wildcard_rule
    ignore_rules_modified: false
wp_102_artifact_manifest:
  implemented_at: 2026-07-17T15:46:21+08:00
  status: completed
  files:
    package: apps/knowledge/artifacts/__init__.py
    manifest: apps/knowledge/artifacts/manifest.py
    tests: apps/knowledge/tests_artifact_manifest.py
  contract:
    schema_version: artifact-manifest/1.0
    artifact_type_closed_values: 11
    pydantic_frozen: true
    extra_fields_forbidden: true
    uuid_validation_before_pydantic_normalization: true
    uuid_parser: apps.core.identifiers.parse_uuid7
    canonical_storage_key_derived: true
    canonical_storage_key_revalidated_byte_exact: true
    hard_max_bytes: 536870912
    size_bool_rejected: true
    created_at_utc_json_z: true
    storage_io_present: false
  validation:
    targeted_tests: 14_passed
    final_combined_tests: 57_passed
    uuid_project_migration_tests: 12_passed
    requirement_analysis_tests: 4_passed
    wp_101_narrow_regression: 27_passed
    django_system_check: passed
    migration_check: passed_no_changes_detected
    py_compile: passed
    combined_test_database: created_and_destroyed
    action_files: 3
    action_files_trailing_whitespace: 0
    action_files_nul: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_patterns: 0
    design_numbered_sections: 25
    design_markdown_fences: 100_balanced
    state_ssot_yaml_parse: passed
    state_keys_consistent: 6_of_6
    target_docs_git_diff_check: passed
    docs_nonempty_sensitive_assignments: 0
    docs_credential_urls: 0
    docs_auth_material_patterns: 0
    docs_known_token_patterns: 0
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line
    final_git_svn_status_checked: true
    external_calls: none
    credential_sources_read: false
  vcs_visibility:
    git: untracked_under_existing_knowledge_app
    svn: unversioned_parent_not_added
    ignore_rules_modified: false
wp_102_artifact_storage:
  implemented_at: 2026-07-17T16:13:31+08:00
  status: completed
  files:
    package_exports: apps/knowledge/artifacts/__init__.py
    adapter: apps/knowledge/artifacts/storage.py
    tests: apps/knowledge/tests_artifact_storage.py
  contract:
    interface: [put, open, verify, delete]
    django_storage_resolution: storages_by_validated_alias
    stream_chunk_bytes: 1048576
    temporary_spool: bounded_spooled_temporary_file
    input_unbounded_read: false
    caller_and_platform_size_limits: true
    hard_max_bytes: 536870912
    hash: sha256_streamed
    backend_resolved_after_hash: true
    existing_canonical_verified_before_idempotent_return: true
    inconsistent_canonical_overwritten_or_deleted: false
    automatic_rename_copy_cleaned: true
    automatic_rename_winner_verified: true
    open_mode: binary_read_only
    verify_streams_size_and_hash: true
    delete: explicit_idempotent_and_absence_confirmed
    production_storage_path_calls: 0
    real_external_storage_calls: none
  validation:
    targeted_tests: 21_passed
    artifact_manifest_and_storage_tests: 35_passed
    final_combined_tests: 78_passed
    uuid_project_migration_tests: 12_passed
    requirement_analysis_tests: 4_passed
    wp_101_narrow_regression: 27_passed
    django_system_check: passed
    migration_check: passed_no_changes_detected
    py_compile: passed
    combined_test_database: created_and_destroyed
    temporary_filesystem: created_and_cleaned
    filesystem_isolation_fix_targeted_retest: 21_passed
    filesystem_isolation_fix_combined_retest: 78_passed
    workspace_media_side_effect: empty_directories_detected_and_cleaned
    workspace_media_projects_absent_after_retest: true
    action_files: 3
    action_files_trailing_whitespace: 0
    action_files_nul: 0
    action_files_lines_over_119: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_patterns: 0
    design_numbered_sections: 25
    design_markdown_fences: 100_balanced
    state_ssot_yaml_parse: passed
    state_keys_consistent: 6_of_6
    target_docs_git_diff_check: passed
    docs_nonempty_sensitive_assignments: 0
    docs_credential_urls: 0
    docs_auth_material_patterns: 0
    docs_known_token_patterns: 0
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line
    final_git_svn_status_checked: true
    external_calls: none
    credential_sources_read: false
  vcs_visibility:
    git: untracked_under_existing_knowledge_app
    svn: unversioned_parent_not_added
    ignore_rules_modified: false
wp_102_secret_ref:
  implemented_at: 2026-07-17T17:05:31+08:00
  status: completed
  files:
    model_and_canonical_identity: apps/core/models.py
    migration: apps/core/migrations/0004_secret_ref.py
    tests: apps/core/tests_secret_ref.py
  contract:
    uid: uuid7_primary_key
    project_fk: nullable_protect
    created_by_fk: nullable_set_null
    scopes: [platform, project]
    purposes: [llm, source, object_storage, browser, mcp, webhook, other]
    providers: [environment, vault]
    statuses: [active, revoked]
    environment_locator: uppercase_ascii_identifier_max_128
    environment_version: empty
    vault_locator: mount_path_hash_field_fail_closed
    vault_version: empty_or_ascii_decimal
    canonical_json: sorted_keys_compact_utf8_ensure_ascii_false_allow_nan_false
    identity_hash: unique_lowercase_sha256
    caller_identity_hash_trusted: false
    caller_identity_hash_overridden_before_field_validation: true
    persisted_uid_mutable_by_model_save: false
    persisted_identity_mutable_by_model_save: false
    locator_in_str_repr_or_validation_errors: false
    raw_or_encrypted_value_fields: 0
    arbitrary_metadata_fields: 0
    json_fields: 0
    resolver_or_environment_value_access_implemented: false
    real_vault_adapter_or_calls: none
  migration:
    depends_on_core: 0003_rename_unified_not_config__idx_unified_not_config__ff7bfc_idx_and_more
    depends_on_projects: 0005_project_uid_constraints
    depends_on_auth_user_model: true
    creates_only: SecretRef_schema_indexes_constraints
    runpython_or_runsql_operations: 0
    legacy_sensitive_fields_or_rows_read_or_modified: false
    real_database_migrated: false
  validation:
    targeted_model_and_migration_tests: 28_passed
    final_combined_tests: 106_passed
    artifact_manifest_tests: 14_passed
    artifact_storage_tests: 21_passed
    uuid_project_migration_tests: 12_passed
    requirement_analysis_tests: 4_passed
    wp_101_narrow_regression: 27_passed
    migration_forward_reverse: passed_in_isolated_test_database
    test_database: created_restored_and_destroyed
    django_system_check: passed
    migration_check: passed_no_changes_detected
    py_compile: passed
    action_files: 3
    action_files_trailing_whitespace: 0
    action_files_nul: 0
    action_files_lines_over_119: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_patterns: 0
    design_numbered_sections: 25
    design_markdown_fences: 100_balanced
    state_ssot_yaml_parse: passed
    state_keys_consistent: 6_of_6
    target_docs_git_diff_check: passed
    docs_nonempty_sensitive_assignments: 0
    docs_credential_urls: 0
    docs_known_token_patterns: 0
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line
    final_git_svn_status_checked: true
    external_calls: none
    credential_sources_read: false
  vcs_visibility:
    model: git_tracked_and_svn_modified
    tests: git_and_svn_untracked
    migration_git: ignored_requires_precise_force_add_at_wp_commit
    migration_svn: unversioned_requires_precise_add_at_wp_commit
    ignore_rules_modified: false
wp_102_secret_resolution:
  implemented_at: 2026-07-20T09:34:08+08:00
  status: completed
  files:
    package: apps/core/secrets/__init__.py
    primitives: apps/core/secrets/base.py
    environment_provider: apps/core/secrets/environment.py
    vault_protocol: apps/core/secrets/vault.py
    resolver: apps/core/secrets/resolver.py
    tests: apps/core/tests_secrets.py
  contract:
    resolver_entrypoint: apps.core.secrets.resolve_secret
    required_context: [secret_ref_uid, expected_project_uid, expected_purpose]
    platform_scope_representation: expected_project_uid_null
    project_scope_identifier: canonical_uuid7
    validation_order: [scope, purpose, active_status, provider]
    environment_read_timing: each_resolution_only
    environment_cross_call_cache: false
    redacted_str_repr: fixed
    redacted_json_serializable: false
    redacted_pickle_serializable: false
    explicit_consumer: consume
    vault_protocol_present: true
    default_vault_provider: unavailable_zero_network
    real_vault_adapter_or_calls: none
    secretref_crud_api_exposed: false
    legacy_sensitive_fields_read_or_modified: false
  validation:
    targeted_default_settings_attempt: failed_before_tests_local_mysql_refused
    targeted_settings_local: 12_passed
    targeted_retest_after_review: 12_passed
    final_combined_tests: 118_passed
    prior_combined_baseline: 106_passed
    test_database: sqlite_in_memory_created_and_destroyed
    mysql_concurrency_claimed: false
    django_system_check_default: passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed
    action_files: 6
    action_files_trailing_whitespace: 0
    action_files_nul: 0
    action_files_lines_over_119: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_patterns: 0
    production_network_imports_or_calls: 0
    production_logging_imports_or_calls: 0
    design_numbered_sections: 25
    design_markdown_fences: 100_balanced
    state_markdown_fences: 6_balanced
    state_yaml_blocks: 2_parsed
    design_20_5_yaml_blocks: 1_parsed
    state_design_keys_consistent: 7_of_7
    docs_nonempty_sensitive_assignments: 0
    docs_credential_urls: 0
    docs_known_token_patterns: 0
    target_docs_git_diff_check: passed_line_ending_warnings_only
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line
    final_git_svn_status_checked: true
    frontend_build: not_rerun_backend_only_no_frontend_changes
    external_calls: none
    credential_sources_read: false
  vcs_visibility:
    git: untracked_under_existing_core_app
    svn: unversioned_under_existing_core_app
    ignore_rules_modified: false
wp_102_projection_outbox_enqueue:
  implemented_at: 2026-07-20T10:14:55+08:00
  status: completed
  files:
    models: apps/knowledge/models.py
    projection_package: apps/knowledge/projections/__init__.py
    canonical_payload_and_identity: apps/knowledge/projections/canonical.py
    transactional_enqueue: apps/knowledge/projections/outbox.py
    migration: apps/knowledge/migrations/0001_initial.py
    tests: apps/knowledge/tests_projection_outbox.py
  contract:
    payload_json_types_only: true
    canonical_json: sorted_keys_compact_utf8_ensure_ascii_false_allow_nan_false
    payload_max_bytes: 262144
    finite_floats_only: true
    forbidden_complete_keys: 16
    key_normalization: unicode_nfkc_lowercase_dash_whitespace_to_underscore
    safe_substring_keys_allowed: [token_count, secret_ref_uid]
    obvious_authorization_cookie_private_key_values_rejected: true
    validation_errors_echo_input: false
    payload_hash: canonical_sha256_lowercase
    idempotency_includes_causation_uid: true
    targets: [qdrant, neo4j, object_storage]
    cursor_unique_per_project_target_aggregate: true
    cursor_next_sequence_strictly_greater_than_completed: true
    event_uid: uuid7_primary_key
    aggregate_and_causation_uid: uuid7
    lease_token: nullable_uuid4
    event_statuses: [pending, processing, retry, succeeded, dead_letter]
    max_attempts_range: 1_through_32
    complete_lease_error_dead_letter_requeue_audit_fields: true
    caller_outer_atomic_required: true
    event_created_before_business_commit: true
    transaction_on_commit_creates_event: false
    duplicate_enqueue_consumes_sequence: false
    repair_causation_creates_new_event: true
    rollback_leaves_business_cursor_or_event: false
    dispatcher_or_handler_registry_implemented: false
    dead_letter_or_requeue_service_implemented: false
    reconciliation_implemented: false
    real_projection_calls: none
  migration:
    name: knowledge.0001_initial
    depends_on_projects: 0005_project_uid_constraints
    depends_on_auth_user_model: true
    creates_only: ProjectionAggregateCursor_and_ProjectionOutboxEvent
    runpython_or_runsql_operations: 0
    later_business_models_created: 0
    real_database_migrated: false
  validation:
    targeted_initial: 36_passed_1_normalization_edge_failed
    targeted_after_normalization_fix: 37_passed
    targeted_final: 38_passed
    prior_combined_baseline: 118_passed
    initial_combined_regression: 155_passed
    final_combined_regression: 156_passed
    migration_forward_reverse: passed_in_isolated_test_database
    test_database: sqlite_in_memory_created_restored_and_destroyed
    sqlite_serial_semantics_only: true
    mysql_enqueue_concurrency_claimed: false
    mysql_skip_locked_claimed: false
    django_system_check_default: passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed
    action_files: 6
    action_files_trailing_whitespace: 0
    action_files_nul: 0
    action_files_lines_over_119: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_patterns: 0
    production_network_imports_or_calls: 0
    production_logging_imports_or_calls: 0
    production_on_commit_calls: 0
    design_numbered_sections: 25
    design_markdown_fences: 100_balanced
    state_markdown_fences: 6_balanced
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    design_20_5_yaml_blocks: 1_parsed
    state_design_keys_consistent: 8_of_8
    docs_nonempty_sensitive_assignments: 0
    docs_credential_urls: 0
    docs_known_token_patterns: 0
    target_docs_git_diff_check: passed_line_ending_warnings_only
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line
    final_git_svn_status_checked: true
    frontend_build: not_rerun_backend_only_no_frontend_changes
    external_calls: none
    credential_sources_read: false
  vcs_visibility:
    git: untracked_under_existing_knowledge_app
    svn: unversioned_under_existing_knowledge_app
    migration_git: ignored_requires_precise_force_add_at_wp_commit
    migration_svn: unversioned_requires_precise_add_at_wp_commit
    ignore_rules_modified: false
wp_102_projection_dispatcher:
  implemented_at: 2026-07-20T11:01:35+08:00
  status: completed
  files:
    handler_registry: apps/knowledge/projections/registry.py
    dispatcher_state_machine: apps/knowledge/projections/dispatcher.py
    tests: apps/knowledge/tests_projection_dispatcher.py
  model_changes: none
  migration_changes: none
  contract:
    registry: explicit_no_global_registration
    registry_key: [target, event_type, schema_version]
    handler_input: frozen_envelope_with_detached_payload_copy
    batch_size_default: 50
    lease_seconds_default: 60
    retry_base_seconds_default: 5
    retry_max_seconds_default: 300
    claim_states: [pending, retry]
    claim_requires_ready_time: true
    claim_requires_registered_handler: true
    claim_requires_aggregate_head: true
    claim_transaction: short_owned_boundary
    mysql_claim_lock: select_for_update_skip_locked
    sqlite_claim_lock: serial_fallback_without_skip_locked
    lease_token: random_uuid4
    claim_increments_attempts: true
    handler_runs_outside_claim_transaction: true
    handler_external_idempotency_key_available: true
    ack_retry_dead_letter_lock_event_and_cursor: true
    ack_retry_dead_letter_require_processing_unexpired_matching_lease: true
    stale_or_expired_worker_result_rejected: true
    ack_advances_cursor_exactly_once: true
    retry_backoff: deterministic_uid_jitter_0_to_20_percent
    unexpected_handler_failure_code: handler_unexpected
    raw_error_text_persisted_or_logged: false
    max_attempts_dead_letter: true
    lease_reaper_preserves_attempts: true
    dead_letter_advances_cursor: false
    requeue_requires_current_head_actor_reason: true
    requeue_preserves_dead_letter_and_error_evidence: true
    crash_before_ack_recovery_idempotent: true
    real_handlers_registered: 0
    celery_tasks_or_schedules_registered: 0
    reconciliation_implemented: false
    external_calls: none
  validation:
    targeted_initial_issue: textchoices_string_subclass_rejected_by_registry
    targeted_after_type_fix: 30_passed_1_mysql_skipped
    targeted_final: 34_passed_1_mysql_skipped
    prior_combined_baseline: 156_passed
    final_combined_regression: 190_passed_1_mysql_skipped
    sqlite_serial_semantics_only: true
    mysql_skip_locked_branch_contract: passed_with_no_database_mock
    mysql_missing_skip_locked_fail_closed: passed
    mysql_two_worker_concurrency: skipped_no_mysql_database
    mysql_concurrency_claimed: false
    django_system_check_default: passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed
    action_files: 3
    action_files_trailing_whitespace: 0
    action_files_nul: 0
    action_files_lines_over_119: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_patterns: 0
    production_network_imports_or_calls: 0
    production_logging_imports_or_calls: 0
    production_on_commit_calls: 0
    production_celery_imports_or_tasks: 0
    design_numbered_sections: 25
    design_markdown_fences: 100_balanced
    state_markdown_fences: 6_balanced
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    design_20_5_yaml_blocks: 1_parsed
    state_design_keys_consistent: 8_of_8
    docs_nonempty_sensitive_assignments: 0
    docs_credential_urls: 0
    docs_known_token_patterns: 0
    target_docs_git_diff_check: passed_line_ending_warnings_only
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line
    final_git_svn_status_checked: true
    test_database: sqlite_in_memory_created_and_destroyed
    frontend_build: not_rerun_backend_only_no_frontend_changes
    credential_sources_read: false
  vcs_visibility:
    git: untracked_under_existing_knowledge_app
    svn: unversioned_under_existing_knowledge_app
    ignore_rules_modified: false
wp_102_projection_reconciliation:
  implemented_at: 2026-07-20T11:50:06+08:00
  status: completed
  files:
    reconciler_contract_and_service: apps/knowledge/projections/reconciliation.py
    tests: apps/knowledge/tests_projection_reconciliation.py
  model_changes: none
  migration_changes: none
  contract:
    registry: explicit_no_global_registration
    registry_key: [target, aggregate_type]
    drift_dataclass: frozen_slotted
    drift_fields: 11_fixed_safe_fields
    drift_types: [missing, unexpected, hash_mismatch, offset_mismatch, stale, none]
    check_database_writes: 0
    check_external_calls: 0
    check_repair_event_uid_initially_null: true
    provider_raw_errors_returned_or_logged: false
    repair_requires_caller_atomic: true
    repair_write_path: existing_enqueue_projection_event_only
    repair_causation: new_or_explicit_uuid7
    repair_return: stdlib_uuid7_event_uid
    same_repair_causation_retry: idempotent_without_sequence_consumption
    same_causation_changed_plan: fixed_conflict_error
    repair_head_ordering: preserved
    outer_rollback_removes_cursor_and_event: true
    real_reconcilers_registered: 0
    celery_tasks_or_schedules_registered: 0
    external_calls: none
  validation:
    targeted_final: 21_passed
    projection_combined: 93_passed_1_mysql_skipped
    prior_combined_baseline: 190_passed_1_mysql_skipped
    final_combined_discovered: 212
    final_combined_regression: 211_passed_1_mysql_skipped
    sqlite_serial_semantics_only: true
    mysql_two_worker_concurrency: skipped_no_mysql_database
    mysql_concurrency_claimed: false
    django_system_check_default: passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed
    test_database: sqlite_created_and_destroyed
    action_files: 2
    action_files_trailing_whitespace: 0
    action_files_nul: 0
    action_files_lines_over_119: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_patterns: 0
    production_network_imports_or_calls: 0
    production_logging_imports_or_calls: 0
    production_on_commit_calls: 0
    production_celery_or_schedule_refs: 0
    production_global_registry_instances: 0
    design_numbered_sections: 25
    design_markdown_fences: 100_balanced
    state_markdown_fences: 6_balanced
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    design_20_5_yaml_blocks: 1_parsed
    state_design_keys_consistent: 8_of_8
    docs_nonempty_sensitive_assignments: 0
    docs_credential_urls: 0
    docs_known_token_patterns: 0
    target_docs_git_diff_check: passed_line_ending_warnings_only
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line_and_line_ending_warnings
    final_git_svn_status_checked: true
    initial_parallel_scan_batch: aborted_on_expected_rg_zero_match_exit_1_not_used_as_evidence
    final_split_scan_and_regression_rerun: passed
    frontend_build: not_rerun_backend_only_no_frontend_changes
    credential_sources_read: false
  vcs_visibility:
    git: untracked_under_existing_knowledge_app
    svn: unversioned_under_existing_knowledge_app
    ignore_rules_modified: false
wp_102_final_acceptance:
  completed_at: 2026-07-20T11:50:06+08:00
  status: done
  design_gate: section_18_9_passed
  completed_actions: 10
  final_combined_regression: 211_passed_1_mysql_skipped
  mysql_skip_is_explicitly_unaccepted: true
  unexplained_failures: 0
  design_deviations: 0
  external_calls: none
  next_ready_wp: WP-103
wp_102_vcs:
  svn: not_committed_network_deferred
  git: not_committed
  synchronized: false
wp_103_boundary_inventory:
  audited_at: 2026-07-20T14:29:34+08:00
  status: action_1_completed_wp_in_progress
  scope: static_source_only
  resume_inputs:
    state_file_utf8_lines_read: 1173
    design_ssot_utf8_lines_read: 3097
    git_status_entries_at_start: 53
    svn_status_entries_at_start: 66
    repository_agents_files: 0
  ai_orchestration_skeleton:
    files: 15
    business_models: 0
    business_migrations: 0
    gateway_protocols_or_adapters: 0
    workflow_tasks: 0
    business_endpoints: 0
    exposed_surface: fixed_secret_free_health_only
    next_migration: ai_orchestration.0001_initial
  legacy_configuration:
    concrete_models: 3
    requirement_analysis: AIModelConfig
    api_testing: AIServiceConfig
    assistant: DifyConfig
    plaintext_secret_fields_present: true
    unused_duplicate_module: apps.requirement_analysis.ai_models
    unused_duplicate_module_importers_found: 0
  direct_call_inventory:
    app_families: 4
    requirement_analysis: raw_httpx_plus_daemon_thread_task_runner
    ui_automation: raw_requests_plus_langchain_chat_model
    api_testing: at_least_5_raw_requests_actions
    assistant: 2_dify_rest_view_surfaces
    unified_gateway_present: false
    official_openai_or_anthropic_sdk_used_by_production_paths: false
  governance_gaps:
    airun: absent
    context_bundle: absent
    retrieval_trace: absent
    immutable_prompt_version: absent
    persisted_llm_invocation_result: absent
    provider_request_id_token_cost_persistence: absent
    schema_validated_structured_output: absent
    stage_cas_lease_checkpoint_idempotency: absent
    retry_after_and_safe_error_taxonomy: absent
    unified_role_route_and_tool_policy: absent
    ai_workflow_v2_secondary_flag: absent
    root_flag_gates_legacy_calls: false
  migration_boundary:
    requirement_analysis_next: requirement_analysis.0003
    api_testing_next: api_testing.0003
    assistant_next: assistant.0003
    ui_automation_next: ui_automation.0027
    ai_orchestration_dependencies: [core.0004_secret_ref, projects.0005_project_uid_constraints, AUTH_USER_MODEL]
    migration_may_read_copy_log_or_output_legacy_secret: false
    migration_strategy: nullable_secret_ref_link_then_explicit_admin_binding_then_dual_read_cutover_then_later_field_removal
    ignored_migrations_require_exact_force_add: true
  scope_conclusion_for_dec_017:
    core_in_scope: AIRun_ContextBundle_RetrievalTrace_PromptVersion_ModelRoute_LLMInvocation_Gateway
    first_domain_integration: requirement_analysis_generation_with_compatibility_facade
    compatibility_boundary: ui_case_generation_and_api_testing_model_calls_route_through_gateway
    browser_use_boundary: gateway_compatibility_now_full_airun_browser_migration_deferred_to_WP_602
    dify_boundary: external_workflow_not_llm_provider_secret_link_and_safe_error_compatibility_only
    secret_links_in_scope: requirement_analysis_api_testing_assistant
    excluded: MCP_headers_and_environment_secrets_remain_with_owner_WP_and_WP_801
    acceptance_status: must_be_frozen_by_DEC_017_before_code
  existing_tests:
    related_files: 2
    files: [apps/ui_automation/tests_ai_case_generation.py, apps/ui_automation/tests_mcp_generation.py]
    airun_gateway_secret_migration_recovery_tests: 0
  validation:
    product_tests_rerun: false
    product_tests_not_rerun_reason: read_only_inventory_no_product_change_and_prior_environment_matrix_already_passed
    database_records_read: false
    credential_sources_read: false
    secret_values_output: false
    external_calls: none
    migrations_generated: false
    product_code_changed: false
    vcs_registration_changed: false
    read_only_helper_failures_with_side_effects: 0
    document_yaml_first_command_failed_before_parse: true
    document_yaml_retry: passed
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    state_markdown_fences: 6_balanced
    design_markdown_fences: 100_balanced
    design_numbered_sections: 25
    state_design_keys_consistent: 8_of_8
    docs_nonempty_sensitive_assignments: 0
    docs_credential_urls: 0
    docs_known_token_or_private_key_shapes: 0
    docs_nul_bytes: 0
    target_docs_git_diff_check: passed_line_ending_warnings_only
    final_git_status_entries: 53
    final_svn_status_entries: 66
    final_git_svn_status_checked: true
wp_103_contract:
  designed_at: 2026-07-20T15:31:12+08:00
  status: action_2_completed_wp_in_progress
  design_version: 1.9.1
  decision: DEC-017
  normative_section: 4.7
  acceptance_section: 18.10
  files_changed: [docs/AI_IMPLEMENTATION_STATE.md, docs/AI_INTELLIGENT_TESTING_PLATFORM_DESIGN.md]
  product_code_changes: none
  model_changes: none
  migration_changes: none
  prompt_or_route_records_created: 0
  external_calls: none
  credential_sources_read: false
  database_records_read: false
  secret_values_output: false
  environment_probes_repeated: false
  recovery_inputs:
    state_file_utf8_lines_read: 1286
    design_ssot_utf8_lines_read: 3112
    truncated_output_ranges_reread_in_smaller_chunks: true
    git_status_entries_at_start: 53
    svn_status_entries_at_start: 66
    repository_agents_files: 0
  architecture:
    persistence_models: 8
    model_names:
      - AIRun
      - AIRunStage
      - AIRunTransition
      - ContextBundle
      - RetrievalTrace
      - PromptVersion
      - LLMModelRoute
      - LLMInvocation
    run_types: 10_closed
    roles: 15_closed
    providers: [internal_gpt, anthropic]
    legacy_caller_ids: 8_closed
    run_statuses: 12_closed
    stage_statuses: 9_closed
    transition_history: append_only
    concurrency: run_and_stage_CAS_plus_uuid4_stage_lease
    checkpoint: airun-checkpoint_1_0_reference_only_max_65536_canonical_bytes
    idempotency_layers: [run, stage, invocation]
    canonical_json: sorted_keys_compact_utf8_ensure_ascii_false_allow_nan_false
    context_and_model_content_storage: controlled_ArtifactManifest_only
  prompt_and_route:
    prompt_content_identity_immutable: true
    prompt_active_slot_unique: true
    route_active_slot_unique: true
    endpoint_source: trusted_registry_alias_only
    arbitrary_legacy_base_url_as_route: false
    secret_source: SecretRef_purpose_llm_exact_scope
    capability_probe_on_startup_or_health: false
    internal_gpt_transport: official_async_sdk_max_retries_0
    anthropic_registered_by_default: false
  gateway:
    provider_neutral_protocol: true
    structured_output: strict_Pydantic2_extra_forbid
    local_normalization: [single_utf8_bom, single_full_json_fence]
    heuristic_json_repair: false
    schema_repair_invocations_max: 1
    default_tool_policy: deny_all
    max_provider_invocations_per_generate: 4
    fallback_chain_depth_max: 1
    unknown_outcome_blind_retry: false
    usage_missing_written_as_zero: false
    provider_error_body_persisted_or_logged: false
  legacy_compatibility:
    requirement_generation: full_AIRun_Gateway_first
    ui_case_and_skill: compatibility_AIRun_Gateway
    api_testing_roles: compatibility_AIRun_Gateway
    browser_agent: seam_only_production_caller_deferred_WP_602
    dify: external_workflow_SecretRef_and_safe_error_only
    duplicate_requirement_ai_models_deleted: false
    selected_v2_path_falls_back_to_plaintext: false
    dual_read_semantics: per_caller_path_coexistence_not_per_request_fallback
  migrations:
    ai_orchestration: 0001_initial_schema_only_8_models
    requirement_analysis: 0003_ai_gateway_compat_nullable_links
    api_testing: 0003_ai_gateway_compat_nullable_links
    assistant: 0003_dify_secret_ref_compat_nullable_links
    ui_automation: no_0027_for_pure_facade
    runpython_operations: 0
    runsql_operations: 0
    legacy_secret_read_copy_log_output: false
    ignored_files_require_precise_force_add: true
  rollout:
    root_flag: TESTHUB_AI_ORCHESTRATION_ENABLED
    secondary_flag: TESTHUB_AI_WORKFLOW_V2_ENABLED
    caller_setting: TESTHUB_AI_WORKFLOW_V2_CALLERS
    all_default_off: true
    invalid_system_checks: [ai_platform.E005, ai_platform.E006, ai_platform.E007]
    automatic_shadow_double_call: false
    first_caller: requirement_generation
    rollback_before_legacy_field_delete: disable_secondary_or_remove_caller
    rollback_after_legacy_field_delete_restores_value: false
  acceptance:
    contracts_canonical_and_golden_vectors: required
    model_migration_constraints_and_immutability: required
    CAS_lease_watchdog_checkpoint_recovery: required
    fake_gateway_schema_repair_retry_fallback_unknown_outcome: required
    token_cost_request_id_and_security: required
    legacy_migrations_facades_flags: required
    real_mysql_concurrency: required_before_DONE
    real_internal_route_smoke: required_before_route_activation
    missing_mysql_keeps_status: VERIFYING_and_flag_off
  validation:
    product_tests_rerun: false
    reason: document_only_design_gate_no_product_change
    first_parallel_agents_check_aborted_on_expected_rg_exit_1: true
    recursive_agents_enumeration_timed_out_read_only: true
    windows_rg_wildcard_literal_error_read_only: true
    first_consistency_patch_failed_atomically_on_stale_anchor: true
    helper_failures_with_file_network_database_or_credential_side_effects: 0
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    state_markdown_fences: 6_balanced
    design_markdown_fences: 124_balanced
    design_numbered_sections: 25
    state_design_keys_consistent: 8_of_8
    run_types_unique: 10_of_10
    roles_unique: 15_of_15
    stale_contract_markers: 0
    docs_nonempty_sensitive_assignments: 0
    docs_credential_urls: 0
    docs_known_token_or_private_key_shapes: 0
    docs_nul_bytes: 0
    target_docs_git_diff_check: passed_line_ending_warnings_only
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line_and_line_ending_warnings
    final_git_status_entries: 53
    final_svn_status_entries: 66
    final_git_svn_status_checked: true
    final_document_checks_pending: false
  next_action:
    id: WP-103_action_4
    scope: eight_governance_models_initial_migration_constraints_immutability_and_migration_tests
    django_models_or_migrations: required_only_ai_orchestration_0001
    legacy_or_flags_changes: forbidden
    state_machine_gateway_provider_sdk_or_network: forbidden
wp_103_pure_contracts:
  implemented_at: 2026-07-20T16:04:25+08:00
  status: action_3_completed_wp_in_progress
  design_version: 1.9.2
  files:
    contracts: apps/ai_orchestration/contracts.py
    tests: apps/ai_orchestration/tests_contracts.py
  model_changes: none
  migration_changes: none
  legacy_app_changes: none
  feature_flag_changes: none
  gateway_or_state_machine_changes: none
  provider_sdk_imports: 0
  external_calls: none
  credential_sources_read: false
  database_records_read: false
  secret_values_output: false
  environment_probes_repeated: false
  recovery_inputs:
    state_file_utf8_lines_read: 1442
    design_ssot_utf8_lines_read: 3699
    truncated_state_ranges_reread_in_smaller_chunks: true
    truncated_design_ranges_reread_in_smaller_chunks: true
    git_status_entries_at_start: 53
    svn_status_entries_at_start: 66
    repository_agents_files: 0
  contract:
    closed_enum_types: 18
    run_types: 10_closed
    roles: 15_closed
    providers: 2_closed
    legacy_callers: 8_closed
    run_statuses: 12_closed
    stage_statuses: 9_closed
    invocation_statuses: 7_closed
    safe_and_cas_error_codes: 18_closed
    pydantic_value_contracts: 4
    pydantic_config: strict_frozen_extra_forbid
    uuid_representation: canonical_uuid7_or_stdlib_uuid7_input_normalized_to_string
    canonical_json: exact_native_types_sorted_keys_compact_utf8_ensure_ascii_false_allow_nan_false
    rejects: [nonfinite_number, cycle, non_string_object_key, non_json_type, container_or_scalar_subclass]
    idempotency_layers: [run, stage, invocation]
    idempotency_construction: canonical_json_object_never_string_concatenation
    golden_vectors: 3_exact_bytes_and_sha256
    validation_error_value_echo: false_on_public_helpers
  tool_policy:
    schema_version: tool-policy/1.0
    default: deny_all
    allowed_effect_levels: [read_only, draft_write, reversible_write, sensitive_write]
    forbidden_effect_permitted: false
    approval_requirements: [none, explicit]
    sensitive_write_requires_explicit: true
    allowed_tool_identifier_restricted: true
    argument_schema_hash_exact_per_allowed_tool: true
    nested_collections_deep_frozen: true
    policy_hash: server_derived_canonical_identity
    caller_supplied_policy_hash: rejected
    unknown_tool_effect_or_malformed_call: denied
  validation:
    initial_test_before_implementation: failed_expected_missing_contract_module
    first_implemented_targeted: 23_passed_1_failed_1_error
    first_failure_root_cause: copied_canonical_json_golden_hash_was_incorrect
    first_error_root_cause: deep_frozen_mappingproxy_required_explicit_pydantic_serializer
    targeted_after_fix: 25_passed
    targeted_final_after_closed_set_expansion: 26_passed
    app_combined: 29_passed
    flags_wiring_app_combined: 50_passed
    database_setup: skipped_unused
    django_system_check_default: passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed
    action_files: 2
    action_files_trailing_whitespace: 0
    action_files_nul: 0
    action_files_lines_over_119: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_or_private_key_shapes: 0
    production_django_model_imports: 0
    production_provider_sdk_imports: 0
    production_network_imports_or_calls: 0
    production_logging_imports_or_calls: 0
    existing_models_migrations_flags_timestamps_unchanged: true
    first_parallel_status_batch_aborted_on_expected_agents_zero_match: true
    corrected_whitespace_scan_after_invalid_powershell_pattern: passed_zero
    final_document_helper_first_attempt_failed_before_parse: true
    final_document_helper_first_failure_root_cause: python_f_string_expression_contained_backslash
    final_document_helper_retry: passed
    helper_failures_with_file_network_database_or_credential_side_effects: 0
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    state_markdown_fences: 6_balanced
    design_markdown_fences: 124_balanced
    design_numbered_sections: 25
    state_design_keys_consistent: 8_of_8
    target_docs_nonempty_sensitive_assignments: 0
    target_docs_credential_urls: 0
    target_docs_known_token_or_private_key_shapes: 0
    target_docs_git_diff_check: passed_line_ending_warnings_only
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line_and_line_ending_warnings
    final_git_status_entries: 53
    final_svn_status_entries: 66
    final_document_checks_pending: false
    final_git_svn_status_checked: true
  next_action:
    id: WP-103_action_4
    scope: eight_models_ai_orchestration_0001_constraints_immutability_and_forward_reverse_tests
    legacy_or_flags_changes: forbidden
    state_machine_gateway_provider_sdk_or_network: forbidden
wp_103_models_checkpoint:
  checkpointed_at: 2026-07-21T10:19:54+08:00
  completed_at: 2026-07-21T11:04:59+08:00
  status: action_4_completed_wp_in_progress
  design_version: 1.9.2
  files_created_or_replaced:
    model_support: apps/ai_orchestration/model_support.py
    run_models: apps/ai_orchestration/run_models.py
    context_models: apps/ai_orchestration/context_models.py
    llm_models: apps/ai_orchestration/llm_models.py
    public_models: apps/ai_orchestration/models.py
    static_tests: apps/ai_orchestration/tests_models.py
    model_record_tests: apps/ai_orchestration/tests_model_records.py
    migration_tests: apps/ai_orchestration/tests_model_migrations.py
    initial_migration: apps/ai_orchestration/migrations/0001_initial.py
  implementation:
    django_models_defined: 8
    model_names: [AIRun, AIRunStage, AIRunTransition, ContextBundle, RetrievalTrace, PromptVersion, LLMModelRoute, LLMInvocation]
    migration_generated: ai_orchestration.0001_initial
    migration_dependencies: [core.0004_secret_ref, projects.0005_project_uid_constraints, AUTH_USER_MODEL]
    migration_operation_types: [CreateModel, AddField, AddIndex, AddConstraint]
    migration_data_or_custom_sql_operations: 0
    migration_prompt_or_route_seed_operations: 0
    historical_model_runtime_mixin_bases: 0
    model_primary_keys: uuidv7
    stage_lease_token: uuidv4
    checkpoint: strict_reference_only_canonical_json_max_65536_bytes
    immutable_paths: [ordinary_save, QuerySet.update, bulk_update]
    append_only_transition_paths: [ordinary_save_after_create, instance_delete, QuerySet.update, QuerySet.bulk_update, QuerySet.delete]
    active_slot_strategy: nullable_unique_server_derived_hash
    invocation_invalid_provider_request_id: original_discarded_hash_only
    legacy_app_changes: none
    feature_flag_changes: none
    state_machine_gateway_provider_adapter_changes: none
  validation:
    initial_red_tests: expected_missing_exports_and_migration
    py_compile_first_pass: passed
    django_system_check_local_first_pass: passed
    makemigrations_output: only_ai_orchestration_0001_initial
    first_runtime_failure: empty_checkpoint_rejected_by_blank_false
    first_database_constraint_failure: nullable_regex_sql_three_valued_logic_allowed_unknown
    fixes_retested: empty_checkpoint_blank_true_and_required_branches_explicit_is_not_null
    static_schema_and_pure_validation_tests: 11_passed
    runtime_model_immutability_and_database_constraint_tests: 29_passed
    migration_source_and_forward_reverse_tests: 2_passed
    action_4_targeted_total: 42_passed
    isolated_migration_round_trip: no_tables_to_0001_to_no_tables_to_latest_leaf_passed
    isolated_database: sqlite_test_database_created_and_destroyed
    flags_wiring_and_ai_orchestration_combined: 92_passed
    django_system_check_default: passed
    django_system_check_local: passed
    migration_drift_check: passed_no_changes_detected
    py_compile: passed_9_files
    action_files: 9
    action_files_trailing_whitespace: 0
    non_generated_action_files_lines_over_119: 0
    action_files_nul: 0
    action_files_nonempty_sensitive_assignments: 0
    action_files_credential_urls: 0
    action_files_known_token_or_private_key_shapes: 0
    production_network_imports_or_calls: 0
    production_environment_access: 0
    production_logging_imports_or_calls: 0
    first_whitespace_scan_false_positive: 20_due_to_powershell_backtick_pattern
    corrected_hex_whitespace_scan: 0
    final_migration_drift_recheck: passed_no_changes_detected
    final_yaml_and_structure_check: passed_state_2_design_3_yaml_state_6_design_124_fences_25_chapters_8_keys
    final_validation_helper_false_positive: powershell_pipe_chinese_literal_encoding_then_ascii_safe_recheck_passed
    target_docs_concrete_sensitive_assignments: 0
    target_docs_credential_urls: 0
    target_docs_known_token_or_private_key_shapes: 0
    target_docs_nul: 0
    target_docs_git_diff_check: passed_with_line_ending_warnings_only
    full_worktree_git_diff_check: failed_only_preexisting_frontend_eof_blank_line_and_line_ending_warnings
    final_git_status_entries: 53
    final_svn_status_entries: 66
    final_git_svn_status_checked: true
    final_document_checks_pending: false
  security_and_scope:
    credential_sources_read: false
    database_records_read: false
    external_calls: none
    environment_probes_repeated: false
    secret_values_output: false
    vcs_add_commit_push_revert_or_cleanup: none
  next_action:
    id: WP-103_action_5
    scope: workflow_registry_cas_transitions_stage_lease_watchdog_checkpoint_child_run_and_deterministic_non_llm_stage
    gateway_provider_adapter_legacy_or_flags_changes: forbidden
wp_103_workflow_state_machine:
  completed_at: 2026-07-21T13:10:28+08:00
  status: action_5_completed_wp_in_progress
  design_version: 1.9.3
  files:
    workflow_registry: apps/ai_orchestration/workflows/registry.py
    state_machine: apps/ai_orchestration/state_machine.py
    run_model_and_migration: [apps/ai_orchestration/run_models.py, apps/ai_orchestration/migrations/0001_initial.py]
    tests: [apps/ai_orchestration/tests_state_machine.py, apps/ai_orchestration/tests_model_records.py, apps/ai_orchestration/tests_model_migrations.py]
  implementation:
    registration: explicit_immutable_workflow_and_deterministic_non_llm_stage_registries_no_import_time_business_registration
    state_and_concurrency: closed_run_stage_transitions_run_then_stage_short_lock_CAS_append_only_sequence
    lease_recovery: ready_claim_uuid4_token_heartbeat_expiry_watchdog_dead_letter_actor_reason_requeue
    checkpoint_and_children: reference_only_checkpoint_validated_output_artifact_child_run_and_parent_supersede
    durable_client_idempotency: sha256_digest_only_unique_by_project_same_identity_reuse_different_identity_fixed_conflict
    deterministic_execution: handler_runs_after_claim_transaction_commit_only
    safe_failures: exception_text_not_persisted_only_fixed_code_and_sha256_digest
  validation:
    state_machine_tests: 13_passed
    model_record_tests: 29_passed
    migration_round_trip_tests: 2_passed_in_50_701_seconds
    pure_app_tests: 40_passed
    flags_wiring_and_pure_app_tests: 61_passed
    split_covered_tests: 105_passed
    direct_combined_command: timed_out_at_outer_wrapper_64_seconds_without_django_failure_output
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed_8_files
    test_database: isolated_sqlite_created_and_destroyed
    document_yaml_helper_initial: failed_before_parse_due_to_powershell_fence_escaping
    document_yaml_consistency_final: passed_2_state_3_design_8_current_keys
    document_structure_and_security_scan: passed_25_sections_6_state_fences_124_design_fences_zero_sensitive_shapes
    target_docs_git_diff_check: passed_line_ending_warnings_only
    full_worktree_git_diff_check: existing_ElementManagerEnhanced_vue_eof_blank_line_only
    final_git_status_entries: 53
    final_svn_status_entries: 66
    final_git_svn_status_checked: true
  boundaries:
    sqlite_serial_semantics_only: true
    mysql_concurrency_verified: false
    workflow_and_legacy_flags: remain_off
    gateway_provider_adapter_legacy_or_flags_changes: none
    external_calls: none
    credential_sources_read: false
    environment_probes_repeated: false
    actor_identity: non_null_legacy_user_fails_closed_without_canonical_uuidv7
  next_action:
    id: WP-103_action_7
    scope: internal_gpt_adapter_and_unregistered_claude_extension_cassette_zero_network_contract
    real_provider_secret_legacy_or_flags_changes: forbidden
wp_103_gateway:
  started_at: 2026-07-21T14:04:58+08:00
  completed_at: 2026-07-21T14:44:23+08:00
  status: action_6_completed_wp_in_progress
  design_version: 1.9.5
  scope: provider_neutral_gateway_artifact_result_record_deterministic_fake_provider_strict_output_one_repair_timeout_retry_fallback_unknown_outcome
  design_refs: [4.7.8, 4.7.9, 4.7.10, 4.7.11, 18.10]
  files:
    contract_identity: [apps/ai_orchestration/contracts.py, apps/ai_orchestration/llm_models.py]
    gateway: [apps/ai_orchestration/gateway/base.py, apps/ai_orchestration/gateway/artifacts.py, apps/ai_orchestration/gateway/structured.py, apps/ai_orchestration/gateway/fake.py, apps/ai_orchestration/gateway/router.py]
    tests: apps/ai_orchestration/tests_gateway.py
  implementation:
    identity_contract_alignment: positive_attempt_is_part_of_invocation_canonical_identity_and_distinguishes_same_kind_retries_without_migration
    provider_boundary: frozen_extra_forbid_sdk_free_values_and_explicit_injected_adapter_registry_no_global_business_registry
    artifacts_and_records: request_manifest_before_invoke_response_and_parsed_manifests_on_success_safe_LLMInvocation_result_fields
    structured_output: utf8_single_json_duplicate_key_rejection_only_bom_or_one_complete_json_fence_strict_pydantic_domain_validation_one_deny_all_repair
    recovery: safe_connect_and_explicit_retryable_retry_deterministic_backoff_retry_after_clamp_explicit_single_hop_fallback_unknown_lookup_or_wait
  validation:
    gateway_tests: 14_passed
    contracts_model_gateway_tests: 70_passed
    state_machine_model_gateway_tests: 38_passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed_8_gateway_and_contract_files
    first_test_failure_and_fix: socket_socket_guard_intercepted_asyncio_internal_wakeup_socket_replaced_with_create_connection_guard_then_14_gateway_tests_passed
    final_git_status_entries: 53
    final_svn_status_entries: 66
    final_git_svn_status_checked_at: 2026-07-21T14:50:24+08:00
  boundaries:
    external_calls: none
    credential_sources_read: false
    environment_probes_repeated: false
    real_provider_sdk_or_network: none
    secret_dotenv_or_secret_reference_access: none
    legacy_app_or_feature_flag_changes: none
    real_artifact_storage_io: none
    action_7_changes: none
  external_calls: none
  credential_sources_read: false
  environment_probes_repeated: false
wp_103_provider_adapters:
  completed_at: 2026-07-21T16:12:34+08:00
  status: action_7_completed_wp_in_progress
  design_version: 1.9.6
  scope: internal_gpt_adapter_unregistered_claude_extension_trusted_endpoint_invocation_credential_seam_and_zero_network_cassettes
  files:
    adapters: [apps/ai_orchestration/gateway/sdk_common.py, apps/ai_orchestration/gateway/internal_gpt.py, apps/ai_orchestration/gateway/anthropic.py]
    registry: apps/ai_orchestration/gateway/__init__.py
    tests: apps/ai_orchestration/tests_provider_adapters.py
    cassettes: [apps/ai_orchestration/test_cassettes/internal_gpt_success.json, apps/ai_orchestration/test_cassettes/anthropic_success.json]
  implementation:
    sdk_versions: [openai_2_14_0, anthropic_0_75_0]
    endpoint_boundary: exact_provider_https_allowed_host_without_userinfo_query_fragment_control_or_backslash
    credential_boundary: invocation_scoped_supplier_and_one_time_redacted_consume_without_adapter_cache_or_persistence
    registry: immutable_and_empty_by_default_all_real_adapters_require_explicit_injection
    internal_gpt: idempotency_header_route_timeout_json_schema_and_provider_neutral_response_mapping
    claude_extension: default_unregistered_no_native_structured_output_system_schema_instruction_and_tool_use_data_only
    recovery: retryable_statuses_bounded_retry_after_and_only_proven_httpx_connect_failures_are_not_sent
  validation:
    adapter_tests: 11_passed
    gateway_and_adapter_tests: 25_passed
    contracts_models_gateway_adapter_tests: 81_passed
    full_ai_orchestration_tests: 110_passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed_11_files
    cassettes: synthetic_sanitized_and_injected_client_only
  boundaries:
    external_provider_network_dns_or_socket_calls: none
    credential_sources_read: false
    secret_dotenv_or_secret_reference_access: none
    legacy_app_or_feature_flag_changes: none
    migration_changes: none
    real_artifact_storage_io: none
    result_lookup_support: none
  next_action:
    id: WP-103_action_8
    scope: nullable_compatibility_migrations_secretref_route_binding_readiness_dual_latch_and_caller_parser
    forbidden: data_migration_legacy_secret_access_auto_route_ui_automation_migration_real_provider_or_plaintext_fallback
wp_103_compatibility_binding_latches:
  completed_at: 2026-07-21T16:39:33+08:00
  status: action_8_completed_wp_in_progress
  design_version: 1.9.7
  scope: nullable_compatibility_migrations_reference_binding_readiness_route_secret_supplier_and_dual_latches
  files:
    models: [apps/requirement_analysis/models.py, apps/api_testing/models.py, apps/assistant/models.py]
    migrations: [apps/requirement_analysis/migrations/0003_ai_gateway_compat.py, apps/api_testing/migrations/0003_ai_gateway_compat.py, apps/assistant/migrations/0003_dify_secret_ref_compat.py]
    binding: apps/ai_orchestration/compatibility.py
    flags_and_settings: [backend/feature_flags.py, backend/settings.py, .env.example]
    tests: [apps/ai_orchestration/tests_compatibility.py, tests/test_ai_platform_wiring.py]
  implementation:
    migration_operations: nullable_foreign_keys_indexes_and_all_null_or_all_bound_constraints_only
    data_or_custom_sql_operations: 0
    ui_automation_migration_created: false
    gateway_binding: atomic_reference_uid_only_project_secretref_route_with_fixed_readiness_codes
    dify_binding: project_and_purpose_other_secretref_without_llm_route
    route_secret_supplier: invocation_scoped_resolve_each_call_no_value_cache
    latch_parser: strict_secondary_boolean_closed_caller_set_and_root_secondary_caller_evaluation
    system_check_ids: [ai_platform.E005, ai_platform.E006, ai_platform.E007]
  validation:
    action_tests: 15_passed
    migration_round_trip: three_apps_0002_to_0003_to_0002_to_latest_passed
    full_ai_orchestration_tests: 125_passed
    affected_flags_wiring_requirement_assistant_tests: 25_passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed_11_initial_files_and_final_compatibility_files
    targeted_git_diff_check: passed_line_ending_warnings_only
    final_git_status_entries: 56
    final_svn_status_entries: 72
    final_git_svn_status_checked_at: 2026-07-21T16:42:58+08:00
  boundaries:
    legacy_secret_value_read_copy_log_output_clear: none
    migration_table_scan_or_seed: none
    automatic_route_generation: none
    external_provider_network_or_secret_value_calls: none
    business_database_access: none_test_database_only
    plaintext_fallback: none
    workflow_and_legacy_flags: remain_off
  next_action:
    id: WP-103_action_9
    scope: requirement_ui_api_testing_and_dify_safe_surface_facades
    browser_agent_production_caller: remain_off
wp_103_legacy_safe_surface_facades:
  completed_at: 2026-07-21T17:54:19+08:00
  status: action_9_completed_wp_in_progress
  design_version: 1.9.8
  scope: requirement_ui_api_testing_and_dify_caller_facades_with_safe_surfaces
  files:
    facade: apps/ai_orchestration/legacy_facade.py
    facade_tests: apps/ai_orchestration/tests_legacy_facade.py
    requirement: [apps/requirement_analysis/models.py, apps/requirement_analysis/views.py, apps/requirement_analysis/serializers.py, apps/requirement_analysis/ai_models.py]
    ui_automation: [apps/ui_automation/ai_case_generator.py, apps/ui_automation/views.py]
    api_testing: [apps/api_testing/views.py, apps/api_testing/serializers.py]
    assistant: [apps/assistant/views.py, apps/assistant/views_config.py, apps/assistant/serializers.py]
  implementation:
    production_facades: explicit_injection_seams_default_unregistered
    gateway_callers: exact_requirement_ui_and_four_api_caller_role_mapping
    browser_agent_production_caller: hard_denied
    project_and_permission: explicit_common_project_uid_match_and_actor_permission_required
    legacy_fields: deferred_and_not_read_on_enabled_paths
    requirement_result: durable_run_uid_required_without_legacy_thread_start
    ui_structured_output: strict_json_only_without_legacy_repair_or_heuristic_fallback
    api_context: header_values_removed_sensitive_named_fields_recursively_removed_url_userinfo_query_fragment_removed
    serializers_and_errors: no_secret_fragments_provider_body_or_exception_text
    dify: independent_safe_facade_without_route_prompt_or_invocation
  validation:
    action_tests_sqlite: 13_passed
    action_tests_mysql: 13_passed_test_database_created_and_destroyed
    affected_sqlite_matrix: 89_passed
    full_ai_orchestration: 138_passed
    django_system_check_default: passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed_13_action_files
    mysql_section_18_10_full_concurrency_claimed: false
  local_mysql_recovery:
    listen_check: tcp_3306
    start_command: '"F:\app\mysql\bin\mysqld.exe" --defaults-file="F:\app\mysql\my.ini"'
    background_equivalent: "Start-Process -FilePath 'F:\\app\\mysql\\bin\\mysqld.exe' -ArgumentList '--defaults-file=F:\\app\\mysql\\my.ini' -WindowStyle Hidden"
    rule: if_3306_not_listening_use_known_command_without_repeating_installation_search
    stop_service: only_if_user_requests
  boundaries:
    workflow_secondary_and_caller_flags: remain_off
    production_facade_registration: none
    real_route_activation: none
    external_provider_network_dns_or_socket_calls: none
    credential_value_read_log_output_or_persist: none
    migration_changes: none
    ui_automation_0027_created: false
    same_request_plaintext_fallback: none
  next_action:
    id: WP-103_action_10
    scope: full_section_18_10_affected_regression_rollout_rollback_and_activation_gate
    forbidden_before_acceptance: production_facade_or_route_activation_real_provider_call_or_flag_enablement
wp_103_action_10_acceptance:
  completed_at: 2026-07-22T09:35:44+08:00
  status: automated_and_real_mysql_acceptance_passed_production_smoke_pending_wp_verifying
  design_version: 1.9.9
  scope: section_18_10_full_matrix_affected_regression_rollout_rollback_mysql_concurrency_and_activation_gate
  files:
    activation_service: apps/ai_orchestration/activation.py
    acceptance_tests: apps/ai_orchestration/tests_acceptance.py
    decimal_canonicalization: apps/ai_orchestration/model_support.py
    decimal_round_trip_regression: apps/ai_orchestration/tests_model_records.py
  implementation:
    prompt_activation: short_transaction_fixed_uid_lock_order_exact_template_schema_tool_policy_and_evaluation_evidence
    route_activation: short_transaction_fixed_uid_lock_order_exact_endpoint_capability_provider_and_explicit_production_smoke_evidence
    resolution: project_active_override_then_platform_active_fallback_missing_or_ambiguous_fail_closed
    activation_network_or_secret_resolution: none
    decimal_identity_fix: canonical_trailing_zero_and_signed_zero_normalization_stable_after_database_round_trip
  validation:
    targeted_sqlite_acceptance: 6_passed_3_mysql_only_skipped
    decimal_database_round_trip_regression: 1_passed
    full_ai_orchestration_sqlite: 148_total_145_passed_3_mysql_only_skipped
    real_mysql_acceptance: 9_passed_zero_skipped
    real_mysql_state_machine_model_and_acceptance: 52_passed
    mysql_two_worker_claim: one_winner_cas_conflict_single_attempt_contiguous_append_only_sequence
    mysql_prompt_and_route_active_slot_races: exactly_one_active_each
    mysql_stale_lease: reaped_reclaimed_old_worker_heartbeat_rejected
    wp_101_wp_102_affected_regression: 205_total_204_passed_1_sqlite_condition_skipped
    requirement_ui_mcp_and_legacy_regression: 53_passed
    api_testing_test_files: none
    assistant_tests: placeholder_only
    django_system_check_default: passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    py_compile: passed_4_files
    action_files_trailing_whitespace_nul_or_lines_over_119: 0
    action_files_credential_shapes: 0
    activation_network_or_provider_sdk_imports: 0
    ui_automation_0027_created: false
    frontend_build: not_required_no_frontend_change
  production_activation_gate:
    operator_approved_real_internal_gpt_smoke: authorized_and_attempted_once
    sent_request_transport_status: http_200
    adapter_outcome: internal_error
    dispatch_certainty: unknown
    strict_schema_success_evidence: absent
    blind_retry: forbidden_not_performed
    route_activation: not_performed
    route_status: candidate
    active_route_count: 0
    production_facade_registration: none
    workflow_secondary_and_caller_flags: remain_off
    browser_agent_production_caller: remain_off
    wp_completion: blocked_until_unknown_outcome_is_diagnosed_and_strict_smoke_evidence_exists
  command_notes:
    rg_available: false_used_select_string_read_only
    first_full_app_sqlite_run: outer_timeout_at_approximately_124_seconds_without_django_failure_not_used_as_evidence
    first_combined_compile_test_helper: compile_only_due_to_tool_return_shape_assumption_no_side_effect
    wrong_single_test_class_label: django_loader_error_correct_label_rerun_passed
    first_action_10_failure: route_decimal_scale_hash_drift_after_database_reload_fixed_and_retested
    first_document_validation_helper: exact_chinese_header_literal_encoding_false_negative_ascii_boundary_retry_passed
  security_and_scope:
    credential_sources_or_values_read: false
    secret_values_output_or_persisted: false
    external_provider_network_dns_or_socket_calls: none
    environment_probes_repeated: false
    migration_changes: none
    vcs_add_commit_push_revert_or_cleanup: none
  next_action:
    id: WP-103_production_activation_gate
    scope: diagnose_http_200_sdk_parse_or_mapping_failure_using_provider_logs_or_approved_redacted_response_shape
    unknown_outcome_retry_allowed: false
    future_smoke_requires: separately_approved_diagnostic_plan_and_new_idempotency_identity
    raw_response_persistence: forbidden
    until_resolved: keep_candidate_active_slot_empty_facades_unregistered_and_all_flags_off
wp_103_production_activation_gate_attempt:
  recorded_at: 2026-07-22T11:13:27+08:00
  status: verifying_blocked_by_unknown_provider_outcome
  design_version: 1.9.10
  authorization:
    minimal_real_internal_gpt_smoke: granted
    conditional_route_activation_after_strict_success: granted_but_condition_not_met
  mysql_governance_state:
    migrations_applied_this_action:
      - projects.0003_project_uid_nullable
      - projects.0004_backfill_project_uid
      - projects.0005_project_uid_constraints
      - core.0004_secret_ref
      - ai_orchestration.0001_initial
    legacy_compatibility_migrations_applied: false
    secret_refs: 1
    secret_ref_value_persisted: false
    routes: 1
    candidate_routes: 1
    active_routes: 0
    runtime_secret_present_after_process_exit: false
    root_flag: false
    secondary_flag: false
    caller_count: 0
    production_facade_count: 0
  smoke:
    pre_send_failures: 3
    pre_send_failure_classes: credential_unavailable_not_sent_and_adapter_secret_source_failed
    root_cause: synchronous_django_orm_credential_source_called_inside_async_event_loop
    fix: sync_to_async_thread_sensitive_credential_consumption_before_provider_sdk_call
    sent_provider_requests: 1
    transport_status: http_200
    adapter_outcome: internal_error
    dispatch_certainty: unknown
    strict_schema_success_evidence: absent
    blind_retry_performed: false
    route_activated: false
  logging:
    provider_transport_info_exposed_endpoint_metadata_once: true
    credential_header_or_response_body_exposed: false
    mitigation: provider_sdk_transport_loggers_non_propagating_at_critical_level
  cleanup:
    temporary_smoke_script_removed: true
    temporary_smoke_bytecode_removed: true
  validation:
    provider_adapter: 13_passed
    full_ai_orchestration_sqlite: 150_total_147_passed_3_mysql_only_skipped
    wp_101_wp_102_affected_regression: 205_total_204_passed_1_sqlite_condition_skipped
    requirement_ui_mcp_legacy_and_activation: 62_total_59_passed_3_mysql_only_skipped
    django_system_check_default: passed
    django_system_check_local: passed
    migration_check: passed_no_changes_detected
    final_py_compile: passed_internal_gpt_anthropic_provider_tests_and_settings
    code_trailing_whitespace_nul_or_lines_over_119: 0
    document_yaml: parsed_and_8_current_state_keys_consistent
    document_structure: 25_numbered_chapters_6_and_124_paired_fences_unique_section_20_5
    scoped_git_diff_check: passed_with_line_ending_warnings_only
    credential_shapes: one_synthetic_invalid_userinfo_url_rejection_fixture_other_shapes_zero
    temporary_smoke_artifacts: absent
  next_action:
    diagnose_via: provider_server_logs_or_separately_approved_redacted_response_shape
    retry_before_diagnosis: forbidden
    future_smoke_identity: new_idempotency_identity_required
    raw_response_persistence: forbidden
wp_103_unknown_diagnostic_attempt:
  recorded_at: 2026-07-22T14:32:48+08:00
  diagnostic_seam_completed_at: 2026-07-22T14:53:47+08:00
  design_version: 1.9.12
  status: fixed_diagnostic_seam_ready_pending_new_smoke_approval
  external_calls: none
  provider_retry: forbidden_not_performed
  local_log_scan:
    app_log_unknown_matches: 4
    app_log_internal_error_matches: 0
    matches_classified_as: http_transport_records_only
    response_body_or_header_output: none
    provider_server_log_available: false
  code_path_review:
    adapter_safe_transport_failure: internal_error_unknown
    possible_safe_branches: sdk_completion_mapping_or_response_parsed_artifact_formation
    definitive_branch_without_redacted_response_shape: unavailable
  diagnostic_seam:
    provider_diagnostic_code_values: 7
    values: sdk_invoke_failed_after_dispatch_response_choices_invalid_response_message_invalid_response_content_invalid_response_blocks_invalid_response_block_invalid_response_contract_invalid
    ordinary_error_text: unchanged_safe_error_code_only
    persisted_invocation_field: none
    ordinary_log_or_api_field: none
    router_persistence_guard_test: passed
    provider_adapter_tests: 15_passed
    gateway_and_adapter_tests: 29_passed
  approved_smoke_plan_required:
    max_provider_requests: 1
    new_idempotency_identity: required
    retry: forbidden
    allowed_output: error_code_dispatch_certainty_diagnostic_code_and_counts_only
    raw_response_persistence: forbidden
  final_validation:
    py_compile: passed_6_files
    code_trailing_whitespace_nul_or_lines_over_119: 0
    credential_shapes: one_synthetic_invalid_userinfo_url_rejection_fixture_other_shapes_zero
    router_model_persistence_references: 0
    document_yaml: parsed_and_8_current_state_keys_consistent
    document_structure: 25_numbered_chapters_6_and_124_paired_fences_unique_section_20_5
    scoped_git_diff_check: passed_with_line_ending_warnings_only
    temporary_smoke_artifacts: absent
  route_activation: not_performed
  flags_and_facades: remain_off_and_unregistered
  next_action:
    diagnose_via: provider_server_logs_or_separately_approved_redacted_response_shape
    retry_before_diagnosis: forbidden
    future_smoke_identity: new_idempotency_identity_required
    raw_response_persistence: forbidden
wp_103_diagnostic_smoke_attempt:
  recorded_at: 2026-07-22T15:16:07+08:00
  status: verifying_blocked_no_strict_schema_evidence
  design_version: 1.9.13
  authorization:
    minimal_diagnostic_smoke: granted_for_one_request
    conditional_route_activation: not_applicable_strict_success_condition_not_met
  preflight:
    active_legacy_writer_rows: 1
    credential_endpoint_model_nonempty: true
    candidate_route_count: 1
    active_route_count: 0
    active_slot_count: 0
    secret_ref_count: 1
    candidate_secret_binding_valid: true
  smoke:
    sent_provider_requests: 1
    idempotency_identity: new_process_generated_not_recorded
    sdk_retry_count: 0
    gateway_or_operator_retry: false
    error_code: internal_error
    dispatch_certainty: unknown
    diagnostic_code: response_choices_invalid
    strict_schema_success_evidence: absent
    raw_response_persisted: false
    response_or_request_identity_output: false
  credential_handling:
    source: legacy_writer_sqlite_read_only_columns
    value_persisted: false
    value_output: false
    process_scoped_and_cleared: true
  route_activation: not_performed
  flags_and_facades: remain_off_and_unregistered
  cleanup:
    temporary_smoke_script_removed: true
    temporary_smoke_bytecode_removed: true
  validation:
    provider_adapter: 15_passed
    gateway_and_adapter: 29_passed
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    py_compile: passed_6_files
    scoped_trailing_whitespace_nul_or_lines_over_119: 0
    scoped_credential_shapes: one_synthetic_invalid_userinfo_fixture_only
    router_model_diagnostic_references: 0
    temporary_artifacts: absent
  next_action:
    diagnose_via: provider_server_evidence_or_new_explicit_diagnostic_approval
    retry_before_diagnosis: forbidden
    future_smoke_identity: new_idempotency_identity_required
    raw_response_persistence: forbidden

wp_103_provider_evidence_recheck:
  recorded_at: 2026-07-22T15:40:24+08:00
  status: waiting_for_explicit_redacted_shape_diagnostic_approval
  design_version: 1.9.13
  scope: workspace_log_metadata_safe_marker_counts_and_static_adapter_legacy_contract_comparison
  external_calls: none
  credential_sources_read: false
  database_records_read: false
  environment_probes_repeated: false
  local_log_recheck:
    provider_server_log_available: false
    newest_app_log_predates_diagnostic_smoke: true
    response_choices_invalid_matches: 0
    internal_error_matches: 0
    generic_unknown_matches: 8
    raw_log_lines_or_values_output: false
  adapter_legacy_comparison:
    legacy_success_contract: choices_array_first_message_content
    adapter_invalid_predicate: choices_not_exact_list_or_cardinality_not_one
    current_diagnostic_ambiguity: missing_wrong_type_empty_or_multiple_choices
    additional_outbound_fields: json_schema_response_format_store_false_max_completion_tokens_and_idempotency_header
    definitive_root_cause: unavailable_without_provider_evidence_or_approved_redacted_raw_shape
  proposed_single_request_diagnostic:
    explicit_operator_approval: required
    provider_requests_max: 1
    new_idempotency_identity: required
    sdk_gateway_and_operator_retry: 0
    request_contract: unchanged_strict_minimal_schema
    raw_response_handling: process_memory_only_then_immediately_discard
    allowed_output: fixed_error_certainty_diagnostic_code_and_structural_counts_only
    forbidden_output: response_values_headers_url_model_uids_locator_request_identity_sdk_repr_or_credential
    raw_response_persistence: forbidden
  document_validation:
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    current_state_keys: 8_consistent
    design_numbered_sections: 25
    state_and_design_fences: 6_and_124_balanced
    private_key_bearer_jwt_or_credential_url_shapes: 0
    target_docs_diff_check: passed_line_ending_warnings_only
  route_activation: forbidden_until_strict_schema_success
  flags_and_facades: remain_off_and_unregistered
  next_action:
    diagnose_via: provider_server_evidence_or_explicit_approval_for_the_documented_single_request_redacted_shape_plan
    retry_before_approval: forbidden

wp_103_redacted_raw_shape_diagnostic_attempt:
  recorded_at: 2026-07-22T16:43:37+08:00
  status: pre_dispatch_harness_failure_no_provider_request
  design_version: 1.9.13
  authorization:
    explicit_single_request_redacted_raw_shape: granted
    route_activation: forbidden
    harness_execution_limit: 1
    authorization_execution_consumed: true
  preflight:
    passed: true
    candidate_route_count: 1
    active_route_count: 0
    active_slot_count: 0
    candidate_binding_valid_count: 1
    active_legacy_writer_count: 1
    credential_nonempty_count: 1
    endpoint_shape_valid_count: 1
    route_model_match_count: 1
    root_flag_true_count: 0
    secondary_flag_true_count: 0
    caller_count: 0
    credential_endpoint_and_model_values_output: false
    credential_endpoint_and_model_values_persisted: false
  static_harness_audit:
    ast_parse_count: 1
    raw_provider_call_site_count: 1
    provider_call_inside_loop_count: 0
    max_retries_zero_count: 1
    activation_call_count: 0
    file_write_call_count: 0
    output_call_count: 1_whitelisted_emitter_only
    sensitive_literal_count: 0
    preexisting_bytecode_count: 0
  execution:
    harness_execution_count: 1
    sent_provider_requests: 0
    idempotency_identity_generated: false
    sdk_retry_count: 0
    gateway_retry_count: 0
    operator_retry_count: 0
    error_code: configuration_invalid
    dispatch_certainty: not_sent
    diagnostic_code: none
    strict_schema_success_evidence: absent
    raw_shape_counts: all_zero_no_response_obtained
    transport_http_success_count: 0
    root_cause: synchronous_django_orm_called_directly_inside_async_harness_before_provider_dispatch
    retry_after_failure: forbidden_not_performed
  safety:
    response_or_header_value_output: false
    url_model_uid_locator_or_request_identity_output: false
    sdk_repr_or_exception_text_output: false
    credential_value_output: false
    raw_response_persisted: false
    sensitive_value_output_count: 0
  cleanup:
    temporary_harness_removed: true
    matching_bytecode_removed_or_absent: true
  synchronous_postflight:
    query_success_count: 1
    candidate_route_count: 1
    active_route_count: 0
    active_slot_count: 0
    route_activation_count: 0
    root_flag_true_count: 0
    secondary_flag_true_count: 0
    caller_count: 0
  validation:
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    current_state_keys: 8_consistent
    design_structure: 25_numbered_sections_unique_20_5_and_124_balanced_fences
    state_fences: 6_balanced
    private_key_bearer_jwt_credential_url_or_nul_shapes: 0
    target_docs_diff_check: passed_line_ending_warnings_only
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    temporary_harness_and_bytecode_count: 0
  next_action:
    current_authorization_reusable: false
    diagnose_via: provider_server_evidence_or_fresh_explicit_approval_after_offline_async_bridge_correction
    retry_or_activation_before_new_evidence_and_approval: forbidden

wp_103_offline_diagnostic_harness_correction:
  recorded_at: 2026-07-22T17:34:54+08:00
  status: offline_audit_passed_waiting_for_provider_evidence_or_fresh_explicit_approval
  design_version: 1.9.14
  scope: ephemeral_offline_only_harness_sync_async_boundary_correction_and_zero_network_self_test
  product_files_changed: false
  provider_requests: 0
  idempotency_identity_generated: false
  route_activation_performed: false
  credential_source_or_raw_provider_response_read: false
  corrected_boundary:
    django_setup_preflight_and_postflight: synchronous
    async_scope: one_injected_synthetic_raw_call_only
    production_client_construction_or_execution_mode: absent
    default_without_offline_flag: fail_closed_exit_2_zero_output
  static_audit:
    ast_parse_count: 1
    raw_provider_call_site_count: 1
    provider_call_inside_loop_count: 0
    async_orm_reference_count: 0
    max_retries_zero_count: 1
    activation_import_or_call_count: 0
    file_write_shape_count: 0
    real_client_construction_count: 0
    url_literal_count: 0
    socket_guard_count: 2
  offline_self_test:
    final_pass_count: 1
    fake_provider_call_count: 1
    sent_provider_requests: 0
    non_loopback_network_connect_count: 0
    error_code: none
    dispatch_certainty: not_sent
    diagnostic_code: offline_self_test_passed
    synthetic_choices_message_content_shape_counts: all_one
    local_sqlite_route_table_available_count: 0
    local_database_migration_or_write_count: 0
    production_route_state_claimed_from_local_sqlite: false
    production_route_state_source: prior_independent_synchronous_postflight_unchanged_by_zero_mutation_run
    root_secondary_caller_and_facade_count: 0
  offline_only_debug_failures:
    count: 3
    fixed_causes: project_root_import_path_local_sqlite_table_absence_and_windows_asyncio_loopback_self_pipe_guard
    provider_request_network_database_write_or_product_side_effect_count: 0
    used_as_passing_evidence: false
  cleanup:
    temporary_harness_count: 0
    matching_bytecode_count: 0
  validation:
    state_yaml_blocks: 2_parsed
    design_yaml_blocks: 3_parsed
    current_state_keys: 8_consistent_and_owner_matched
    design_structure: 25_numbered_sections_unique_20_5_and_124_balanced_fences
    state_fences: 6_balanced
    private_key_bearer_jwt_credential_url_nul_or_sub_shapes: 0
    target_docs_diff_check: passed_line_ending_warnings_only
    django_system_check_default: passed_zero_issues
    django_system_check_local: passed_zero_issues
    migration_check: passed_no_changes_detected
    final_git_status_entries: 64
    final_svn_status_entries: 80
  next_action:
    offline_bridge_correction_complete: true
    diagnose_via: provider_server_evidence_or_fresh_explicit_single_request_approval
    retry_or_activation_before_new_evidence_and_approval: forbidden

wp_103_fresh_redacted_raw_shape_diagnostic:
  recorded_at: 2026-07-22T19:03:02+08:00
  status: strict_schema_provider_evidence_passed_route_not_activated
  design_version: 1.9.15
  authorization:
    explicit_single_request_redacted_raw_shape: granted
    route_activation: forbidden
    authorization_execution_consumed: true
    rerun_performed: false
  preflight:
    mysql_candidate_active_and_slot_counts: 1_0_0
    sqlite_active_and_ready_writer_counts: 1_1
    route_secret_binding_endpoint_route_model_and_capability_counts: 1_1_1_1
    root_secondary_caller_and_facade_count: 0
    passed: true
  static_harness_audit:
    ast_parse_count: 1
    raw_provider_call_site_count: 1
    provider_call_inside_loop_count: 0
    async_orm_reference_count: 0
    real_client_construction_count: 1
    max_retries_zero_count: 1
    activation_import_or_call_count: 0
    file_write_url_sensitive_literal_raw_parse_and_retry_loop_count: 0
    output_print_count: 1_whitelisted_emitter_only
    default_without_approved_flag: fail_closed_exit_2_zero_output
  execution:
    harness_execution_count: 1
    idempotency_identity_generated: true_not_output_or_persisted
    provider_call_count: 1
    provider_response_count: 1
    sdk_gateway_and_operator_retry_count: 0
    error_code: none
    dispatch_certainty: accepted
    diagnostic_code: none
    transport_http_success_count: 1
    response_body_size_within_limit_count: 1
    raw_json_parse_and_root_mapping_counts: 1_1
    raw_error_key_count: 0
    raw_choices_key_list_cardinality_and_item_mapping_counts: 1_1_1_1
    raw_message_key_and_mapping_counts: 1_1
    raw_content_key_string_null_list_and_mapping_counts: 1_1_0_0_0
    strict_schema_success_count: 1
  safety:
    raw_response_persisted_count: 0
    sensitive_value_output_count: 0
    response_header_url_model_uid_locator_request_identity_sdk_repr_or_credential_output: false
    route_activation_performed: false
    product_file_or_database_write_count: 0
  preflight_helper_failures:
    count: 5
    causes: mysql_legacy_compat_columns_absent_secretref_value_unavailable_wrong_mysql_config_source_and_two_shell_quote_parse_failures
    provider_request_identity_database_write_or_product_side_effect_count: 0
    used_as_passing_evidence: false
  postflight:
    harness_candidate_active_slot_and_activation_counts: 1_0_0_0
    independent_candidate_active_slot_and_activation_counts: 1_0_0_0
    sqlite_active_writer_count: 1
    root_secondary_caller_and_facade_count: 0
  cleanup:
    temporary_harness_count: 0
    matching_bytecode_count: 0
  regression:
    provider_adapter_tests: 15_passed
    gateway_and_adapter_tests: 29_passed
    django_system_check_default_and_local: passed_zero_issues
    migration_check: passed_no_changes_detected
  next_action:
    further_provider_request_required: false
    explicit_route_activation_approval_required: true
    activation_actor_required: true
    facade_or_flag_enablement_before_activation_approval: forbidden

wp_103_activation_authorization_checkpoint:
  recorded_at: 2026-07-23T10:47:03+08:00
  status: waiting_for_explicit_route_activation_approval_and_actor
  recovery:
    state_file_utf8_lines_read: 2568
    design_ssot_utf8_lines_read: 3947
    design_read_method: dotnet_read_all_lines_to_true_eof
    truncated_ranges_reread_in_smaller_chunks: true
    repository_agents_files: 0
    git_status_entries: 64
    svn_status_entries: 80
  activation_contract_review:
    service: apps.ai_orchestration.activation.activate_model_route
    actor_requirement: persisted_django_user_on_target_database
    audit_field: LLMModelRoute.activated_by
    evidence_match: endpoint_alias_capability_version_capability_hash_registered_provider_and_explicit_smoke_true
    activation_network_calls: 0_by_contract
    activation_secret_resolution: 0_by_contract
    activation_facade_or_flag_changes: 0_by_contract
  authorization:
    route_activation_explicitly_approved: true
    activation_actor_specified: false
    activation_actor_input: placeholder_not_a_username
    prior_single_request_diagnostic_authorization_reusable: false
  mutations:
    route_activation_performed: false
    database_writes: 0
    product_files_changed: false
    provider_requests: 0
    credential_sources_read: false
    credential_values_output_or_persisted: false
  validation:
    state_and_design_yaml_blocks: 2_3_parsed
    current_state_keys: 8_consistent
    design_numbered_sections: 25
    state_and_design_fence_markers: 6_124_balanced
    private_key_bearer_credential_url_jwt_and_nul_shapes: 0
    target_docs_diff_check: passed_line_ending_warnings_only
    first_yaml_helper_failure: chinese_section_title_literal_encoding_false_negative
    corrected_ascii_section_boundary_check: passed_unique
    second_yaml_helper_failure: activation_checkpoint_child_indentation_after_timestamp_patch
    corrected_child_indentation_check: passed_final_reparse
    third_yaml_helper_failure: assumed_activation_checkpoint_in_first_state_yaml_block
    corrected_top_level_block_selection: passed
  next_action:
    require_user_to_explicitly_approve_existing_candidate_route_activation: false
    require_user_to_identify_auditable_persisted_actor: true
    until_then: keep_candidate_active_slot_empty_facades_unregistered_and_all_flags_off

wp_103_production_activation_gate_completion:
  recorded_at: 2026-07-23T11:04:53+08:00
  design_version: 1.9.16
  status: done
  authorization:
    existing_candidate_route_activation: explicitly_approved
    requested_actor: admin
    actor_selection_or_guessing_performed: false
  recovery_and_preflight:
    initial_mysql_connection_refused: true
    database_write_before_mysql_recovery: false
    mysql_started_from_existing_recorded_fixed_path: true
    mysql_listener_ready: true
    target_database_vendor: mysql
    actor_admin_persisted_active_and_same_database: true
    candidate_active_and_slot_counts_before: 1_0_0
    provider_registry_facade_secondary_callers_browser_and_root_flags_all_off: true
    credential_or_secretref_value_read: false
  activation:
    service: apps.ai_orchestration.activation.activate_model_route
    evidence: candidate_exact_endpoint_alias_capability_version_hash_provider_and_smoke_true
    transaction_committed: true
    candidate_active_and_slot_counts_after: 0_1_1
    activation_audit_count: 1
    activated_by_admin: true
    activated_at_persisted: true
    old_active_route_count_before: 0
    old_route_retirement_required: false
    provider_request_count: 0
    facade_or_flag_mutation_count: 0
  independent_postflight:
    target_database_mysql: true
    candidate_active_slot_and_admin_audit_counts: 0_1_1_1
    provider_registry_empty: true
    production_facades_unregistered: true
    secondary_flag_false_and_caller_allowlist_empty: true
    browser_production_caller_off: true
    all_platform_root_flags_off: true
  validation:
    django_system_check: passed_zero_issues
    activation_rollout_and_browser_caller_tests: 3_passed
    provider_requests_during_activation_and_validation: 0
    test_database: existing_isolated_mysql_test_database_preserved
    product_code_or_migration_changes: none
    credential_values_output_or_persisted: false
  completion:
    wp_103: done
    next_ready_wp: WP-201
    wp_201_implementation_started_this_turn: false
    production_facade_or_flag_enablement_authorized: false

wp_103_vcs:
  svn: not_committed_network_deferred
  git: not_committed
  synchronized: false
  final_git_status_entries: 64
  final_svn_status_entries: 80
  final_checked_at: 2026-07-23T11:10:36+08:00
wp_201_vcs:
  svn: not_committed_network_deferred
  git: not_committed
  synchronized: false
  final_git_status_entries: 64
  final_svn_status_entries: 80
  final_checked_at: 2026-07-25T14:32:04+08:00
golden_baseline:
  bundle_version: 1.0.0
  manifest_sha256: d9e773e450718711e53d7e5fb7b6732ea8e81680f85849e58b5d5856b745d793
  manifest_files: 18
  cassettes: 3
  security_cases: 27
  web_states: 8
  web_edges: 10
  contract_tests: 8_passed
  combined_regression_tests: 48_passed
  report: docs/baselines/WP-001_GOLDEN_BASELINE.md
svn:
  primary: true
  env_ignored: true
  context_docs_scheduled_add: true
  committed: false
  commit_deferred_by_user: true
  defer_reason: corporate_network_proxy_unavailable
  last_attempt: timed_out_no_revision
  working_copy_lock_cleaned: true
git:
  mirror_enabled: true
  branch: main
  context_docs_tracked: true
  design_checkpoint_commit: 9c528c9
  wp_002_commit: 9e28eaa
  committed: true
  remote_push: passed_direct_without_persistent_proxy_change
  remote_ref: origin/main
  remote_sync_verified: true
  remote_sync_scope: through_wp_001_completion_status
  wp_001_commit: 3d191e7
  wp_001_remote_sync: passed
portal:
  http: reachable
  https_443: refused
  secure_context: false
  real_credential_submitted: false
```

---

## 5. 会话交接记录

### 2026-08-04 / Git `all_dev` 分支代码快照

- 按用户明确指令从`main`当前提交基线创建并切换到新分支`all_dev`，提交说明固定为`AI全链路开发`；WP-202状态和唯一下一动作`WP-202_action_10_capability_capacity_rollout_acceptance`不变。
- 本次快照纳入当前项目源码、配置示例、migrations、测试、前端源码、requirements及双SSOT/runbook；排除credential/local environment、运行日志、`db.sqlite3`、下载物、备份、IDE/agent元数据、空临时文件与非代码二进制资产。不读取`.env`或任何credential value，不使用`git add -A`扩大范围。
- 分支创建和提交只影响Git；不执行SVN add/commit/switch/update，也不删除或清理被排除的工作树资产。提交后以staged diff、敏感形态、分支/commit metadata及Git/SVN状态只读复核作为证据。

### 2026-08-04 / WP-202 action 9 完成：独立门闩、safe search、AIRun trace 与 rollout 控制面

- 按恢复协议从`WP-202_action_9_flags_rollout_search_surface`续接；本逻辑轮次已完整读取双SSOT至EOF，开工与收尾Git/SVN均为66/82项且零冲突。所有既有修改和未跟踪内容继续作为用户资产保护；未执行add、commit、push、revert、cleanup、删除、登记或工作树重置，也未重复已通过的环境探测。
- 新增严格且默认关闭的`QDRANT_PROJECTION_V1_WRITE`与`HYBRID_RETRIEVAL_V2_READ`二级门闩、E010/E011安全配置检查及只报告配置态的health latches。projection handler只通过显式函数在root+write同时开启时注册；默认不在import/AppConfig/startup构造provider、读取credential或领取pending event。
- 新增`POST /api/knowledge/search/`严格闭集请求面：flag关闭在认证/body/runtime前固定404，未认证在body前固定401，跨项目在runtime/provider前固定403，默认未注册runtime固定503。获准请求先写受控query ArtifactManifest，再创建`query_planning`单stage零LLM/tool AIRun，执行vector retrieval后从MySQL重验Project/source/artifact/revision/chunk/current/ready/ACL并生成RetrievalTrace和受控trace artifact；响应只含安全UID/hash/count/rank/score/title/path/snippet/citation，不含point、payload、ACL principal、physical collection、endpoint/fingerprint、provider raw或异常原文。授权/current/status竞态整次fail closed并保留固定failed trace。
- 扩展WP-303内部seam到最多80个已授权、text-free RRF候选，保持公开retrieval最多20且内部不调用reranker。新增provider-neutral rollout port/controller及两个默认dry-run命令，覆盖backfill/shadow/cutover/rollback/retire；apply必须显式actor/reason/expected compatibility/expected alias/exact physical target，cutover/rollback要求read/write二级门闩关闭、in-flight和drift为0、IDF/golden/shadow通过并执行一次CAS alias switch，rollback旧collection须先catch-up，retire须至少7天/一次演练/非alias target。默认runtime为None，未执行真实apply或自动collection清理。
- 最终Action 9定向15/15、受影响矩阵115/115、Qdrant/projection相关117通过/1个既有条件跳过；默认/本地Django check零问题、local migration drift为No changes，最后3个改动文件py_compile通过。真实Qdrant/Ollama/reranker/socket/network调用、alias mutation、rollout/retention apply、credential source读取均为0；没有创建migration/`knowledge.0003`，所有root/secondary flags和production runtime继续关闭。
- `WP-202`保持`IN_PROGRESS`且参数探测仍未开始；唯一下一动作切换为`WP-202_action_10_capability_capacity_rollout_acceptance`，执行第18.12节完整专项、真实MySQL、受控synthetic Qdrant/Ollama capability、容量/回填/rollback与受影响回归。Action 10验收不等于生产flag activation，任何真实rollout仍需操作员另行授权。

### 2026-08-04 / WP-202 action 8 完成：filtered retrieval、MySQL 再授权、RRF 与可选 reranker

- 按恢复协议从`WP-202_action_8_filtered_retrieval`续接；本逻辑轮次已完整读取双SSOT至EOF并确认无`AGENTS.md`，开工Git/SVN为66/82项且零冲突。全部既有修改与未跟踪内容继续作为用户资产保护；未执行add、commit、push、revert、cleanup、删除或工作树重置，也未重复Neo4j/Ollama/Qdrant/Atlassian/scanner等已通过环境探测。
- 新增provider-neutral filtered reader、closed `RetrievalScope`和二次授权payload allowlist，并在typed SDK reader中固定stable alias、dense/lexical named vector、每路最多240、`with_vectors=false`和exact payload include。mandatory ACL filter不可放宽，scope只能追加outer `must`；业务边界不接受自由Qdrant filter，返回payload不含text/title/path/ACL arrays，reader不具备admin/collection mutation能力。
- 新增`VectorRetrievalService`：事务内调用在任何provider动作前拒绝；dense与lexical两路在事务外并发并共用同一mandatory filter/scope，至少一路成功后以单次bounded `select_related`查询对Chunk/Revision/Artifact/Source/Project、current/ready/active、point mapping、compatibility、search/projection hash及authoritative deny-first ACL逐项重验。每模态只对授权候选取top60再RRF；可选reranker只处理授权RRF top80，成功取top20，未注册或任一closed failure完整回落RRF并显式标记degraded；双路失败固定`retrieval_unavailable`且不做MySQL语义fallback。结果/trace只保留UID、hash、rank/score、count、latency和闭集code，不含query/正文/ACL principal/Qdrant payload/vector/provider raw/endpoint/header/exception/credential。
- 最终Action 8定向12/12、Qdrant client+filtered retrieval 25/25、action 3～8相关离线矩阵115/115；默认/本地Django check零问题、local migration drift为No changes、5文件py_compile通过，目标文件NUL/trailing/超过100字符均为0，核心模块socket/http/settings/logging import为0，实际`query_points`只存在于SDK reader。全部SDK query证据均为注入AsyncMock；真实Qdrant/Ollama/reranker/socket/network调用为0，未读取credential source或真实业务文档，未启动服务、修改alias、migration/schema/settings/flags/business API或执行retention apply。
- 状态头与设计20.5当前checkpoint前缀分别解析并核对7个关键状态键一致，Action 8状态块在两份SSOT中一致。设计20.5后部一条既有WP-103历史记录仍有未闭合quoted scalar，导致整块历史YAML无法一次性解析；该行不属于Action 8且为保护已有资产未改写，本轮未把整块解析误报为通过。
- `WP-202`保持`IN_PROGRESS`且参数探测仍未开始；唯一下一动作切换为`WP-202_action_9_flags_rollout_search_surface`，实现独立read/write flags、backfill/shadow/cutover/rollback command、safe search API/AIRun trace和WP-303 seam，所有flags仍默认关闭，不执行真实rollout/retention apply，也不在action 10前启动或探测真实Qdrant/Ollama/reranker。

### 2026-08-04 / WP-202 action 7 完成：deterministic Projection handlers、exact delete 与九类 reconciliation

- 按恢复协议从`WP-202_action_7_projection_handler`续接；本逻辑轮次此前已完整读取双SSOT并检查开工Git/SVN为66/82项，全部既有修改和未跟踪内容继续作为用户资产保护。未执行add、commit、push、revert、cleanup、删除或工作树重置，也未重复已通过的Neo4j/Ollama/Atlassian/scanner等环境探测。
- 新增`apps.knowledge.projections.qdrant`：定义不创建SDK client的exact-point write port与deterministic内存fake，三个handler只通过显式registry注入且无import/startup全局注册。Revision handler在短事务内按Artifact→Revision锁序重读authoritative graph并CAS到`indexing`，事务提交后才以64-point batch、最多16项dense子批执行fake embedding/sparse/Qdrant；从exact retrieve校验完整Chunk/Project、payload/vector hash并跳过已完成point，同Chunk旧hash重算，不同Chunk/Project point ID固定永久collision。写入先`staged/is_current=false/wait=true`并写后retrieve verify，再重读authoritative current/status/ACL，把新Revision ready/current后更新同Artifact其余point，最后短事务复核immutable chunk set并CAS到`ready`；handler返回后仍由既有dispatcher ack。
- 固定retryable/permanent闭集到既有dispatcher错误类型；timeout/unknown write/delete先retrieve/verify再决定重试，最后一次retry或permanent失败只保存fixed code与SHA-256 digest并把所属Revision标`degraded`。`degraded→indexing`只接受显式dead-letter requeue或已有前序event的新reconciliation event。所有fake/provider调用均有DB transaction-outside guard；测试覆盖最后一次失败、显式requeue恢复、authoritative title变化不误CAS ready和ack前重复执行不重复embedding。
- 新增闭合的`knowledge.artifact_projection_changed`事务内producer/handler及`knowledge.qdrant_points_delete` producer/handler。Artifact payload不含ACL entries、正文或locator，handler不信任payload状态而重读DB，tombstone使所有point tombstoned/false，restore只有新event才恢复ready/current；delete每批只接受最多256个排序Chunk UID，逐点派生/retrieve/full identity检查后exact ID delete、`wait=true`和absent verify，代码中没有filter delete、collection clear或数据库整数point identity。
- 新增独立`qdrant_reconciliation`，不扩写既有generic `ProjectionDriftType`；只读check覆盖`missing_point/unexpected_point/payload_mismatch/vector_mismatch/current_mismatch/acl_mismatch/staged_orphan/alias_mismatch/point_id_collision`，repair必须位于调用方事务并且只调用既有Outbox enqueue生成标准revision/change/delete event，相同causation/plan幂等、不同plan冲突，alias/collision要求operator处理且不直接写Qdrant或打开flag。Point payload ordinal同时收紧为与immutable Chunk一致的zero-based non-negative值，无migration。
- action定向11/11；Projection handler/dispatcher/Outbox/generic reconciliation/ingestion persistence/retrieval contracts/Qdrant client/dense/lexical窄回归215通过/2个既有条件跳过；默认与local Django check零问题、local migration drift为No changes、6文件py_compile和目标文件NUL/trailing/超过120字符/敏感赋值/credential URL/Bearer扫描均为0。完整knowledge共378项，其中358通过/5个条件跳过，既有hierarchical chunker词表工件缺失仍按原门禁产生15项capability mismatch；未联网补取或放宽门禁。
- 完整knowledge回归暴露action 6的SDK构造参数会在后台隐式尝试一次本机server compatibility请求并产生unable warning；该尝试失败、目标仅loopback且`api_key=None`，没有读取/发送credential或启动服务。现已把构造边界改为`check_compatibility=false`，能力核对只在显式inspect/init发生，并以mocked compatibility method复验Qdrant client 14/14，后续窄回归无warning。除此之外真实Qdrant/Ollama/reranker调用、alias mutation、live collection apply、真实业务文档/credential source读取、retention apply均为0。
- `WP-202`保持`IN_PROGRESS`且参数探测仍未开始；action 8成为唯一下一动作，只实现mandatory-filtered dense+sparse read、MySQL二次授权、授权后RRF、可选reranker和显式degraded trace。不得开放业务search API、连接真实服务、启用root/read/write flag、生成`knowledge.0003`或执行retention apply。

### 2026-08-04 / WP-202 action 6 完成：锁定 Qdrant SDK、typed collection/filter 与 dry-run init/check

- 按恢复协议用UTF-8读取双SSOT至EOF，随后检查开工Git/SVN为65/81项；未发现`AGENTS.md`。全部既有修改与未跟踪内容继续按用户资产保护，未执行add、commit、push、revert、cleanup或工作树重置，也未重复Neo4j/Ollama/Qdrant/Atlassian/scanner等已完成环境探测。
- 锁定`qdrant-client 1.18.0`及本次新增的`grpcio 1.83.0`、`h2 4.4.1`、`hpack 4.2.0`、`hyperframe 6.1.0`。PyPI元数据确认direct为Apache-2.0、Python>=3.10且支持3.11，新增传递依赖为Apache-2.0/MIT；OSV对5个exact版本均返回0个已知漏洞，direct wheel SHA-256已仅作为审计摘要记录，`pip check`无broken requirements。
- 新增`apps.knowledge.retrieval.qdrant`：运行时exact SDK version gate、loopback HTTP/allowlisted non-loopback HTTPS受信endpoint、redacted admin-only client、dense 1024/Cosine与lexical sparse typed config、23个exact keyword/bool/integer/datetime payload indexes、provider-neutral mandatory ACL filter到SDK typed model的逐结构序列化、physical collection和stable alias expected-target检查。admin类型没有业务search surface，init只创建physical collection/index且永不创建、更新或删除alias。
- 新增`initialize_knowledge_vector_collection`命令：默认完全离线dry-run；`--check`只读，`--apply`必须同时提供safe actor/reason、expected compatibility hash和expected alias target。live模式只从固定环境变量即时读取endpoint/可选credential且普通输出不含值、path或raw response；本轮没有执行live check/apply。实际默认dry-run通过，输出23个index和`alias_mutations=0`。
- 定向首次14项中13项通过，唯一失败是测试预填typed canonical config SHA-256错误，逐字段golden已通过；将测试常量校正为实际canonical bytes hash后14/14。action 3～6加knowledge contracts合并118/118，默认/本地Django check零问题、local migration drift无变化、3文件py_compile、target diff check与4文件NUL/trailing/line-length检查通过。一次只读敏感正则扫描因PowerShell引号解析失败且无匹配输出/副作用，随后计数式扫描和safe-term人工可见面通过。
- 本动作只对PyPI/OSV进行依赖元数据只读查询；没有启动、连接或探测Qdrant，没有Qdrant服务请求、collection live apply/check、alias mutation、数据库读写、credential source读取、真实业务文档、migration/schema/settings/flags/API/Outbox handler或retention apply。`WP-202`保持`IN_PROGRESS`，唯一下一动作是action 7，只以fake Qdrant/embedding实现Outbox projection/reconciliation。

### 2026-08-03 / WP-202 action 5 完成：完整 lexical-v1 tokenizer、IDF builder 与 sparse encoder

- 在action 3 primitives上完成Unicode 15.0.0 fail-closed binding、无标签document/query规范化、CJK unigram/bigram、ASCII identifier/components、其他Unicode L/N、oversize安全计数、post-hash frozen IDF builder以及document/query sparse encoder；synthetic Unicode binding只用于离线测试，不作为生产capability证据。
- 定向22/22，lexical/dense/retrieval与knowledge contracts合并104/104；默认/本地check、local migration drift、6文件py_compile和纯导入边界通过。既有hierarchical chunker的已验证词表工件仍缺失，因此未重跑、未联网补取或放宽门禁；未增加Qdrant依赖、migration/settings/flags/API/Outbox handler，也未连接任何服务。

### 2026-08-03 / WP-202 action 4 完成：dense 输入、Ollama 注入式 adapter、fake 与 cache

- 按恢复协议复核双 SSOT 与工作树保护摘要；开工和实现后 Git/SVN 均为65/81项、摘要一致且冲突为0，全部既有修改和未跟踪内容继续按用户资产保护，未执行add、commit、push、revert、cleanup或工作树重置，也未重复任何已通过的环境探测。
- 新增纯 provider-neutral dense contracts、cache service、deterministic fake和无默认HTTP client的Ollama adapter；document/query严格执行plain Unicode、无surrogate/NUL、LF/NFC与大小边界，golden固定exact model input UTF-8、input SHA-256、binary32 vector bytes/hash、dense compatibility hash与八字段cache key。query instruction只存在于dense model input，canonical query单独保留给action 5 lexical输入。
- Ollama wire固定为单次ordered `POST /api/embed`、model/input/truncate=false/keep_alive=30m；endpoint仅允许loopback HTTP或显式allowlist的非loopback HTTPS，拒绝userinfo/path/query/fragment并禁redirect。batch默认16、合法1～32且不隐式逐条拆分；timeout为5/10/120/5秒、单batch硬截止180秒、总attempts=3，只重试connect/read timeout与408/429/502/503/504。合法ASCII十进制0～2秒`Retry-After`覆盖对应0.25/1.0秒本地回退，非法/缺失值回退且无jitter。
- response只读取`embeddings`并忽略额外timing；严格验证ordered count、每项恰1024个非bool plain JSON number、输入和binary32均finite、L2 norm大于0，以little-endian 4-byte binary32串联SHA-256。成功cache value只有vector binary/hash、created/expiry与dense compatibility hash，最多7天；完整hit不调用transport，failure不负缓存，cache不可用只损失性能。普通error/repr仅固定11值code、安全digest及必要attempt/count，不带endpoint、body、header、异常原文、输入或vector。
- test-first首次运行只确认缺失action 4导出；实现后定向20/20、action 3+4受影响合并97/97、默认/本地Django check零问题、local migration drift无变化、6个Python文件py_compile和5个生产模块AST边界均通过。文档同步后的收尾复跑中，既有hierarchical chunker依赖的已校验本机tokenizer词表缓存已不存在，原有fail-closed门禁使其15项报告capability mismatch；action 4未改chunker/tiktoken文件，随后action 4定向20/20及不依赖该工件的contracts/retrieval/dense合并82/82再次通过。未联网补取词表、未放宽门禁或把该波动伪装成全绿。所有action 4测试使用注入transport和synthetic fixture，真实provider/network请求、数据库读写、真实文档、凭证读取、scanner smoke、flag变更与retention apply均为0。
- `WP-202`保持`IN_PROGRESS`且参数探测仍未开始；唯一下一动作切换为`WP-202_action_5_lexical_encoder`，只实现完整`lexical-v1` tokenizer/encoder、Unicode gate、frozen IDF与exact/collision golden，不连接Qdrant或任何真实服务。

### 2026-08-03 / WP-202 action 3 完成：纯检索契约、ACL/RRF 与 lexical exact/collision golden

- 按恢复协议完整载入双 SSOT，并以开工 Git/SVN 65/81 项和零冲突为保护基线；全部既有修改及未跟踪内容继续按用户资产保护，未执行 add、commit、push、revert、cleanup 或工作树重置。
- 新增三个零 Django model/Qdrant SDK/network/settings/logging 依赖的纯检索模块和一份 synthetic golden：固定8类闭集、`chunk-sha256-uuid8-v1`逐字节派生、注入mapper collision fail-closed、strict compatibility hash/physical name、37字段closed payload及自校验projection hash、Project隔离principal hash和必须含Project/everyone的deny-first mandatory filter。
- 固定`lexical-v1`的frozen IDF snapshot、SHA-256 prefix uint32 big-endian index、BM25 document/query权重、`math.fsum`碰撞合并和仅一次little-endian binary32 round；exact文本的6个index、snapshot hash、document/query权重以及注入碰撞golden均逐字节通过。RRF只接受MySQL授权后每路最多60项，固定1-based rank、k=60和score→best rank→Chunk UID tie-break；未实现完整tokenizer/encoder，它仍属于action 5。
- action定向36/36、既有knowledge contracts与hierarchical chunker合并77/77通过；默认/本地Django check均零问题，local migration drift为No changes，5个受影响文件py_compile通过。首次用标准库runner合并Django测试因未初始化settings在类准备阶段报错，改用项目Django runner后77/77通过；默认migration drift虽返回No changes但因默认数据库不可用产生历史检查警告，local settings复验干净通过且没有数据库写入。
- 本动作没有新增Django model/schema/migration或依赖，没有修改settings、flags、API、Outbox handler，没有启动/探测/调用Qdrant、Ollama或reranker，没有重复scanner smoke，没有读取真实业务文档或凭证，所有flags保持关闭且retention apply为0。
- 唯一下一动作是`WP-202_action_4_dense_adapter`：实现provider-neutral dense request/result、Ollama adapter、deterministic fake、document/query input、cache key、固定timeout/retry及finite/binary32/dimension/vector hash；只允许注入transport的离线测试，禁止真实模型/网络调用及Qdrant依赖。

### 2026-08-03 / WP-202 action 2 完成：接受 DEC-019，固定 Embedding/Qdrant/混合向量检索精确契约

- 按恢复协议以 UTF-8 完整载入双 SSOT；开工 Git/SVN 为 65/81 项且冲突均为0，所有既有修改/未跟踪内容按用户资产保护。未执行add/commit/push/revert/cleanup或工作树重置。
- 设计升至1.11.0并接受`DEC-019`。第4.9节固定WP-202/WP-303边界、SHA-256→UUIDv8 point及full UID碰撞防御、compatibility physical+stable alias、closed payload、hashed-principal ACL deny优先和MySQL二次授权、dense exact wire/cache、`lexical-v1`冻结IDF/BM25 golden、RRF/可选reranker、Outbox staged-ready/batch/resume/reconciliation、ACL/current/tombstone/retention事件、独立read/write门闩和backfill/cutover/rollback。
- 第18.12节固定纯contracts、dense/lexical、ACL/filter、projection崩溃恢复、flags/API/trace、init/backfill/alias、真实capability/容量、MySQL/依赖/回归及安全专项门槛；第21.2.3节记录ADR，并同步第5.5、7、13.3、15.2/15.3/15.5、20.3/20.5和版本摘要。无需`knowledge.0003`，禁止给Chunk增加Qdrant point字段。
- 本动作只修改双SSOT；未改产品代码/测试/settings/flags/API/handler/schema，未安装依赖、生成/应用migration，未启动或探测Qdrant/Ollama/reranker，未运行产品测试、读取凭证或执行retention apply。
- 唯一下一动作是`WP-202_action_3_contracts`：纯closed sets/canonical hash、point/config/payload/ACL filter/RRF/lexical exact golden；继续零外部调用、零依赖/migration且全部flags关闭。

### 2026-08-03 / WP-202 action 1 完成：Embedding/Qdrant/混合检索静态边界盘点

- 按恢复协议完整载入状态文件与设计 SSOT，检查 Git/SVN 为 65/81 项且冲突均为 0；未发现 `AGENTS.md`。全部既有未提交目录、文档、配置、日志、数据库与本地产物均按用户资产保护，未执行 add/commit/push/revert/cleanup。
- 只读确认 `embeddings` 与 `retrieval` 各只有空包入口；没有 Qdrant client 依赖/import/settings、dense/lexical/reranker adapter、collection init/alias/backfill command、真实 Outbox handler/reconciler、projection task、`HYBRID_RETRIEVAL` secondary flag、search route 或 retrieval golden fixture。既有 `qdrant_retrieval` 根开关仍默认关闭。
- 可复用边界为 Project UUIDv7、64-hex deterministic Chunk UID、Artifact hashed-principal ACL/current revision、Revision reserved projection states、`knowledge.revision_chunks_ready` Outbox event、显式 handler/reconciler registry，以及已声明的 Ollama/httpx/numpy；最新 knowledge migration 为 0002，下一编号为 0003。本轮只读查看本地 migration 状态，没有运行 migration 或写数据库。
- 当前摘要设计尚不能唯一生成安全实现：Qdrant point mapping、collection/alias、dense/sparse exact wire、ACL allow/deny filter、current/ACL/tombstone 传播、Revision readiness、Outbox 幂等/reconciliation、独立读写门闩、RRF/reranker 降级、WP-202/WP-303 分界和回填/回滚仍需精确化。下一动作严格为 action 2 文档设计门，新增第 4.9/18.12/21.2.3 节并接受 `DEC-019`；在此之前禁止实现或外部探测。
- 本动作无产品代码、schema、migration、依赖、settings、feature flag、API、测试 fixture 或外部服务变更；未读取凭证，未连接 Qdrant/Ollama/reranker，未重复既有环境探测。

### 2026-08-03 / WP-201 action 10 scanner blocker 解除方案澄清：推荐本机 ClamAV + production-factory clean smoke

- 只读核对生产实现、验收测试和实时 Git/SVN；Git 65 条、SVN 81 条状态项继续全部保护，没有 add、commit、push、revert、cleanup 或工作树重置。未安装/下载软件、未启动服务、未执行 scanner smoke，未访问网络、业务服务、数据库、真实文档或凭证。
- 当前 Worker 的生产 factory 在显式调用时优先发现 PATH 或标准安装目录中的本机 `clamscan[.exe]` 并构造 `ClamAvScanner`；发现失败才回退 `WindowsAmsiScanner`。`WindowsDefenderScanner` 虽已实现，但未接入该 factory。当前实现不支持远程 `clamd`、Docker TCP scanner 或任意 scanner URL，因此只启动容器不能解除 blocker，除非另立 ADR 并增加 adapter/安全测试。
- 推荐解除路径是在实际 Worker 的受控 Windows 环境中，由管理员/IT 安装来源和完整性可验证的 ClamAV，使 `clamscan.exe` 位于 Worker PATH 或 `%ProgramFiles%\ClamAV`，并通过批准的在线或离线流程准备可用且足够新的签名库。不得在聊天或文档中传递代理/仓库凭证；网络仍受阻时应由 IT 离线交付安装包和签名数据库。
- 验收前需要一个窄幅测试修正：现有显式真实 clean smoke 硬编码 `WindowsAmsiScanner`，而生产 Worker 走 factory。选择 ClamAV 后应把 smoke 改为通过 `build_production_upload_security_registry()` 获取实际生产 scanner，再只扫描无敏感内容的 synthetic clean text；固定只输出 provider 类型/`CLEAN` 结论和测试计数，不输出 executable path、签名库路径、stdout/stderr 或原始内容。
- blocker 的解除证据固定为：生产 factory 确实选择 `ClamAvScanner`、synthetic clean verdict 为 `CLEAN`、timeout/unavailable/unknown 继续 fail closed、目标定向测试/默认 capability 矩阵/check/migration drift/py_compile 无新增失败。通过前 `WP-201` 保持 `VERIFYING`，全部 flags 关闭，不执行真实 retention apply，不推进 WP-202。
- 下一步需要用户明确选择并授权：优先方案是“允许在当前/指定 Worker 安装或由 IT 离线部署 ClamAV、准备签名库、修改上述一个验收测试并执行一次 synthetic clean smoke”；若只提供另一个已准备好的同构 Worker/CI 环境，也必须明确其是目标部署基线并允许在该环境执行同一 smoke。

### 2026-08-03 / WP-201 action 10 scanner blocker SSOT 一致性续接：无新授权，不重复探测

- 以 UTF-8 完整读取 3,447 行实施状态文件和 4,908 行设计 SSOT 到 EOF，随后检查实时 Git/SVN 状态；Git 为 65 条、SVN 为 81 条状态项。所有既有用户改动继续保护，没有 add、commit、push、revert、cleanup 或工作树重置。
- 权威续接点仍是 `WP-201_VERIFYING / WP-201_action_10_production_malware_scanner_acceptance`。没有新的可用签名库/provider、受控 scanner 环境或明确新授权；本次没有重复 ClamAV 下载/安装、Defender/AMSI/WinDefend、命令/目录/service 检查或 clean smoke，也没有网络、业务服务、真实文档、数据库或凭证访问。
- 设计第 4.8.14 节 action 10 仍误写为生产 MIME/parser/Worker/资源隔离“尚未实现/验收”，与 v1.10.11 的实现和门槛证据冲突；本次只把该摘要校正为已通过能力及唯一 scanner blocker，并把设计版本升至 v1.10.12。没有修改产品代码、Schema、migration、依赖或运行配置。
- 首个合并终检 helper 因 PowerShell 剥离 `python -c` 脚本内双引号而在读取文件前 `SyntaxError`，未作为证据且无副作用；改用只读标准输入后，状态/设计 YAML 2/3 块解析、7 个当前键一致、25 个编号章节、唯一 20.5、状态/设计 6/130 个成对 fence、陈旧摘要 0、v1.10.12 版本记录 1 均通过。目标 docs diff check 仅有既有 LF→CRLF 提示；文档-only 未重跑产品或环境矩阵。
- `production_malware_scanner_not_accepted` blocker 保持不变；root/read/write flags 继续关闭，不执行真实 retention apply，不推进 `WP-202`。下一动作仍是在具备可用签名库/provider 的受控环境中完成 production malware scanner clean smoke，且需要新的环境方案或明确授权。

### 2026-08-03 / WP-201 action 10 scanner blocker 只读复核：无新环境或授权，未重复尝试

- 按恢复协议完整读取本状态文件与设计 SSOT 到 EOF，并重新执行 Git/SVN 状态检查；当前 Git 为 65 条、SVN 为 81 条状态项。所有既有用户改动继续保护，没有 add、commit、push、revert、cleanup 或工作树重置。
- 仅做本机已安装能力的只读检查：`clamscan`/`clamdscan` 命令不存在，`MpCmdRun.exe` 不在 PATH，固定 ClamAV 安装目录不存在，`WinDefend` 为 `Stopped/Manual`。没有下载、安装、启动服务、调用网络/业务服务、读取真实文档或读取/输出凭证。
- 没有发现新的可行 scanner 环境/provider，也没有新的明确 scanner 授权；按 action 10 安全边界不重复此前 ClamAV 下载、Defender 启动、AMSI 或 clean smoke 尝试。`production_malware_scanner_not_accepted` blocker 保持不变。
- `WP-201` 继续保持 `VERIFYING`，root/read/write flags 继续关闭，不执行真实 retention apply，不推进 `WP-202`；下一动作仍是具备可用签名库/provider 的受控环境中的 production malware scanner clean smoke。

### 2026-07-27 / WP-201 action 10 production capability 部分验收：MIME/parser/Worker/隔离通过，scanner 阻塞

- 从双 SSOT 的 `WP-201_action_10_production_scanner_mime_parser_resource_isolation_acceptance` 恢复，先保护 Git/SVN 中全部既有改动；没有 add、commit、push、revert、cleanup，没有启用 root/read/write flags，也没有执行真实 retention `--apply`。
- 新增生产 MIME/OOXML detector：识别 PDF/PNG/JPEG、UTF-8 文本族、DOCX/XLSX；OOXML 对 entry 数、展开大小、压缩比、路径、大小写冲突/重复、链接、加密、宏、嵌入对象、危险后缀与 XML DTD/entity 做 fail-closed 校验，普通 ZIP 拒绝。capability factory 不在 import/check/health 时探测主机。
- 新增 ClamAV 与 AMSI fail-closed adapters；scanner 只接收有界 stdin/临时材料，丢弃第三方 stdout/stderr，不回显路径或原始错误。Defender CLI 退出码 2 已修正为 `unknown`，不再误报 malware。官方 ClamAV 安装两次均因 `0x80072efd` 失败且未安装；Defender clean smoke 不可判定，AMSI 初始化无 provider/context，获批启动 WinDefend 后仍 stopped/disabled，因此真实 scanner clean smoke 尚未通过。
- 新增 code-owned 隔离 parser runtime：使用 `python -I -B`、最小环境、随机受限目录、stdin 原文、禁网 audit hook 与 strict JSON envelope；父进程执行 wall-clock、CPU、RSS、Windows handle/Unix FD、输出、取消和 process-tree termination。生产 registry 覆盖 deterministic 文本 parser、pypdf、python-docx 与 read-only spreadsheet route，Docling 未安装时显式 unavailable 并只允许既定同格式 fallback。
- 新增完整 ingestion Worker 与 `knowledge.process_ingestion` Celery 接线，串联 claim、quarantine/security、永久 raw 复核、隔离 parse、parsed artifact、hierarchical chunk、batch persistence 和 current/Outbox/Job 原子完成；API 只在 transaction commit 后传递 job UID、expected version 和安全 worker ID，调度故障不向客户端泄漏 broker 错误。synthetic TXT E2E 最终为 `completed/succeeded`。
- 完整 knowledge 回归共 273 项，268 通过/5 个预期条件跳过；真实资源 smoke 的 wall/CPU/RSS/handle/output/cancellation 全通过；synthetic TXT/PDF/DOCX 隔离 parser 通过；API+capability 初始矩阵 19 通过/2 个显式 smoke 跳过。最终默认 capability 矩阵共 10 项，8 通过/2 个显式 smoke 跳过；11 个相关文件的尾随空白、超长行、NUL、非空敏感赋值、带凭证 URL 与私钥标记计数全部为 0。
- `WP-201` 保持 `VERIFYING`；MIME/parser/Worker/resource isolation 已解除 blocker，唯一 blocker 收敛为 `production_malware_scanner_not_accepted`。没有新的可行环境/网络方案或明确新授权时不重复 ClamAV 下载、Defender 启动或 AMSI smoke；WP-202 不得开始。

### 2026-07-27 / WP-201 action 10 部分验收收口：真实 MySQL 与 retention 通过，生产 capability 待实现

- 严格按恢复协议完整读取状态文件与设计 SSOT 到 EOF，随后取得实时 Git/SVN 清单并保护全部既有改动；没有重做已通过的安装搜索或外部能力探测，没有 VCS add/commit/push/revert/cleanup。
- 3306 未监听时只使用状态文件既有固定程序/配置路径启动 MySQL，未读取配置内容且未停止服务。首次真实 MySQL 三类合并测试为 upload/final 通过、dispatcher 失败且零 skip；根因是 claim 查询的共享 Project join 与无可用索引的全局 filesort 扩大 `SELECT FOR UPDATE` 锁范围，使第二 Worker 跳过全部候选。修复为只 join aggregate cursor 并清除独立 aggregate 间无契约的全局排序；dispatcher 单项 1/1、三类合并 3/3 通过，测试库均按 Django 生命周期销毁。
- 只读生产 capability 审计确认非测试代码只有 `MimeDetector/MalwareScanner/ParserAdapter/ParserExecutionGuard` protocol、immutable registry、limits 和 fail-closed seam；没有 production detector/scanner/parser adapter、ingestion Worker 或真正强制 wall-clock/CPU/memory/FD 隔离的实现。requirements 中已有的零散解析库不构成 capability；本轮未安装/下载依赖、未调用 scanner/parser、未读取真实文档或凭证。
- 新增 `apps.knowledge.ingestion.retention`、默认 dry-run 的 `knowledge_retention` 管理命令、4 项测试和 `docs/runbooks/WP201_INGESTION_RETENTION_RUNBOOK.md`。cleanup 只从单个 terminal job 派生 exact manifest，只允许 succeeded/cancelled；apply 需要 canonical job UID、kind、UTC cutoff、expected version、legal-hold clearance 和安全 approval ref。不接受/输出 storage key 或 manifest，不列目录、不递归删除、不改 MySQL evidence；本轮真实对象 apply 次数为 0。
- retention SQLite 4/4、真实 MySQL 4/4；dispatcher SQLite 模块 34 通过/1 个真实 MySQL 条件跳过；完整 knowledge 265 项为 262 通过/3 个真实 MySQL 条件跳过；default/local Django check、`No changes detected`、3 个新 Python 文件 py_compile、5 个 action/runbook 文件 trailing whitespace/长行/NUL 0/0/0，命令 help 发现通过。
- MySQL 与 retention blocker 已解除；`WP-201` 继续 `VERIFYING`，唯一 blocker/next action 是 production scanner/MIME/parser + ingestion Worker 的真实资源隔离实现与验收。全部 root/read/write flags 继续关闭，不推进 WP-202。

### 2026-07-25 / WP-201 action 9 完成：batch persistence、current/Outbox 原子提交与恢复对账

- 按 action 9 恢复点保护既有 Git/SVN 工作树；测试先行新增 `tests_ingestion_persistence.py`，首次运行按预期只因私有 `apps.knowledge.ingestion.persistence` 尚不存在而 import 失败，不作为通过证据。没有 add、commit、push、revert、cleanup 或既有资产修改。
- 新增私有 persistence boundary，只接受 exact `ParsedArtifactResult`、`ArtifactType.SOURCE_PARSED` manifest 与 `ChunkingResult`。ParsedDocument 先以 `model_dump(mode=json)` 进入受 128 MiB text + block metadata 上限约束的 canonical UTF-8 bytes，再逐字节复核 parsed manifest 的 project/type/content-type/hash/size；Revision UID、detected MIME 与 frozen normalizer/chunker/tokenizer/DLP identity 必须一致。
- batch 最多 500 条，在 artifact→revision→job 固定锁序和 active UUIDv4 lease/CAS 下，把 write-once parsed manifest、immutable Chunk 与 reference-only Job checkpoint/stats 同事务提交。checkpoint 只保存 manifest UID/hash、连续 offset/count 和 expected version；重放已经提交的完整 batch 时逐字段比较 UID/ordinal/path/parent/text/hash/token/locator/attributes/derived，完全相同才无版本递增地幂等返回，缺口、交叠、跨 revision、manifest 或 checkpoint/stats 漂移均固定 conflict。
- final 短事务重验 expected count、零基连续 ordinal、全部 deterministic UID、parent preorder 与 chunk-set hash；Revision 从 processing 置 `chunks_ready` 并 write-once 写 parser/normalizer/chunker/tokenizer/count/hash，artifact current 切到新 Revision且旧 Revision 原样保留。Job 在同一事务内依次走 `committed→projection_enqueued→completed`、置 `succeeded` 并清空 lease。
- final 只通过既有 caller-transaction enqueue 创建一个 target=`qdrant`、aggregate=`knowledge_revision`、event=`knowledge.revision_chunks_ready` 的 pending event，causation 为 Job UID；payload 仅含 project/artifact/revision UID、raw/profile/chunk-set hash、count 和处理版本，零正文/filename/title/URL/ACL/manifest/key/checkpoint，Neo4j event 为零。WP-102 既有模型/DB constraint 只接受 namespaced schema token，因此把原设计逻辑 `1.0` 一致性修正为 `knowledge-revision-chunks-ready/1.0`，未新增 migration。
- count/hash 错误、enqueue 异常，以及 Outbox 已插入但 Job projection ack 前的故障注入都证明 Revision/current/Outbox/Job 全部回滚。重复 final 只有在调用方使用当前完成版本且 durable state 精确一致时幂等；stale version 仍拒绝。只读 reconciliation 返回 fixed issue codes、persisted/expected count 与最长精确连续 prefix resume offset，覆盖 missing/extra/identity/manifest/checkpoint/current/event/job drift，不返回正文或 key。
- action 9 定向 18 项中 17 通过、1 个真实 MySQL 双 worker 条件跳过；contracts/models/state/upload/parser/chunker/manifest/storage/Outbox 受影响矩阵 182 项中 181 通过/1 跳过；完整 knowledge 246 项中 244 通过/2 个明确条件跳过。SQLite 只证明串行语义，未冒充真实 MySQL 并发验收。
- 默认/本地 Django check 均 0 issue，knowledge migration drift 为 `No changes detected`，2 文件 py_compile、trailing whitespace/NUL/超过 119 字符、网络/logging/Celery/on_commit/env/flag surface 与目标 diff check 均通过。没有真实 parser/scanner/storage/LLM/network、credential source、API、Celery、settings、migration/schema/dependency/flag 改动；全部 knowledge/upload/read/write flags 继续关闭。
- 设计升至 1.10.8，`WP-201` 保持 `IN_PROGRESS`。下一且唯一动作是 action 10 API/flags/权限/legacy compatibility，并执行第 18.11 节完整专项、真实 MySQL、受影响回归与 rollout/rollback 验收；本轮不提前开始。

### 2026-07-25 / WP-201 action 8 完成：hierarchical chunker 与 exact golden fixtures

- 按状态文件恢复到 action 8，先保护全部 Git/SVN 既有改动；已有测试和 fixture 停在 red 阶段，首次定向运行按预期仅因 `apps.knowledge.chunking.hierarchical` 尚不存在而 import 失败，不作为通过证据。
- 新增显式 frozen `HierarchicalChunkerConfig/TokenizerBinding/ChunkTextPolicyBinding` 与无全局生产实例的纯内存 chunker。Revision UID、exact `ParsedDocument`、processing profile、chunker/tokenizer/DLP version 均重新验证；未知或不匹配 capability 固定 fail closed，普通异常和策略原文不进入错误文本。
- `cl100k_base` 绑定严格要求已锁定的 tiktoken 0.12.0，special-token-looking 文本按普通文档编码。首次本机无词表缓存且沙箱网络拒绝；用户批准后只对官方公开词表做一次 HEAD 和一次缓存获取，无 credential/request body，随后 action 测试与产品切块路径均从本地 capability 离线执行。
- 语义切片保留 heading context、嵌套 list、测试步骤号/动作/预期、跨页 table header+row、code/comment/image caption locator 与 derived 属性；不可分割测试步骤超过 1,200 tokens 整体失败，不伪拆成成功。普通长文本先选结构/句子安全边界，再以可重放 token 边界切分；叶子目标上限 800、硬上限 1,200，同一长语义单元相邻叶子精确 overlap 80。
- 多叶语义单元先输出 80～150 token 的 deterministic extract parent summary，固定 `derived=true`、parent 先于 child、连续 ordinal、唯一结构路径；模块 AST 证明没有 LLM、Django model、事务、storage、日志或网络 surface。DLP 前 source hash 和 DLP 后 search hash/UID 分离，所有 UID 与 chunk-set hash 复用 action 3 canonical identity。
- exact golden fixture 固定 source/normalized/result SHA-256、9 个 chunk UID、chunk count、chunk-set hash 和 `[80,80,80,80,0,0,0]` 相邻 evidence overlap；另有中文+emoji 用例验证多字节 token 边界保持有效 Unicode、≤800 token 与精确 overlap。
- action 8 定向 15/15，parser/upload/state/contracts/models/storage 前序窄回归 99/99，完整 knowledge 228 项无失败（227 通过、1 个既有 SQLite/真实 MySQL 并发条件跳过）。默认/本地 Django check 均 0 issue，migration drift 为 `No changes detected`，2 文件 py_compile 和纯模块静态安全测试通过。
- 一次默认 MySQL 合并回归在创建测试库前因本机 `127.0.0.1:3306` connection refused 失败，没有执行或修改数据库；随后按既有本地测试策略在隔离 SQLite 全部通过。全工作树 `git diff --check` 仍只报告既有 `ElementManagerEnhanced.vue` EOF 空行，未替用户修改。
- action 8 不写 parsed manifest/Revision/Job/KnowledgeChunk/current/Outbox，不接 API、Celery、settings 或 flags，也未增加 migration/schema/dependency；全部 knowledge/upload/read/write flags 继续关闭。设计升至 1.10.7，`WP-201` 保持 `IN_PROGRESS`，下一且唯一动作是 action 9 batch persistence、current switch、Outbox 与 crash recovery/reconciliation。

### 2026-07-25 / WP-201 action 7 完成：parser registry、Docling 单跳 fallback 与 ParsedDocument

- 从状态文件指定的 action 7 恢复；双 SSOT 已在本逻辑轮次以 UTF-8 完整读取到 EOF，开工 Git/SVN 为 64/80 项且与 action 6 收尾一致。全部已有 UI、frontend、migration、日志、本地数据库、前序 WP、未跟踪目录和双文档改动继续作为用户资产保护；没有 add、commit、push、revert、cleanup、删除或工作树重置，也没有重复任何已通过环境探测。
- 测试先行新增 `tests_ingestion_parser_registry.py`；首次运行按预期只因私有 `apps.knowledge.ingestion.parser_registry` 尚不存在而 import 失败，该 red 阶段不作为通过证据。随后新增内部模块，不接 URL、serializer、Celery、settings、dependency 或 feature flag。
- ParserRegistry/Route/Binding/Limits/Context 均为显式注入的 frozen/versioned 值，模块不存在 production registry instance。registry 与 Revision frozen profile 的 parser registry/route policy version 必须精确匹配；route 只由服务端 detected MIME 与 OCR capability snapshot 决定，未知 MIME/capability/version 均固定 fail closed。
- orchestration 要求已保存且 processing 的 Revision，并逐字段重新验证 raw ArtifactManifest 的 project/type/hash/size/content type 与 Revision；先用既有 ArtifactStorageAdapter 完整性复核，再向 parser 只暴露拒绝无界 `read()`、不含 name/path/storage key 的有界 binary stream、frozen profile/context 和显式 input/output/block/page/wall-clock/CPU/memory/FD limit。执行 guard 在存储/解析前后以及 capability 内可检查取消/资源；数据库 transaction 内调用会在 parser 前固定拒绝。
- PDF/DOCX/XLSX primary 固定为名为 Docling 的注入 capability，只有 `unavailable/unsupported` 可进入配置的 pypdf/python-docx/read-only spreadsheet 同格式单跳；security/corrupt/encrypted/limit/cancel/MIME/schema/internal/unknown 均不 fallback。pypdf 输出没有非空文本时固定 `unsupported`，不得冒充 OCR；CSV/TXT/Markdown/JSON/YAML/HTML built-in route 禁止 fallback，PNG/JPEG 必须有与 processing profile 精确匹配的 OCR capability version。
- parser 返回值必须是 exact `ParsedDocument` 并重建验证 strict Schema、ordered graph、MIME 和 action limits；普通异常、raw response、正文和 path 不进入固定错误文本或模型。action 7 仅返回 frozen 内存 `ParsedArtifactResult` 和安全 parser name/version/fallback 标记，不写 parsed manifest、Revision/Job stage、current、chunks 或 Outbox，最终 `parsed`/`completed/succeeded` 仍属于 action 9 的恢复/提交路径。
- action 7 定向 17/17、parser+upload+状态机+contracts+模型+storage 合并窄回归 99/99、完整 knowledge 213 项无失败（212 通过、1 个既有 SQLite/真实 MySQL 并发条件跳过）。默认/本地 Django check 均 0 issue，migration drift 为 `No changes detected`，2 文件 py_compile、trailing whitespace/NUL/超过 119 字符、敏感形态、禁止 import/无界 read/path/事务/持久化写扫描均通过。
- 首个 NUL helper 因 `rg` 未启用 text mode 而拒绝匹配，首个合并敏感形态 helper 因 PowerShell 引号未闭合而解析失败；二者均只读、未输出命中且不作为证据，随后使用 `rg -a` 和拆分的安全正则全部通过。全程只读取 deterministic 测试 bytes，未安装/导入/探测真实 Docling 或调用真实 parser/storage/network，未读取 `.env`/凭证/真实上传正文，未增加 dependency/migration/schema/API/Celery/flag 或实现 chunker/batch/current/Outbox。
- 设计升至 1.10.6；`WP-201` 保持 `IN_PROGRESS`，下一且唯一动作推进到 action 8 hierarchical chunker 与 exact golden fixtures，继续排除 batch persistence/current/Outbox、业务 API、Celery task 和 feature flag 接线。
- 双文档终检确认状态/设计 2/3 个 YAML 可解析且 8 个当前键一致，设计保持 25 个编号章节、唯一第 20.5 节和状态/设计 6/130 个成对 fence；private-key/Bearer/JWT/credential URL/NUL 形态为 0，目标 docs diff check 仅有既有行尾转换提示。结束前 Git/SVN 仍为 64/80 项，全部开工既有用户资产保留，未执行 VCS 登记、提交、同步、回退或清理。

### 2026-07-25 / WP-201 action 6 完成：流式 quarantine、安全检查与幂等晋升

- 从状态文件指定的 action 6 恢复；开工 Git/SVN 仍为 64/80 项，与 action 5 收尾一致。全部既有 UI、frontend、migration、日志、本地数据库、前序 WP、未跟踪目录和双文档改动继续作为用户资产保护；没有 add、commit、push、revert、cleanup 或工作树重置，也没有重复 Neo4j、Ollama、Qdrant、Atlassian、门户、模型、真实 scanner/storage 等已通过环境探测。
- 测试先行新增 `tests_ingestion_upload_security.py`；首次运行按预期只因私有 `apps.knowledge.ingestion.upload_security` 尚不存在而 import 失败，该 red 阶段不作为通过证据。随后新增内部模块，不接 URL、serializer、Celery、settings、依赖或 feature flag。
- receipt 使用既有 ArtifactStorageAdapter，以固定 1 MiB chunk 和服务端实际计数写独立 quarantine alias；Content-Length 只用于读 body 前的过大早拒绝。空文件、超限、断流、backend 写后抛错和 DB 失败均安全失败并精确补偿本次 canonical object；无法确认删除时抛固定 compensation error，不扫描或递归清理目录。
- 原 filename 仅生成安全 display filename，不进入 storage key、Artifact/Revision identity 或普通 receipt。短事务验证已保存的 Project/active User，惰性复用每项目 `upload/manual_upload` Source；隐式 Artifact 使用 raw SHA-256 identity，Revision 使用 raw+frozen profile identity并在 Artifact 锁下分配序号。客户端 Idempotency-Key 只在内存处理并仅持久 SHA-256 digest，同 key/同 fingerprint 复用、不同 fingerprint 固定冲突且不回显输入。
- 显式 frozen registry 注入版本化 detector/scanner；能力只接收拒绝无界读取的受控 stream、安全 display filename 和 detected MIME。服务端 extension→MIME policy 覆盖 PDF/DOCX/XLSX/CSV/TXT/Markdown/HTML/JSON/YAML/PNG/JPEG，危险双扩展、宏/可执行格式、MIME mismatch、unsafe container 与 malware 均 fail closed；未注册、异常、unknown 或 policy mismatch 进入 retry_wait，数据库只保存固定 code/digest。
- clean 分支先在 artifact→revision→job 短事务写 detected MIME 与 `security_validated`，永久复制失败后可跳过 detector/scanner续跑；随后从已复核 quarantine stream 写 permanent ArtifactStorage，再校验 size/hash，最后在 matching lease/CAS 下 write-once 提交 raw manifest、Revision processing 与 Job raw_stored。raw commit 后才精确删除 quarantine；删除失败只返回 cleanup_required。永久对象写成后 Worker 被 supersede 的故障注入证明 stale Worker 无法写 Revision/Job，精确 orphan 留给 reconciliation。
- 定向测试 12/12、upload+状态机+模型+storage 合并窄回归 56/56、完整 knowledge 196 项无失败（195 通过、1 个既有 SQLite/MySQL 并发条件跳过）。默认/本地 Django check 均 0 issue，migration drift 为 `No changes detected`，2 个 action 文件 py_compile、trailing whitespace/NUL/超过 119 字符、禁止 import、无界 read、框架 upload 对象和本地 path call 扫描均通过。
- action 6 全程只读取受控内存测试 stream 并调用 deterministic fake storage/detector/scanner；没有处理真实外部上传、安装/探测 Docling/ClamAV/libmagic、访问真实对象存储/网络、读取凭证、实现 parser/chunker/final current/Outbox/Celery/API、增加 migration/schema/依赖或改变 flags。`WP-201` 保持 `IN_PROGRESS`，下一且唯一动作推进到 action 7 parser registry、Docling/fallback 与 ParsedDocument，仍须用 fixture/fake 隔离真实服务。
- 双文档首个终检 helper 因 numbered-section 正则被 shell 过度转义而断言失败，未作为证据；改用简单行首编号规则后确认状态/设计 YAML 2/3 块可解析、8 个当前键一致、25 个编号章节、唯一第 20.5 节、6/130 个 fence 成对、敏感形态与 NUL 为 0。目标 docs diff check 仅有既有行尾转换提示；最终 Git/SVN 仍为 64/80 项，开工时全部已有用户资产均保留，未执行 VCS 登记、提交、同步、回退或清理。

### 2026-07-25 / WP-201 action 5 完成：IngestionJob CAS/lease/checkpoint 恢复状态机

- 承接本轮已经 UTF-8 分片完整读取到 EOF 的双 SSOT 和 Git/SVN 64/80 项开工基线；全部 UI、frontend、migration、日志、本地数据库、前序 WP、未跟踪目录与双文档改动继续作为用户资产保护。没有 add、commit、push、revert、cleanup，也没有重复 Neo4j、Ollama、Qdrant、Atlassian、门户、模型或其他已通过的环境探测。
- 测试先行新增 `tests_ingestion_state_machine.py`；首次运行按预期只因 `apps.knowledge.ingestion` 尚不存在而 loader 失败，该 red 阶段不作为通过证据。随后新增私有 ingestion package/state machine，不接 URL、serializer、Celery、storage、scanner、parser、chunker、网络或 feature flag。
- 状态机所有公开写操作先校验 canonical UUIDv7/UUIDv4、strict positive expected version、worker/reason/actor，再在短事务中按 artifact→revision→job 固定顺序加锁。claim 只接受到期 queued/retry_wait 且未耗尽 attempts 的 Job；每次 CAS 都递增 version 并用服务端 stage/version 重建 strict checkpoint，hash 继续由模型派生。
- running/pause_requested/cancel_requested 的 matching lease 均可 heartbeat；普通 checkpoint ack/retry/permanent fail 只允许 running，request 状态仅允许 Worker 在安全 checkpoint 确认 paused/cancelled。stage 只允许同 stage 或前进一步，`completed/succeeded` 明确拒绝并留给 action 9 的 revision/current/Outbox/job 最终原子事务。
- retry/watchdog 使用 Job UID+attempt 派生的确定性、有界指数退避，不在事务内 sleep；watchdog 只处理过期 lease并保留 attempts，达到上限进入 dead_letter。stale/expired/reused owner/token/version 无法 heartbeat、写 checkpoint/stats/stage 或结果；失败仅保存固定 safe code 和内存异常 SHA-256 digest，不保存或输出异常原文。
- requeue 只接受 failed/dead_letter，要求目标数据库中已保存且 active 的 User 与 strict reason，重置 attempt 后记录 actor/reason/count；succeeded/cancelled 不可恢复。定向测试覆盖 claim/heartbeat、CAS/lease mismatch、严格 checkpoint/stats、stage 单调、pause/cancel/resume、retry/fail/ready、watchdog/stale worker、dead-letter/requeue、错误不回显与固定锁序/零外部执行 import。
- 首次实现后 SQLite 10 项中 9 通过；唯一失败是测试用字符串索引误把函数返回注解中的 `IngestionJob` 当作加锁调用，改为比较三个 `.objects` 锁查询后 10/10 通过，产品行为未改。审阅又补齐 request 状态 heartbeat，并加入暂停请求后续租回归。
- 默认测试命令在执行任何用例前因本机 MySQL 未监听而建库失败，没有创建/修改真实数据库或读取凭证；沿用已记录的 `backend.settings_local` 隔离 SQLite 配置后，状态机 10/10、contracts+模型+状态机 49/49、完整 knowledge 184 项无失败（183 通过、1 个既有 SQLite/MySQL 并发条件跳过）。真实 MySQL 并发仍只在 action 10 验收，不以 SQLite 冒充。
- 默认/本地 Django check 均 0 issue，migration drift 为 `No changes detected`，3 个 action 文件 py_compile、trailing whitespace/NUL/超过 119 字符、敏感形态和禁止外部执行 import 扫描均通过。没有新 migration/schema、上传文件读取、真实 storage/scanner/MIME/parser/chunker/Celery/网络/API/凭证访问或 flag 变更。
- 设计升至 1.10.4，修正 control-request 状态必须可续租直到安全确认的闭环，并同步第 4.8.7/4.8.14、20.3/20.5、21.4 与结尾摘要。`WP-201` 保持 `IN_PROGRESS`；下一且唯一动作是 action 6 upload streaming、quarantine/security/idempotency 与 fake scanner/MIME/storage，不提前安装/探测 Docling、调用真实 scanner/storage、实现 parser/chunker/final transaction/API 或启用 flags。
- 文档首个只读验证 helper 因构造 Markdown fence 正则错误而提取到零 YAML block，未作为证据；改用 `chr(96) * 3` 后确认状态/设计 YAML 2/3 块可解析、8 个当前键一致、25 个编号章节、唯一第 20.5 节、6/130 个 fence 成对、敏感形态与 NUL 为 0，目标 docs diff check 仅有行尾转换提示。最终 Git/SVN 仍为 64/80 项，开工时全部已有用户资产均保留，未执行 VCS 登记、提交、同步、回退或清理。

### 2026-07-24 / WP-201 action 4 完成：六核心模型与 schema-only migration

- 承接已完整读取双 SSOT、开工 Git/SVN 64/80 项的恢复检查点；再次核对六个 action 文件存在且时间戳与实现阶段一致。全部既有 UI、frontend、migration、日志、本地数据库、前序 WP、未知目录和双文档改动继续作为用户资产保护；没有 add、commit、push、revert、cleanup 或环境重复探测。
- 设计 v1.10.2 先修正 `ArtifactRevision` 只保存 profile hash 却要求审计接收策略的矛盾：同时保存 strict bounded canonical `processing_profile` snapshot，hash 从校验后的 canonical bytes 服务端派生；source config、external ID、ACL、structural path、search text、checkpoint/stats hash 公式也已固定。该修正没有扩大 action 4 范围。
- 新增 `model_support.py`/`knowledge_models.py`，并由既有 `models.py` 公开六模型；实现 Source/upload/auth/cursor、Artifact/current/tombstone、Revision profile/manifest/processing evidence、Chunk deterministic UID/parent/locator/整体不可变、Job identity/lease/checkpoint/stats/quarantine/requeue/terminal 条件，以及 ordinary save、QuerySet update、bulk_update 的防绕过保护。Chunk 不含 Qdrant point 字段，CAS/state transition service 留给 action 5。
- 新增 `knowledge.0002_wp201_core`：精确依赖 knowledge.0001、projects.0005、core.0004 和 swappable User，只含 6 个 CreateModel、1 个 `current_revision` AddField、11 个 AddIndex、53 个 AddConstraint；无 RunPython/RunSQL/seed/legacy import/filesystem/network/env/secret read。隔离 SQLite forward→constraint→reverse→leaf restore 往返通过，WP-102 Projection 两表保持存在。
- 测试先行首次按预期因六模型和 migration 尚不存在失败，仅作为 red 阶段证据。最终模型 13/13、migration 3/3、合并 16/16；受影响 knowledge 147 项中 146 通过、1 个 SQLite/MySQL 并发条件预期跳过。默认/本地 Django check 均 0 issue，migration drift 为 `No changes detected`，6 个 action 文件 py_compile 通过。
- 最终静态终检确认 action 文件 trailing whitespace/NUL/非生成文件超长行为 0/0/0，migration AST operation 边界准确；回写前后双 SSOT YAML 2/3、25 个编号章节、唯一 20.5、6/130 个 fence 成对，private-key/Bearer/JWT/credential URL/具体 secret 赋值/NUL 形态为 0。前两次敏感赋值 helper 分别因允许跨行空白、允许无引号标识符而产生假阳性；首个回写后 helper 因 PowerShell stdin 中全角中文字面量编码产生假阴性，下一 helper 又发现裸 `64_80` 会被 YAML 解析为带下划线整数；这些运行均未输出命中且未作为证据，改用同一行精确字符串规则、ASCII 锚点和加引号状态值后完整通过。
- 本 action 没有读取上传文件、访问数据库业务记录、调用 storage/scanner/parser/Celery/网络/外部服务、读取 credential source/value 或修改 feature flags。最终 Git/SVN 仍为 64/80 项，`apps/knowledge/` 仍整体未跟踪/未登记，全部既有资产保留。下一且唯一动作是 action 5：实现 IngestionJob CAS/lease/state machine/checkpoint/watchdog/requeue，不提前进入上传、安全扫描、parser、chunker 或业务 API。

### 2026-07-24 / WP-201 action 3 完成：纯 contracts、ParsedDocument 与确定性 identity

- 按恢复协议以 UTF-8/.NET 分片完整读取实施状态 2,789 行和设计 SSOT 4,358 行到真实 EOF，并检查 `git status --short`/`svn status`；首次 PowerShell 默认编码输出乱码和长输出截断后没有把该结果作为证据，随后补读所有区间。全部既有 UI、migration、日志、本地数据库、前序 WP、未跟踪目录和双文档改动继续作为用户资产保护；没有 add、commit、push、revert、cleanup，也没有重复 Neo4j/Ollama/Qdrant/Atlassian/门户/provider 环境探测。
- 新增纯 `apps.knowledge.contracts` 与 `tests_contracts`：固定 10 个 DEC-018 主闭集及 exact fail-closed parser；canonical JSON 只接受普通 dict/list/str/int/bool/null，拒绝所有 float、空 key、非法 Unicode、循环、UUID/Decimal/bytes/tuple/set 及容器/标量子类，按 Unicode code point key order、compact UTF-8 和 65,536-byte bound 生成小写 SHA-256。
- 实现 strict/frozen/extra-forbid processing profile、hashed-principal-only ACL、closed locator、reference-only checkpoint、count-only stats、document/block attributes/diagnostics 与 `ParsedDocument v1`；blocks 非空有序，ID/path 唯一，child refs 只前向，单 block/总 text 与 block count 有界，unknown metadata、原始异常、path/storage key/request body 没有字段可进入。
- structural path 固定为 typed segment 的 NFC value + stable source ordinal，使用 `<type>:<ordinal>:<value>` 后 RFC 6901 escaping；revision/chunk/chunk-set/request fingerprint 使用四个版本化 exact canonical object，空/重复 chunk set 拒绝。profile/ACL/locator/checkpoint/stats/revision/chunk/chunk-set/request 共 9 个 exact bytes/SHA-256 golden vectors已锁定；request title 采用 NFC、空白折叠和 512-byte 安全上限。
- 测试先行的首次运行按预期因 module 尚不存在产生 loader ImportError，该结果只证明 red 阶段、不作为通过证据。实现后 action 3 定向 26/26；与 ArtifactManifest、Projection canonical identity/payload、knowledge health 合并纯窄回归 58/58；默认 settings action 3 再跑 26/26。默认/本地 Django check 均 0 issue，migration drift 为 `No changes detected`，2 文件 py_compile 通过。
- 新生产模块 AST/导入边界确认没有 Django model、UploadedFile、storage/scanner/parser SDK、Celery、network 或 logging import；唯一静态关键字命中是模块边界 docstring。两个 action 文件 trailing whitespace/NUL/超过 119 字符行均为 0。没有模型/migration、数据库/文件/上传读取、storage/scanner/parser/Celery/网络调用、依赖安装/探测、凭证 source/value 访问或 feature flag 变更。
- 设计升至 1.10.1 并在第 4.8 节补齐 ACL/locator/checkpoint/stats、typed path、空 chunk-set、request fingerprint/title、ParsedDocument metadata 的 exact v1 wire 细节；第 4.8.14、20.3、20.5、21.4 与结尾摘要同步。下一动作严格为 action 4 六核心模型、约束/immutability 和 schema-only `knowledge.0002_wp201_core` forward/reverse 测试；不得提前实现状态机、上传、scanner/parser/chunker 或业务 API。
- 文档终检确认状态/设计 YAML 2/3 块可解析，当前 version/WP/status/action 一致，设计 25 个编号章节、唯一第 20.5 节、状态/设计 6/130 个 fence 成对，private-key/Bearer/credential URL/JWT 形态为 0；目标 docs diff check 仅有既有 LF→CRLF 提示。首个 helper 因 PowerShell 消费 Python 命令中的 Markdown literal backtick 而错误提取 YAML，改用 `chr(96)` 后的一次运行被用户中断且未作为证据，随后完整重跑通过；两次均只读、无文件/数据库/网络/凭证副作用。最终 Git/SVN 仍为 64/80 项，全部既有资产保留。

### 2026-07-23 / WP-201 action 2 完成：接受 DEC-018，固定知识模型与上传解析精确契约

- 按恢复协议重新读取状态文件、设计 SSOT 相关章节并检查 Git/SVN；工作树仍为 Git 64 项、SVN 80 项，既有 UI、前端、日志、本地数据库、migration、未跟踪目录和双文档改动均按用户资产保留，没有 add、commit、push、revert 或 cleanup；未重复 Neo4j、Ollama、Qdrant、Atlassian、门户或模型探测。
- 仅修改 `docs/AI_IMPLEMENTATION_STATE.md` 与 `docs/AI_INTELLIGENT_TESTING_PLATFORM_DESIGN.md`：设计升至 1.10.0，接受 `DEC-018`，新增/固定第 4.8 节和第 18.11 节，更新第 2.2、4.2/4.3、15.5、20.3、20.5、21.2/21.4 节。
- `SourceSyncCursor` 纳入 WP-201 作为通用、默认 inert 的 Schema；manual upload singleton 不写 cursor。Revision identity 固定为 raw content hash + processing profile hash；Chunk UID、chunk-set、request fingerprint 使用 exact canonical JSON/SHA-256；current revision、chunks_ready、Outbox、job completion 使用最终短事务原子切换。
- 固定独立 quarantine storage、服务端流式 size/hash、MIME/容器/病毒检查 fail closed、verified ArtifactManifest/stream-only parser、Docling/fallback 单跳规则、ParsedDocument v1、hierarchical chunker v1、CAS/lease/checkpoint、API 三门闩、`knowledge.0002_wp201_core` schema-only migration 以及 rollout/rollback。
- action 2 没有生成模型、Schema、migration、依赖或 API，没有读取数据库/文件上传/环境凭证，没有运行产品测试或外部服务；下一动作是 `WP-201_action_3_contracts`，只实现纯值对象、canonical identity 与 golden vectors。
- 回写前文档终检：状态/设计 YAML 2/3 块全部解析，当前恢复键与 action 一致；设计 25 个编号章节、唯一第 20.5 节、状态/设计 fence 6/130 成对，DEC-018 index/detail=1/1。private-key/Bearer/credential URL/JWT/secret assignment/NUL 定向形态均为 0；目标 docs `git diff --check` 通过且仅有 LF→CRLF 提示。最终 Git/SVN 仍为 64/80 项，`synchronized=false`。
- 两次回写后“结构验证 + diff/VCS”合并 helper 都因把含反斜杠的正则直接放入 Python f-string 表达式而在解析阶段 `SyntaxError`；两次均未读取结构验证内容、未写文件且无数据库/网络/凭证副作用，同行独立 diff/VCS 子命令成功但不替代结构证据。改为先计算中间计数再打印后完整重跑通过，失败 helper 均未作为证据。

### 2026-07-23 / WP-201 action 1 完成：知识模型与上传解析静态边界盘点

- 按恢复协议完整读取状态文件与设计 SSOT，并重新检查 Git/SVN；既有跨 WP、UI、日志、本地数据库和未跟踪目录全部保持不动。未重复 Neo4j、Ollama、Qdrant、Atlassian、门户或模型环境探测。
- `apps.knowledge` 当前产品 Schema 仅有 WP-102 的 `ProjectionAggregateCursor`/`ProjectionOutboxEvent` 和 `knowledge.0001_initial`；Source/Artifact/Revision/Chunk/Job、上传业务 URL、parser/chunker/ingestion task 尚不存在，下一个 migration 空间为 `knowledge.0002`。
- WP-102 的 UUIDv7、`ArtifactManifest v1`/Storage adapter 和事务 Outbox 可复用。legacy requirement document 解析依赖本地 `.path` 且错误面不满足新安全契约；UI case 上传一次性读入内存并在进程内解析 ZIP/XML。两者只作为兼容/fixture 参考，不直接复用为受信 ingestion。
- requirements 已有 PDF/DOCX/HTML/XML 基础库，但没有 Docling、MIME 探测或 ClamAV client 声明；没有导入、安装或运行这些可选依赖。本 action 只有只读静态盘点与文档变更，无产品代码/schema/migration、数据库/外部调用或凭证值读取，所有知识/上传 flags 保持关闭。
- 终检确认状态/设计 YAML 为 2/2、3/3 可解析，当前 active/status/design version 与 action 2 一致；设计 25 个编号章节、唯一第 20.5 节、状态/设计 fence 6/124 成对。private-key/Bearer/credential URL/API key/client secret/password 赋值形态均为 0；宽泛 token 扫描的 2 个命中均为非凭证 lease-token 元数据。目标 docs `git diff --check` 仅有既有 LF→CRLF 提示，Git/SVN 最终仍为 64/80 项。首次 YAML helper 因 PowerShell 解释 Markdown 反引号而误选 block，改用 `chr(96)` 后全部通过；失败 helper 只读且无副作用。
- 下一动作只做 WP-201 精确设计门和专项测试矩阵；完成前不得实现 `knowledge.0002`、上传业务 API、parser/chunker 或新依赖。SVN 仍为权威但未提交，Git 镜像仍未提交，`synchronized=false`。

### 2026-07-23 / WP-103 production activation gate 完成：admin actor，WP-201 READY

- 按恢复协议复读当前实施状态、设计 SSOT 第 20.5 节并检查 Git/SVN；Git/SVN 工作树仍为 64/80 项，全部既有改动和未登记目录继续作为用户资产保护。本轮没有 add、commit、push、revert 或 cleanup，也没有重复 Neo4j、Ollama、Atlassian、门户或 provider 探测。
- 目标 MySQL 初次只读连接因本地 mysqld 未监听而被拒绝；依据状态文件已记录的固定路径启动隐藏本地 mysqld，3306 随后监听。启动命令未读取或输出配置值，未产生 provider 请求；此后只读门禁确认目标 vendor=mysql。
- 用户建议尝试 `admin` 后，目标数据库只读确认恰有一个已持久化且启用的 `admin` User，且 actor 属于同一数据库；candidate/active/slot=1/0/0，provider registry、production facade、Browser production caller、secondary/caller allowlist 与全部平台根 flags 均关闭。一次 tuple-return helper 初始断言错误已按实现修正，未作产品证据且无副作用。
- 在单一目标数据库事务内调用既有 `apps.ai_orchestration.activation.activate_model_route`，传入 candidate 当前精确 endpoint alias、capability version/hash、registered provider 与显式 `production_smoke_passed=true` evidence。事务提交成功：candidate/active/slot=0/1/1，`activated_by=admin` 与 activation timestamp 已写入；激活前旧 active=0，因此没有需退休的旧 Route。service 不联网、不解析 SecretRef、不注册 facade、不修改 flags，activation provider request=0。
- 独立 postflight 再次确认 target MySQL、candidate/active/slot/admin-audit=0/1/1/1、provider registry/facade/secondary/caller/Browser/root flags 全部保持关闭。`python manage.py check` 无问题；3 项 activation/rollout/Browser-caller 最小回归通过，并使用现有隔离 test database，未修改生产数据库之外的产品 schema。
- 文档终检：状态/设计 YAML=2/3，可解析；当前 8 个恢复键一致；设计 25 个编号章节、唯一第 20.5 节、状态/设计 fence=6/124 且成对；private-key/Bearer/credential URL/JWT/NUL 形态=0；目标 docs `git diff --check` 只有既有 LF→CRLF 警告。WP-103 已标记 DONE，WP-201 标记 READY；本轮未开始 WP-201。SVN 仍为权威但未提交，Git 仍未提交，synchronized=false。

### 2026-07-23 / WP-103 Route activation 授权门复核：等待明确批准与 actor

- 按恢复协议先完整读取实施状态 2,568 行，并通过 `.NET ReadAllLines` 分片完整读取设计 SSOT 3,947 行到真实 EOF；长输出发生截断的区间均用更小分片补读。开工 `git status --short`/`svn status` 为 64/80 项，仓库 `AGENTS.md` 为 0；全部既有改动、未登记目录、migration、日志和本地产物继续作为用户资产保护，没有 add、commit、push、revert 或 cleanup。
- 权威续接点仍是 `WP-103 / VERIFYING / WP-103_production_activation_gate`。fresh redacted raw-shape 的严格 Schema 证据已经通过，不需要且不得再发 provider 请求；既有单请求授权已消耗并明确不包含 Route activation。
- 只读核对 `apps.ai_orchestration.activation.activate_model_route` 与 action 10 验收测试：activation 必须接收一个已持久化且属于目标数据库的 Django User，并把它写入 `LLMModelRoute.activated_by`；同时逐项匹配 candidate 的 endpoint alias、capability version/hash、registered provider 与显式 `production_smoke_passed=true`。该 service 按契约不联网、不解析 SecretRef、不注册 facade、不修改 flags。
- 当前继续指令没有明确授权把既有 candidate 改为 active，也没有指定可审计 actor。为避免越过生产治理边界，本轮没有查询或代选用户记录，没有调用 activation service，没有数据库写入、Route/SecretRef/facade/flag 变更、provider 请求、credential source/value 读取或敏感输出。
- 文档终检确认状态/设计分别有 2/3 个可解析 YAML block，8 个当前状态键一致，设计有 25 个编号章节、唯一 ASCII `20.5` 边界和状态/设计 6/124 个成对 fence；private-key/Bearer/credential URL/JWT/NUL 形态均为 0，目标 docs diff check 只有行尾转换提示。首个 helper 通过 PowerShell stdin 传递中文第 20.5 节标题时产生编码假阴性，改用 ASCII section 边界后唯一性检查通过；失败命令只读、无副作用且未作为最终证据。
- 下一动作保持不变：由操作员明确批准激活既有 candidate，并指定目标数据库中已持久化的审计 actor；在此之前 candidate、空 active slot、未注册 production facade、Browser agent production caller 与全部 workflow/secondary/caller flags 必须继续关闭。

### 2026-07-23 / WP-103 continuation request：授权仍不完整

- 用户发送“继续”，但未明确批准把既有 candidate Route 改为 active，也未指定目标数据库中已持久化的 Django User actor。该消息不能安全替代 activation authorization/actor 输入。
- 本次仅更新交接记录，没有调用 `activate_model_route`，没有读取或代选用户记录，没有数据库写入、provider 请求、SecretRef/credential 读取、facade/flag 变更或敏感输出。上一检查点的 candidate、空 active slot 和全部生产门闩状态继续有效。
- 下一动作仍是等待用户明确批准激活并提供可审计 actor；收到前不重试 provider、不激活 Route、不注册 facade、不启用 workflow/secondary/caller flags。

### 2026-07-23 / WP-103 activation approval received：actor 仍为占位符

- 用户明确批准激活现有 candidate Route，但提交的 `activation actor=<目标数据库中已持久化的 Django 用户名>` 仍是文字占位符，不是实际用户名，无法解析为目标数据库中的 `User`。
- 本轮没有把占位符当作 actor，没有代选用户，没有调用 `activate_model_route`，没有数据库写入、provider 请求、SecretRef/credential 读取或敏感输出；Route 继续为 candidate，active slot 保持为空。
- 文档终检的一个只读 helper 初次假设 activation checkpoint 位于状态文件第一个 YAML block，实际它位于第二个 evidence block；按顶层键重新选择 block 后 YAML/一致性检查通过，未作为产品证据，且无文件、数据库、网络或凭证副作用。
- 下一动作是用户提供实际的、已持久化于目标数据库的 Django 用户名；在此之前继续保持 production facade 未注册和全部 workflow/secondary/caller flags 关闭。

### 2026-07-22 / WP-103 fresh redacted raw-shape diagnostic：严格 Schema 成功，未激活

- 用户在离线 bridge 修正完成后重新明确批准继续；该批准严格解释为一次 redacted raw-shape provider 请求、全新且不记录的 idempotency identity、全链路 retry=0，并延续“不激活 Route”的边界。开工 Git/SVN 为 64/80 项，临时 harness/bytecode 为 0，既有工作树全部保留。
- 安全门最终确认：MySQL candidate/active/slot/activation=1/0/0/0；获批 legacy writer 来自本地 SQLite，只读 active/ready=1/1；Route→SecretRef 结构、HTTPS endpoint、route/model 与 provider capabilities 均为 1；root/secondary/caller/facade=0。MySQL legacy 表尚未应用 nullable compatibility 列，不能用 canonical ORM 完整加载；SecretRef provider 在当前进程也不能解析值，因此诊断按既定 staged 边界从 SQLite 同步读取 legacy writer 旧字段、仅把 SecretRef 用作结构治理门禁，没有应用 migration 或写库。
- 一次性 harness 静态审计通过：AST parse=1、raw call site=1、inside loop=0、async ORM=0、真实 client 构造=1、`max_retries=0`；activation/file-write/URL/sensitive literal/raw SDK parse/retry loop 均为 0，唯一 print 为白名单 emitter。无参数退出 2 且零输出；执行前 bytecode=0。
- 唯一批准执行只发起一个 provider call，并收到一个 response；使用全新 identity，SDK/Gateway/operator retry 均为 0。固定安全结果为 `error_code=none`、`dispatch_certainty=accepted`、`diagnostic_code=none`。HTTP success、body bound、raw JSON/root mapping、choices key/list/cardinality/item mapping、message key/mapping、content key/string 和 strict Schema success 均为 1；raw error key、content null/list/mapping 均为 0。
- raw response 只在进程内做结构计数后立即丢弃，未持久化；没有输出 response 值、header、URL、model、UID、locator、provider request ID、idempotency identity、SDK repr、异常原文或 credential。此次成功直接补足 provider raw-shape 与严格最小 Schema 证据；旧 `response_choices_invalid` 不再是当前 production smoke blocker，但不得据此自动扩张权限。
- harness 内同步 postflight 与清理后的独立同步 postflight 均确认 candidate/active/slot/activation=1/0/0/0、SQLite writer=1、root/secondary/caller/facade=0。临时脚本与匹配 bytecode均为 0；没有激活 Route、注册 production facade、开启 Browser agent production caller 或任何 workflow/secondary/caller flag。
- preflight 期间一次 canonical MySQL legacy ORM 查询因兼容列未应用而失败，一次 SecretRef value resolve 返回 `credential_unavailable`，一次只读检查误选 MySQL Browser 配置，以及两次 SQLite helper 在 Python 前被 PowerShell 引号解析拒绝；这些 helper 均在真实请求前、没有 provider call/identity/数据库写入/产品副作用，也未作为通过证据。最终联合 MySQL Route + SQLite writer 安全门通过后才执行唯一请求。
- 离线回归通过：provider adapter 15/15、Gateway+adapter 29/29，默认/本地 Django check 均为 0 issue，migration drift 为 `No changes detected`。`WP-103` 继续 `VERIFYING`；下一动作不再需要 provider 请求，而是等待操作员单独明确批准 Route activation 并指定可审计 activation actor。本次单请求授权已经消耗且不包含激活。

### 2026-07-22 / WP-103 diagnostic harness 离线边界修正：零网络通过，等待新批准

- 按恢复协议补读设计 SSOT 至真实 EOF；设计文档实际含 3,868 个 LF 行，PowerShell `Get-Content` 在当前文件形态下提前停止，改用 UTF-8 原文分行后补读 3,561～3,868 行。重新执行 `git status --short` 与 `svn status`，开工仍为 64/80 项；临时 harness/bytecode 初始均为 0，全部既有改动按用户资产保留，没有 add、commit、push、revert 或 cleanup，也没有重复环境探测。
- 只读审计确认 Internal GPT 与 Anthropic 产品 adapter 已使用 `sync_to_async(..., thread_sensitive=True)` 获取调用期凭证；上次 `configuration_invalid/not_sent/none` 故障局限于临时 operator harness，不需要修改产品 adapter。离线修正后的边界为同步 Django setup/preflight、仅 injected synthetic client 的 async raw-call seam、同步 postflight；脚本没有真实 client 构造或真实执行模式，无参数退出码 2 且零输出。
- 最终静态审计为 AST parse=1、raw-call site=1、async ORM reference=0、provider call inside loop=0、`max_retries=0`，activation/file-write/真实 client/URL literal 均为 0，socket guard 为 2。离线 self-test 最终通过：fake provider call=1、provider request=0、非 loopback network connect=0，synthetic choices/message/content 的 presence/type/cardinality 计数均为 1；`error_code=none`、`dispatch_certainty=not_sent`、`diagnostic_code=offline_self_test_passed` 只表示 harness 自检，不是生产 Schema 成功证据。
- `backend.settings_local` 的 SQLite 没有 `ai_llm_model_routes` 表；自检以固定 `database_route_snapshot_available_count=0` fail-safe 表示，未运行 migration、未写数据库，也未把零计数冒充生产 Route 查询。生产 Route 的 candidate=1、active=0、active slot=0 继续以最近一次独立同步 postflight 为权威；本轮没有任何 Route/SecretRef/facade/flag 修改路径，root/secondary/caller/facade 本地计数仍为 0。
- 三次离线调试失败依次为项目根未加入导入路径、本地 SQLite 缺治理表、全局 socket guard 误拦 Windows asyncio loopback self-pipe；均发生在 synthetic seam 前或自检基础设施内，provider 请求、外部网络、数据库写入和产品副作用均为 0，且未作为通过证据。修正后重新静态审计并得到最终通过结果。
- 临时 `scripts/_wp103_operator_smoke_tmp.py` 已用精确补丁删除，对应 bytecode 为 0；没有保留可误执行的 operator harness。本轮没有读取 provider credential 或 raw response，没有生成 idempotency identity，没有调用真实 provider，也没有激活 Route。
- 终检通过：状态/设计 2/3 个 YAML 可解析，8 个当前状态键和 owner 一致，设计保持 25 个编号章节、唯一 §20.5 与状态/设计 6/124 个成对 fence；private-key/Bearer/JWT/credential URL/NUL/SUB 形态为 0，目标 docs diff check 仅行尾转换提示。默认/本地 Django check 均为 0 issue，migration drift 为 `No changes detected`；最终 Git/SVN 仍为 64/80 项，临时脚本/bytecode 均为 0。
- `WP-103` 继续 `VERIFYING`。离线 sync ORM/async bridge 修正已完成；下一动作收敛为取得 provider-side evidence，或由操作员给予新的明确单请求批准。此前批准不可复用；新证据/新批准前继续禁止 retry/activation，所有生产 facade、Browser agent production caller 和 workflow/secondary/caller flags 保持关闭。

### 2026-07-22 / WP-103 redacted raw-shape diagnostic：发请求前安全失败，未激活

- 用户明确批准一次 WP-103 单请求 redacted raw-shape diagnostic，并明确禁止 Route 激活。执行前以同步只读方式复核 candidate=1、active=0、active slot=0、SecretRef 绑定有效、legacy writer 唯一且必要字段非空、route/model 一致，root/secondary/caller 均为 0；任何实际 credential、endpoint、model、UID、locator 或 identity 均未输出或持久化。
- 一次性 harness 静态审计通过：AST 可解析，恰好一个 `with_raw_response.create` 调用点且不位于循环，SDK `max_retries=0`，无 Gateway/operator retry、激活调用或文件写入；唯一输出是固定 key/value 白名单 JSON，源码不含真实 URL、model、UID、locator、credential 或 request identity，执行前没有对应 bytecode。
- harness 严格只执行一次，安全结果为 `provider_request_count=0`、`error_code=configuration_invalid`、`dispatch_certainty=not_sent`、`diagnostic_code=none`，所有 raw-shape 和 transport 计数均为 0。失败发生在生成 idempotency identity 和 provider dispatch 之前，因此没有 provider HTTP 请求、raw response 或 strict Schema 成功证据。
- 离线定位为 harness 自身边界错误：async `_execute` 在 provider 调用前直接求值 Django 同步 ORM QuerySet，触发同步/异步安全门；`finally` 中的同步 ORM postflight 也因此未填充原始输出的 postflight 计数。按照“唯一一次执行、异常也不重跑”约束，没有修复后再次执行；本轮授权不得复用。
- 临时 harness 已用精确补丁删除，对应 bytecode 数为 0。随后独立同步 postflight 成功确认 candidate=1、active=0、active slot=0、route activation=0、root/secondary/caller 均为 0；未注册 facade，未开启 Browser agent production caller，raw response 持久化和敏感值输出均为 0。
- 文档终检通过：状态/设计 2/3 个 YAML 均可解析且 8 个当前状态键一致，设计保持 25 个编号章节、唯一第 20.5 节和 6/124 个成对 fence；private-key/Bearer/JWT/credential URL/NUL 形态为 0，目标 docs diff check 仅有行尾转换提示。默认/本地 Django check 均 0 issue，migration drift 为 `No changes detected`；最终 Git/SVN 状态仍为 64/80 项，所有既有改动继续保留。
- `WP-103` 保持 `VERIFYING`。下一动作是取得 provider-side evidence，或离线修正并审计 sync ORM/async bridge 后取得新的明确单次请求批准；在此之前禁止 retry 或 activation，后续仍须使用新的、不记录的 idempotency identity 和全链路 retry=0。
- 本轮辅助命令中的一次 AST 计数 helper 因未定义局部函数失败，一次可选并行静态扫描超时后其正则包装又解析失败，一次 postflight 编排脚本在调用工具前发生 JavaScript 语法错误；最终文档 helper 又先后因 f-string 表达式含反斜杠和误选状态摘要 YAML 而失败。它们均未调用 provider、未改数据库或产品文件，也未作为最终证据；修正后的 AST 审计、bytecode 检查、同步 postflight 和文档终检均通过。

### 2026-07-22 / WP-103 provider evidence 离线复核：无新服务端证据，等待明确批准

- 按恢复协议以 UTF-8 分段完整读取两份 SSOT；最初 PowerShell 默认编码读取出现乱码且长输出截断，随后对两个文件逐段补读到文件末尾。开工 Git/SVN 清单仍约为 64/80 项，既有 UI、前端、日志、本地数据库、migration、前序 WP 和文档改动全部保留；未执行 add、commit、push、revert 或 cleanup，也未重复 Neo4j、Ollama、Atlassian、门户等环境探测。
- 只读复核 workspace 日志文件名、时间、大小和固定安全 marker 计数；没有输出任何日志行或值。最新 `app.log` 早于 15:16 diagnostic smoke，未发现 provider server log；`response_choices_invalid` 与 `internal_error` 均为 0，8 个通用 `unknown` marker 不能归因于本次 provider 响应。
- 静态比较确认 legacy 成功路径只消费 `choices[0].message.content`；Internal GPT adapter 当前把“`choices` 不是精确 list 或数量不为 1”统一归类为 `response_choices_invalid`，因此现有证据无法区分字段缺失、类型异常、空数组或多项。新路径还增加 strict JSON Schema response format、`store=false`、`max_completion_tokens` 和 idempotency header；没有 provider-side evidence 时不能安全断言是哪一项不兼容，也没有作猜测性代码修改。
- 已固定下一次可批准的最小诊断方案：仍最多一个 provider 请求、全新 idempotency identity、SDK/Gateway/operator retry 全为 0、保持同一严格最小 Schema；仅在进程内读取 raw HTTP JSON 形态并立即丢弃，只输出固定 error/certainty/diagnostic code 与 key-presence/type/cardinality 计数，禁止输出或持久化任何响应值、header、URL、model、UID、locator、request identity、SDK repr 或 credential。未获得新的明确批准前不得执行该请求或激活 Route。
- 本轮没有读取 credential source、数据库记录或 raw response，没有调用 provider，没有修改产品代码、Route、SecretRef、facade 或 flag。`WP-103` 继续 `VERIFYING`；candidate/active/slot 与全部生产门闩沿用上一检查点的关闭状态。
- 一次只读并行依赖检索因包含不存在的 `pyproject.toml` 返回非零，改为只扫描实际存在的 requirements 后成功；该失败无文件、网络、数据库或凭证副作用，未作为诊断证据。
- 首次文档 YAML helper 因 PowerShell here-string 管道中的中文第 20.5 节标题字面量编码失配而在定位阶段返回 `IndexError`；改用 `active_wp/owner/state_schema_version` ASCII 键定位后，状态 2 个 YAML、设计 3 个 YAML、8 个当前状态键、25 个编号章节、6/124 个成对 fence 和四类敏感形态扫描均通过。失败命令只读且未作为证据。

### 2026-07-22 / WP-103 diagnostic smoke：一次请求得到 response_choices_invalid，未激活

- 按恢复协议保护既有 Git/SVN 64/80 工作树；未执行 add、commit、push、revert 或工作树清理，也未重复 Neo4j、Ollama、Atlassian、门户等已通过环境探测。先以只读方式核对本地 active legacy writer 配置的非敏感计数，以及 MySQL candidate Route/SecretRef 绑定；未输出任何配置值。
- 操作员批准的诊断方案严格执行：一次性 harness 在进程内读取 legacy writer 的 credential/endpoint/model，生成全新 idempotency identity，adapter `max_retries=0`，最多调用一次 `invoke()`；不创建或修改 Route/SecretRef，不写文件/环境变量，不启用 Gateway/operator retry。
- provider 请求计数为 1；仅输出固定安全分类：`error_code=internal_error`、`dispatch_certainty=unknown`、`diagnostic_code=response_choices_invalid`、`strict_schema_success=false`。未输出或持久化 raw response、SDK repr、header、URL、model、UID、locator、provider request ID 或 request identity。
- 严格 Schema 成功证据缺失；按 unknown-outcome 契约未重试、未激活 Route。治理状态复核为 candidate=1、active=0、active slot=0、SecretRef=1、12 个平台 flags 全部关闭，生产 facade/Browser agent caller 未注册。
- harness `.py` 与对应 bytecode 已立即精确删除；既有日志未修改或清理。provider adapter 15/15、Gateway+adapter 29/29；默认/本地 Django check 均 0 issue，migration drift 为 `No changes detected`，6 文件 py_compile 通过，临时产物不存在。
- `WP-103` 继续 `VERIFYING`。下一动作是取得 provider-side evidence 或新的明确诊断批准；在此之前禁止重试/激活，后续请求必须使用新的 idempotency identity 且不得持久化 raw response。

### 2026-07-22 / WP-103 diagnostic seam 完成，等待新 smoke 方案批准

- 按恢复协议重新读取两份 SSOT，复核 Git/SVN 64/80；未执行 add、commit、push、revert、cleanup，未重复环境探测，未再次调用 provider。
- 在 `apps.ai_orchestration.gateway.base` 增加固定闭集 `ProviderDiagnosticCode`，覆盖 dispatch 后 SDK 调用失败、OpenAI-compatible choices/message/content 结构异常、Anthropic blocks/block/content 结构异常和 response contract 失败。该字段只存在于进程内 `ProviderTransportFailure`，不进入 `ProviderResponse`、`LLMInvocation`、普通 API、普通日志、retry/fallback decision 或异常文本。
- Internal GPT/Anthropic adapter 对 generic SDK exception 和 response mapping/contract exception 都以 `internal_error + unknown` 安全折叠，同时携带固定诊断码；不保留 SDK repr、响应正文、header、URL 或 request identity。Gateway router 源码守卫确认不会持久化该字段。
- 零网络 provider adapter 定向测试 15/15 通过，Gateway+adapter 合并 29/29 通过；默认/本地 Django check 均无问题，migration drift 仍为 `No changes detected`，相关 py_compile 通过。没有读取 SecretRef 值，没有 Route/flag/facade 变更。
- 下一次真实 diagnostic smoke 仍需新的明确批准方案：最多一个 provider 请求、使用新的 idempotency identity、禁止 retry，只输出 `error_code`、`dispatch_certainty`、固定 `diagnostic_code` 和计数；严格成功证据不足时保持 candidate，unknown 仍不得激活。

### 2026-07-22 / WP-103 unknown-outcome 只读诊断：缺少 provider server evidence

- 按恢复协议重新完整读取两份 SSOT，并复核 Git/SVN 64/80；没有执行 add、commit、push、revert、cleanup，没有重复 Neo4j、Ollama、Atlassian、门户等已通过环境探测，也没有再次调用 provider。
- 仅对 workspace 中已有日志做脱敏计数扫描：`logs/app.log` 命中 4 条 `unknown`，均只能归类为 HTTP transport 记录；扫描范围没有发现 `internal_error`、provider/adapter 异常或可用 provider server log，也没有输出、读取后持久化或回显任何响应正文、header、credential、endpoint、model、UID 或 request identity。既有日志仍按工作树保护规则不修改、不清理。
- 只读复核 adapter/Gateway 代码路径确认：adapter 的 `safe_transport_failure` 会安全折叠为 `internal_error / unknown`；在成功 HTTP 200 之后，尚可能是 SDK completion mapping 不符合 adapter 约束，也可能是 response artifact 或 parsed artifact 形成分支。没有脱敏响应形态或 provider 服务端诊断，无法安全区分，未增加猜测性修复。
- 没有重试、没有创建新的 idempotency identity、没有读取 SecretRef 值、没有激活 Route。candidate=1、active=0，生产 facade、Browser agent 和全部 workflow/secondary/caller flags 继续关闭。
- `WP-103` 仍为 `VERIFYING`。下一动作仍是取得 provider server log 或单独批准的脱敏响应形态；在 unknown outcome 解决前禁止重试和激活，后续新 smoke 必须使用新的明确诊断方案与新的 idempotency identity，并且不得持久化 raw response。

### 2026-07-22 / WP-103 production activation gate：真实 smoke 为 unknown，未激活

- 按恢复协议保护 Git/SVN 64/80 开工基线，未执行 add、commit、push、revert 或工作树清理，也未重复 Neo4j、Ollama、Atlassian、门户等已通过环境探测。用户明确批准一次最小真实内部 GPT route smoke，并批准仅在严格 smoke 成功后通过事务化 service 激活 Route。
- 默认本地 MySQL 只应用 `projects.0003_project_uid_nullable`、`projects.0004_backfill_project_uid`、`projects.0005_project_uid_constraints`、`core.0004_secret_ref` 与 `ai_orchestration.0001_initial`；未顺带应用 UI、app automation 或三套 legacy compatibility migration。创建一个只含 environment locator 元数据、不含 secret value 的 SecretRef，以及一个 candidate Route；最终 candidate=1、active=0，root/secondary flag 均为 false，caller 与生产 facade 均为 0。
- 三次失败都发生在 provider 发送前，安全分类为 credential/source unavailable 或 adapter secret-source failure。根因是同步 Django ORM credential source 被 adapter 在 async event loop 内直接调用；Internal GPT 与 Anthropic adapter 已改为在 SDK 调用前通过 `sync_to_async(..., thread_sensitive=True)` 消费 invocation-scoped credential，并新增同步数据库风格 source 不得看到 running event loop 的契约测试。secret 不缓存、不写入 SecretRef、不写入文件或持久环境变量，临时进程退出后即移除。
- 修复后只真正发送一个 provider 请求；传输层收到 HTTP 200，但 OpenAI-compatible SDK/adapter 解析或映射阶段返回固定 `internal_error`，dispatch certainty 为 `unknown`，没有形成严格 Schema 成功证据。HTTP 200 不等于 smoke 成功；按 unknown-outcome 契约没有盲目重试，条件激活未执行，Route 继续为 candidate。
- provider SDK/HTTP transport 的 INFO 日志曾输出一次 endpoint metadata；没有输出 credential、header 或响应正文。`backend.settings` 已将 `httpx`、`openai`、`anthropic` logger 设为 CRITICAL 且禁止传播，adapter 契约也验证原始 transport metadata 不传播。既有日志按工作树保护规则未修改或清理，文档不记录实际 endpoint、model、UID、locator 或 request identity。
- 一次性 smoke 脚本及对应 bytecode 已精确删除，没有保留 legacy bridge。最终验证为 provider adapter 13/13；完整 SQLite `apps.ai_orchestration` 150 项中 147 通过、3 个 MySQL-only 跳过；WP-101/WP-102 受影响组 205 项中 204 通过、1 个 SQLite concurrency 跳过；requirement/UI/MCP/legacy/activation 组 62 项中 59 通过、3 个 MySQL-only 跳过。默认/本地 Django check 均 0 issue，migration drift 为 `No changes detected`。
- 最终离线终检通过：Internal GPT、Anthropic、provider adapter tests 与 settings 四文件 py_compile 成功；四个代码文件 trailing whitespace/NUL/超过 119 字符行均为 0，双 SSOT YAML 可解析且 8 个当前状态键一致，设计文档保持 25 个编号章节、唯一第 20.5 节和 6/124 个成对 fence。目标 `git diff --check` 仅有行尾转换提示；敏感形态扫描只命中明确用于拒绝测试的 synthetic `.invalid` userinfo URL fixture，private-key/Bearer/JWT 形态为 0；临时 smoke 脚本与 bytecode 均不存在。
- `WP-103` 保持 `VERIFYING`。下一动作是通过 provider 服务端日志或经单独批准的脱敏响应形态查明 HTTP 200 后的 SDK 解析/映射失败；unknown 未解决前不得重试或激活。后续若需新 smoke，必须使用新的、明确批准的诊断方案与新的 idempotency identity，且不得持久化 raw response；production facade、Browser agent 和全部 workflow/secondary/caller flags 继续关闭。

### 2026-07-22 / WP-103 action 10 自动化与真实 MySQL 验收完成，生产激活待批准

- 按恢复协议承接已完整读取的两份 SSOT 与 Git/SVN 64/80 开工基线；全部既有 UI、前端、日志、本地数据库、migration、前序 WP 和文档改动均保留。未执行 add、commit、push、revert、cleanup，也未重复 Neo4j/Ollama/Atlassian/门户等已通过探测。
- 新增 `apps.ai_orchestration.activation`：PromptVersion/LLMModelRoute 激活使用短事务、`select_for_update` 和全 slot 固定 UID 锁序；旧 active 退休后才激活 candidate。Prompt 精确校验 template/output Schema/ToolPolicy/evaluation hash 与 artifact；Route 精确校验 endpoint alias、capability version/hash、registered provider 与调用方明确提供的 production smoke 通过证据。激活不探测 endpoint、不解析 SecretRef 值、不导入 provider SDK、不注册 facade、不修改 flag。
- resolver 精确执行 project active override→platform active fallback；缺失、多 active、未知 role、非法 name 或未持久化 project 全部以固定 `configuration_invalid` fail closed，不回显 UID、hash、endpoint 或输入。
- 首次 Route 激活测试暴露 Decimal 输入 `0.2/1/5` 与数据库回读 `0.200/1.000/5.000` 导致 canonical hash 漂移。`normalize_decimal` 现去除非语义尾零并统一正负零；新增创建→回读→生命周期保存的 route/identity hash 稳定回归。修复后通用 activation/rollout 6/6、Decimal 回归 1/1 通过。
- SQLite 完整 `apps.ai_orchestration` 共运行 148 项且无失败：145 通过，3 个显式 MySQL-only 用例跳过。真实本地 MySQL 定向 9/9 且零 skip：双 Worker claim 只有一个赢家、另一个 CAS conflict，attempt 只加一次且 transition sequence 连续；Prompt/Route 并发激活各精确一个 active；lease 过期/reap/reclaim 后旧 Worker/token heartbeat 被拒绝。MySQL 状态机+模型记录+验收组合 52/52 通过。
- 完整受影响回归无失败：WP-101 flags/wiring + WP-102 Project/SecretRef/Knowledge 共运行 205 项，其中 204 通过、1 个 SQLite 条件并发用例按设计跳过；requirement analysis、UI AI case/MCP 与 legacy facade 53/53。`apps/api_testing` 无测试文件，`apps/assistant/tests.py` 仅默认占位；其新路径由 orchestration compatibility/legacy facade 契约覆盖。本动作无前端变更，因此未重复 Vue build。
- 默认/本地 `manage.py check` 均为 0 issue，`makemigrations --check --dry-run` 为 `No changes detected`，4 个相关文件 py_compile 通过；action 文件 trailing whitespace/NUL/超长行、credential URL/token/private-key 形态和 activation 生产网络/provider SDK import 均为 0，未生成 `ui_automation.0027`。
- 操作员批准的真实内部 GPT smoke 未执行，也没有调用任何真实 provider、读取 `.env`/SecretRef 值、输出或持久化凭证/响应原文。真实 route 仍为 candidate，生产 Gateway/Dify facade 未注册，Browser agent 与全部 workflow/secondary/caller flags 保持关闭；fake/cassette/MySQL 成功不等同生产激活。`WP-103` 因此进入 `VERIFYING`，不能标记 `DONE`。
- 非产品失败均已隔离：当前 shell 无 `rg`，只读检索改用 `Select-String`；首次全 app SQLite 外层约 124 秒超时且无 Django failure，延长后 148 项无失败（145 通过/3 跳过）；首次 compile/test helper 因错误假设工具返回对象而只执行 compile；一次单测类标签写错产生 loader error，使用实际类名后通过；一次文档多 hunk patch 锚点不匹配原子失败；首次文档终检经 PowerShell pipe 传递中文精确 header literal 时出现编码假阴性，改用 ASCII 边界与版本号断言后通过。以上均无网络、业务数据库、凭证或部分文件副作用，未作为最终通过证据。
- 唯一下一动作需要新增授权：操作员明确批准最小真实内部 GPT route smoke 后，才能记录安全 smoke evidence、激活批准 route 并重跑 rollout/rollback 门槛。未获批准前继续保持 candidate/facade unregistered/flags off，不自动调用 provider。

### 2026-07-21 / WP-103 action 9 完成：legacy caller facade 与安全 surface

- 新增 `apps.ai_orchestration.legacy_facade` 及定向测试。Gateway/Dify facade 都是显式注入 seam，生产默认不注册；中央层精确映射 requirement writer/reviewer、UI case/skill 和四个 API caller，硬拒绝 Browser agent production caller。caller 开启后必须依次通过 readiness、role、route、SecretRef、显式 common Project UID 和 actor permission；legacy integer User 只用于权限校验，不作为 AIRun actor。
- Requirement 新路径在读取旧 key/endpoint/model 和创建线程前完成 dispatch，要求 facade 返回 durable `run_uid`；失败不启动 legacy daemon thread。UI v2 只接受 `dict` 并进入专用 strict `json.loads` 路径，不执行 fence/substr/repair/heuristic fallback。四个 API caller 在 facade 前保留原 API Project 权限并要求显式 common Project UID，删除所有 header value、递归敏感命名字段及 URL userinfo/query/fragment；新路径按 endpoint 固定输出类型。
- Serializer 将 `api_key` 设为 write-only，v2 不返回旧 endpoint/model 或任何原值 mask/片段；连接测试和 facade 错误使用固定安全 shape，不返回 provider body、raw content 或异常原文。Dify 使用独立 Project + `purpose=other` SecretRef facade，不进入 Gateway，也不创建 Route/Prompt/Invocation。所有 production facade/route 与 workflow/secondary/caller flags 保持关闭。
- 最终代码后 13/13 SQLite Action 9 定向、13/13 本地 MySQL 测试库定向、89/89 SQLite 受影响矩阵、138/138 全 `ai_orchestration` 通过；默认/`backend.settings_local` check、`makemigrations --check --dry-run` 与 13 文件 py_compile 通过。MySQL 13 项只证明本动作定向行为，不等于第 18.10 节完整并发、rollout/rollback 或 production activation 验收。
- 用户确认本地 MySQL 安装固定在 `F:\app\mysql`。以后若 TCP 3306 未监听，直接执行 `"F:\app\mysql\bin\mysqld.exe" --defaults-file="F:\app\mysql\my.ini"`；需要隐藏后台时使用等价 `Start-Process` 方式。不要重新搜索安装位置，也不要停止服务，除非用户明确要求。该命令只含程序与配置路径，不记录任何凭证值。
- 本动作没有调用真实 provider/network/DNS/socket，没有读取、记录、输出或持久化 credential value，没有新 migration、旧字段删除、自动 route、真实 route 激活或 `ui_automation.0027`；测试只使用注入 facade/fake 与测试数据库。开工及收尾 Git/SVN 状态均复核，全部既有改动和本地产物保留，无 add、commit、push、revert 或 cleanup。
- 双文档终检确认当前 YAML 可解析且 7 个关键状态一致，设计保持 25 个编号章节、124 个成对 fence、唯一 §20.5/`1.9.8` 版本记录；目标 diff check、未跟踪 facade 文件空白/NUL 与修改文档敏感形态扫描通过，最终 Git/SVN 为 64/80。全工作树 diff check 只命中开工前已有的 `ElementManagerEnhanced.vue` 尾部空行和行尾转换提示，未修改该用户资产。首次 YAML helper 的中文精确分隔符未命中、一次预期非零 diff check 使并行包装未回传其余结果、一次 marker 汇总受 PowerShell 引号/管道解析拒绝；均为只读且无文件、网络、数据库或凭证副作用，拆分后最终检查通过，失败命令未作为证据。
- 设计与状态升至 `1.9.8`，`WP-103` 保持 `IN_PROGRESS`。唯一下一动作是 action 10：完整执行第 18.10 节专项、完整受影响回归和 rollout/rollback 验收，核对真实 MySQL 并发与 production activation gate；在此之前全部 flags、Browser agent、生产 facade 和真实 route 继续关闭。

### 2026-07-21 / WP-103 action 8 完成：兼容 migration、引用绑定与双门闩

- `AIModelConfig`/`AIServiceConfig` 各新增 nullable Project、SecretRef、LLMModelRoute FK，`DifyConfig` 只新增 nullable Project/SecretRef；三者都有 all-null/all-bound DB constraint 与项目/角色查询索引。三套 `0003` migration 只含 `AddField/AddIndex/AddConstraint`，无数据 migration、旧字段操作、seed、环境/网络访问，也没有为纯 facade 创建 `ui_automation.0027`。
- `apps.ai_orchestration.compatibility` 只以 canonical UUIDv7 reference 绑定 row；Gateway readiness 固定验证 legacy role→LLM role、route active、Project/scope 与同一 SecretRef，Dify 明确使用 `purpose=other` 且不创建 Route/Invocation。route credential supplier 只捕获引用 UID/期望 scope，每次 invocation 调用既有 resolver，不缓存或提前消费值；错误只返回固定 code，不携带 UID、locator 或输入。
- `AI_WORKFLOW_V2` 继续是 secondary latch，`AI_WORKFLOW_V2_CALLERS` 只接受八个闭集 caller；缺失/空集合默认关闭，重复、空 token、未知 caller 和非严格 boolean fail closed。E005～E007 覆盖 secondary 非布尔、secondary 无 root、caller 非闭集或无 secondary；12 个根开关数量保持不变。
- 首轮 14 项定向的 4 个失败均为测试问题：静态扫描误把 Django 必需 `model_name=` 参数当作旧字段，另一个 readiness 用例在检查 cross-project 前仍处于 candidate，正确先返回 route inactive；收紧精确字段操作形态并显式切换测试内存状态后 14/14，通过后补强 invocation-scoped supplier 并最终 15/15。隔离测试库完成三 migration `0002→0003→0002→latest`，且均已销毁。
- 最终 15/15 action 定向、125/125 全 `ai_orchestration`、25/25 flags/wiring/requirement/assistant 回归、local check、migration drift 与 py_compile 全绿。没有业务数据库、真实 provider/network/DNS/socket、SecretRef value、legacy secret、自动 route、明文 fallback、flag 激活或 VCS 写操作。
- 最终 `git status --short`/`svn status` 已重查为 56/72 项；新增三 migration 在 SVN 中精确显示未登记，Git 仍受既有 migration ignore/未跟踪父目录折叠影响。所有条目继续作为用户资产保留，本轮未 add、commit、push、revert 或 cleanup。
- 双文档终检的首个 helper 因正则反斜杠双重转义误计 0 个 YAML/章节；第二个 helper 又把合并后的第 3 个向量示例 YAML 当成设计 §20.5，触发只读 `KeyError`。明确列出 5 个 block 的顶层键后，以第 1 个状态 block 与第 5 个设计当前状态 block 复核通过；两次失败均未写文件、联网、访问数据库或凭证，也未作为验证证据。
- 设计与状态升至 `1.9.7`，`WP-103` 保持 `IN_PROGRESS`。唯一下一动作是 action 9 requirement/UI case/API testing/Dify safe surface facade；Browser agent production caller 保持关闭，旧字段暂不删除。

### 2026-07-21 / WP-103 action 7 完成：SDK adapter、可信 endpoint 与零网络 cassette

- 新增 `InternalGPTAdapter` 和默认不注册的 `AnthropicAdapter`。两者只保存注入的 invocation-scoped credential supplier，调用时消费不可序列化的 redacted value；不缓存、持久化、日志化或公开 credential。endpoint 在任何 client 构造前精确校验 provider、HTTPS、allowed host，并拒绝 userinfo、query、fragment、控制字符、反斜杠和非法端口，不做 DNS 或网络探测。
- Internal GPT 使用正式 `Idempotency-Key`、route timeout 与 OpenAI-compatible `json_schema`，Claude 明确 `supports_structured_output=false` 并把 Schema 作为 system 指令；tool-use 只映射为 provider-neutral 数据，仍受 Gateway deny-all policy 约束。registry immutable 且默认为空，任何 real adapter 都必须显式注入，import/settings/health 不会自动激活 Claude。
- SDK 错误只映射固定安全 code/classification；只有明确底层 `httpx.ConnectError/ConnectTimeout` 才允许 `not_sent`，其余无法证明未发送的 timeout/connection failure 为 unknown。provider body/header/SDK exception text、credential 和原始 SDK object 均不进入返回值或持久记录。
- 两份 cassette 均标记 synthetic/sanitized，测试全部注入 client，无真实 endpoint。11/11 adapter、25/25 Gateway+adapter、81/81 contracts+模型记录+Gateway+adapter、110/110 全 `ai_orchestration` 回归、local check、migration drift 与 11 文件 py_compile 全绿；没有真实 provider/network/DNS/socket、secret/.env/SecretRef、legacy app/flags、migration 或真实 artifact storage I/O。
- 设计与状态升至 `1.9.6`，`WP-103` 保持 `IN_PROGRESS`。唯一下一动作是 action 8 三套 nullable compatibility migrations、SecretRef/route binding/readiness 与双门闩/caller parser；所有 migration 必须 schema-only，禁止读取或搬运 legacy secret、自动生成 route、真实 provider 调用或明文 fallback。

### 2026-07-21 / 全量范围与工期评估（只读，无 action 7 实现）

- 已按恢复协议完整 UTF-8 重读本状态文件与设计 SSOT，并重新执行 `git status --short`、`svn status`；现有 UI、前端、日志、本地数据库、migration、前序 WP 实现和文档改动均继续作为用户资产保护。
- 本次只核对全量非 `DEFERRED` 工作包、依赖、里程碑和验收门槛，以回答全量 AI 开发工期；没有开始 `WP-103` action 7，没有编辑产品代码、配置、migration 或测试，也没有重新进行任何环境探测、外部调用、秘密读取或 VCS 操作。
- 可恢复状态不变：`design_version=1.9.5`、`active_wp=WP-103`、`WP-103_IN_PROGRESS`，唯一下一动作仍为 action 7 internal GPT adapter 与默认未注册 Claude extension 的 cassette/零网络契约。

### 2026-07-21 / WP-103 action 6 完成：provider-neutral Gateway、严格输出与恢复边界

- `apps.ai_orchestration.gateway` 现只提供可显式注入的 provider-neutral `ProviderRequest/Response/Lookup/Capabilities`、`ProviderAdapter` protocol、in-memory `ArtifactManifest` seam、deterministic fake provider、严格输出解析器与同步 Gateway facade；没有 provider SDK、HTTP/socket client、日志、endpoint、credential resolver、settings 或 module-global business/provider registry。Gateway 将 route timeout、deadline、stable invocation key、Schema hash、tool-policy hash 和整型参数作为中立值传给 adapter；每个 request artifact 都先写入/验证再调用 fake provider。
- action 6 先修复了已有内在契约矛盾：设计 §4.7.5、`InvocationIdempotencyIdentity`、canonical helper、`LLMInvocation` server-derived key 与 golden vector 现在都纳入正整数 `attempt`。因此 primary/retry/fallback/schema-repair 可复用 request group，却不会让同 kind 的独立 retry 撞全局 idempotency key；无字段或 migration 变更。
- structured output 对 UTF-8、大小、空值、截断、多顶层、前后文本、duplicate key、Unicode 非 JSON whitespace、extra/domain 失败均 fail closed；仅移除一个 BOM **或**一个包住全部内容的 `json` fence，不能串接两种规范化、提取子串、补标点、改 key 或猜值。repair 只允许一个独立 `schema_repair` record，使用独立 role Prompt/route、temperature 0、deny-all，且 repair request 只保存原响应 artifact UID、Schema identity 与安全 validation path/code，不含被拒绝值。
- retry/fallback/unknown outcome 均在 invocation 事务外：connect-not-sent 与明确 retryable response 才可重试，jitter 从 invocation UID 派生，Retry-After clamp 至 120000 ms，deadline 前不 sleep/不重发；fallback 只沿显式、同 project/scope/role、能力/分类/residency 兼容的一跳 route；unknown 只 lookup，结果复用同一 record，否则 `waiting_for_provider`，不盲目 retry/fallback。成功 raw/parsed artifact 分开保存，error body/header/exception text 不进入模型、artifact、result 或日志；unsafe provider request ID 仅保留 hash，缺失 usage/cost 保持 NULL/false。
- 首轮 12 项 Gateway 测试中唯一失败是 test guard 把 `socket.socket`（asyncio 内部 wakeup 机制）也拦截，导致 fake coroutine 未启动；没有产品代码/网络失败。guard 收窄到 outbound `socket.create_connection` 后 14/14 Gateway 测试通过。随后 contracts+模型记录+Gateway 70/70、状态机+模型+Gateway 38/38、`check`、`makemigrations --check --dry-run` 与 8 文件 `py_compile` 全部通过。
- 本动作没有读取 `.env`、credential/secret reference、Cookie 或 legacy key；没有真实 provider/network、真实 artifact storage、MySQL/Neo4j/Ollama/Jira/Confluence/门户调用，也没有改 legacy app、migration、settings、URL、flag 或 action 7。SQLite 结果仍仅覆盖本地串行记录语义，真实 MySQL 并发和 adapter activation 不因 fake 测试而验收。设计与状态已升至 `1.9.5`，`WP-103` 继续 `IN_PROGRESS`；唯一下一动作是 action 7 internal GPT adapter 与默认未注册 Claude extension 的 cassette/零网络契约。

### 2026-07-21 / WP-103 action 6 开始：provider-neutral Gateway 的纯本地边界

- 已按恢复协议以 UTF-8 全文重读实施状态文件与设计 SSOT，并重新执行 `git status --short` 与 `svn status`；开工基线为 Git 53 项、SVN 66 项。现有 UI、前端、日志、本地数据库、migration、前序 WP 实现和文档改动均作为用户资产保留；没有 add、commit、push、回退、清理或重复任何已通过的环境探测。
- 已复核 action 6 的唯一规范边界：第 4.7.8～4.7.11 与第 18.10 节。计划只新增 provider-neutral、可注入的 Gateway/值对象/确定性 fake provider 及定向测试，使用已有 `LLMInvocation` 和 `ArtifactManifest` 契约；不得实现真实 SDK/HTTP/socket、读取 `.env` 或 SecretRef、修改 legacy app/flags、执行真实 artifact storage I/O 或进入 action 7。
- 本检查点尚无 action 6 产品代码、migration、配置、flag 或测试结果；下一最小步骤是审阅现有 contracts、LLMInvocation、ArtifactManifest 和测试工厂，先写定向失败测试，再实现最小纯本地行为。

### 2026-07-21 / WP-103 action 5 完成：workflow registry、CAS/lease 恢复与持久 client-idempotency digest

- 按恢复协议完整 UTF-8 读取状态文件与设计 SSOT，并在任何编辑前执行 `git status --short` 与 `svn status`；开工基线仍为 Git 53 项、SVN 66 项。UI 自动化、前端、日志、本地数据库、migration、WP-101/102/103 前序实现及双文档原有改动全部视为用户资产保留；没有 add、commit、push、回退、清理或重复任何已通过的环境探测。
- `apps.ai_orchestration.workflows.registry` 现在只提供显式注入的 immutable WorkflowDefinition/WorkflowStageDefinition 与 DeterministicStageRegistry；没有 import-time 业务 workflow/handler 注册。workflow hash 从固定 stage DAG、required/max-attempts、executor 与 output contract 服务端派生，未知/重复/非闭集定义均 fail closed。
- `state_machine` 固定 Run/Stage 合法转换、Run→Stage 短事务锁序、expected-version CAS、append-only transition sequence、required/optional stage 语义、safe checkpoint pause/cancel、ready claim/随机 UUIDv4 lease/heartbeat、expiry watchdog/retry/dead-letter、审计 actor/reason requeue、child Run 创建和 parent supersede。deterministic handler 只在 claim 事务提交后运行；输出 ArtifactManifest 在 ack 前按 project/type/hash 再校验，checkpoint 保持 reference-only。handler 异常只留下固定 error code 与 SHA-256 digest，原异常文本不进模型或普通日志。
- action 5 补齐跨进程恢复所需的持久化 client idempotency 边界：`AIRun.client_idempotency_key_digest` 是原始客户端 key 的 SHA-256，带 `(project, digest)` 唯一约束和 SHA-256 check；完整 `idempotency_key` 仍是 canonical Run identity hash。创建与 child Run 服务先按 digest 取既有 Run：identity 相同复用，不同固定 conflict；原始 key 从不写入模型、migration、日志或文档。现有 legacy User 尚无 canonical UUIDv7 identity，因此 non-null actor 继续 fail closed，未擅自改 legacy 用户模型。
- 定向验证均使用 `backend.settings_local` 的隔离 SQLite 测试库：状态机 13/13、模型记录 29/29、migration round-trip 2/2（50.701 秒）、纯 app 40/40、flags/wiring+pure app 61/61 通过，拆分覆盖总集 105 项。`python manage.py check --settings=backend.settings_local`、`makemigrations --check --dry-run --verbosity 2 --settings=backend.settings_local` 和 8 文件 `py_compile` 均通过。直接合并 state-machine/model-record/migration 命令只被外层 64 秒时限终止，未输出 Django failure；拆分后取得完整通过结果。临时迁移测试日志仅位于系统临时目录，确认后已删除。
- 本动作未实现 Gateway/provider adapter、SDK、socket、真实模型调用、legacy facade/flags 或业务 API，未读取 `.env`、SecretRef locator/value、Cookie、legacy key 或数据库业务记录，未访问 MySQL/Neo4j/Ollama/Atlassian/门户。SQLite 结果明确不等于真实 MySQL 双 Worker/CAS 并发验收，`AI_WORKFLOW_V2` 与全部 workflow/legacy caller flags 仍保持关闭。
- 文档已升至并保持 `1.9.3`：设计第 4.7.14、20.3、20.5、21.4 与结尾摘要以及本状态文件均转为 action 5 completed/action 6 next。`WP-103` 仍为 `IN_PROGRESS`；唯一下一动作是 action 6 provider-neutral Gateway、artifact/result record、deterministic fake provider、strict structured output/最多一次 repair、timeout/retry/fallback/unknown-outcome 定向测试。不得调用真实 provider、读取 secret、修改 legacy app/flags、联网或提前进入 action 7。

### 2026-07-21 / WP-103 action 4 完成：八治理模型、不可变约束与初始 migration

- 按恢复协议承接已完成的 UTF-8 全量读取证据：实施状态 1,566 行、设计 SSOT 3,711 行，并以开工 `git status --short` 53 项、`svn status` 66 项为保护基线。既有 UI、前端、日志、本地数据库、migration、WP-101/102/103 前序实现和双文档改动全部保留；没有 add、commit、push、回退或清理，也没有重复 Neo4j/Ollama/Atlassian/门户等已通过环境探测。
- 新增 `model_support.py`、`run_models.py`、`context_models.py`、`llm_models.py`，统一由 `models.py` 公开八模型。全部治理主键使用 UUIDv7；Run/Stage/Invocation identity、Context/Trace/Prompt/Route server-derived hash、ArtifactManifest project/type/hash 再校验、strict SemVer/model/timeout/price/currency、SecretRef purpose/status/scope、cross-run/stage/project 与安全字符串表示均在模型边界 fail closed。
- `AIRun` 只验证并冻结由后续 service 提供的 Run idempotency key，不增加 SSOT 未定义的 actor/client digest 字段；精确 Run 公式留给 action 5 创建 service。Stage/Invocation 因公式输入已在关系和字段中，保存时按 action 3 helper 重算 key。checkpoint 接受确定性空对象或严格 reference-only schema，最多 65,536 canonical bytes，并校验可选 run UID/workflow/current stage 与治理记录一致。
- 普通 save 通过持久 identity 快照拒绝首次保存后的身份改写；code-owned QuerySet/Manager 拒绝 identity/active-slot 的 `update` 和 `bulk_update`。`AIRunTransition` 在实例与 QuerySet 的 save-after-create/update/bulk_update/delete 路径均 append-only。Prompt/Route active slot 是 server-derived nullable unique hash；Stage processing 必须持有完整 owner/UUIDv4 token/expiry lease，其他状态必须全空。
- `LLMInvocation` 对 request/result artifact 做 project/type/hash 配对，成功态要求 accepted dispatch、response/parsed artifact+hash、closed finish reason 与 completed time；usage/cost 缺失保持 NULL，`cost_complete=false` 不允许伪造 0/currency。合法 provider request ID 保留并 hash，不合法原文在 CharField 校验前丢弃且只保存 UTF-8 SHA-256。Route fallback 限定同 scope/project/role、单跳、相同 residency，且 bool capability/token/classification 不低于主 route。
- 首版运行时测试发现默认空 checkpoint 被 `blank=False` 提前拒绝；修为显式 `blank=True` 后继续。首版 DB 旁路测试发现 nullable regex 分支可因 SQL 三值逻辑以 UNKNOWN 通过；所有必须有值的 active/output/result/request-ID/price/cost/requeue/degraded 分支补齐显式 `IS NOT NULL`，并把 processing lease 改成双向状态约束。修正后 11/11 静态/纯校验、29/29 模型/immutability/DB constraint 测试通过。
- `ai_orchestration.0001_initial` 精确依赖 `core.0004_secret_ref`、`projects.0005_project_uid_constraints` 与 `AUTH_USER_MODEL`，只含八个 CreateModel、循环 FK 所需三个 AddField 及 AddIndex/AddConstraint；历史模型 bases 仅 `models.Model`，无 `RunPython/RunSQL`、seed、legacy import、环境读取或网络调用。2/2 migration 测试在隔离 SQLite 库完成无表→0001、unique/check 验证、反向无表与恢复完整 leaf，测试库已销毁；未把 SQLite 声称为真实 MySQL 并发验收。
- action 4 最终定向为 42/42；WP-101 flags/wiring + 整个 ai_orchestration（含 action 3 contracts、health、action 4）合并窄回归为 92/92。默认/本地 Django check、全局 `makemigrations --check --dry-run` 与 9 文件 py_compile 通过。9 个 action 文件无 trailing whitespace/NUL，8 个非生成文件无超过 119 字符行；非空敏感赋值、credential URL、known token/private-key、production network/environment/logging 路径均为 0。
- 首次 whitespace helper 在 PowerShell 单引号 pattern 中使用反引号而误把普通结尾字符计为 20 项；改用 `\x20/\x09` 后全部 action 文件为 0。该只读误报没有修改文件或接触外部状态。最终 Git/SVN 仍为开工 53/66 项；新增 action 文件折叠在既有未登记 `apps/ai_orchestration/` 下，不能以状态计数不变替代文件审计。
- 文档收尾再次确认全局 migration drift 为 `No changes detected`；状态/设计 2/3 个 YAML、6/124 个成对 fence、25 个编号章节及 8/8 当前状态键一致。双文档 concrete sensitive assignment、credential URL、known token/private-key 与 NUL 均为 0，目标文档 diff check 通过；全工作树仍只命中开工前 `ElementManagerEnhanced.vue:2023` EOF 空行。首轮校验 helper 因 PowerShell 管道中的中文断言字面量编码产生假阴性，改用 ASCII 锚点复核后全绿，未修改文件或接触外部状态。
- `WP-103` 保持 `IN_PROGRESS`，设计版本保持 `1.9.2` 且无 deviation。唯一下一动作是 action 5 workflow registry、Run/Stage CAS/state transition、claim/lease/heartbeat/watchdog/checkpoint/child Run 和 deterministic non-LLM stage；在完成前不得实现 Gateway/provider adapter、修改 legacy app/flags、读取 secret 或联网。

### 2026-07-20 / WP-103 action 3 完成：纯闭集、canonical hash、三层幂等与 ToolPolicy v1

- 按恢复协议以 UTF-8 完整读取当前 1,442 行实施状态文件和 3,699 行设计 SSOT；状态/设计发生输出截断的区间均以更小分片补读。随后重新执行完整 `git status --short` 和 `svn status`，开工仍为 53/66 项，并以定向递归确认仓库 `AGENTS.md` 为 0。已有 UI、前端、日志、本地数据库、migration、WP-101/102/103 action 1～2 和双文档改动全部按用户资产保留，没有 add、commit、push、回退或清理。
- 新增 `apps/ai_orchestration/contracts.py` 与 `tests_contracts.py`，没有修改现有 `models.py`、migration、legacy app、feature flags、settings、URL、health、task 或 provider 代码。纯模块固定 10 个 run type、15 个 role、2 个 provider、8 个 legacy caller，以及 Run/Stage/Invocation/Retrieval/Prompt/Route status、invocation kind、scope、classification、dispatch certainty、18 个 safe/CAS error、5 个 tool effect 和 2 个 approval requirement 等 18 类闭集；closed parser 接受对应 enum/普通字符串/字符串子类并规范化，unknown、bool 和其他类型 fail closed。
- `canonical_json_bytes/hash` 只接受 exact JSON native null/bool/int/finite-float/str/list/dict，使用 sorted keys、compact separators、UTF-8、`ensure_ascii=False`、`allow_nan=False`；递归拒绝 NaN/Infinity、循环、非字符串 object key、UUID/Decimal/tuple/set/bytes 和 scalar/container subclass。错误为不含输入值的固定消息；bool 保持 JSON boolean，不误作普通 int。
- Run/Stage/Invocation identity 都是 strict、frozen、`extra=forbid` Pydantic 2 值对象；UUIDv7 只接受标准库 UUIDv7 或 canonical lowercase/hyphen string 并统一为 string，identifier/version/hash/enum 均严格校验。三个公式逐字段构造 JSON object 后 canonical hash，未使用字符串拼接；三组 exact bytes 与 SHA-256 golden vector 固定了 `null`、key order、role/kind、Schema/tool/parameter identity。
- `ToolPolicy v1` 默认精确 deny-all；tool/effect 去重排序，`forbidden` 永不允许，非空 allow policy 必须正 call budget、effect 和每个 tool 的 argument Schema hash，`sensitive_write` 必须 explicit approval。mapping 使用 `mappingproxy` 深冻结并提供确定性 Pydantic serializer；`policy_hash` 是除自身外 canonical identity 的 computed field，caller 传入会被 extra-forbid 拒绝。unknown/malformed tool/effect/hash/call/approval、预算耗尽或未批准全部返回 deny。
- 测试先按预期因 `contracts` 尚不存在而 import 失败；首版实现执行 25 项时 23 通过、1 失败、1 error，首因分别为手工抄写的 canonical JSON golden SHA 常量错误，以及 deep-frozen `mappingproxy` 需要显式 Pydantic serializer。修正后 25/25，通过补全 safe/CAS error 与 scope 全闭集后最终 26/26；这些失败均在纯内存测试内，无文件、数据库、网络或凭证副作用。
- 最终 `python manage.py test apps.ai_orchestration --settings=backend.settings_local` 为 29/29；flags+wiring+app 合并窄回归为 50/50，均跳过未使用数据库。默认/本地 Django check、`makemigrations --check --dry-run` 和两文件 py_compile 通过。两文件 trailing whitespace、NUL、超过 119 字符行、非空敏感赋值、credential URL、known token/private-key 均为 0；AST 测试确认 production contract 无 Django model/provider SDK/network/logging import。
- 首个 Git/SVN/AGENTS 并行批次因 AGENTS 零匹配的 `rg` 退出码 1 未返回其余结果，随后拆分完整重跑；一次 whitespace helper 把 PowerShell 单引号内的反引号误作 tab，产生 4 个假阳性，改用十六进制空白类确认 0。两者均只读、未用作最终证据，也未访问 database/.env/secret 或外部服务；没有重复 Neo4j/Ollama/Atlassian/门户探测。
- 设计升至 `1.9.2`，第 4.7.10 节补齐 ToolPolicy version/effect/approval/hash/deny 语义，第 4.7.11 节把 18 个 safe/CAS error 固定为闭集；这只精确化 `DEC-017` action 3 契约，没有新增架构偏差。`WP-103` 保持 `IN_PROGRESS`，唯一下一动作是 action 4 八模型、`ai_orchestration.0001_initial`、constraints/immutability 与隔离 migration 测试；不得提前实现 state machine/Gateway/provider 或修改 legacy/flags。
- 文档/工作树终检通过：状态/设计 2/3 个 YAML、6/124 个成对 fence、25 个编号章节和 8/8 状态键一致；目标四文件非空敏感赋值、credential URL、known token/private-key 与 NUL 为 0，双文档 diff check 仅行尾提示。全工作树仍只命中开工前 `ElementManagerEnhanced.vue` EOF 空行；最终 Git/SVN 与开工相同为 53/66 项，新增两个 action 文件折叠在既有未登记 `apps/ai_orchestration/` 下，未改变 VCS 登记状态。

### 2026-07-20 / WP-103 action 2 完成：接受 DEC-017，固定 AIRun / Context / LLM Gateway 精确契约

- 按恢复协议以 UTF-8 分段完整读取当前 1,286 行实施状态文件和 3,112 行设计 SSOT；工具输出曾截断的状态 900～1,199 与设计 2,750～2,999 区段已用 100 行小分片补读。重新执行完整 `git status --short` 和 `svn status`，开工仍为 53/66 项；已有 UI 自动化、前端、日志、本地数据库、migration、WP-101/102/103 action 1 与双文档改动全部保留，没有 add、commit、push、回退或清理。
- 接受 `DEC-017`，选择“统一持久治理核心 + compatibility facade + 外部 SecretRef + 双门闩/闭集 caller 渐进切换”；拒绝在四个 app 永久维持各自重试/Schema/任务状态，也拒绝一次硬切并删除旧配置。新 v2 caller 一旦被选择，配置/SecretRef/provider 失败必须 fail closed，不能在同一请求回退明文 key。
- 第 4.7 节固定八个模型：`AIRun`、`AIRunStage`、`AIRunTransition`、`ContextBundle`、`RetrievalTrace`、`PromptVersion`、`LLMModelRoute`、`LLMInvocation`。Run/Stage 使用 expected-version CAS，Stage 使用 UUIDv4 lease；transition append-only；checkpoint 只含 UID/version/hash/ref，最多 64 KiB；Run/Stage/Invocation 分别使用 exact canonical JSON/SHA-256 幂等键。
- Prompt/route 内容 identity 不可变，active slot 使用 nullable unique hash 避免依赖 MySQL partial unique；endpoint 只能来自受信 registry alias，credential 只通过同 scope/purpose 的 SecretRef。内部 GPT adapter 固定官方 async SDK 且 SDK retry=0；Claude 默认不注册，只可作为显式批准的单跳 fallback；Dify 是 external workflow，不创建 route/invocation。
- Gateway 固定 strict Pydantic 2/extra-forbid structured output；本地只允许移除单个 UTF-8 BOM 或包住全部内容的单个 JSON fence，禁止 heuristic JSON 修复。最多一次独立 `schema_repair` invocation，ToolPolicy 默认 deny-all。connect-not-sent/明确 retryable 响应才重试；read timeout 的 unknown outcome 先 lookup/reconciliation，不能盲目重发或自动把数据发给 Claude。usage/cost 缺失保持 NULL，不伪造 0；provider body/header/SDK exception 不进普通模型、日志或 API。
- migration 顺序固定为 `ai_orchestration.0001_initial` 八模型、requirement/API testing 的 `0003_ai_gateway_compat`、assistant 的 `0003_dify_secret_ref_compat`；全部 schema-only、无 RunPython/RunSQL/secret read/copy/log。`ui_automation.0027` 不为纯 facade 无故创建。三套旧配置只加 nullable project/SecretRef/route link，由管理员先外部配置再显式绑定；旧字段零读观察后另立删除 migration。
- rollout 固定 root `TESTHUB_AI_ORCHESTRATION_ENABLED` + secondary `TESTHUB_AI_WORKFLOW_V2_ENABLED` + `TESTHUB_AI_WORKFLOW_V2_CALLERS`；全部默认关闭，非法组合由 `E005`～`E007` 拒绝。先 requirement generation，再 UI case/skill、四个 API caller；Browser agent 只建 seam，生产迁移留 `WP-602`；不自动双调用 shadow。
- 第 18.10 节固定 contracts、八模型/migration、CAS/lease/watchdog、Context/Prompt/route、fake Gateway/repair/retry/fallback/unknown outcome、usage/cost/security、legacy/flags、MySQL 并发和 route activation 专项矩阵。真实 MySQL 并发缺失时 WP 必须保持 `VERIFYING`/flag off；真实内部 route smoke 未显式通过时 route 保持 candidate。
- 本动作只修改两份上下文文档，没有生成产品代码、model、migration、Prompt/route 记录，也没有运行产品测试、真实 provider smoke或已通过的环境探测；未读取数据库记录、`.env`、credential source 或 legacy key。首次并行 AGENTS 检查因零匹配 `rg` 返回 1、一次递归枚举超时、一次 Windows wildcard `rg` 路径错误均已改用精确只读命令复核，均无文件/网络/数据库/凭证副作用。
- 文档终检通过：状态/设计 2/3 个 YAML、6/124 个成对 fence、25 个编号章节、8/8 状态键、10/10 run type 与 15/15 role 唯一；旧 waiting/idempotency/模糊 JSON-repair marker 为 0，敏感赋值、credential URL、常见 token/private-key 和 NUL 为 0。目标文档 diff check 仅行尾提示；全工作树仍只命中开工前 `ElementManagerEnhanced.vue` EOF 空行。一次一致性补丁因旧锚点原子失败，拆分后成功且无部分修改。
- `WP-103` 保持 `IN_PROGRESS`。唯一下一动作是 action 3 纯 contracts/enums/canonical JSON/hash/ToolPolicy 与定向单元测试；在其完成前不得创建 Django model/migration、修改 legacy app/flags、导入 provider SDK、读取 secret、联网或实现 Gateway/state machine。

### 2026-07-20 / WP-103 action 1 完成：AIRun / LLM Gateway / SecretRef migration 静态边界盘点

- 按恢复协议以 UTF-8 分段完整读取 1,173 行实施状态文件和 3,097 行设计 SSOT，检查 `git status --short` 53 项与 `svn status` 66 项，并确认仓库没有 `AGENTS.md`。开工前已有的 UI 自动化、前端、日志、本地数据库、migration、WP-101/102 与两份文档改动全部按用户资产保留；本动作没有 add、commit、push、回退、清理或 VCS 登记变化。
- `apps.ai_orchestration` 当前只有 15 个骨架文件；models/tasks/admin 均为占位，migration 目录只有 `__init__.py`，仅暴露固定无秘密 health。没有 `AIRun`、`ContextBundle`、`RetrievalTrace`、`PromptVersion`、模型路由/调用记录、Gateway protocol/provider adapter、状态机、Celery task 或业务 API，`ai_orchestration.0001_initial` 仍可从受治理的新模型开始。
- 静态确认三套 legacy 配置：requirement analysis 的 `AIModelConfig`、API testing 的 `AIServiceConfig`、assistant 的 `DifyConfig` 均仍有明文 secret 字段，且 serializer/query scope/error handling 的安全程度不一致；未读取任何数据库记录或字段值。`apps.requirement_analysis.ai_models` 还包含一套无人导入的重复实现，当前不删除，待兼容方案固定后处理误导入风险。
- 现有模型调用至少分散在四个 app：requirement analysis 以 raw httpx 加 daemon thread/私有 event loop 运行旧任务，UI automation 同时使用 raw requests 和 LangChain ChatOpenAI，API testing 至少 5 个 action 直接 requests，assistant 有两处 Dify REST surface。当前没有统一 idempotency、provider result、Pydantic/JSON Schema 输出、Retry-After、安全错误分类、token/context/cost/request ID 持久化、ToolPolicy 或能门闩旧路径的二级 flag；已有依赖足以实施，不需要重新安装或探测模型环境。
- migration 边界固定为只在新表/nullable compatibility link 上前进：`ai_orchestration.0001_initial` 依赖 `core.0004 + projects.0005 + AUTH_USER_MODEL`，其余候选为 requirement_analysis/api_testing/assistant 的 `0003` 与 ui_automation 的 `0027`。任何 migration/RunPython 都不得读取、复制、记录或输出旧 secret；管理员必须先在环境/Vault 配置并显式绑定 SecretRef，验证 dual-read 后关闭 legacy read，最后以独立 migration 清空/删除旧字段。现有 ignore 规则要求提交时精确 force-add migration，禁止 `git add .`。
- action 2 的设计边界已收敛为：核心 AIRun/Context/Prompt/Invocation/Gateway 与 requirement generation 属于 WP-103；UI case generation、API testing 通过 compatibility facade 纳入统一 Gateway；Browser Use 先兼容 Gateway、完整 AIRun/browser workflow 留给 WP-602；Dify 是 external workflow 而不是 LLM provider，只纳入 SecretRef 与安全错误兼容；MCP secret 留给所属 WP/WP-801。该边界尚未成为 accepted 决策，必须先由 `DEC-017` 固定 Schema、状态机、迁移、rollout/rollback 和专项测试后才能写代码。
- 本动作是无产品变更的只读审计，因此没有重跑 WP-102 的 212 项矩阵、既有 AI 测试或已通过的 Neo4j/Ollama/Atlassian/门户探测。四类只读 helper 问题均已修正后完成盘点：零匹配 `rg` 的退出码导致首批编排提前结束、一次假设了不存在的 assistant URL 文件、带 BOM 的 Python 文件需以 `utf-8-sig` 解析、一次 PowerShell 正则引号解析失败；均无文件或外部副作用，也未接触凭证值。
- 文档终检确认状态/设计分别有 2/3 个可解析 YAML block、6/100 个成对 Markdown fence、25 个编号设计章节，8 个关键状态一致；非空敏感赋值、credential URL、常见 token/private-key 形态和 NUL 均为 0，目标文档 diff check 仅有行尾转换提示。首个 YAML helper 因 PowerShell 引号处理在 parse 前失败，改用无反引号构造后通过且无副作用；最终 Git/SVN 仍为开工时的 53/66 项。
- `WP-103` 现为 `IN_PROGRESS`，action 1 完成。唯一下一动作是 SSOT/ADR 设计门；在接受 `DEC-017` 前不得创建 migration、读取/搬运旧 key、调用真实模型、修改旧 AI 流程或实现产品代码。

### 2026-07-20 / WP-102 action 10 完成并通过最终验收 → WP-103 READY

- 按恢复协议以 UTF-8 完整读取最新实施状态文件和设计 SSOT，复核第 4.6.6、18.9、20.5 节，并在实施前检查 Git/SVN；仓库没有 `AGENTS.md`。工作树原有 UI 自动化、前端、日志、本地数据库、migration 及前序 WP 资产全部保留，本动作只新增 `apps/knowledge/projections/reconciliation.py`、`apps/knowledge/tests_projection_reconciliation.py` 并更新两份上下文文档，没有 add、commit、push、回退或清理。
- 新增无全局实例的 `ProjectionReconcilerRegistry`，按 `(target, aggregate_type)` 精确注册 deterministic fake reconciler。`ProjectionDrift` 为 frozen/slotted 且只有规范要求的 11 个字段，接受 `missing/unexpected/hash_mismatch/offset_mismatch/stale/none` 闭集；check 使用显式 context，测试在 `SimpleTestCase` 下证明零数据库访问，返回身份与初始空 repair event UID 均再次校验。
- check/provider 故障统一为不含输入或 provider 原始异常的固定错误，不写日志；报告没有正文、payload、secret 或任意扩展字段。repair 要求调用方已处于 `transaction.atomic()`，plan 经过既有 canonical payload/敏感内容校验，只调用 `enqueue_projection_event` 写入 head-ordered event；自动生成或显式复用 UUIDv7 causation，同 causation/同内容直接返回已有 event UID 且不消耗 sequence，同 causation/变更 plan 固定冲突，外层 rollback 不留 cursor/event。
- 规范终检发现草稿曾返回额外 result wrapper，而第 4.6.6 节明确要求直接返回 event UID；在形成完成证据前改为返回标准库 UUIDv7，并重跑全部相关矩阵。最终 21/21 Reconciliation 定向通过，Projection 三模块 93 通过/1 条件跳过，WP-102 全量窄回归发现 212 项、211 通过/1 条件跳过；唯一跳过仍是当前无真实 MySQL 的双 worker 并发测试，明确记录为未验收，未以 SQLite 替代。
- 默认/本地 Django system check、全局 migration drift、两文件 py_compile 均通过；两文件 trailing whitespace、NUL、超长行、非空敏感赋值、credential URL、known-token、生产网络/logging/on_commit/Celery/隐式 registry 计数均为 0。未读取凭证源、legacy 敏感字段，未连接 Qdrant、Neo4j、S3/MinIO、Vault、模型网关或注册真实 handler/reconciler/周期任务。
- 第 18.9 节专项矩阵无未解释失败，`WP-102` 标记 `DONE`；依照既有交接规则本轮不自动启动后继实现，将 `WP-103` 排为 `READY`。其首动作只做 AIRun/AIModelConfig/LLM 调用与 SecretRef/migration 边界静态盘点，不读取配置值、不调用模型网关、不生成 migration。

### 2026-07-20 / WP-102 action 9 完成：Projection Outbox dispatcher、lease 与 dead-letter 恢复

- 按恢复协议以 UTF-8 完整读取 974 行实施状态文件和 3,087 行设计 SSOT，重新检查 Git/SVN，并确认仓库没有 `AGENTS.md`。当前工作树已有大量 UI 自动化、前端、日志、数据库、本地产物及 WP-101/102 未登记改动；本动作只新增 `apps/knowledge/projections/registry.py`、`dispatcher.py` 与 `tests_projection_dispatcher.py` 并更新两份上下文文档，没有修改模型/migration/settings/URL/admin/task，没有覆盖、回退、清理、add、commit 或 push 任何既有资产，也没有读取 `.env`、凭证记录或 legacy 敏感字段。
- 新增显式 `ProjectionHandlerRegistry`，以 `(target, event_type, schema_version)` 精确匹配，重复或非法 registration fail closed，模块没有全局 registry 或 import-time handler。handler 只接收 frozen `ProjectionEventEnvelope` 和深拷贝 payload，可取得 event `idempotency_key` 实现 already-applied；claim 只选择已注册、pending/retry、到期且 `sequence=last_completed+1` 的聚合 head，在自行持有的短事务中写 processing、递增 attempts、opaque worker、随机 UUIDv4 lease token 和 expiry。
- 生产 MySQL 分支强制 `select_for_update(skip_locked=True)`，缺少 row lock/skip-locked 能力时明确失败；SQLite 分支只提供不带 skip-locked 的串行 fallback。claim/ack/retry/dead-letter/reaper/requeue 都拒绝被包入调用方外层事务，确保 handler 在 claim 提交后执行。ack/retry/dead-letter 在新事务按 cursor→event 顺序加锁，并同时校验 UUIDv7 event、UUIDv4 token、processing、未过期 lease 和当前 head；wrong/stale/expired/reused token 均不改变状态。
- 成功 ack 清 lease、写 completed_at，并且只从 `sequence-1` 推进 cursor 一次。retry 使用 event UID 派生的确定性 0～20% jitter、指数退避和 300 秒上限；达到 event `max_attempts` 或显式 permanent error 时进入 dead-letter且不推进 cursor。未知 handler exception 固定为 `handler_unexpected`；原始 exception 只在内存计算 SHA-256 digest，模型和普通日志只保留安全 code/digest，不写 payload、响应或原始文本。
- lease reaper 只处理已过期 processing head，保留 attempts，未耗尽时立即 retry、耗尽时 dead-letter；显式 requeue 只接受当前 head dead-letter 和已持久化 actor/非秘密 reason code，重置 attempts、清 lease、立即 retry、增加审计计数，同时保留最近 dead-letter 时间与 error evidence。fake handler 模拟“外部成功、ack 前崩溃”后通过 expiry→reap→新 lease 重试，两次 handler 调用只产生一个 idempotency effect，cursor 只推进一次；dead-letter 在 requeue/成功前持续阻塞后续序列。
- 最终定向发现 35 项：本地 SQLite 下 34/34 可执行项通过，真实 MySQL 双 worker 并发 1 项因当前数据库非 MySQL 明确跳过；无数据库分支测试确认 MySQL 会请求 `skip_locked=True` 且缺能力 fail closed，但未把它报告为真实 MySQL 并发验收。最终合并发现 191 项，190 通过/1 条件跳过；默认/本地 Django check、全局 migration drift、三文件 py_compile、trailing whitespace/NUL/超长行及敏感赋值/credential URL/known-token/生产网络/logging/on_commit/Celery 扫描均通过，隔离数据库已销毁。
- 首轮定向的集中失败来自 registry 用 `type(x) is str` 拒绝 Django `TextChoices` 字符串枚举；修正为接受字符串子类并立即规范为普通字符串后全绿。随后补强 owned transaction boundary、严格 UID/token、worker ID、MySQL 能力分支与无输入回显测试，最终 34 通过/1 环境跳过。`WP-102` 保持 IN_PROGRESS；唯一下一动作是 Reconciliation registry/frozen drift/fake check/repair，只通过现有 enqueue，不实现真实 reconciler/handler、Celery 周期任务或外部连接。

### 2026-07-20 / WP-102 action 8 完成：Projection Outbox canonical payload、Schema 与事务 enqueue

- 按恢复协议以 UTF-8 完整读取 865 行实施状态文件和 3,081 行设计 SSOT，重新检查 Git/SVN，并确认仓库没有 `AGENTS.md`。当前工作树已有大量 UI 自动化、前端、日志、数据库、本地产物及 WP-101/102 未登记改动；本动作只修改 `apps/knowledge/models.py`，新增 `apps/knowledge/projections/`、`knowledge.0001_initial`、`tests_projection_outbox.py` 并更新两份上下文文档，没有覆盖、回退、清理、add、commit 或 push 任何既有资产，也没有读取 `.env`、凭证记录或 legacy 敏感字段。
- 新增 `canonical_projection_payload`、payload hash 与 projection identity/idempotency helper：只接受精确 JSON 原生类型，固定 sorted/compact/UTF-8/`ensure_ascii=False`/`allow_nan=False` 和 262,144-byte 上限，递归执行 NFKC/小写/连字符与空白规范化后拒绝 16 个敏感完整 key，并拒绝明显 Authorization、Cookie header 与 PEM private-key 字符串；`token_count`/`secret_ref_uid` 等完整键非误报。循环结构、非有限数值、非 JSON 类型和非 canonical UUID 均 fail closed，错误不回显命中 key/value。
- 在 `apps.knowledge.models` 新增私有 `ProjectionAggregateCursor` 与 `ProjectionOutboxEvent`：Project/cursor 均为 `PROTECT`，event/aggregate/causation 使用 UUIDv7，lease token 限 UUIDv4；固定三种 target、五种 status、1～32 `max_attempts`，包含 pending/processing/retry/succeeded/dead-letter、lease/error/dead-letter/requeue/audit 全部字段。聚合 identity、`cursor+sequence`、幂等键均唯一，target/identifier/schema/digest/status/sequence/attempts/code 有 DB checks；event payload hash/idempotency 由服务端公式覆盖，模型身份不可变。
- 新增 `knowledge.0001_initial`，精确依赖 `projects.0005_project_uid_constraints + AUTH_USER_MODEL`，只创建 cursor/event 两张基础表、索引与约束，没有 `RunPython`/`RunSQL`、后续 KnowledgeSource/ArtifactRevision/AIRun 表或真实数据库 migrate。隔离测试库完成无表→`knowledge.0001`→反向无表→恢复 leaf 的 forward/reverse 验证并销毁。
- 新增 `enqueue_projection_event`：显式检查所用 connection 已位于调用方业务 `transaction.atomic()`，先查幂等键，再用 `select_for_update().get_or_create()` 竞态安全锁定/创建 cursor，锁内复查后分配并递增 sequence；嵌套 savepoint 只用于唯一约束最终裁决。同 causation/内容重复返回原 event 且不消耗 sequence，新 repair causation 产生连续新 event；调用方 rollback 后业务写、cursor、event 与增量均不存在。未使用 `transaction.on_commit` 创建事件，未导入网络/logging client或访问任何外部服务。
- 最终 38/38 定向测试与 156/156 合并窄回归通过；覆盖 exact canonical bytes/hash、UTF-8/排序/有限浮点、256 KiB 边界、全部敏感 key 及变体/安全非误报、明显敏感值、UUID、完整模型字段、DB constraints、幂等/repair/独立 cursor/rollback、migration 往返、无 API/admin、零 socket/on_commit。默认/本地 Django check、全局 migration drift、六文件 py_compile 与文件/敏感赋值/credential URL/known-token/生产网络/logging 扫描均通过。测试只证明 SQLite 串行语义，未声称 MySQL 并发或 `skip_locked` 验收。
- 首轮 37 项定向测试唯一失败是首尾空白会把敏感 key 规范化为带首尾下划线；修正为移除分隔符填充后 37/37 通过，终检再补强短材料 Authorization scheme、单一常见会话 Cookie、持久化 Project identity、cursor ID 与 `max_attempts` 严格校验并扩展至 38/38，随后最终 156 项合并回归再次全绿。`WP-102` 保持 IN_PROGRESS；唯一下一动作是 dispatcher 核心状态机、handler registry、head-only claim、lease/ack/retry/dead-letter/reaper 与显式 requeue，只用 fake handler，不实现 reconciliation、真实 handler、Celery 调度或外部连接。

### 2026-07-20 / WP-102 action 7 完成：Secret resolver、environment/Vault provider 与 redacted value

- 按恢复协议以 UTF-8 完整读取 786 行实施状态文件和 3,075 行设计 SSOT，重新检查 Git/SVN，并确认仓库没有 `AGENTS.md`。当前工作树已有大量 UI 自动化、前端、日志、数据库、本地产物及 WP-101/102 未登记改动；本动作只新增 `apps/core/secrets/` 与 `apps/core/tests_secrets.py` 并更新两份上下文文档，没有覆盖、回退、清理、add、commit 或 push 任何既有资产，也没有读取 `.env` 或凭证记录。
- 新增稳定入口 `apps.core.secrets.resolve_secret`/`SecretResolver`：输入 SecretRef UUIDv7、显式 `expected_project_uid`（`None` 表示 platform scope）和 `expected_purpose`，加载引用后严格按 scope/project → purpose → active status → provider 顺序 fail closed。缺失/非 canonical 引用、跨项目或平台越权、purpose mismatch、revoked、unsupported/unavailable provider、缺值和 provider 故障均只返回固定安全错误码/消息，不带 UID、locator、provider 原始异常或解析值。
- `EnvironmentSecretProvider` 只接受既有大写 ASCII locator/空 version，并在每次 `resolve` 的确切时刻读取该进程环境；resolver/provider/result 均不保存跨调用值缓存。`RedactedSecretValue` 不是字符串子类，无公开 value 属性或 `__dict__`，`str/repr/format` 固定为 `[REDACTED]`，只有显式 `consume()` 返回当前调用栈所需值，并拒绝默认 JSON 与 pickle 序列化。
- 新增 `VaultSecretProvider` protocol 和默认 `UnavailableVaultProvider`；默认实现不导入 Vault/HTTP/socket client，直接以安全 unavailable 失败。本动作仅用进程内 deterministic fake 验证协议注入，未访问真实 Vault、Qdrant、Neo4j、S3/MinIO 或其他外部服务；没有新增 serializer/view/router/admin，现有 core router/serializer 无 SecretRef CRUD。
- 新增 12 项定向测试，覆盖 environment 成功/即时二次读取、platform scope、缺失环境值、缺失/非 canonical 引用、跨项目/平台越权、scope→purpose→revoked→provider 校验顺序、默认 Vault 零 socket、fake Vault protocol、provider 原始异常/日志/traceback 不泄露、redacted JSON/pickle/log 表示和无 CRUD。`backend.settings_local` 下 12/12 定向与最终 118/118 合并窄回归通过，隔离 SQLite 测试库均已销毁；默认和本地 Django check、migration drift 与六文件 py_compile 通过。
- 首次 `python manage.py test apps.core.tests_secrets --verbosity 2` 在运行任何测试前因默认配置的本机 MySQL `127.0.0.1` 拒绝连接失败；未创建/修改真实数据库，也未读取或输出数据库凭证。状态文件既有证据指定回归使用 `backend.settings_local`，因此使用该隔离配置重跑后全绿；本动作不涉及 Outbox/MySQL `skip_locked`，未把 SQLite 结果报告为 MySQL 并发验收。
- 六个 action 文件无尾随空白、NUL 或超过 119 字符行，非空敏感赋值、credential URL、已知 token pattern、生产网络 import/call 与生产 logging import/call 均为 0。两份 YAML 可解析且 7 个状态键一致，设计保持 25 个编号章节/100 个成对 fence，目标文档 diff check 通过；全工作树 diff check 仍只命中既有前端 EOF 空行。最终 Git/SVN 已复核，除本动作新增 `apps/core/secrets/`、`apps/core/tests_secrets.py` 和两份文档更新外，开工时的既有状态保持；没有迁移 legacy 明文字段、实现真实 Vault、增加 secret 缓存/API、实现 Outbox 或改动 ignore。
- 唯一下一动作是实现 Projection Outbox canonical payload/idempotency、cursor/event 模型、`knowledge.0001_initial` 与事务 enqueue/rollback/sequence 测试；在其完成前不实现 dispatcher、真实 handler、dead-letter service 或 reconciliation，也不访问任何真实派生存储。

### 2026-07-17 / WP-102 action 6 完成：SecretRef 模型、canonical identity 与 migration

- 沿用本轮已完成的完整状态/SSOT 读取和边界审计，只复核权威续接点、Git/SVN、`apps/core/models.py` 与 migration 目录未在上下文压缩期间变化；确认唯一目标仍是 SecretRef 模型/migration。保留全部 UI、前端、日志、legacy 敏感模型与其他未提交资产，没有读取 `.env`、数据库凭证记录或任何 secret 值。
- 在 `apps.core.models` 新增固定 scope/purpose/provider/status 枚举和只保存引用元数据的 `SecretRef`：UUIDv7 主键、nullable `Project(PROTECT)`、nullable `created_by(SET_NULL)`、显示名、locator/version/status、唯一 server-computed identity hash、轮换和 UTC 审计字段。任意调用方 digest 会在 CharField 校验前被 canonical hash 覆盖；普通 save 严格拒绝非 UUIDv7、持久化后 UID 或 identity 字段改写；name/status/last_rotated_at 可更新，`str/repr` 只包含 UID。
- canonical identity helper 对 scope/project UUIDv7、purpose/provider、locator/version 先 fail closed 校验，再按 sorted keys、compact separators、UTF-8、`ensure_ascii=False`、`allow_nan=False` 生成 JSON 字节并计算小写 SHA-256。environment locator 只允许 1～128 位大写 ASCII 标识且 version 为空；Vault 固定 `mount/path#field`，拒绝 scheme/authority/query/空段/`.`/`..`/反斜杠/控制字符/缺 field，version 为空或 ASCII 十进制。校验错误不回显 locator。
- 新增 `core.0004_secret_ref`，精确依赖 `core.0003 + projects.0005 + AUTH_USER_MODEL`，只执行 `CreateModel/AddIndex/AddConstraint`；scope/project、闭集 purpose/status、provider locator/version、非空 name 和 64 位小写 identity hash 有 DB check，identity hash unique。migration 没有 `RunPython/RunSQL`，未读取、迁移、清空或修改任何 legacy 敏感字段/记录，也未对真实数据库执行 migrate。
- 新增 28 项定向测试，覆盖 exact canonical bytes/hash、所有 identity 分量、字段/枚举闭集、UUIDv7、两种 scope、FK 删除语义、environment/Vault 合法与非法格式、caller hash 覆盖、身份不可变、非身份字段更新、unique 和 QuerySet 旁路 DB constraints、无原值/密文/metadata/JSONField、表示与错误不泄露，以及 `core.0003 → 0004 → 0003 → leaf` 隔离库往返。28/28 定向和最终 106/106 合并窄回归通过，Django check、全局 migration drift 与三文件 py_compile 通过，测试库已销毁。
- 首轮全绿后的代码终检补强 caller hash：原实现会重算合法长度的伪 hash，但超长伪值会先触发字段长度校验；现改为在 `full_clean` 前无条件生成 canonical hash，并把同一测试扩展到合法长度、错误格式和超长三类输入。修正后 28/28 定向与 106/106 合并窄回归均再次通过，最终 check、migration drift、py_compile 和静态扫描仍全绿。
- 三个 action 文件无尾随空白、NUL 或超过 119 字符行；非空敏感赋值、credential URL 和已知 token pattern 均为 0。没有实现 resolver、读取进程环境 secret、访问真实 Vault/外部服务、暴露 API/serializer/admin、实现 Outbox，或修改 ignore/VCS 登记状态。模型为现有 tracked/SVN modified，测试是 Git/SVN 未登记，`core.0004` 被既有 Git migration ignore 隐藏且在 SVN 未登记；WP 提交时必须精确 add/force-add，禁止 `git add .`。
- 手工 migration 首次全局 drift 检查以退出码 1 且无诊断结束；限定 `core --dry-run --verbosity 3` 定位为 purpose/status `__in` 的 tuple/list state 差异，改成与模型状态一致的 list 后最终 `No changes detected`。一次只读敏感赋值扫描因 PowerShell 嵌套引号解析失败，改用无嵌套引号的等价模式后零命中；首次文档 fence helper 因 PowerShell 解释反引号而误把空串计数为 2004，改用 `chr(96) * 3` 后确认 25 个编号章节、100 个成对 fence。三者都没有生成文件、修改产品行为或接触凭证。
- 状态文件和设计第 20.5 节 YAML 均可解析且 6 个关键状态一致；设计保持 25 个编号章节/100 个成对 fence，目标文档 diff check、非空敏感赋值、credential URL 和已知 token pattern 扫描通过。正常全工作树 diff check 仍只允许命中开工前已有的前端 EOF 空行，最终 Git/SVN 状态需在结束前再次复核。
- 唯一下一动作是实现 `apps.core.secrets` resolver、environment provider、Vault protocol/unavailable 与 redacted value，覆盖成功/缺失/revoked/scope/purpose/unsupported Vault 和不可序列化/无缓存/遮罩测试；在其完成前不访问真实 Vault、不暴露 CRUD、不实现 Outbox。

### 2026-07-17 / WP-102 action 5 完成：Django Storage adapter

- 按恢复协议完整重读实施状态文件和设计 SSOT，重新检查 Git/SVN 并确认无 `AGENTS.md`；目标只有 action 4 已验证的 manifest，没有 `storage.py` 或重叠测试。`apps/knowledge` 仍是 WP-101 未登记资产，其他 UI、前端、migration、日志和本地产物保持不动。
- 新增无状态 `ArtifactStorageAdapter`，生产 resolver 严格使用 Django `storages[validated_alias]`。`put` 先用 manifest 契约预校验 metadata，再以 1 MiB 固定 chunk 写入内存有界、自动转临时文件的 spool，同时计算 SHA-256/实际大小；调用方上限与 512 MiB 平台硬上限独立生效，超限/输入流异常在 backend 解析前停止并自动清理 spool。
- hash 完成后才构造最终 frozen manifest/canonical key 并解析 backend。已存在 canonical 对象必须流式核对大小/hash后才幂等返回；不一致对象从不覆盖或删除。`storage.save()` 返回自动改名时，只删除本次意外副本，再验证 canonical 竞态 winner；副本清理失败、winner 缺失或损坏均 fail closed。成功保存后也会重新流式验证。
- `open/verify/delete` 只接受并重新校验 `ArtifactManifest`；`open` 固定二进制只读，`verify` 固定 chunk 校验大小/hash，`delete` 是显式、幂等且确认对象已不存在的操作。adapter 业务代码没有 `.path()` 调用，未直接拼 `MEDIA_ROOT`；fake 的 `path()` 为强制失败断言，临时 filesystem 测试验证默认 Django registry 往返和清理。
- 21/21 storage 定向测试通过，覆盖固定分块、空文件、caller/platform 双限、非法 metadata/流、backend 延迟解析、同 manifest 幂等、不同 artifact UID 不去重、已存在损坏冲突、自动改名成功/冲突/无 winner/清理失败、保存后损坏、missing、tampered manifest、open/verify/delete 与 filesystem。最终 78/78 合并窄回归通过：35 项 manifest/storage、12 项 UUID/Project/migration、4 项 requirement analysis、27 项 WP-101 flags/wiring/app；Django check、migration check 与五文件 py_compile 通过，测试数据库和临时 filesystem 均已销毁/清理。
- filesystem 首版测试使用 `override_settings(STORAGES=...)`，但导入期已缓存的默认 storage 仍指向工作区 media；文件虽由 adapter 删除，backend 留下 `media/projects/...` 空目录。终检确认该路径在开工状态中不存在、位于工作区且文件数为 0 后，仅逐级删除这些本轮空目录；测试随后改为给默认 resolver 所读取的 registry seam 显式绑定 `TemporaryDirectory` backend。修正后 21/21 与 78/78 重跑通过，`media/projects` 不存在且 Git/SVN 计数均为 0。
- 三个 action 文件无尾随空白/NUL/超过 119 字符行，非空敏感赋值、带凭证 URL 和已知 token pattern 计数均为 0。设计仍为 25 个编号章节/100 个成对 fence，状态/第 20.5 节 YAML 可解析且 6 个关键状态一致，两文档敏感扫描和目标 diff check 通过；正常全工作树 diff check 仍只命中既有前端 EOF 空行。没有读取 `.env`/凭证记录、访问真实对象存储或其他外部服务、创建模型/migration、修改 ignore、add、commit 或 push。
- 一次终检 helper 为压制 CRLF warning 临时使用 `git -c core.autocrlf=false diff --check`，导致现有 CRLF 工作树被整文件误报 trailing whitespace；恢复正常 `git diff --check` 后确认仍只有既有 `ElementManagerEnhanced.vue:2023` EOF 空行。该 helper 未修改任何文件，误报不属于产品失败。
- 唯一下一动作是实现 `SecretRef` 模型/canonical identity hash、`core.0004_secret_ref` migration/约束及定向测试；在其完成前不实现 resolver/provider 或 Outbox。

### 2026-07-17 / WP-102 action 4 完成：ArtifactManifest v1 Schema 与 canonical key

- 按恢复协议完整重读实施状态文件、SSOT 的治理/WP-102 契约与验收章节，并重新检查 Git/SVN；`apps/knowledge` 是 WP-101 已有的未登记资产，原先没有 `artifacts` 包或同名 manifest 实现，其他 UI、前端、migration、日志和本地产物保持不动。
- 新增 `apps.knowledge.artifacts.manifest`：`ArtifactType` 固定 11 个值；`ArtifactManifest` 使用 Pydantic 2 `frozen=True`、`extra="forbid"`，字段覆盖固定 schema version、两个 UUIDv7、storage alias/key、SHA-256、严格整数大小、规范 MIME 与 UTC 时间。UUID 在 mode-before validator 中调用 `apps.core.identifiers.parse_uuid7`，避免 uppercase/compact 等输入被 Pydantic 先规范化。
- `derive_storage_key` 只从已验证的 project UID、artifact type、artifact UID 与 hash 派生唯一 key；manifest model-level validator 再派生并逐字节比较。测试覆盖结构合法但 UID 不一致的 key，以及穿越、反斜杠、绝对路径、重复分隔符、控制字符、URL 编码和额外前后缀拒绝。manifest 不包含原文件名、签名 URL、临时路径、header、session 或凭证字段，也不做跨 artifact 内容去重。
- 14/14 定向测试通过，覆盖闭集枚举、frozen、JSON round-trip/UTC `Z`、JSON Schema、UUIDv4/非 canonical UUID、非法 alias/hash/大小/MIME/时间/key 和 extra field；最终 57/57 合并窄回归通过，包含 12 项 UUID/Project/migration、4 项 requirement analysis 与 27 项 WP-101 flags/wiring/app。Django check、`makemigrations --check --dry-run` 和三文件 py_compile 均通过，测试数据库已创建并销毁。
- 三个 action 文件无尾随空白/NUL，非空敏感赋值、带凭证 URL 和已知 token pattern 计数均为 0；设计仍为 25 个编号章节/100 个成对 fence，状态与第 20.5 节 YAML 可解析且 6 个关键状态一致，两文档敏感扫描和目标 diff check 通过。全工作树 diff check 仍只命中既有前端 EOF 空行。没有读取 `.env`/凭证记录、访问外部服务、执行 storage I/O、创建模型/migration、修改 ignore、add、commit 或 push。
- `apps/knowledge` 整体仍未进入 SVN/Git；根级状态可见该未登记 app，直接对子路径运行 `svn status` 会因未登记父目录返回 W155010。本动作保持未 add，WP-102 最终提交时仍须只登记精确归属路径。
- 唯一下一动作是实现 Django Storage adapter 的 `put/open/verify/delete`、流式 hash/双重大小上限与 filesystem fake/竞态测试；在其完成前不实现 SecretRef 或 Outbox。

### 2026-07-17 / WP-102 action 3 完成：UUIDv7 与兼容 Project UID

- 按恢复协议完整重读状态文件、SSOT 核心治理/WP-102 章节并重新检查 Git/SVN；目标 `apps/projects/models.py` 等无既有重叠改动，其他 UI、前端、migration、日志和本地产物保持不动。
- 新增 `apps.core.identifiers`：唯一 provider 入口调用 `uuid_extensions.uuid7`，只返回标准库 UUIDv7；provider 抛错、错误类型或错误版本均 fail closed。`parse_uuid7` 只接受标准库 UUIDv7或小写带连字符 canonical 字符串，拒绝 UUIDv4、compact、uppercase、brace、前后空白和其他类型。
- 通用 `Project` 保留整数 `id` 主键和全部既有关系；新增 `uid=UUIDField(default=generate_uuid7, unique=True, editable=False)`。普通 `save()` 会先拒绝非 UUIDv7，再比较数据库原值并拒绝持久化后改写；未修改现有 serializer/API。
- 新增 `projects.0003_project_uid_nullable`、`0004_backfill_project_uid`、`0005_project_uid_constraints`，未改写 `0001/0002`。migration 测试在隔离 SQLite 内存库验证 nullable→每行独立 backfill→non-null/default/unique、整数主键和成员外键不变、重复 UID 拒绝、反向清空/删列及恢复最新状态。
- 初版 10/10 定向测试通过；增加显式 UUIDv4 拒绝和普通更新保持 UID 后，最终合并 43/43 通过：12 项 UUID/Project/migration、4 项 requirement analysis、27 项 WP-101 flags/wiring/app。Django system check、`makemigrations --check --dry-run` 和目标文件 py_compile 均通过。
- 没有访问外部服务、读取 `.env`/凭证记录、修改旧 serializer/API、运行真实数据库 migration、提交或推送。测试库为自动创建并销毁的 SQLite in-memory 数据库。
- 现有 `.gitignore` 的 `apps/*/migrations/*` 会隐藏五个 WP-102 migration（`projects.0003`～`0005`、`core.0004` 与 `knowledge.0001`）；SVN 当前将所有新 migration 显示为未登记。本动作未修改用户 ignore 或执行 add。WP-102 最终提交前必须只对精确路径 `svn add`，Git 镜像需显式 force-add 五个 migration，禁止 `git add .`。
- 三个非产品 helper/编辑失败已定位并修正：首次 migration 依赖扫描的 PowerShell regex 引号错误，改用 literal `SimpleMatch` 后通过；首次 save 校验补丁把 tests anchor 放到 models hunk，`apply_patch` 原子失败且无部分修改；最终验证证据的首次多文件 patch 含空 hunk，亦原子失败且无部分修改。两次 patch 均修正后通过。
- 唯一下一动作是 frozen `ArtifactManifest v1`、ArtifactType、canonical storage key 派生/严格校验和单元测试；在其完成前不实现 storage adapter、SecretRef 或 Outbox。

### 2026-07-17 / WP-102 action 2 完成：精确基础契约

- 按恢复协议完整重读状态文件与设计 SSOT 全文，并重新检查 Git/SVN；既有 UI 自动化、前端、migration、日志、本地数据库和运行产物改动均保持不动。本动作只修改两份上下文文档。
- 接受 `DEC-016` 并把设计升为 v1.8.1；第 4.6 节成为 WP-102 规范入口，第 18.9 节固定自动化门槛。UUIDv7 统一使用返回标准库 UUID 的 `apps.core.identifiers` 入口；通用 Project 保留整数主键，只增加不可变 UID。
- 固定 `ArtifactManifest v1` 字段/枚举/canonical storage key、流式 hash/大小、存在对象完整性验证、storage 自动改名竞态清理和禁止 `.path`；manifest 为 frozen 值对象，不单独建表，filesystem `default` alias 为开发基线。
- 固定引用型 `SecretRef`：只保存 scope/purpose/provider/locator/version/identity metadata，不保存原值或密文；WP-102 只实现 environment provider 和 Vault protocol，不访问真实 Vault、不暴露 CRUD、不迁移 legacy 敏感字段。
- 固定 Projection cursor/event Schema、canonical payload 和敏感 key 拒绝、聚合 head 顺序、MySQL `skip_locked` claim、lease token/ack、指数退避、dead-letter 阻塞与显式 requeue。为避免 content-only 去重阻断投影丢失修复，幂等键纳入由源业务操作稳定复用、repair 时新建的 `causation_uid`。
- 固定 migration 顺序：`projects.0003` nullable、`0004` 逐行 backfill、`0005` 收紧；随后 `core.0004_secret_ref` 与 `knowledge.0001_initial`。基础设施默认 inert，不新增根开关、不注册真实 handler/周期任务、不安装 S3 依赖。
- 本动作未写产品代码、模型或 migration，未运行上一轮已通过的测试矩阵，未读取 `.env`/凭证记录，未访问 Neo4j、Qdrant、模型、Atlassian、门户、Vault 或对象存储服务。
- 文档验证通过：25 个编号章节、100 个 Markdown fence 成对；状态与第 20.5 节 YAML 均可解析且 6 个关键状态一致；DEC/章节/版本 marker 唯一；两文档的敏感非空赋值、credential URL、认证材料与已知 token pattern 计数均为 0；目标文档 `git diff --check` 通过。
- 全工作树 `git diff --check` 只因会话开始前已修改的 `ElementManagerEnhanced.vue` 尾部新增空行返回非零；按工作树保护规则未触碰。校验 helper 初次因 PowerShell 插值/inline Python 引号写法失败，修正后最终 YAML parse 与一致性检查通过，非产品或文档内容失败。
- 唯一下一动作是实现 UUIDv7 wrapper/validator、Project UID 三阶段 migration 和对应定向测试；在该动作通过前不开始 ArtifactManifest、SecretRef 或 Outbox。

### 2026-07-17 / WP-102 action 1 完成：启动与边界盘点

- 按恢复协议完整重读状态文件、SSOT 第 0/1/2/3/4/13/14/15/18/19/20/21 节，并重新检查 Git/SVN；工作树中既有 UI、前端、migration、日志和本地产物改动均保持不动。
- UID：仓库模型当前没有 `uid` 字段，新契约 UID 也尚无调用；旧运行时标识均使用 UUIDv4。依赖文件已锁定两个 UUIDv7 实现，实际可用入口中只有 `uuid_extensions.uuid7` 返回 Django `UUIDField` 可直接接受的标准库 UUID；后续仍必须通过项目包装函数隔离第三方模块名。
- 对象存储：当前没有 Django `STORAGES`/S3 配置或 S3 依赖，默认使用 filesystem `MEDIA_ROOT`；部分旧代码直接依赖本地 `.path`/目录。WP-102 应新增独立 Django Storage adapter 与 manifest/key 契约，不在本工作包重写旧文件路径调用。
- SecretRef：当前不存在引用模型、resolver 或 Fernet/AES-GCM secret backend；已有加密依赖可复用，但多个旧模型/serializer 仍保存或可能返回敏感配置。按 SSOT，WP-102 只建立无原值引用基础，旧 AI 配置由 WP-103、其他字段由所属工作包渐进迁移；本轮未读取任何记录值。
- Outbox：仓库没有 `ProjectionOutboxEvent`、dispatcher、dead letter 或 reconciliation；已有本地执行调度仅提供 `transaction.atomic + select_for_update` 领取模式，没有 `skip_locked`、lease、幂等键或投影顺序保证，可借鉴但不能当作 Outbox 完成证据。
- Migration：`knowledge` 与 `ai_orchestration` 都只有空 migration package，可各自创建新的 `0001_initial`，不需要改写任何现有 migration；现有通用 `Project` 仍仅有自增 ID，WP-102 不应无设计地批量改造所有遗留聚合根。
- 本动作只有静态代码/依赖审计，没有产品代码或 schema 变更，因此没有重复上一轮已通过的测试；未访问 Neo4j、Qdrant、模型、Atlassian、门户或其他外部服务。
- 唯一下一动作是先在 SSOT 固定 UUID、manifest/storage、SecretRef 与 Outbox 的精确 Schema/状态机/归属/回滚契约；完成前不得生成 migration。

### 2026-07-17 / WP-101 完成 → WP-102 READY

- 按恢复协议重新完整读取状态文件与设计 SSOT，并在执行前后核对 Git/SVN 工作树；大量既有 UI 自动化、前端、migration、日志和本地产物改动均保持不动。
- `python manage.py test tests.test_ai_platform_feature_flags tests.test_ai_platform_wiring apps.knowledge apps.ai_orchestration --verbosity 2`：27/27 通过，未建立未使用数据库。
- `python -m unittest tests.test_golden_baseline -v`：8/8 通过；`apps.requirement_analysis.tests` 4/4、UI AI/MCP 36/36、三模块合并回归 40/40 均使用 `backend.settings_local` 通过，临时测试数据库已销毁。
- `python manage.py check` 与 `python manage.py check --settings=backend.settings_local` 均无问题；`python manage.py makemigrations --check --dry-run --settings=backend.settings_local` 返回 `No changes detected`。
- Vue 3/Vite 构建把 88 个产物写入唯一系统临时目录，构建成功后已安全清理；未写入或覆盖既有 `frontend/dist`。仅保留基线已知的 tree-sitter `fs/path` externalization、`eval` 和大 chunk 警告。
- 本轮未重复 Neo4j/Ollama/Atlassian/门户等外部环境探测，未创建业务模型或 migration，未读取/输出凭证。最终门槛全绿后将 `WP-101` 标记为 `DONE`、`WP-102` 标记为 `READY`；本次未自动启动 `WP-102`。
- WP-101 仍未提交：SVN 按用户要求等待公司网络/代理恢复，Git 镜像也未提交；`synchronized=false`，没有发起提交、推送、回退或清理用户工作树。

### 2026-07-17 / WP-101 next_action 4 完成

- 新增独立 `tests/test_ai_platform_wiring.py`，没有改写现有 13 个 flags 测试或两个 app 的 6 个基础测试，也没有修改产品实现。
- 8 个综合测试持久化了跨文件契约：两个 AppConfig 与 12 个类型化 settings、`.env.example` 精确 12 项默认 false、两个命名 URL/仅 health URLConf、缺省关闭、12 项逐个独立开启、两个 health flag 相互隔离、固定 JSON/`no-store`/无 cookie/无敏感字段。
- 使用 `SimpleTestCase` 阻止数据库访问，并 patch `socket.getaddrinfo` 与 `socket.create_connection`；两个 health 在同时启用时仍未触发网络。9 个未来业务路径在根开关关闭和开启两种配置下都保持 `Resolver404`。
- `python manage.py test tests.test_ai_platform_wiring --verbosity 2`：8/8 通过并跳过未使用数据库。
- `python manage.py test tests.test_ai_platform_feature_flags tests.test_ai_platform_wiring apps.knowledge apps.ai_orchestration --verbosity 1`：27/27 通过；`python manage.py check` 正常通过。非法配置 `E001`～`E004` 已包含在合并测试中，没有重复进程级非法 smoke。
- 下一且唯一动作是运行最终 WP-101 验收矩阵：WP-101 目标测试、黄金集、既有 40 tests、Django check、migration check 和 Vue build；只有全部通过才能完成 WP-101。

### 2026-07-17 / WP-101 next_action 3 完成

- 增量审计并保留 `backend/settings.py`、`backend/urls.py`、`.env.example` 的既有中断改动；未触碰 UI 自动化、前端、migration、日志或本地运行产物。
- `settings.py` 现在无条件安装两个轻量 app，以保证 system check 和 health 可用；新业务能力仍全部受 flags 控制。缺失环境变量以 `None` 进入严格解析，非法值由无原值 sentinel 延后到 Django check。
- 两个 configuration-only health URL 前置于通用 `api/` include，避免未来 router catch-all 遮蔽；两个 app URLConf 当前各只有一个 health pattern，没有业务 API。
- `.env.example` 精确列出 12 个环境变量且全部为 `false`，并明确只有 `true/false` 合法、缺失等价于关闭、显式空值非法；没有加入真实 secret。
- 只读一致性脚本通过：`apps=2 flags=12 urls=2 sample_defaults=12`；脚本只输出计数，没有读取或回显 `.env` 值。
- `python manage.py test tests.test_ai_platform_feature_flags apps.knowledge apps.ai_orchestration --verbosity 1`：19/19 通过；`python manage.py check` 正常通过；临时非法字面量仍按预期以 `ai_platform.E003` 失败且未写文件。
- 下一最小动作是补齐并验证综合配置/URL/无业务 API 泄漏测试；全量黄金集、既有 40 tests、migration check 和 Vue build 仍属于其后的最终动作。

### 2026-07-17 / WP-101 next_action 2 完成

- 复核发现 SSOT 第 15.5 节仍列后续 10 个迁移开关，而 v1.7.0 台账和中断实现采用 12 个初始能力根开关；先将设计升级至 v1.7.1，明确两层开关关系，再修改代码，没有合并 Neo4j/UI 图读写回滚边界。
- 保留现有 12 个逻辑名和环境变量名；缺失值默认关闭，环境字面量只接受大小写不敏感的 `true/false`。空字符串、`1/0`、`yes/no`、`on/off`、数字和其他类型全部非法。
- 非 mapping、未知逻辑名、非法值和代码定义漂移分别由 `ai_platform.E001`～`E004` 拒绝。非法环境值转换为不保存原始值的 sentinel，使 settings 可加载到 Django check；运行时访问仍 fail closed。
- `python manage.py test tests.test_ai_platform_feature_flags --verbosity 2`：13/13 通过；`python manage.py test tests.test_ai_platform_feature_flags apps.knowledge apps.ai_orchestration --verbosity 2`：19/19 通过；均未建立未使用数据库。
- `python manage.py check` 正常配置通过；进程级临时设置非严格字面量后同一命令按预期以 `ai_platform.E003` 失败，错误只列 `knowledge_api`，未回显原值，且未写入配置文件。
- 下一最小动作是审计并完成 `backend/settings.py`、`backend/urls.py` 与 `.env.example` 的接线；本次未把这些已有改动提前标记完成。

### 2026-07-17 / WP-101 next_action 1 完成

- 按恢复协议完整读取状态文件与设计 SSOT，并重新检查 Git/SVN；现有 UI 自动化、前端、日志、本地运行产物及其他未提交内容均保持不动。
- 恢复时发现两个新 app、feature flags、settings/root URL/`.env.example` 接线和综合测试已作为未登记改动存在；全部按用户资产保留。本次只审计并验收第一个动作，不提前宣告后续动作完成。
- `knowledge` 与 `ai_orchestration` 已具有 AppConfig、仅 health 的 URL/API、空模型边界、未来子模块包和边界说明；没有业务表、模型调用或外部服务访问。
- `python manage.py test apps.knowledge apps.ai_orchestration --verbosity 2`：6/6 通过，未建立未使用的数据库，Django system check 无问题；覆盖默认关闭、显式启用、`Cache-Control: no-store` 和无业务 API 泄漏。
- 下一最小动作是审计并完成 12 个 feature flags 的严格解析、默认关闭与 Django system check 契约；不得覆盖工作树中已有的中断实现。

### 2026-07-17 / WP-101 开始

- 用户要求继续，并询问关机恢复；当前状态已在代码修改前持久化为 `WP-101 IN_PROGRESS`，可从第一未完成动作恢复。
- 后端 `settings.py`、`urls.py`、`.env.example` 当前无用户未提交改动；现有 UI 自动化/前端改动继续隔离保护。
- 契约固定为 12 个默认 false 的细粒度 flags、严格布尔解析、Django system check、两个无秘密 health endpoints；不在本 WP 创建业务表。
- 下次启动不得重做 WP-000～001、PAT、Neo4j/Ollama 探测；先创建两个 app 骨架并运行定向测试。

### 2026-07-17 / WP-001 完成 → WP-101 READY

- 建立 `tests/golden/v1` bundle 1.0.0：18 个 manifest/hash 保护文件、Jira/Confluence/SynapseRT 三类 cassette、27 个安全案例、8 状态/10 边 Web 真值图。
- cassette 全部 synthetic/sanitized/read-only，并严格限制 PIMC、P331/66978175；SynapseRT 写/执行/克隆/删除/AI endpoint fail closed。
- 建立 loopback-only 可控 Web server，覆盖 route/login/tab/modal/form/pagination/dynamic ID/loop/risk/prompt injection。
- 篡改 hash、跨项目 Issue、非脱敏字段、ACL、prompt injection、SSRF 和危险动作均有故障注入测试。
- 验收通过：8/8 golden tests、48/48 合并回归、Django check、migration check、Vue build；报告为 `docs/baselines/WP-001_GOLDEN_BASELINE.md`。
- 当前工作包 Git 主提交为 `3d191e7`，完成检查点为 `3d135dd`；两者已推送到 `origin/main`。SVN 继续按用户要求等待网络恢复。

### 2026-07-17 / WP-001 开始

- 用户授权开始 WP-001，并允许推送当前 `main` 领先远端的全部 5 个提交。
- 默认本地 Git 代理未运行导致首次 push 失败；使用仅本次命令生效的空代理参数直连成功，未修改全局配置，`origin/main` 已更新到 `ea3f713`。
- WP-001 只建立脱敏 fixture、cassette 契约、安全黄金集和基线报告，不提前实现 WP-203～205 正式连接器。
- 仓库没有现成 golden/cassette 框架；采用 Python 标准库和 Django/`unittest` 可离线运行，避免引入新的网络测试依赖。

### 2026-07-17 / WP-002 完成 → WP-001 READY

- requirement fixture 已补 `Project.owner`；4/4 测试通过。
- UI AI 两个失败已以三个最小 hunk 修复：业务流草稿保留“创建类流程”标题语义，结构化数据要素重建 warning 明确包含“数据要素创建流程”；用户其他生成器改动未覆盖。
- app_automation `0003` 对齐 24 个仅元数据 `AlterField`；无 Add/Remove/Create/Delete/SQL/Python 操作，在干净测试库应用成功，migration check 无漂移。
- 验收通过：目标 40/40 tests、Django check、migration check、Vue build。Vue 仅保留既有 bundle/tree-sitter 警告。
- Git 设计检查点已本地提交为 `9c528c9`；`WP-002` 代码提交为 `9e28eaa`。SVN 与远端 Git 按用户要求等待网络/范围条件。

### 2026-07-17 / WP-002 开始

- 用户确认旧 Jira/Confluence PAT 已撤销；轮换后的 Confluence PAT 通过身份与 P331/66978175 最小只读验证，均返回 200。
- 用户授权提交本轮设计文档到 SVN，并要求后续内容同步到 Git；采用 SVN 权威主线 + Git 镜像，按工作包进行路径级提交。
- SVN 连接连续超时且未产生 revision；用户随后明确要求网络/代理恢复前不提交 SVN。本地 working-copy lock 已清理，待办保留。
- `WP-002` 已切换为 `IN_PROGRESS`；第一动作是检查目标测试、生成器和 migration 的现有改动归属。
- 门户密码轮换尚未确认，作为非阻塞安全待办保留；平台不使用该密码。

### 2026-07-16 / WP-000 完成 → WP-002 READY

- 完成完整 SSOT 设计、工作包、验收和上下文协议。
- 根据用户环境更新到设计 v1.4.1。
- 完成 Neo4j、Ollama、GPT 配置、Atlassian 地址/TLS/未认证 REST 的只读探测。
- Jira PAT 从 `.env` 安全读取且与聊天暴露值不同；Confluence PAT 只读探测虽成功但仍是聊天暴露值，已记录必须撤销替换；PIMC/P331 范围、SynapseRT 与分页能力已完成只读探测。
- SVN 已确认为主 VCS，`.env` 已 ignore，两份上下文文档已 schedule add，未 commit。
- 基线发现 migration drift、4 个 fixture error 和 2 个 UI AI test failure；Vue build/Django check 通过。
- 下一会话从 WP-002 开始，不重复 Neo4j/Ollama/Atlassian/基线探测。

---

## 6. 用户重启后的固定续接提示词

电脑重启、对话过长或新开会话时，用户只需发送：

```text
继续 TestHub AI 智能测试平台项目。请先完整读取：
1. docs/AI_IMPLEMENTATION_STATE.md
2. docs/AI_INTELLIGENT_TESTING_PLATFORM_DESIGN.md

然后检查 git status --short 和 svn status，保护所有已有改动；从 state 文件的 active_wp 和第一个未完成 next_action 继续。不要重做已通过的环境探测，不要依赖历史聊天，不要在输出或文件中泄露任何凭证。每次结束前更新实施状态文件和设计文档第 20.5 节。
```

如果只想询问状态而不继续开发，在末尾增加：`只汇报状态，不修改代码。`

---

## 7. 每次结束前的强制保存清单

- [ ] 更新真实 `last_updated`。
- [ ] 更新 active WP/status、已完成项、测试结果和第一个 next action。
- [ ] 把新架构决策写入 SSOT/ADR，而不是只留在聊天。
- [ ] 记录新增 migration、Prompt/Schema/collection/graph snapshot 版本。
- [ ] 记录失败命令的第一个根因和已排除原因。
- [ ] 检查文件中没有密码、Token、Cookie、client secret 或敏感原文。
- [ ] 重新检查 Git/SVN 状态，确认没有覆盖用户改动。
- [ ] 工作包完成且用户授权时，使用选定的唯一版本控制系统形成可恢复提交。
