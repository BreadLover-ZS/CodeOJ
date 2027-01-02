# CodeOJ AI 第三轮（Windows）独立联调脚本

本目录提供第三轮 G0–G3 可复跑的 Windows 独立环境编排和验收脚本。

## 目录

| 文件 | 作用 |
| --- | --- |
| `compose.yaml` | 独立 compose 栈：MySQL 8 / Redis 6 / RabbitMQ 3.12 / Nacos 2.2 / Qdrant / 沙箱 / Gateway / user / question / judge；所有必需凭据通过环境变量传入。 |
| `Dockerfile.backend`、`Dockerfile.codesandbox` | 本地镜像缺失时构建后端/沙箱镜像。 |
| `start.ps1` | 一键启动：生成私有目录与随机凭据、建库迁移 V001～V006、初始化 AI 库、构建索引 v1、启动服务/前端/受控模型 Worker、写入种子账号与题目。 |
| `seed.py` | 通过网关注册两普通用户和管理员，创建“多组 A+B（读到 EOF）”练习题。 |
| `check.ps1` | 启动后健康检查。 |
| `cleanup.ps1 -RunDir <目录>` | 仅停止并清理 `state.json` 中记录的本轮进程和 `codeoj-ai-r3-*` compose 项目（含卷/网络）。 |
| `mock_model.py` | OpenAI 兼容受控模型服务，`POST /control` 支持 `normal / fail / fail_compose / slow_compose / invalid_json_once`。 |
| `g1_check.py <RunDir>` | R3A-01～10 API 级闭环断言（包含并发追问、幂等、跨用户、重复 MQ、Python 停机 503、原数据只读等）；输出 `g1-evidence.json`。 |
| `r3a10_toggle_check.py <RunDir>` | 在 question 服务 `AI_TUTORING_ENABLED=false` 时验证 503 `AI_DISABLED`、幂等重放 200、判题正常。 |
| `g2_real_chain.py <RunDir>` | 临时切到 `.env` 的真实模型/Embedding 执行一轮 WA→辅导冒烟并恢复受控 Worker；输出 `g2/real-chain-evidence.json`。 |
| `g3_faults.py <RunDir> f1 f2 f3` | 受控模型故障与恢复用例（F1/F2/F3）。 |
| `g3_rag_faults.py <RunDir>` | 真实 Qdrant/Embedding 发布、撤销、恢复等 F4 故障用例。 |
| `g3_security.py <RunDir>` | S1 跨用户/越权/响应一致性安全检查。 |
| `g3_perf.py <RunDir>` | 受控模型辅导延迟与 AI 故障期间判题 P95 隔离检查。 |
| `g3_real_perf.py <RunDir>` | 真实模型端到端 20 样本性能 + 24 样本判题隔离复测（输出 `g3/real-p1-latency.json`，`formal=false`）。 |
| `r6_sandbox_check.py <RunDir>` | 直接调用本轮沙箱验证短时限 AC/TLE/异常退出与恢复（输出 `g3/sandbox-short-check.json`）。 |
| `recompose_question.py <RunDir> KEY=VALUE...` | 用本轮凭据临时重建 question 容器并覆盖环境变量（用于开关/赛事验证，不改 compose.yaml/.env）。 |
| `r6_contest_check.py <RunDir>` | 赛事全链路验收（需临时 `ASYNC_REGISTRATION_ENABLED=true`、`SCOREBOARD_ENABLED=true`；输出 `g3/contest-chain-evidence.json`）。 |

## 典型流程

```powershell
# 1. 启动独立栈（默认端口 18101/18102/...；可传 -Timestamp 与端口参数）
.\scripts\ai-round3\start.ps1 -Timestamp 20270101-demo

# 2. 健康检查
.\scripts\ai-round3\check.ps1 -RunDir .\outputs\local\round3\20270101-demo

# 3. R3A-01～10（脚本会清理同一测试账号的旧 AI 记录以便复跑）
cd codeoj-ai-service
.\.venv\Scripts\python.exe ..\scripts\ai-round3\g1_check.py ..\outputs\local\round3\20270101-demo

# 4. 可选：在 compose 环境将 question 的 AI_TUTORING_ENABLED 覆盖为 false 后运行开关检查
.\.venv\Scripts\python.exe ..\scripts\ai-round3\r3a10_toggle_check.py ..\outputs\local\round3\20270101-demo

# 5. 可选：真实模型 + 真实 Embedding 冒烟（需 .env 有效凭据与本地 Qdrant）
.\.venv\Scripts\python.exe ..\scripts\ai-round3\g2_real_chain.py ..\outputs\local\round3\20270101-demo

# 6. 清理本轮资源（只删 state.json 对应项目）
.\scripts\ai-round3\cleanup.ps1 -RunDir .\outputs\local\round3\20270101-demo
```

## 注意事项

- `.env`、`credentials.json` 含凭据，禁止打印或提交；`outputs/local/` 已被 `.gitignore` 忽略。
- `start.ps1` 依赖本机镜像 `codeoj-ai-user/question/judge/gateway:local`、`codeoj-ai-codesandbox:isolated`、`codeoj-isolation:local`；缺失时按 Dockerfile 构建。
- 第二轮 `scripts/ai-round2/start.cmd` 是打包源模板，直接运行会因缺少 `worker` 应用/knowledge 目录失败；双击验证应使用打包解压后的 `CodeOJ-AI-Windows-Round2` 目录。
- 前端已包含 `.prettierrc` 与 `.gitattributes` 统一生成文件 LF；第六轮 Windows 标准 `npm.cmd run build` 已验证通过（不要禁用 ESLint 或修改全局 Git 配置）。
