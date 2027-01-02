# 候选知识卡（未进入活动索引）

本目录存放第六轮检索降级调查发现的候选补充文档，当前状态全部为 `PENDING_HUMAN_REVIEW`：

| 文档 | 对应缺口 | 状态 |
| --- | --- | --- |
| `java-compilation-errors.md` | CE 样本（10 条）无编译错误知识卡 | 待人工审核 |
| `java-memory-limit.md` | MLE 样本（2 条）无内存限制知识卡 | 待人工审核 |

## 审核与启用流程

1. 评审员核对正文事实、提示边界与来源，确认不包含隐藏测试数据或完整可提交答案。
2. 审核通过后：把文档移到 `knowledge/` 根目录，将 `candidates/manifest.json` 中对应条目的 `reviewStatus` 改为 `APPROVED`、填写 `reviewer`，再合并到 `knowledge/manifest.json`（必要时提升 `documentVersion`）。
3. 使用新的索引版本构建，例如：`python -m app.rag.index_cli build --index-version v2`，核对校验问题与活动别名切换结果。
4. 未经人工审核，不得把本目录文档加入 `knowledge/manifest.json` 或活动索引 `knowledge_v1`。

## 可复跑命令

```powershell
cd E:\gitStore\CodeOJ\codeoj-ai-service
.\.venv\Scripts\python.exe -m app.rag.index_cli build --index-version v1
```
