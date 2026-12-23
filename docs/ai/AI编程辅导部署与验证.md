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
- RAG：语义切片、Embedding（OpenAI 兼容或离线 Hash）、向量库（Qdrant / 内存）、检索（TopK 8、阈值 0.60、同文档 ≤2、≤4 片段，语言与 APPROVED 及 indexVersion 过滤，失败降级）、入库（内容哈希、新版本集合、别名切换、旧版本清理、撤销）与索引 CLI。
- 知识源：`knowledge/` 5 篇经审核的原创 Java 常见问题文档与 `manifest.json`。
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
5. 执行知识入库：`python -m app.rag.index_cli build --index-version v1`。
6. 启动 `codeoj-ai-service`：`uvicorn app.main:app --host 0.0.0.0 --port 8090`，确认 `/readyz` 返回就绪且 RabbitMQ 队列 `codeoj.ai.task.dispatch` 已声明。
7. 部署前端，提交页出现“AI 辅导”入口；首次进入辅导页不会自动创建任务，点击“开始 AI 辅导”才创建。

## 三、验证结果（本地）

| 验证项 | 命令 | 结果 |
| --- | --- | --- |
| Java AI 定向测试 | `mvn -o -q -pl codeoj-backend-question-service -am test -Dtest='AiContractVectorsTest,AiInnerAuthFilterTest,AiTutoringIntegrationTest' -Dsurefire.failIfNoSpecifiedTests=false` | 19 个测试全部通过（3 + 6 + 10） |
| Java question-service 全量测试 | `mvn -o -q -pl codeoj-backend-question-service -am test` | 182 个测试，0 失败 0 错误，55 个跳过（既有 Redis 集成测试因本机无 Redis 跳过） |
| Python 测试 | `pytest -q` | 53 passed（contract / ledger / schemas / context / rag / graph / worker / api） |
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
