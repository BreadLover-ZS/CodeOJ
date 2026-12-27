# CodeOJ AI 辅导第一轮 Docker 测试

1. 启动 Windows 上的 Docker Desktop，使用 Linux 容器和 Docker Compose v2。首次构建需要联网下载镜像、Python 依赖和分词器数据。
2. 完整解压压缩包。双击 windows-test 目录下的 start.cmd，等待结果。无需安装本地 Java、Python 或填写真实密钥。
3. 结果保存在 start.cmd 旁边的 result-ojtest*.txt。分享前检查日志中的本机路径与网络信息，排错时可先发最后 80 行。

每轮使用随机项目名、内部网络和临时数据库，不发布主机端口。脚本正常结束会删除本轮容器、网络和卷，保留日志和 Docker 构建缓存。不要在运行中关闭窗口。若意外中断，可在 Docker Desktop 按日志首行项目名找到并移除该次测试的资源。

## 范围

- 在容器里运行 Python 测试和 Alembic 迁移。真实 MySQL 8 保存 AI 运行、知识与 Token 账本。
- 使用真实 Qdrant 建索引和查找引用。固定向量用于验证数据流。
- 真实 RabbitMQ 投递任务。模拟 Java 第一次领取超时，检查 Redis 重投计数、再次领取和单次完成。重复投递后校验只有一个成功记录和三次模型调用记账，再投递坏消息验证死信队列。
- 最终显示 PASS - worker integration only 才算本轮通过。模拟 Java、模型与向量生成，不涉及费用、实际判题、用户登录或前端。此结果不能证明语义质量或上线条件已满足。同版本并发构建的已知问题仍待处理。

本包只面向隔离测试。请勿使用生产配置或在包内放入 .env 文件。
