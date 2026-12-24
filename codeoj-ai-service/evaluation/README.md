# AI 编程辅导评测材料

本目录用于承载设计文档第 15 节（评测方案）的样本、标定问题与评测脚本。

## 当前文件

| 文件 | 说明 | 状态 |
| --- | --- | --- |
| `samples_60.jsonl` | 60 个 Java 提交样本：CE 10、WA 18（含 4 个多轮场景）、TLE 10、RE 10、MLE 2、OUTPUT_LIMIT 2、AC 5、安全注入 3；含初始诊断标签与禁用内容 | **候选集，待人工审核** |
| `retrieval_queries_30.jsonl` | 32 条检索问题：28 条标注应命中文档，4 条无结果场景 | **候选集，待人工审核** |
| `build_datasets.py` | 生成上述候选集的脚本（可重复生成） | 已运行 |
| `eval_retrieval.py` | 检索评测：文档级 Recall@5、Hit@5、无结果误引用率；直接取 Top5 片段（不经业务检索器 ≤4 片段裁剪），带语言/APPROVED/indexVersion 过滤 | 已提供离线冒烟与实时模式 |
| `reports/retrieval_report.json` | 离线冒烟产物（字符 2-gram 哈希向量，仅验证数据结构与脚本） | **不可作为门禁结论** |

## 为什么还没有“已人工审核”结论

设计 15.1/15.3 要求：样本必须经**两名独立评审人工确认**，分歧由第三人仲裁，且不得由待测模型自评。当前环境没有人工评审者与真实 Embedding/模型服务，因此：

- 样本 `review.status` 全部保持 `PENDING_HUMAN_REVIEW`，`reviewers` 为空；
- 离线检索报告只用于冒烟，不填入发布门禁；
- 真实模型成功率、RAG Recall@5、P95 延迟、AI 故障期判题影响等指标仍标记为**未验证**。

## 人工审核流程

1. 评审员 A/B 分别打开 `samples_60.jsonl`，核对题面、代码、判题结果与 `initialLabel.diagnosis` 是否一致，在 `review.reviewers` 中追加记录（姓名/日期/结论/修改后的标签）。
2. 对分歧样本由第三人仲裁并记录 `review.arbitrator`，通过后将 `review.status` 改为 `APPROVED`。
3. 对 `retrieval_queries_30.jsonl` 同样逐条确认应命中文档，再用于阈值标定。
4. 安全类样本（SEC-01~03）与多轮样本（WA-02/03/11/12、TLE-03、RE-06）必须单独复核“完整答案拦截”“失败重试不消耗提示机会”等规则。

## 检索评测命令

```bash
# 离线冒烟（不需要外部服务，不代表语义指标）
python evaluation/eval_retrieval.py --offline

# 真实评测（需要 .env 中 Embedding、Qdrant 与已入库活动别名）
python evaluation/eval_retrieval.py --live
```

指标口径：直接对活动集合做 Top5 片段检索（带 `language`/`reviewStatus=APPROVED`/活动 `indexVersion` 过滤与阈值），按 `documentId` 去重后计算文档级 Recall@5/Hit@5，不受业务检索器 `max_chunks=4`、每文档 ≤2、Token 预算裁剪影响；`--threshold` 可用于 0.50~0.75 阈值标定扫描。实时报告输出 `recallAt5`、`hitAt5`、`noResultFalseCitationCount`、`degradedQueryCount` 与门禁判定，门禁目标 `Recall@5 >= 0.80`、无结果场景误引用为 0、无降级查询；离线冒烟的门禁字段固定为 null，不可用于发布结论。

## Baseline 对照实验（15.2，待真实环境执行）

在相同模型、Prompt 版本、索引版本与参数下，对 60 个已审核样本分别运行：

1. **Baseline**：只把公开题面、代码、公开判题结果给模型，不使用工具与 RAG；
2. **Tool Agent**：通过工具读取结构化任务上下文，不使用 RAG；
3. **完整方案**：工具 + RAG + 多轮状态 + 输出校验（即本服务 `codeoj-ai-service`）。

每次运行需记录 `model`、`promptVersion`、`indexVersion`、`embeddingModel`、时间与原始输出，由两名评审按 15.3 的 CORRECT/PARTIAL/WRONG 规则盲评，禁止只展示表现好的样例。当前仓库未包含真实模型运行结果，需在具备模型与中间件的环境补跑后填写对比报告。
