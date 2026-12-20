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

## 2026-12-21 修订（4 条被判 manipulation / unsupported_data 之后）

- note 只写事实：谁发布、哪天、原文数字和一句原文引语；代码逐句删掉结论/概率/“confirms”/“therefore”/提到阈值、截止、结算、Yes/No 的句子，删完还剩就不交。
- 每个数字和引语必须能在链接页面（或附带 CSV）里找到；DATA 类不再写代码算出的百分比、阈值差、波动率；提交前重新抓一次页面核对引语。
- 屏蔽聚合/改写站（ainvest.com 等，见 `BLOCK_DOMAINS`），候选来源按 official > major > other 排序；other 级来源要 impact 5 才交。
- 试运行模式（默认开，`TRIAL_MODE=0` 才关）：每次最多 2 条、24 小时最多 4 条；修订后出现任何 manipulation 判定，或 Delphi 24 小时 strikes ≥ 6，自动停交。试运行时优先有机读一手数据的市场和刚上线几小时内的市场。
- 模型默认先用 Groq（`MODEL_ORDER=groq`），Gemini 只做后备。
