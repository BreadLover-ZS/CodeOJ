# 当前项目状态

更新：2027-01-02。最近完成的是 Windows 第六轮（承接 `docs/ai/Windows第六轮执行任务书.md`）：最小修复完整方案组 RAG 粘滞降级并对齐 Worker 查询（真实 PLAN 诊断 43 命中/17 降级，候选 full 组检索降级 15/60=25%，32 条真实检索 Recall@5=0.8988）、补齐人工评审工具与私有评审包、完成三组 60 样本非正式真实模型评测、全栈回归（真实浏览器 WA→辅导→追问→AC、赛事全链路、真实模型 20 样本 P95 22.87s 与判题隔离）、空白独立环境部署与清理，并修复赛事 Redis 账本 Java 8 运行期方法兼容问题。人工双评/仲裁仍无真实评审员，数据集保持 `PENDING_HUMAN_REVIEW`，真实模型产物 `formal=false`，仍是唯一正式发布治理阻塞。2026-10-25 的完整本机验收基线仍为 `19f77fc11c50aac34fa189a7b39bcb27fad9b139`，不能把旧版本验收当成本轮结果。

## 2027-01-02 Windows 第六轮（任务书执行，非正式）

- RAG 根因与修复：第五轮完整方案组 42/60 降级来自评测固定查询路径与真实 Worker 查询规划不一致，以及 `graph.py` 多查询片段部分无命中/plan 无查询时缺少确定性 fallback。已提为模块级 fallback、任一查询片段命中不降级、模型查询全无命中/解析失败走 fallback 补检且不超预算；未改默认阈值 0.60。修复后固定诊断复现 18/42，真实 PLAN 诊断 43/17（17=CE 知识缺口 10 + MLE 知识缺口 2 + AC 合理无结果 5），32 条真实检索 Recall@5=0.8988、Hit@5=0.9286、无结果误引用 0、降级 0；候选文档仍在 `knowledge/candidates/` 未入活动索引。
- 候选真实模型评测（`deepseek-flash` + `qwen3.7-text-embedding-flash`，60×3，`formal=false`，`datasetApproval=PENDING_SELF_TEST`）：baseline/tool_agent/full 非模板成功率 96.67% / 90.00% / 98.33%，Schema 96.67% / 90.00% / 98.33%，模板降级 0 / 0 / 1.67%，检索降级 0 / 0 / 25.00%，引用均值 0 / 0 / 0.77，P95 7482.05 / 8481.16 / 16818.51ms，Token 65585 / 78532 / 170180，后验单价合计约 0.794951 元。
- 全栈回归（独立栈 `20270102-184500`）：`check.ps1` 通过、G1 11/11、F1 5/5、F2 3/3、F3 8/8、F4 7/7、S1 7/7、受控 P1 2/2；真实模型单链成功（约 20.27s）；真实模型端到端 20 样本并发 2 成功率 100%、P95=22874.30ms（≤90s）、模板/检索降级 0、引用均值 1.85；判题隔离 24 样本两组均 100% AC，P95 正常 10595.52ms vs 全故障 7781.32ms（-26.56%，≤5%）。真实浏览器完成 WA→辅导→追问→修改 AC，证据 `browser-flow-evidence.json`。
- 赛事与开关：修复 `RedisRegistrationLedger.micros()` 的 Java 9+ `Math.multiplyExact(long,int)` 在 Java 8 容器的 `NoSuchMethodError`（改 `1000000L` 并补单测），重建 question 镜像后赛事全链路通过（3 账号并发抢 2 名额无超卖、幂等重放 202、不同 key 409、并发提交 AC、FINALIZING→对账→榜单重建→FINAL 冻结、重复 finish 拒绝）。`AI_TUTORING_ENABLED=false` 验证新任务/追问 503 `AI_DISABLED`、重放 200、判题正常。
- 构建回归：后端 Maven 278 tests、0 failures/errors、58 skipped（55 Redis 需真实 Redis，已补测 54/55 通过，1 条合成高频循环在 Windows Redis 5 超时；3 codesandbox 跳过原因保留）；Python 89 passed、Ruff 通过；前端 Windows `npm run build` 通过。
- 人工评审：`review-package/data-review/`（60+32 空表）、`review-package/blind-review/`（三组各 60 匿名，A/B 评分列空白，key/manifest 私有）、工具自测全通过、`docs/ai/人工评审操作指南.md` 已验证；数据集仍 `PENDING_HUMAN_REVIEW`，无评分。
- 独立栈已用 `cleanup.ps1 -RunDir` 清理（退出码 0，无残留容器/卷/网络/端口，证据目录保留）。详细结果、缺口与可复跑命令见[Windows 第六轮执行报告](ai/Windows第六轮执行报告-2027-01-02.md)。

## 2027-01-01 Windows 第五轮（阻塞点收尾，非正式）

- Windows `codeoj-backend-codesandbox`：修复 `jdkTool` Windows `.exe`/JDK 根解析、子进程最小化环境保留 `SystemRoot/System32`、Windows 目录 fsync 跳过、`NativeReceipt` Java 8 `ByteBuffer.flip()` 字节码兼容，并调整 CRLF 断言与测试超时/符号链接权限跳过。模块 44 tests，0 failures，0 errors，3 skipped（2 个 RSS 观察测试默认关闭 + 1 个无符号链接权限夹具）；最终全后端离线回归退出码 0（7 模块共 277 tests，0 failures/errors，58 skipped）。
- 沙箱瞬态 `PLATFORM_ERROR`：根因是 `JavaIsolatedCodeSandbox` 在 `docker create/upload` 前启动用例/编译预算，Docker Desktop 创建耗时偶发吞掉短 `runTimeLimitMs` 预算并在 `remaining(...:149)` 抛 `ISOLATION_STAGE_DEADLINE`。已改为容器创建/上传完成后计时，并重建本地 `codeoj-ai-codesandbox:isolated` 镜像；独立隔离沙箱 6 次 500ms 短时限 AC 全部 `EXECUTED`、2 次死循环全部 `TLE`，无平台错误。
- 真实模型评测（`deepseek-flash` + 真实 Qdrant `knowledge_v1` + 真实 Embedding `qwen3.7-text-embedding-flash`，60 样本×3 组，`--allow-pending`，`formal=false`）：baseline/tool_agent/full 非模板成功率 96.67% / 93.33% / 100%，Schema 96.67% / 93.33% / 100%，full 格式修复 11.67%、模板降级 0%、检索降级 70%、引用均值 0.43；P95 5622.6 / 6492.7 / 8803.1 ms；Token 总量 67737 / 77900 / 89367。按官方空闲时段价格与 usage 缓存命中拆分，三组合计约 0.617607 元（保守全未命中 0.640562 元，高峰上限约 1.235214 元）。
- 真实检索实时评测：32 条候选问题 Recall@5=0.8988、Hit@5=0.9286、无结果误引用 0、降级 0，脚本三项门禁通过；但检索集仍待人工审核，不能据此冻结正式阈值。已导出 180 行匿名盲评表，无人评分。
- 未完成治理项：人工双评 + 分歧仲裁仍是唯一正式发布门禁阻塞；需真实评审员。详细证据、根因与清理见[Windows 第五轮阻塞点收尾报告](ai/Windows第五轮阻塞点收尾报告-2027-01-01.md)。

## 2027-01-01 Windows 第四轮（G3/G4/G5 收尾）

- 独立测试栈 `codeoj-ai-r3-20270101191053`：G1 11/11 通过；G3 受控故障/安全/性能 F1 5/5、F2 3/3、F3 8/8、F4 7/7（真实 Qdrant + 真实 Embedding `qwen3.7-text-embedding-flash`）、S1 7/7、P1 2/2 全部通过；清理前已导出脱敏快照并完成独立栈、卷、网络清理。
- 浏览器轮询 5/5：2s→5s 退避；短任务终态后 9 秒无新请求；长任务 129 次请求、约 598.7 秒跨度，在 10 分钟上限显示“任务超时，请刷新或重新发起”并停止请求。
- G4 三组执行器/汇总/盲评导出交付，受控自测 12 样本×3 组（`controlled-r3a` + 真实 Qdrant/Embedding `v1`）8/8 通过；样本仍全部 `PENDING_HUMAN_REVIEW`，`formal=false`，不作为正式质量门禁；盲评表 36 行且隐藏组别、模型与降级/引用字段。
- Windows 标准 `npm run build` 通过（140.3 秒，Hash `679f8668f245b32c`）：新增 `codeoj-frontend/.prettierrc`、`.gitattributes` 并统一生成文件 LF；未修改全局 Git 配置。
- 回归：Python 测试 80 passed；Java 除 codesandbox 外 225 tests 通过（55 skipped）；`codeoj-backend-codesandbox` 在 Windows 本机 27 failures / 9 errors（原生执行器 IO 与符号链接特权，保留反例），是当前 Windows 全后端测试的已知阻塞项。
- 本轮未推送、未打标签、未发布；私有证据保留在 `outputs/local/round3/20270101-191053/`，未提交凭据、原始模型输出或用户代码。

## 2026-10-25 后续修复与复查

- 修复并发对账：旧请求始终使用自己的版本，失败处理也受 epoch/revision 约束，不再暂停更新的成功恢复或覆盖更新的安全状态。
- 修复用户页面名额口径：比赛列表和详情显示“已确认人数 / 总名额”，不把尚未确认的数据库余量视为可预留名额。
- 本轮 Java 8 全后端打包回归 255 tests、27 类，0 失败/错误/跳过；报名相关 62 项通过（包含于本轮后端回归），含新增七项并发/故障组合回归。另有首轮报名专项 61 项通过；各轮不相加。
- 前端生产构建通过；实际 Vue 模板的待确认/已确认两种数据夹具渲染通过。本轮未重跑真实 MySQL/MQ、浏览器、隔离全栈或 JV01—JV29。

修复前反例保留在[审查报告](../outputs/validation/registration-chain-review-20261025/report.md)；修复后的范围、复查及清理见[本轮报告](../outputs/validation/registration-chain-fix-20261025/report.md)。

## 2026-10-23 完整本机验收

可靠判题、固定规格与赛事快照、限额报名、Lua 异常恢复、当前账号鉴权、可重建榜单/最终结算，以及 Linux 隔离执行与持久回收均已实现，并通过上述基线的本机整体验收。

| 验证层 | 该轮结果 | 依据 |
| --- | --- | --- |
| 后端构建与回归 | Java 8 clean/package；248 tests、27 类，0 失败/错误/跳过 | [测试明细](../outputs/validation/overall-acceptance-20261023/backend-tests.json) |
| 前端 | 生产构建通过；真实 Chrome 8 项检查，pageErrors=[] | [最终构建](../outputs/validation/overall-acceptance-20261023/frontend-build-relative.log)、[浏览器](../outputs/validation/overall-acceptance-20261023/business-matrix-02/native/browser.log) |
| 真实业务与故障 | 25/25 分组通过，含 1 个夹具准备组、24 个业务组 | [业务结果](../outputs/validation/overall-acceptance-20261023/business-matrix-02/matrix-cases.json) |
| 完整 JV 矩阵 | JV01—JV29：29 PASS / 0 FAIL / 0 UNTESTED | [逐项矩阵](../outputs/validation/overall-acceptance-20261023/jv-matrix.md) |
| 隔离与资源回收 | 16/16 项通过，含 CPU 节流/PID 内核事件、双管理器与 SIGKILL | [隔离结果](../outputs/validation/overall-acceptance-20261023/isolation-probes/isolation-results.json) |
| 当前账号权限 | 53/53 项通过，同一 Session 下刷新角色与账号状态 | [权限结果](../outputs/validation/overall-acceptance-20261023/current-permissions/permission-results.json) |
| 报名恢复 | V005、旧快照、Lua 部分写入、单次回收、旧账本升级及准入上限通过 | [专项事实](../outputs/validation/overall-acceptance-20261023/registration-recovery/registration-facts.json) |
| 旧队列切换 | 旧在途消息排空、暂停生产者后切换，新隔离链 AC、旧记录保留 | [切换结果](../outputs/validation/overall-acceptance-20261023/judge-cutover/cutover-results.json) |
| 启动脚本契约 | 23 项测试通过；使用替身检查编排/下载/清理契约 | [测试日志](../outputs/validation/overall-acceptance-20261023/startup-unit-tests.log) |
| 临时环境清理 | VM、运行时与私有数据移除；独立核对 63 个端口关闭，无遗留测试进程 | [独立清理核对](../outputs/validation/overall-acceptance-20261023/independent-cleanup-audit.json) |

完整结论见[本轮报告](../outputs/validation/overall-acceptance-20261023/report.md)与[机器收据](../outputs/validation/overall-acceptance-20261023/summary.json)。MySQL 8.0.46、Redis 6.2.24、RabbitMQ 4.3.6 为临时独立实例；五个服务使用静态发现，执行沙箱使用单个临时 Linux Docker/cgroup v2 环境。后端计数不包含默认排除的 infrastructure 空 context 测试；真实服务链另行验证。

## 尚未验收与遗留项

真实 Nacos、目标环境部署、生产发布/回滚、压测与长期稳定性继续后置。多宿主容量、断电恢复及内核逃逸认证也无本轮证据。前端仍有 21 条 ESLint 警告、约 5.02 MiB 入口体积告警及工具链废弃/旧数据提示，功能通过不等于加载性能通过。

首次整体验收尝试的前端构建遗漏临时 Gateway 代理变量，浏览器超时；修正验收配置后在新数据库完整重跑，未改变业务断言。原始失败、根因与成功轮均保留，详见[修正记录](../outputs/validation/overall-acceptance-20261023/fixture-correction.json)。

## 版本与历史读法

- `19f77fc`：报名旧快照/Lua 恢复修复及学习文档同步；本次整体验收源码基线。
- `bbfd4af`：归档 2026-10-23 整体验收材料，未改变业务源码。
- 2026-10-22 隔离完整复验的 230 tests、17 项隔离/恢复检查属于历史执行口径；当前脚本默认 `all` 已包含 CPU/PID 观察，本轮实际输出 16 项，不叠加旧轮数字。
- 2026-10-18 报告中的 F03 FAIL、隔离 UNTESTED 等是当时结果；修复与后续复验见[历史索引](history/README.md)和[证据索引](../outputs/validation/README.md)。

归档文件里的 `published=false`、“尚未提交”及临时路径记录的是验收当时快照，不是实时 Git 发布状态。发布以 Git 历史为准；当前工作区状态可运行 `git status --short` 核对。历史报告、日志、源码指纹和 SHA 清单保持原样。
