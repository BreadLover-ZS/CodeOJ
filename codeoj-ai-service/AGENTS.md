# 项目

CodeOJ AI 编程辅导 Agent：CodeOJ 同仓库中的独立部署 Python 微服务，负责 Agent 编排、模型调用、RAG、多轮上下文与运行追踪；Java 后端继续负责登录、业务权限和数据边界。

技术栈：Python 3.11、FastAPI、LangGraph、Pydantic、SQLAlchemy、Alembic、HTTPX、MySQL、Redis、RabbitMQ、Qdrant、Pytest、Ruff、Docker。

目录结构（规划结构，随实现逐步创建）：

```text
codeoj-ai-service/
├─ app/
│  ├─ api/                 # FastAPI 内部接口与健康检查
│  ├─ consumer/            # AI 任务消费与异常处理
│  ├─ agent/               # LangGraph 状态、图、Prompt 与结构化输出
│  ├─ tools/               # Java 业务工具与知识检索工具
│  ├─ rag/                 # 知识入库、检索与引用
│  ├─ models/              # AI 数据结构
│  ├─ repositories/        # 数据访问
│  ├─ observability/       # Trace、指标与脱敏日志
│  └─ core/                # 配置、错误、模型客户端与截止时间
├─ knowledge/              # 经审核的知识源文件与来源信息
├─ tests/
│  ├─ unit/
│  ├─ contract/
│  ├─ integration/
│  └─ evaluation/
├─ pyproject.toml
├─ Dockerfile
└─ AGENTS.md
```

# 常用命令

以下命令在模块代码和 `pyproject.toml` 落地后使用，实际入口以项目配置为准。

安装：

```bash
python -m pip install -e ".[dev]"
```

启动：

```bash
uvicorn app.main:app --reload
```

测试：

```bash
pytest
```

静态检查：

```bash
ruff check .
```

# 开发规则

- 小步修改，不动无关文件。
- 新增依赖前先说明。
- 修改功能时同步补充测试。
- 不将模型密钥、内部服务密钥或隐藏测试数据写入代码、日志和测试快照。
- Agent 只能调用已登记的受控工具，不新增任意 SQL、Shell、Docker 或自动提交能力。
- AI 功能故障不得影响现有提交与判题链路。

# 完成标准

- 测试通过。
- 列出修改文件。
- 说明验证结果和遗留问题。

# 每次任务前置说明

每次任务先写三行：

```text
目标：
允许修改的范围：
验收标准：
```
