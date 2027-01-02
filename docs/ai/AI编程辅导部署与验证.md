# AI 编程辅导部署与验证说明

对应的设计文档为《AI编程辅导Agent开发设计.md》（v3.1 冻结稿）。本文说明本次落地的实现范围、上线顺序、配置项和验证结果。

## 一、实现范围

### 1. Java 侧（codeoj-backend）

- 门面与接口：`codeoj-backend-question-service/.../ai/` 下新增 AI 辅导门面 `AiTutoringController`（`/api/question/ai/tutoring/*`）、内部接口 `AiInnerController`（`/inner/ai-*`）、`AiTutoringService`、任务状态机 `AiTaskCommands`、幂等与准入、恢复扫描 `AiTaskRecovery`、Outbox `AiTaskOutboxStore/AiTaskOutboxRelay`、输出校验 `AiResultValidator`、内容策略 `AiContentPolicy`、错误包络 `AiErrorAdvice` 与错误文案 `AiErrorMessages`。
- 鉴权分流：`InnerApiAuthFilter` 与 `InnerAuthConstant` 改造为按 context-path 分流，仅 5 个 AI POST 内部接口白名单接受 `X-AI-Inner-Secret`，其余内部接口仍使用原 `INNER_AUTH_SECRET`。
- 迁移：`codeoj-backend/mysql-init/migrations/V006__ai_tutoring.sql`（会话、消息、任务、请求幂等、配额/账本相关表等，以设计文档第 6 章为准）。
- 配置：`application.yml` 新增 `codeoj.ai-inner-auth-secret`（无默认值，未配置时 AI 内部接口返回 403 且 AI 功能禁用）与 `codeoj.ai.*` 开关、超时、预算、限流等配置。

### 2. Python 微服务（codeoj-ai-service）

- 服务骨架：FastAPI `app/main.py`（lifespan 启动自检，按开关启动消费者）、`/healthz`、`/readyz`、`/metrics`。
- Agent：LangGraph 图（prepare / plan / search_knowledge / compose / validate / repair_output / bounded_fallback / persist_and_complete / record_failure）、Schema 与内容策略校验、11.4 分块上下文预算、Prompt（`promptVersion=tutoring-v1`）。
- 可靠性与账本：Token 账本（MySQL `GET_LOCK` / sqlite 进程锁保证原子预留，结算取 `max(实际, 预留)`，未知用量保留 `RESERVED`，超额冻结后续预留）、工具调用与运行记录仓库、上下文快照仓库、RabbitMQ 消费者（手动 ack/nack、重投计数、DLX/DLQ）、Runner 对 StaleRun/超时/依赖异常的处置。
- RAG：语义切片、Embedding（OpenAI 兼容或离线 Hash）、向量库（Qdrant / 内存）、检索（TopK 8、阈值 0.60、同文档 ≤2、≤4 片段，语言与 APPROVED 及活动别名对应的 indexVersion 强制过滤，失败降级）、入库（内容哈希、新版本集合、≥10 条固定查询抽样验证、活动版本不可变幂等复用、DB REVOKED 状态优先于 manifest、显式 reapprove、原子别名切换、失败清理新集合、旧版本清理）与索引 CLI。
- 知识源：`knowledge/` 5 篇经审核的原创 Java 常见问题文档、`manifest.json` 与 `verify_queries.json`（12 条抽样验证查询）。
- 工程化：Alembic `0001_initial`（附录 A.2 全量 DDL）、`Dockerfile`、`pyproject.toml`、`.env.example`。

### 3. 前端（codeoj-frontend）

- API 与类型：`src/api/tutoring.ts`（任务创建、追问、任务轮询、会话详情/列表、错误文案映射、请求指纹与本地存储辅助）。
- 组件：`TutoringResultCard.vue`（诊断、提示级别、提示、知识点、引用折叠、追问、限制与降级标记）、`TutoringPanel.vue`（会话恢复、创建任务、2s/5s 轮询、超时、追问输入、版本冲突与活动任务自动恢复、失败重试）。
- 页面与路由：`views/tutoring/TutoringView.vue` 同时承载“我的辅导会话”列表与 `/tutoring/:submissionId` 详情；`router/routes.ts` 注册 `/tutoring` 与 `/tutoring/:submissionId`（需登录）。
- 提交入口：`QuestionSubmitView.vue` 提交列表新增“AI 辅导”列，判题成功且非赛事提交的记录可点击进入辅导页。

## 二、上线与配置顺序（对应设计 17.4）

1. 按顺序执行数据库迁移 V001~V005，再执行 `V006__ai_tutoring.sql`。
2. 开启 Java 依赖开关：`RELIABLE_JUDGE_ENABLED=true`、`AI_TUTORING_ENABLED=true`，并配置 `AI_INNER_AUTH_SECRET`（与 Python 侧一致，无默认值）。按需调整 `AI_MAX_ATTEMPTS`、`AI_TASK_TOKEN_BUDGET`、`AI_USER_RATE_LIMIT_PER_HOUR` 等。
3. 创建 `codeoj_ai` 库并执行 Alembic：`alembic upgrade head`。
4. 配置 Python 环境变量（见 `codeoj-ai-service/.env.example` 与 README），确认 `JAVA_BASE_URL` 指向 question-service 的 `/api/question` 基地址。
5. 执行知识入库：`python -m app.rag.index_cli build --index-version v1`（自动读取 `knowledge/verify_queries.json`，抽样验证全部命中预期文档后才切换别名；失败保留旧别名并清理新集合。已生效的活动版本不可原地重建，内容变更必须提升 indexVersion；已撤销文档需显式 `reapprove --document-id <id> --reviewer <name>` 并提升版本后才重新入库）。
6. 启动 `codeoj-ai-service`：`uvicorn app.main:app --host 0.0.0.0 --port 8090`。启动自检会校验配置/凭据、数据库连通性与（MySQL）Alembic head；启用消费者时还会校验 Redis/Qdrant 与 RabbitMQ 连接，任一失败拒绝启动。确认 `/readyz` 返回就绪且 RabbitMQ 队列 `codeoj.ai.task.dispatch` 已声明。
7. 部署前端，提交页出现“AI 辅导”入口；首次进入辅导页不会自动创建任务，点击“开始 AI 辅导”才创建。

## 三、验证结果（本地）

| 验证项 | 命令 | 结果 |
| --- | --- | --- |
| Java AI 定向测试 | `mvn -o -q -pl codeoj-backend-question-service -am test -Dtest='AiContractVectorsTest,AiInnerAuthFilterTest,AiTutoringIntegrationTest' -Dsurefire.failIfNoSpecifiedTests=false` | 19 个测试全部通过（3 + 6 + 10） |
| Java question-service 全量测试 | `mvn -o -q -pl codeoj-backend-question-service -am test` | 182 个测试，0 失败 0 错误，55 个跳过（既有 Redis 集成测试因本机无 Redis 跳过） |
| Python 测试 | `pytest -q` | 71 passed（contract / ledger / schemas / context / rag / graph / worker / api / observability / evaluation data） |
| Python 静态检查 | `ruff check .` | 通过 |
| 前端 lint | `npx vue-cli-service lint --fix` | 0 errors（仅既有 any 等 warning） |
| 前端构建 | `npx vue-cli-service build` | 构建成功，产物在 `codeoj-frontend/dist` |

## 四、已知限制

- 本地未安装/启动 Docker，未与真实 MySQL、RabbitMQ、Redis、Qdrant、Embedding 服务及真实大模型做端到端联调；Java 集成分测试使用 H2（MySQL 模式）加载 V001 与 V006，Python 测试使用 SQLite 与脚本化模型/内存向量库。
- 上线前需在具备上述中间件的环境中按第二节顺序联调一条完整链路：提交判题成功 → 创建辅导任务 → Java Outbox 投递 → Python 消费并回写 → 前端轮询展示与追问。
- 提交详情页路由为 `/submission/:id`，由现有分页列表接口按 id 查找最近提交（未新增后端详情接口）；会话列表页提供“我的辅导会话”查看历史。


## 五、验收问题修复记录（第二轮）

| 问题 | 修复内容 | 回归测试 |
| --- | --- | --- |
| P0 RabbitMQ 队列声明冲突 | 统一 Java `AiTaskMessagingConfiguration.DLQ_ROUTING_KEY` 与 Python `Settings.mq_dlq_routing_key` 为 `ai.task.quarantine`，Python 消费者声明不再硬编码 `ai.task.dlq` | `AiTaskMessagingConfigurationTest`、`test_mq_dlq_routing_key_matches_java_contract` |
| P1 Token 重试未独立预留 | `OpenAIChatClient.complete()` 改为单次 HTTP 尝试；重试循环移入 `graph._call_model`，每次尝试（包括超时/429/5xx 重试）独立执行 `reserve → settle/note_unknown/abort` | `test_model_timeout_then_retry_success_records_both_reservations`、`test_openai_chat_client_does_not_retry_internally`、更新后的超时/连接失败/429 测试 |
| P1 budgetOverrun 后未冻结 | 账本 `reserve` 发现该 task 存在 `SETTLED` 且 `settledTokens > reservedInputTokens + reservedOutputTokens` 的行时，无条件拒绝后续所有预留（即使剩余预算仍够）；超额后走预算耗尽模板分支并记录 `ai_budget_overrun_total` | `test_overrun_freezes_even_when_actual_is_below_budget`、`test_actual_over_reservation_records_overrun_and_freezes_future_calls` |
| P1 刷新后重试丢失原文/意图 | `TutoringPanel.vue` 从会话历史中失败 USER 消息读取 `content` 与 `intent` 重试；失败消息旁提供重试按钮；空会话（首次失败）刷新后走 `POST /tasks` 新 key 续作，不再只重新加载会话 | 前端 lint/构建通过（交互需浏览器联调复核） |
| P1 指标与清理缺失 | 在模型调用、预算、校验/修复、模板降级、检索、runner/worker 处埋点；`Metrics` 支持计数与耗时汇总，`/metrics` 返回非空 JSON；新增 `app/observability/cleanup.py`，启动后台保留期清理（快照按 `expiresAt`，run/tool/model 按 30 天）并可 `python -m app.observability.cleanup` 手动执行 | `test_metrics_records_counters_and_timings`、`test_cleanup_deletes_expired_snapshots_and_old_runs`、`test_graph` 中指标断言 |
| 提交详情页入口缺失 | 新增 `/submission/:id` 页面（提交信息、判题信息、代码与按准入规则启用的“AI 辅导”按钮）以及 `ViewQuestionView.vue` 提交成功后的“查看提交详情”入口 | 前端构建通过 |
| 评测样本/检索集缺失 | 新增 `codeoj-ai-service/evaluation/`：60 个提交候选样本、32 条检索候选问题、数据集生成脚本、检索评测脚本与说明；样本统一标记 `PENDING_HUMAN_REVIEW`，未伪造人工审核结论 | `test_evaluation_data.py`、离线检索冒烟 |

### 第二轮本地验证结果

| 验证项 | 结果 |
| --- | --- |
| Java AI 专项测试（含 MQ 路由键测试） | 20 个全部通过（3 + 6 + 1 + 10） |
| Python 测试 | 61 passed |
| Python ruff（含 evaluation） | 通过 |
| 前端 lint / 构建 | 0 errors / 构建成功 |
| 离线检索冒烟（字符 2-gram，非门禁） | 32 条查询脚本可跑通；结果仅用于验证脚本，不代表真实 Embedding 效果 |
| 判题服务回归 | 28 个测试全部通过 |

### 第三轮独立验收补充修复

独立验收模拟（直接装配组件做故障注入，不复用测试夹具）发现并修复一处遗漏：`/metrics` 路由响应类型仍声明为 `dict[str, int]`，存在浮点耗时指标时 FastAPI 响应校验会返回 500。已改为 `dict[str, int | float]`，并在 `test_api.py` 中加入“计数 + 浮点耗时均可序列化”的回归断言。修复后独立模拟三个场景全部通过：超时重试 3 次 HTTP = 3 条账本行且超时预留保留；overrun 后新 run 小额预留被拒绝；完整调用后 `/metrics` 返回 24 项业务指标。

### 仍未完成的验收项（需真实环境/人工）

- 真实 MySQL、RabbitMQ、Redis、Qdrant、Embedding、真实模型的端到端联调；若队列此前已按旧属性创建，上线前需删除旧 `codeoj.ai.task.dispatch` 队列后由新代码重新声明。
- 60 个样本与 32 条检索问题的**人工审核**（`review.status` 仍为 `PENDING_HUMAN_REVIEW`）。
- Baseline / Tool Agent / 完整方案对照实验、真实模型成功率 ≥85%、RAG Recall@5 ≥0.80、端到端 P95 ≤90 秒、AI 故障期间判题 P95 增幅 ≤5% 的实测。


## 六、第四轮独立验收修复记录（代码审计）

独立审计从生产适配器与冻结条款重新核对，发现并修复以下问题（均有回归测试）：

| 问题 | 风险 | 修复内容 | 回归测试 |
| --- | --- | --- | --- |
| `QdrantVectorStore` 生产别名适配错误 | `get_collection_aliases(collection_name=alias)` 参数语义错误，真实 Qdrant 上别名查找返回空导致检索恒降级；`update_collection_aliases` 传 dict 在 qdrant-client 校验失败；先 delete 再 create 非原子，存在别名空窗 | `alias_collection` 改用全局 `get_aliases()` 扫描；`switch_alias` 在单次请求中提交 `DeleteAliasOperation + CreateAliasOperation` 原子切换；新增 `collection_exists/delete_collection` 适配 | `test_qdrant_adapter_uses_global_alias_scan_and_atomic_typed_switch` |
| RAG 查询未按活动索引版本过滤 | `graph.initial_state.indexVersion=""`，生产检索不带 `indexVersion` 过滤，新旧版本混检；`agent_run.indexVersion` 恒为空 | Retriever 从活动别名集合 `knowledge_v{n}` 推导版本并在未显式传入时强制过滤；Runner 启动时记录活动版本到 `agent_run.indexVersion` 与图状态 | `test_retriever_threshold_filters_dedupe_and_budget` 隐式版本断言、`test_graph` 记录断言 |
| 索引构建未抽样验证、失败不清理 | CLI 直接切别名，违反 12.2/12.5；失败可能在集合中留下脏向量，DB 先更新 | `KnowledgeIndexer.build` 强制 ≥10 条固定查询验证且要求命中预期文档；`knowledge/verify_queries.json` 提供 12 条；验证通过后才写 DB/切别名；失败回滚 DB 并清理非活动新集合 | `test_indexer_builds_new_collection_switches_alias_and_is_idempotent`、`test_indexer_requires_verification_and_keeps_old_alias_on_failure` |
| `retrievalDegraded` 可被模型谎报为 false | 检索失败/跳过/无结果时模型仍输出 `retrievalDegraded=false` 且空引用可通过校验，违反 9.3/12.3 与计量 | `validate` 节点在本轮实际降级但模型标记 false 时强制判违规（`RETRIEVAL_DEGRADED_REQUIRED`），进入一次修复或模板降级 | `test_model_cannot_hide_degraded_retrieval_flag` |
| 启动自检不完整 | 未校验模型密钥/服务地址/Embedding 配置、数据库连通性与 Alembic 版本、启用时的 Redis/Qdrant 依赖 | `Settings.startup_problems` 补齐配置/凭据检查（本地模型地址允许无密钥）；`verify_database` 校验数据库连通性与 MySQL Alembic `0001_initial`；启用消费者时 `verify_broker_dependencies` 校验 Redis/Qdrant，RabbitMQ 连接失败由消费者启动阻断 | `test_startup_self_check_rejects_missing_secret_and_bad_window`、`test_startup_self_check_allows_local_model_without_key`、`test_startup_database_check_rejects_unreachable_database` |
| 17.3 管理删除流程缺失 | 无法按 userId/sessionId 级联清理业务数据与 Python 运行记录 | 新增 Java `AiAdminService`/`AiAdminController`：`POST /inner/admin/ai-tutoring/sessions/{sessionId}/delete`、`POST /inner/admin/ai-tutoring/users/{userId}/delete`（走既有 `/inner/**` 共享密钥，不在 AI 白名单内），级联删除 message/outbox/audit/task/session 并返回 `taskIds`；Python `cleanup.py` 新增 `purge_task` 与 `python -m app.observability.cleanup --task-id <id>` 清理 run/账本/工具/快照 | `adminDeleteCascadesSessionAndReturnsTaskIds`、`adminDeleteByUserRemovesAllSessionsAndReturnsTaskIds`、`test_purge_task_deletes_runs_ledger_tools_and_snapshots_only_for_target` |

### 第四轮本地验证结果

| 验证项 | 结果 |
| --- | --- |
| Java AI 专项测试 | 22 个全部通过（3 + 6 + 1 + 12） |
| Python 测试 | 71 passed |
| Python ruff | 通过 |
| 前端构建 | 通过（本轮未修改前端业务代码） |


## 七、第五轮独立验收修复记录（索引故障隔离与评测）

| 问题 | 原风险 | 修复内容 | 回归测试 |
| --- | --- | --- | --- |
| P1 同版本重建失败污染活动索引 | 活动集合 `knowledge_v{n}` 被原地 upsert 后验证失败，未经验证的内容已进入线上 | 已生效活动版本视作不可变：先对比现有集合与计划内容签名，完全一致才允许只读幂等复用（`reused=true`）；内容不一致直接返回 `INDEX_VERSION_ACTIVE_MISMATCH`，抽样验证失败返回 `INDEX_VERSION_VERIFY_FAILED`，两种情况均不写向量、不改 DB、不切别名 | `test_active_version_rebuild_failure_never_mutates_active_collection`、`test_indexer_builds_new_collection_switches_alias_and_is_idempotent` |
| P1 已撤销文档被 manifest 重建重新启用 | DB 中 `REVOKED` 记录被 manifest 的 `APPROVED` 覆盖，未经重新审核回流 | 构建前查询 DB `knowledge_document.reviewStatus=REVOKED`，优先于 manifest 跳过并返回 `skippedRevoked`；重新启用必须显式 `reapprove_document`/CLI `reapprove`；index CLI 构建强制连接 DB，移除 `--skip-db` 旁路 | `test_revoked_document_never_revived_by_rebuild_until_explicit_reapproval`、`test_revoke_document_removes_vectors_and_marks_db` |
| P1 检索评测脚本失效 / Recall@5 口径失真 | 离线评测未传验证查询导致构建失败、全部降级；使用业务检索器 ≤4 片段/每文档≤2/Token 裁剪计算 Recall@5 | 评测脚本复用 `load_verify_queries` 并检查构建结果；直接对活动集合做 Top5 片段检索（带 language/APPROVED/主动 indexVersion 过滤与阈值），按 documentId 去重计算文档级 Recall@5/Hit@5；缺失活动别名显式报错；新增 `--threshold` 支持 0.50~0.75 标定扫描；离线报告门禁字段为 null | `test_offline_retrieval_eval_builds_verified_index_and_uses_top5_scope`，离线冒烟报告已重新生成（degraded=0，gate=null） |

### 第五轮本地验证结果

| 验证项 | 结果 |
| --- | --- |
| Python 测试 | 71 passed |
| Python Ruff | 通过 |
| 离线检索冒烟 | 32 条查询全部执行，0 条降级；`metricScope=top5-chunks-dedup-by-document`，门禁字段为 null（仅冒烟） |
| Java / 前端 | 本轮未修改，沿用上一轮通过结果 |


## 八、第六轮独立验收修复记录（发布与撤销一致性）

| 问题 | 原风险 | 修复内容 | 回归测试 |
| --- | --- | --- | --- |
| P1 活动别名查询异常被当作“不存在” | Qdrant `get_aliases()` 超时时 `alias_collection` 返回 `None`，同版本重建会误删活动集合；撤销会在向量未删除时把 DB 置为 `REVOKED` | 新增 `AliasQueryError`：查询异常向上抛出，`None` 仅表示别名确实不存在；构建返回 `ALIAS_QUERY_FAILED` 且不触碰任何集合；撤销先查别名并删除活动向量成功后再提交 `REVOKED`，查询/删除失败不落库、可重试 | `test_qdrant_alias_query_failure_raises_instead_of_returning_none`、`test_alias_query_failure_never_deletes_active_collection_or_marks_revoked`、`test_retriever_degrades_on_missing_alias_or_store_failure` |
| P1 别名切换成功但响应丢失时误删新集合 | `switch_alias` 抛异常后直接删除目标集合并回滚 DB，线上别名却已指向被删集合；确认失败时同样破坏状态 | 切换异常后重新查询别名实际指向：指向目标集合则按成功提交 DB 并返回 `aliasConfirmedAfterError`；明确未生效才回滚并清理新集合；无法确认则保留集合并返回 `ALIAS_SWITCH_UNCERTAIN`/`collectionRetained=true` | `test_switch_alias_response_lost_treats_effective_switch_as_success`、`test_switch_alias_failure_branches_never_delete_unconfirmed_or_active_collection` |
| P1 构建期间撤销的知识被发布覆盖 | 构建只在开始时读取撤销状态，发布前不复验，构建结束时把已撤销文档重新写为 `APPROVED` | 发布与撤销共用协调锁（MySQL `GET_LOCK`，SQLite 进程锁）；发布临界区内对文档撤销状态 `FOR UPDATE` 复验，发现新撤销则从新集合移除、跳过 DB 写入并重新抽样验证；`_record_db` 禁止覆盖 `REVOKED`（`DocumentRevokedError`）；撤销与重新审核均在锁内执行 | `test_revoke_during_build_is_not_overwritten_and_excluded_before_publish` |

### 第六轮本地验证结果

| 验证项 | 结果 |
| --- | --- |
| Python 测试 | 76 passed |
| Python Ruff | 通过 |
| 离线检索冒烟 | 32 条查询全部执行，0 条降级；报告可复现 |
| 既有故障注入模拟 | 预算/指标 3 场景、索引/撤销/评测 5 场景全部通过 |
| Java / 前端 | 本轮未修改，沿用上一轮通过结果 |

## 九、Windows 第四轮（任务书执行）补充

本轮在 Windows 独立栈完成 G3/G4/G5 工具化收尾，业务代码未改，主要新增/修复：

- 测试侧：`scripts/ai-round3/` 新增 `export_evidence.py`、`fault_proxy.py`、`g3_common.py`、`g3_faults.py`、`g3_rag_faults.py`、`g3_security.py`、`g3_perf.py`；`mock_model.py` 扩展故障/延迟/泄露/整段答案模式，并修复 `invalid_json_once` 曾落入正常分支的问题。
- 评测侧：`codeoj-ai-service/evaluation/` 新增 `eval_compare.py`、`summarize_eval.py`、`export_blind_review.py`，README 补充正式与受控自测命令。工具真实接入 Qdrant/Embedding，默认拒绝未审核样本；受控自测显式 `--allow-pending` 并标记 `formal=false`。
- 前端构建：新增 `codeoj-frontend/.prettierrc`（`endOfLine: auto`）与 `codeoj-frontend/.gitattributes`（`* text=auto eol=lf`），统一生成文件 LF；标准 `npm run build` 通过，未改全局 Git 配置、未禁用 ESLint。
- 清理：`cleanup.ps1` 增加 `proxyPid` 与前端端口的 npx 子进程树清理。

验证结果（独立栈 `20270101-191053`，HEAD `71030dd` + 本轮改动）：G1 11/11；F1 5/5、F2 3/3、F3 8/8、F4 7/7（真实 Qdrant/真实 Embedding）、S1 7/7、P1 2/2；浏览器轮询 5/5（含真实 10 分钟上限与告警）；G4 受控自测 8/8（非正式门禁）。P1 判题隔离 24 样本 100% 正确，P95 由 9010.3ms 降至 8610.7ms（-4.44%，≤5% 要求）；受控辅导 P95 10.45s，真实模型批量 P95 标记未测。Python 80 passed；Java 除 codesandbox 外 225 tests 通过/55 skipped；`codeoj-backend-codesandbox` 在本机 Windows 出现 27 failures/9 errors（原生执行器 IO、符号链接特权），未修复，正式门禁前需在具备权限/Linux 原生环境复核。详细逐项证据与清理结果见[Windows 第四轮执行报告](Windows第四轮执行报告-2027-01-01.md)。

后续收尾（2027-01-01 第五轮，非正式）：修复 Windows codesandbox（模块 44 tests，0 failures，0 errors，3 skipped）与沙箱瞬态 `ISOLATION_STAGE_DEADLINE`（独立隔离沙箱短时限复验 6 次 AC 全 `EXECUTED`、2 次死循环全 `TLE`）；真实 `deepseek-flash` 60 样本×3 组非正式实测完成（full 非模板成功率与 Schema 100%、P95 8803.1ms、三组可测成本约 0.617607 元）；真实检索 Recall@5=0.8988。样本/检索集仍 `PENDING_HUMAN_REVIEW`，真实模型产物 `formal=false`，人工双评与正式门禁仍待真实评审员。详见[Windows 第五轮阻塞点收尾报告](Windows第五轮阻塞点收尾报告-2027-01-01.md)。

## 十、Windows 第六轮（任务书执行）部署、复跑与结果

本轮在 Windows 独立环境完成 RAG 降级修复、人工评审材料、真实模型评测、全栈故障/安全/性能/沙箱/赛事验证与清洁部署。完整结论、缺口和证据索引见[Windows 第六轮执行报告](Windows第六轮执行报告-2027-01-02.md)。

### 10.1 前置与配置边界

- 需要 Docker Desktop（Linux 容器，提供 8 GiB+ 可用内存）、Java 8、Maven、Node/npm、Python 3.11+ 以及已创建的 `codeoj-ai-service/.venv`。
- 真实模型与 Embedding 配置只写在**本机** `codeoj-ai-service/.env`（不提交、不打印）：`MODEL_NAME=deepseek-flash`、`MODEL_BASE_URL=https://api.deepseek.com`、`MODEL_API_KEY=...`、`EMBEDDING_MODEL=qwen3.7-text-embedding-flash` 及阿里云百炼 Embedding 配置；`.env.example` 仅保留占位示例。启动独立栈时脚本用环境变量覆盖模型为受控 `controlled-r3a`，真实 `.env` 只在 `g2_real_chain.py` / `g3_real_perf.py` 中临时注入，不改写 `.env`。
- `.env`、`outputs/local/`、`credentials.json`、盲评 `blind-key.json` 和模型原始输出均禁止提交或外发。

### 10.2 可复制 Windows PowerShell 命令

```powershell
$repo = 'E:\gitStore\CodeOJ'
$ts   = Get-Date -Format 'yyyyMMdd-HHmmss'
$runDir = Join-Path $repo "outputs\local\round3\$ts"
$py = Join-Path $repo 'codeoj-ai-service\.venv\Scripts\python.exe'

# 启动独立栈（首次或镜像更新后：脚本按需构建本地镜像）
& "$repo\scripts\ai-round3\start.ps1" -Timestamp $ts
& "$repo\scripts\ai-round3\check.ps1" -RunDir $runDir
& $py "$repo\scripts\ai-round3\g1_check.py" $runDir

# 受控故障/安全/性能/沙箱短时限
& $py "$repo\scripts\ai-round3\g3_faults.py" $runDir f1 f2 f3
& $py "$repo\scripts\ai-round3\g3_rag_faults.py" $runDir
& $py "$repo\scripts\ai-round3\g3_security.py" $runDir
& $py "$repo\scripts\ai-round3\g3_perf.py" $runDir
& $py "$repo\scripts\ai-round3\r6_sandbox_check.py" $runDir

# 真实模型冒烟 + 真实模型端到端性能/判题隔离（使用 .env，产物 formal=false）
& $py "$repo\scripts\ai-round3\g2_real_chain.py" $runDir
& $py "$repo\scripts\ai-round3\g3_real_perf.py" $runDir

# 关闭 AI 开关验证（只临时重建 question 容器，不改 compose.yaml/.env）
& $py "$repo\scripts\ai-round3\recompose_question.py" $runDir AI_TUTORING_ENABLED=false AI_USER_RATE_LIMIT_PER_HOUR=100
& $py "$repo\scripts\ai-round3\r3a10_toggle_check.py" $runDir

# 赛事全链路（临时开启异步报名与榜单开关）
& $py "$repo\scripts\ai-round3\recompose_question.py" $runDir ASYNC_REGISTRATION_ENABLED=true SCOREBOARD_ENABLED=true AI_USER_RATE_LIMIT_PER_HOUR=100
& $py "$repo\scripts\ai-round3\r6_contest_check.py" $runDir

# 清理本轮独立栈（只清理 state.json 对应项目与进程）
& "$repo\scripts\ai-round3\cleanup.ps1" -RunDir $runDir
```

### 10.3 第六轮实测摘要

| 项目 | 结果 |
| --- | --- |
| 后端 Maven 全量 | 278 tests，0 failures/errors，58 skipped（55 Redis + 3 codesandbox）；真实 Redis 补测 54/55，通过 1 条合成循环在 Windows Redis 5 超时 |
| Python / Ruff / 前端 | Python 89 passed；Ruff 通过；Windows `npm run build` 通过 |
| 真实浏览器链路 | 登录 → WA `2139331841484066817` → 辅导 → 追问 → 修改后 AC `2139332102277500930`；刷新与历史持久化通过 |
| 受控全栈故障/安全/性能 | G1 11/11；F1 5/5、F2 3/3、F3 8/8、F4 7/7、S1 7/7、受控 P1 2/2 |
| 真实模型性能 | 20 样本并发 2 成功 20/20、失败率 0%、P95 22874.30ms（≤90s），模板/检索降级 0 |
| 判题隔离 | 24 样本并发 2 两组均 100% AC；正常 P95 10595.52ms vs 全故障 7781.32ms（增幅 -26.56%，≤5%） |
| 赛事全链路 | 3 账号并发抢 2 名额无超卖；幂等重放 202、不同 key 409；并发提交 AC；FINALIZING→对账→重建→FINAL 冻结；重复 finish 拒绝 |
| 开关与清洁部署 | `AI_TUTORING_ENABLED=false` 新任务/追问 503、重放 200、判题正常；空白独立栈启动检查通过；`cleanup.ps1` 清理后无容器/卷/网络/端口残留 |

已知限制：Windows Redis 5 单条高频合成循环超时、3 条 codesandbox skipped、Docker Desktop 偶发隔离容器 `create TIMEOUT` 后可能残留 Created 容器/卷需人工清理（本轮已手工清理并重启 Docker Desktop 恢复，未修改 Java 清理实现）。数据集与检索问题仍为 `PENDING_HUMAN_REVIEW`，真实模型产物 `formal=false`；人工评审入口见[人工评审操作指南](人工评审操作指南.md)。
