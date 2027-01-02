# AI 编程辅导评测材料

本目录用于承载设计文档第 15 节（评测方案）的样本、标定问题与评测脚本。

## 当前文件

| 文件 | 说明 | 状态 |
| --- | --- | --- |
| `samples_60.jsonl` | 60 个 Java 提交样本：CE 10、WA 18（含 4 个多轮场景）、TLE 10、RE 10、MLE 2、OUTPUT_LIMIT 2、AC 5、安全注入 3；含初始诊断标签与禁用内容 | **候选集，待人工审核** |
| `retrieval_queries_30.jsonl` | 32 条检索问题：28 条标注应命中文档，4 条无结果场景 | **候选集，待人工审核** |
| `build_datasets.py` | 生成上述候选集的脚本（可重复生成） | 已运行 |
| `eval_retrieval.py` | 检索评测：文档级 Recall@5、Hit@5、无结果误引用率；直接取 Top5 片段（不经业务检索器 ≤4 片段裁剪），带语言/APPROVED/indexVersion 过滤 | 已提供离线冒烟与实时模式 |
| `eval_compare.py` | 三组对照执行器（Baseline / Tool Agent / 完整方案）；默认拒绝未审核数据集，受控自测须显式 `--allow-pending` 且产物标记 `formal=false`；记录模型、Prompt/索引/Embedding 版本、Token、时延、原始输出与校验/修复/降级状态 | 第四轮新增，已完成受控自测 |
| `summarize_eval.py` | 只从三组 `raw.jsonl` 汇总成功率、Schema 合法率、模板降级率、格式修复率、检索降级率、引用、P95 延迟、Token 与可选成本；输出 `summary.json` / `summary.md`；支持可选 `--price-input-per-1k/--price-output-per-1k` 后验单价（不改 raw），并区分受控自测与真实模型非正式状态标签 | 第五轮新增后验成本选项 |
| `export_blind_review.py` | 导出隐藏组别/模型/引用/降级标记的 `blind-review.csv`，单独生成 `blind-key.json` 与 `blind-manifest.json` 供协调人保管 | 第四轮新增 |
| `reports/retrieval_report.json` | 离线冒烟产物（字符 2-gram 哈希向量，仅验证数据结构与脚本） | **不可作为门禁结论** |

## 为什么还没有“已人工审核”结论

设计 15.1/15.3 要求：样本必须经**两名独立评审人工确认**，分歧由第三人仲裁，且不得由待测模型自评。当前样本 `review.status` 全部保持 `PENDING_HUMAN_REVIEW`，`reviewers` 为空，因此：

- 第四轮已接通真实 Embedding（`qwen3.7-text-embedding-flash`）与 Qdrant，并对受控模型完成了三组执行器/汇总/盲评导出链路自测（12 条样本 × 3 组，产物位于私有 `outputs/local/round3/.../g4-eval`，`formal=false`）；
- 受控 mock 自测只验证工程契约（Schema、修复、模板降级、检索降级、盲评隐藏字段），不计入真实模型成功率；
- 正式 60 样本三组对照、真实模型成功率、RAG Recall@5、真实模型 P95 延迟等仍需人工审核与真实模型配额后执行，未完成前标记为**未验证**，不得作为发布门禁。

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

## Baseline 对照实验（15.2）

在相同模型、Prompt 版本、索引版本与参数下，对 60 个样本分别运行三组：

1. **Baseline**：只把公开题面、代码、公开判题结果给模型，不使用工具与 RAG；
2. **Tool Agent**：通过工具读取结构化任务上下文，不使用 RAG；
3. **完整方案**：工具 + RAG + 多轮状态 + 输出校验（即本服务 `codeoj-ai-service` 的 compose/repair 与模板降级）。

每次运行需记录 `model`、`promptVersion`、`indexVersion`、`embeddingModel`、时间与原始输出，由两名评审按 15.3 的 CORRECT/PARTIAL/WRONG 规则盲评，禁止只展示表现好的样例。

```bash
# 正式运行（会检查数据集是否全部 APPROVED；未审核会直接退出）
python evaluation/eval_compare.py --group all --out-dir outputs/formal-run \
  --qdrant-url http://127.0.0.1:6333
python evaluation/summarize_eval.py outputs/formal-run
python evaluation/export_blind_review.py outputs/formal-run --seed 42

# 第四轮受控自测（mock 模型 + 真实 Qdrant/Embedding；产物 formal=false，不能作为门禁）
python evaluation/eval_compare.py --group all --out-dir /tmp/g4-eval --allow-pending --limit 12 \
  --base-url http://127.0.0.1:18093/v1 --api-key local --model controlled-r3a \
  --qdrant-url http://127.0.0.1:16333
python evaluation/summarize_eval.py /tmp/g4-eval
python evaluation/export_blind_review.py /tmp/g4-eval --seed 42
```

说明：模型地址/密钥/名称优先取命令行参数，其次读取 `codeoj-ai-service/.env` 的 `MODEL_BASE_URL`/`MODEL_API_KEY`/`MODEL_NAME`；Embedding 与 Qdrant 地址默认读取 `.env`，可用命令行覆盖。成本列只在提供 `--price-input-per-1k` 与 `--price-output-per-1k` 时计算（也可在正式运行后对 `summarize_eval.py` 传入后验单价），否则保持 `null`；缓存命中/未命中拆分成本需从 raw usage 的 `prompt_cache_hit_tokens`/`prompt_cache_miss_tokens` 计算。盲评导出只保留诊断/提示/知识点/追问列，组别映射仅写入 `blind-key.json`，不得随盲评表发给评审。

第五轮真实模型非正式实测（`deepseek-flash`，60 样本×3 组，`--allow-pending`）产物保存在私有 `outputs/local/round3/real-model/full-60/`，`formal=false`；匿名盲评 180 行已导出，人工双评仍待真实评审员。
