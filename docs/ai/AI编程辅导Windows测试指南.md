# CodeOJ AI 编程辅导 · Windows 测试指南

**第一轮 · Python Worker 与中间件联调**　适用包 `CodeOJ-AI-Windows.zip`，业务代码基线 `3b7c96b`。

> **快速开始**　启动 Docker Desktop → 完整解压 → 双击 `CodeOJ-AI\windows-test\start.cmd` → 等待窗口显示最终结果 → 保留同目录下本次生成的 `result-ojtest*.txt`。

## 1. 这一轮验证什么

一次辅导任务可能因为网络超时被重复投递。测试用同一个任务模拟三次领取，检查它能否在首次超时后恢复、只生成一次有效结果，并让格式错误的消息进入隔离队列。

| 环节 | 本轮使用 | 能验证的内容 |
|---|---|---|
| 消息投递 | RabbitMQ 4、Redis 7 | 消费、重投计数、重复投递和死信路由 |
| 数据与检索 | MySQL 8、Alembic、Qdrant | AI 库迁移、运行记录、Token 账本、索引和引用 |
| 辅导流程 | 项目 Python Worker、LangGraph | 领取、规划、检索、生成、校验、回写 |
| 外部依赖 | 模拟 Java 接口、固定模型响应和测试向量 | 验证调用顺序和数据传递，不评价真实回答质量 |

本轮不会启动 OJ 网页、网关、Java 服务或判题沙箱。没有网页地址需要打开。无需安装本机 Java、Python、Node.js，也无需提供 API Key、生产数据库或用户代码。

## 2. 运行前检查

1. 使用可写目录，例如 `C:\CodeOJ-Test`。先在资源管理器中选择“全部解压”，保留整个目录结构。只复制 `windows-test` 会缺少构建需要的源码。
2. 启动 Docker Desktop，等待引擎就绪。使用 Linux 容器和 Docker Compose v2，确认当前 Docker 上下文指向本机测试环境。
3. 首次运行需要联网拉取镜像、安装 Python 依赖并下载分词器数据。不要向测试包放入个人 `.env` 文件。
4. 若不确定 Docker 是否就绪，在 PowerShell 中依次执行以下命令。

```powershell
docker context show
docker compose version
docker info --format "{{.OSType}}"
```

第一条应显示你打算使用的本机 Docker 上下文，第二条应输出 Compose 版本，第三条应输出 `linux`。若显示 `windows`，先将 Docker Desktop 切换到 Linux 容器。若无法连接引擎，先解决 Docker 启动问题。

## 3. 启动与查看进度

双击 `CodeOJ-AI\windows-test\start.cmd`。也可以进入 `windows-test` 文件夹，在资源管理器地址栏输入 `powershell` 并回车，执行以下命令。

```powershell
.\start.cmd
```

**只选一种启动方式。** 脚本会显示日志路径，构建和测试的详细输出都写入该文件。窗口短时间没有新文字时，先查看日志。需要实时跟踪时，在同一目录另开 PowerShell，执行以下命令。

```powershell
$log = Get-ChildItem -File -Filter 'result-ojtest*.txt' |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
Get-Content -LiteralPath $log.FullName -Tail 40 -Wait
```

在**查看日志的窗口**按 Ctrl+C 停止跟踪。保留启动脚本窗口，等待它自动清理并显示最终结果。每轮项目名不同，如有多份日志，以启动窗口打印的文件名为准。

## 4. 判断是否通过

### 先看启动窗口

| 窗口结果 | 本轮结论 | 下一步 |
|---|---|---|
| `PASS - worker integration only` | Worker 联调通过 | 保存日志，继续安排真实 Java 联调 |
| `NOT PASSED` | 未通过 | 按第 6 节区分环境、测试断言或清理失败 |
| 无最终提示、手动中断或日志缺失 | 未完成 | 保留已有证据，核对资源后重新运行 |

最终提示显示在命令窗口。日志最后几行可能是容器和网络清理记录。即使日志出现最后一条 PASS，若窗口显示 NOT PASSED，也要检查退出码和清理结果。

### 再核对日志

按执行顺序搜索下列文字。当前基线包含 76 项 Python 测试，数量随版本变化。

| 日志标记 | 对应检查 |
|---|---|
| `76 passed` | Python 测试套件通过，后面还有迁移和容器联调 |
| `PASS: MySQL migration and Qdrant index/search` | AI 库结构及迁移版本检查通过，Redis、Qdrant 可用，测试文档已建索引并找到片段 |
| `PASS: retry, Redis counter, duplicate delivery, single completion and ledger` | 重投、去重、回写、引用、运行状态及账本断言通过 |
| `PASS: malformed event routed to DLQ` | 隔离队列收到脚本发送的原始坏消息 |
| `PASS: worker integration` | Worker 测试程序执行完成，继续等启动窗口给出最终结果 |

## 5. 测试用例与预期结果

这些步骤由脚本自动执行。首次超时和坏消息是主动注入的故障，单独看到对应警告不能判定测试失败。

| 编号 | 脚本执行的场景 | 通过标准 |
|---|---|---|
| W01 | 初始化独立的 `codeoj_ai` 数据库 | Alembic 迁移成功，服务能读取所需表和预期版本 |
| W02 | 向 Qdrant 写入“Java 多组输入”测试文档并检索 | 索引验证成功，最终回答的引用与实际检索片段一致，未使用降级模板 |
| W03 | 首次领取模拟超时，RabbitMQ 重新投递 | Redis 中该事件的重投计数恰好为 1，重投后能够完成 |
| W04 | 成功后再次投递相同 taskId 和 eventId | 模拟 Java 只收到一次完成回写，失败回写为 0，数据库仅一条成功运行记录 |
| W05 | 检查两次规划和一次生成的模型调用 | 该任务恰好三条账本记录，状态均为 SETTLED |
| W06 | 发送无效 JSON | 死信队列在脚本等待的 10 秒内返回同一条坏消息 |

**三个易混淆的计数**　首次领取超时后由消息队列自动重投一次，任务完成后测试脚本又主动发送一次重复事件。三条模型账本记录对应两次规划和一次生成，均属于同一轮成功处理。

## 6. 失败排查与重跑

先找日志中第一处失败及其上文。最后出现的容器停止信息通常只说明脚本进入了清理阶段。

| 现象或关键词 | 优先检查 |
|---|---|
| 找不到 `docker`、`Cannot connect`、输出 `windows` | 回到第 2 节检查 Docker Desktop、当前上下文和容器模式 |
| `pull access denied`、`TLS handshake timeout`、`pip`、`tiktoken` 下载失败 | 查看首个失败的镜像或下载地址，检查网络、代理和镜像源 |
| `COPY failed`、`not found`、缺少 `pyproject.toml` | 检查是否完整解压，确认 `app`、`tests`、`knowledge` 与 `windows-test` 同级 |
| `unhealthy`、依赖启动失败 | 记录服务名和首次报错，检查 Docker Desktop 可用内存、磁盘及容器状态 |
| `76 passed` 后停在 Alembic、MySQL 或 Qdrant | 记录迁移错误、连接异常或索引错误。Qdrant 启动较慢时可重跑一次并保留两份日志 |
| 重投、回写或账本断言失败 | 保存从第一条 Python 异常到断言结束的内容，标明最后一个通过的步骤 |
| DLQ 等待超时 | 检查死信交换机、队列绑定和路由键。该包只验证 Python 侧声明 |
| 日志已有 Worker PASS，窗口仍报失败 | 检查容器退出状态及 `docker compose down` 清理错误 |

**重跑和清理**　脚本会创建独立的随机项目名和内部网络，不发布主机端口。进入 Compose 测试后，正常结束或测试报错时都会尝试删除本轮容器、网络及卷，日志和镜像缓存保留。若强行关闭窗口，按日志首行的 `Project ojtest…` 在 Docker Desktop 中定位本轮项目，只清理已确认属于本轮的资源。不要清理其他项目或全局删除卷。再次双击即可生成新日志。

## 7. 测试记录

每次运行保留一份记录。反馈时附上启动窗口的最终提示和日志，失败时优先提供首个错误前后的内容。分享前遮盖账号、个人目录、代理凭据和密钥。

```text
测试日期与时间
代码版本 / 测试包版本
Windows 版本 / Docker Desktop 版本 / Compose 版本
项目名与日志文件名
启动窗口最终提示
W01–W06 各项结果（通过 / 失败 / 未执行）
第一处异常与最后一个通过的步骤
清理是否完成
重跑结果与对应日志
```

## 8. 本轮通过后的测试计划

以下项目需要另行安排，启动脚本不会执行。

1. **同版本并发构建回归。** 在隔离环境让 A、B 同时构建 v2，A 等待向量生成，B 先发布成功，再让 A 超时。确认活动别名仍指向 B 发布的集合、内容可检索、审核状态不变。基线 `3b7c96b` 已复现活动集合被误删，修复前不要并发发布同一版本。
2. **真实 OJ 联调。** 接入 Java、网关、前端与独立测试业务库。用本人普通提交依次验证首轮辅导、追问、刷新恢复、失败重试和重复投递。验证他人提交、赛事提交及未完成判题均无法创建任务，原判题结果保持不变。
3. **质量与性能验收。** 使用经人工审核的至少 60 个诊断样本和 30 条检索问题，接入真实模型与向量服务，对比基线。重点核对真实模型成功率 ≥85%、Recall@5 ≥0.80、无积压端到端 P95 ≤90 秒、AI 全故障期间判题 P95 增幅 ≤5%。完整门槛见仓库《AI编程辅导Agent开发设计》第 15.4 节。

**复核依据**　测试包中的 `windows-test/start.cmd`、`compose.yaml` 和 `check.py` 分别定义运行与清理方式、服务依赖和断言。本文是执行指南，实际结果以当次日志为准。
