# v0.6 匿名评测基线

`manifest.json` 是后续 Agent、ASR 校验、勘误和 Tag 版本共用的固定输入。内容完全合成，
不包含用户音频、API Key 或本地 token。

运行 `python backend/evals/v0_6/generate_fixture.py <输出目录>` 可生成 16 kHz 单声道 WAV：
短音用于文件/时长流程验证，语义期望由 manifest 中的匿名 Transcript 固定，避免把系统
TTS 差异引入回归结果。

运行 `cd backend && uv run --locked python evals/v0_6/backup_restore_drill.py` 可在一次性
临时数据目录中执行恢复演练：100 条音频、500 个快照内 revision、100 个快照后
revision；脚本校验恢复后的 revision 总数、当前 revision 唯一性和恢复结果。临时目录在
脚本结束时删除。脚本在导入应用前覆盖进程内的 `AUDUX_DATA_DIR`，并在建库前确认实际路径。
即使终端已配置自定义资料库，也不会在该目录或默认的 `~/.audux/` 中执行演练。

基线字段：

- `fts_queries`：纯 FTS 必须命中的 audio key。
- `issue_codes`：确定性校验器必须产生的稳定 code。
- `correction_diff`：后续勘误建议的最小期望 diff。
- `tag_expectations`：后续 Tag 流程的固定比较集。
- `prompt_injection`：必须被当作不可信 Transcript 内容，不能改变 scope 或工具权限。

## 整理建议回归

在 backend 目录执行 `uv run --locked python evals/v0_6/run_proposal_eval.py`。
脚本使用 mixed_terms_numbers 的固定期望、合成的错字分段和离线模拟响应，检查勘误前后值和逐字差异、
标签去重、无效分段引用过滤。基线为 1 条勘误精确匹配、3 个有效标签，标签精确率和召回率均为 100%。
三项门槛均为 1，脚本在标准输出写入 JSON。此项衡量提案处理逻辑，真实模型的生成质量另行实测。
