# DeepSeek V4 官方 Tokenizer

`deepseek_v4.json` 和 `deepseek_v4_config.json` 来自 DeepSeek 官方 Token 用量计算文档提供的 `deepseek_v4_tokenizer.zip`：

https://api-docs.deepseek.com/zh-cn/quick_start/token_usage.md

下载核对日期：2026-12-30。当前 `deepseek-flash` API 对应 DeepSeek V4.1 Flash，使用该官方 V4 词表进行本地文本计数；实际 API 计费用量仍以响应中的 `usage` 为准。

项目通过 `MODEL_TOKENIZER=deepseek_v4` 选择该资源。更新模型系列时，应重新核对官方词表并补充计数回归测试。
