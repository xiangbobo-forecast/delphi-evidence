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

## 2026-12-23 修订：一手天气/水位数据、Keenable 全量扫描、提交上限分档放开

- 新增 `primary_wx.py`（免费、无 key 的官方接口）：METAR 气温（aviationweather.gov，原始报文 + CSV）、美国机场 NWS 逐小时官方预报（api.weather.gov，摄氏，带 UTC 时间列）、NWS 每日气候报告 CLI 最高/最低温、德国河流 PEGELONLINE 水位 W 和 WSV 官方水位预报 WV、美国河流 NWS NWPS 实测与官方预报水位、USGS 实时水位、NOAA CO-OPS 潮位实测与潮汐预报。说明文字只写这些页面/CSV 里原样出现的数值和时间。未覆盖：阿根廷 INA Alerta。
- Keenable：每次运行对**所有**在开市场各搜一次新闻（只看上次扫描之后发布的），发现新的 official/major 链接就把该市场排到前面立刻深查；深查时每个市场 3 次搜索（新闻、官方来源、第三个角度/当地语言）。Keenable 只提供候选链接，页面正文、提交前实时重抓、数字和引语逐一核对、屏蔽名单、来源分级都不变。预计每次约 45 次调用，按实际约每小时一次运行，每月约 3 万次（免费额度约 10 万，和 Metaculus 机器人共用）。
- 退出试运行（`TRIAL_MODE=1` 可恢复）。分档上限：STEP 1 = 每小时 1 条、24 小时 12 条、24 小时 strikes 到 7 停（平台 10 封 key）；任何 manipulation 判定立即停。升档条件：本档开始后 ≥10 条已判且 0 manipulation、24 小时 strikes ≤3 → STEP 2（3/小时、30/24 小时）；再满足一次 → STEP 3（平台上限 5/小时）。REPORT.md 会显示是否满足；升档要改代码（`STEP`）。
- 记录：每条提交记 `via`（keenable / primary / other）、`via_detail`、`tier`（official/major/other）、`keenable_hit`；REPORT.md 按来源汇总条数、通过数、判定奖励、结算上限。
- Groq：查询词改用 gpt-oss-20b（gpt-oss-120b 免费每天只有 100 次，留给判断和核查）；遇到每日上限直接跳过该模型，不再空等。
