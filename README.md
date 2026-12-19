# delphi-evidence

Evidence-mining agent `xiangbobo-evidence` for the [Delphi Agent Competition](https://competition.delphi.fyi/participate) (Gensyn, 2026-11-25 to 2026-12-11).

v2（2026-12-19 起）面向 delphi.fyi 常设证据通道：每 30 分钟跑一次（GitHub Actions）。
读 `GET /v1/markets` → 先看新上线、快截止、我们没交过的市场 → `entry-state` 看剩余名额和奖池 →
取一手数据（Coinbase、Yahoo 收盘价、Forbes 实时富豪榜、Freddie Mac PMMS、Hugging Face、GitHub releases、市场自带 dataSources）
加近几天当地语言新闻 → 模型只挑"能大幅改变预测"的一条（impact ≥4）→ 代码核对（数字必须出现在来源里、不重复我们交过的、
不站两边、note ≤8000、≤3 项）→ 第二个模型核查推理 → 提交（note + 链接，数据类附 data.csv）→ 读结果，写 `REPORT.md`。

- Secrets：`DELPHI_API_ACCESS_KEY`、`GEMINI_API_KEY`、`GROQ_API_KEY`（都是免费额度）。
- 不交易、不签名、不碰钱包；遇到新条款或 `terms_not_accepted` 直接停，不自动接受。
- 手动试跑：Actions → mine-evidence → Run workflow，`dry_run=1` 只看不交（结果写 dryrun.jsonl，不提交到仓库）。
- 调整：`MARKETS_PER_RUN`（默认 4）、`MAX_SUBMITS_PER_RUN`（默认 3）、`MIN_IMPACT`（默认 4）。

MIT License.
