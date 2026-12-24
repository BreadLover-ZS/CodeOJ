# codeoj-ai-service

CodeOJ 的 AI 编程辅导 Agent 独立微服务（Python 3.11 / FastAPI / LangGraph / SQLAlchemy / Alembic / RabbitMQ / Redis / Qdrant）。设计依据见仓库 `docs/ai/AI编程辅导Agent开发设计.md`（v3.1）。

## 职责与边界

- Java 后端（`codeoj-backend-question-service`）保存题目、提交、会话与消息，负责登录鉴权、业务权限、状态机、幂等、配额、任务 Outbox、恢复扫描与结果回写。
- 本服务只消费 RabbitMQ 中的 `AI_TASK_DISPATCH` 消息，通过带 `X-AI-Inner-Secret` 的内部接口读写最小必要上下文，调用 OpenAI 兼容模型与向量检索，产出受 Schema 与内容策略约束的结构化辅导结果，经内部接口回写。
- 本服务不直接连接 `codeoj` 业务库，只使用独立库 `codeoj_ai`（运行记录、工具调用记录、上下文快照、Token 账本、知识入库版本）。

## 目录

```text
app/
  api/            # /healthz /readyz /metrics
  agent/          # LangGraph 图、状态、Schema、内容策略、上下文预算、Prompt、Runner
  consumer/       # RabbitMQ 消费者、重投计数、DLQ
  core/           # 配置、错误码、时间、Token 计数、模型客户端
  models/         # SQLAlchemy 表映射（附录 A.2）
  rag/            # 切片、Embedding、向量库、检索、入库、索引 CLI
  repositories/   # Token 账本与运行/工具/快照仓库
  tools/          # Java 内部接口客户端
  observability/  # 脱敏 JSON 日志与指标
alembic/          # 0001_initial 迁移
knowledge/        # 经审核的知识源 Markdown 与 manifest.json
tests/            # contract / unit
```

## 启动步骤

1. 创建 `codeoj_ai` 数据库并执行迁移：

```bash
cd codeoj-ai-service
python -m pip install -e ".[dev]"
cp .env.example .env   # 按实际环境填写
alembic upgrade head
```

2. 知识入库（需要可用的 Embedding 服务与 Qdrant；`--skip-db` 可仅写向量库不记库）：

```bash
python -m app.rag.index_cli build --index-version v1
# 下线某文档：
python -m app.rag.index_cli revoke --document-id <documentId>
# 管理删除：清理某 task 的 Python run/账本/快照（Java 侧先调用 /inner/admin/ai-tutoring 接口）
python -m app.observability.cleanup --task-id <taskId>
# 撤销后的文档只有显式重新审核并提升版本后才能重新入库：
python -m app.rag.index_cli reapprove --document-id <documentId> --reviewer <name>
```

3. 启动服务（`AI_TUTORING_ENABLED=true` 时同时启动 RabbitMQ 消费者）：

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8090
```

健康检查：`GET /healthz`（存活）、`GET /readyz`（自检与依赖就绪）、`GET /metrics`。

## 关键环境变量

| 变量 | 说明 |
| --- | --- |
| `AI_TUTORING_ENABLED` | 总开关，关闭时只提供健康检查，不消费 MQ |
| `AI_INNER_AUTH_SECRET` | 与 Java `codeoj.ai-inner-auth-secret` 一致的内部调用密钥（必填，无默认值） |
| `JAVA_BASE_URL` | Java 内部接口基地址，默认 `http://127.0.0.1:8082/api/question`（按实际部署端口修改，本地 question-service 为 8103） |
| `MYSQL_HOST/PORT/USER/PASSWORD/DATABASE` | `codeoj_ai` 数据库连接 |
| `REDIS_URL` | 重投计数 |
| `RABBITMQ_URL` | 任务队列地址；拓扑为 exchange `codeoj.ai.task`（direct）、routing key `ai.task.dispatch`、queue 同名、DLX `codeoj.ai.task.dlx`、DLQ `codeoj.ai.task.dlq`；死信路由键统一为 `ai.task.quarantine`（与 Java `AiTaskMessagingConfiguration` 一致） |
| `MODEL_BASE_URL/API_KEY/NAME/TOKENIZER` | OpenAI 兼容对话模型；上下文窗口须 ≥ 32768 |
| `EMBEDDING_BASE_URL/MODEL` | OpenAI 兼容 Embedding 服务，默认 `bge-m3` |
| `QDRANT_URL` | 向量库地址；物理集合 `knowledge_v{n}`，别名 `knowledge_active` |
| `CONTEXT_SNAPSHOT_ENABLED` | 是否记录上下文快照，默认关闭 |

其余预算、超时、重试阈值见 `app/core/config.py`，均有与设计文档一致的默认值。缺失模型、密钥或上下文窗口不足时服务启动自检会拒绝启动。

## 测试与静态检查

```bash
pytest -q
ruff check .
```

当前：76 个测试通过（contract / ledger / schemas / context / rag / graph / worker / api / observability / evaluation data），ruff 无告警（含 evaluation）。

## Docker

```bash
docker build -t codeoj-ai-service .
docker run --env-file .env -p 8090:8090 codeoj-ai-service
```

镜像内入口为 `uvicorn app.main:app --host 0.0.0.0 --port 8090`，健康检查访问 `/readyz`。

## Agent 行为要点

- 图路径：`prepare → plan → (search_knowledge)* → compose → validate → (repair_output)? → (bounded_fallback)? → persist_and_complete / record_failure`。
- 主模型调用与模板降级统一先通过 Token 账本预留再调用；模型调用次数、检索次数、修复次数、工具调用次数均受上限约束。
- 每次 HTTP 模型尝试（含网络/429 重试）都独立先预留再调用；重试在 Agent 图内编排，客户端本身不暗中重试。模型未返回 usage 时按预留全额结算；调用可证明未发出才允许 `ABORTED`，不确定是否发出时保留 `RESERVED` 防止超发；实际用量超过预留时按实际结算并永久冻结该 task 后续预留。
- 模型超时、连接失败、JSON 非法、Schema/内容策略/引用非法、检索降级、上下文溢出、Java 工具超时或 `AI_STALE_RUN` 等都有明确错误码与降级/重试处置。
- 输出经 `content_policy` 与 `hintLevel` 校验，禁止泄露隐藏测试或系统内部信息；引用必须来自本次检索片段。
- 索引入库强制读取 `knowledge/verify_queries.json`（≥10 条固定查询）做抽样验证，全部命中预期文档才单请求原子切换别名；失败保留旧别名并清理新集合。检索按活动别名指向的 `knowledge_v{n}` 强制过滤 `indexVersion`。
- 活动索引版本不可变：同版本重复构建仅在内容逐点一致时做只读幂等复用；内容变更必须提升 `indexVersion`。DB 中 `REVOKED` 状态优先于 manifest，重建自动跳过已撤销文档，只有显式 `reapprove` 才能恢复。
- 发布与撤销一致性：`AliasQueryError` 与“别名不存在”严格区分，查询失败不删除任何集合且撤销不落库；发布与撤销共用协调锁（MySQL `GET_LOCK` / SQLite 进程锁），发布前 `FOR UPDATE` 复验撤销状态并跳过已撤销文档；别名切换异常后先核对实际指向，已生效按成功提交、确认未生效才清理新集合、无法确认则保留集合并返回 `ALIAS_SWITCH_UNCERTAIN`。
- 检索评测 `evaluation/eval_retrieval.py` 直接按 Top5 片段（非业务检索器 ≤4 片段裁剪）计算文档级 Recall@5；离线模式先用 12 条固定验证查询构建索引并检查构建结果，报告门禁字段为 null。
- 启动自检：配置/凭据缺失或非法、数据库不可达、MySQL Alembic 未到 `0001_initial` 均拒绝启动；启用消费者时还会检查 Redis/Qdrant 与 RabbitMQ 连接。
- 指标：`/metrics` 暴露模型调用/错误/重试、预算拒绝与超额、Schema 校验与修复、模板降级、检索降级、任务成功/失败、MQ ACK/NACK/DLQ、耗时汇总等计数；后台任务每小时清理过期上下文快照（7 天）与 run/tool/model 记录（30 天），也可 `python -m app.observability.cleanup` 手动触发。

## 评测材料

`evaluation/` 包含 60 个提交候选样本、32 条检索候选问题、检索评测脚本与人工审核流程说明。候选样本均标记 `PENDING_HUMAN_REVIEW`，真实模型对照实验与门禁指标需在具备真实服务与人工评审的环境补跑，详见 `evaluation/README.md`。
