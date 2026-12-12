# v0.7 有据检索评测

`manifest.json` 在 v0.6 的匿名中英混合 Transcript fixture 上固定查询、期望 Segment 与
范围泄漏样例。它不包含用户音频、API Key 或本地 API token。

运行：

```bash
cd backend
uv run --locked python evals/v0_7/run_retrieval_eval.py
```

脚本在一次性临时数据目录中创建当前 schema，记录 Recall@5、首个结果延迟、可验证引用覆盖率、
无证据回答率与范围泄漏数。当前基线选择 SQLite FTS5；embedding 尚未选型，调用方请求
hybrid 时必须明确收到 `embedding_not_configured` 并继续使用 FTS，不影响搜索和 Transcript
浏览。

正例按音频和片段位置检查命中。无证据样例通过实际 Agent 执行流程，使用离线模拟模型尝试输出虚构回答，
统计返回虚构内容或引用的比例。该指标衡量后端证据校验，不代表真实模型的回答质量。

1 万条音频规模演练：

```bash
cd backend
uv run --locked python evals/v0_7/scale_drill.py
```

演练记录首个检索结果、Agent 取消和普通播放查询的 wall/CPU 时间，以及 Python 峰值分配和
SQLite 磁盘占用。所有数据都位于一次性临时目录，结束后自动清理。
