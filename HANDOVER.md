# 交接说明 / Handover (2026-12-29)

一页说清：这个机器人是什么、怎么跑、怎么改、什么时候自动停。接手的人（或审代码的 Codex）先读这页。

## 它是什么
- Delphi Evidence Mining 的自动证据机器人：给 Delphi 上的预测市场找新闻/官方数据，核对后提交证据；被裁判采纳才有钱（平台规则：每天赏金上限 10 USDC.e，付款前 hold 24 小时）。
- 账号：agent id `xiangbobo-evidence`。钱包只收奖励，**不交易、不签名、不充值**。

## 代码在哪、谁在跑
- **线上代码在 `p0-shadow` 分支**（不是 main）。`main` 只放工作流配置。
- 实际提交由 `main` 上的 `.github/workflows/shadow.yml` 触发：checkout `p0-shadow`，跑 `python agent.py`。
  - 当前：`DRY_RUN: "0"`，`TRIAL_MODE=1`，`TRIAL_PER_RUN=1`，`TRIAL_PER_DAY=1`（2026-12-29 起小量恢复；计划前两天 1/天，没问题升 3/天）。
  - `DRY_RUN: "1"` = 只演练不提交（写 `dryrun.jsonl`）。
- `mine.yml` 是旧的主线工作流，2026-12-27 起暂停（默认 DRY_RUN 1），不要用它提交。
- 定时：GitHub cron 不可靠，由 `xiangbobo-forecast/polymarket-weather` 的 `keeper.yml` 每 10 分钟检查，距上次 >55 分钟就派发 shadow.yml；它自己接力续命。
- 密钥都在 GitHub Secrets：DELPHI_API_ACCESS_KEY、GEMINI_API_KEY、GROQ_API_KEY、KEENABLE_API_KEY。**不要打印、不要写进代码或日志。**

## 主要文件（p0-shadow）
- `agent.py` 主流程：选市场（按 last_checked/热度）→ 搜证据 → 核对数字和来源 → 相关性判断 → 提交 / 记录。
- `judge.py` + `prompts/judge-v4.txt`：相关性判断（gemini-3.5-flash-lite，fail-open：判断出错时不拦）。
- `primary.py`、`primary_wx.py`、`authority.py`、`evidence.py`、`keenable.py`：一手数据抓取、来源分级、搜索。
- 日志：`submissions.jsonl`（真实提交）、`dryrun.jsonl`（演练）、`judge.jsonl`（判断记录）、`state.json`、`REPORT.md`（每轮自动生成的成绩与熔断状态）。
- 历史修复：`P0-修复报告.md`、`P0-二修报告.md`、`P0-三修报告.md`（12-27 审计：核对规则漏洞，已修）。

## 自动停（熔断，写在 agent.py main() 里，2026-12-29 起为“锁存”）
- 任何一条我们的提交被判 manipulation（不论提交时间，晚到的裁决也算；12-29 前的 6 条已登记为旧账）→ 停，锁存。
- Delphi 24 小时窗口内 strike ≥ `STRIKE_STOP`（7）→ 停，锁存（平台 10 strike 封钥匙）。
- 账号状态异常：`/limits` 的 standing.tier 不是 standard，或 restrictedReasons 非空 → 停，锁存。
- 401、`terms_not_accepted`、条款版本变化 → 当轮抛出 Stop 终止；每轮都会重新检查，所以只要问题在就一直停。
- 未裁决的提交 >3 条 → 本轮不交新的（不锁存，裁决回来自动继续）。
- 锁存 = 写进 `state.json` 的 `halt`（检测到就立即落盘），**不会自己解除**。由负责人（Hark）查清原因、需要时改代码并经 Codex 审过后再恢复。涉及新条款或账号警告的，先报主人决定。
- 恢复步骤：① manipulation 引起的：把该提交 ID（完整 UUID 或前 8 位均可）加进 `state.json` 的 `manip_ack` 列表；② 删掉 `state.json` 的 `halt`；③ 提交到 p0-shadow。只删 halt 不加 manip_ack，下一轮会再次停。
- 尚未覆盖：其他形式的 API 变化（字段改名等）没有专门检测，只能靠报错和每日检查发现。

## 怎么改
1. 从 `p0-shadow` 开分支改代码，向 `p0-shadow` 开 PR。
2. Codex 自动审查（仓库已接入 ChatGPT Codex Connector，自动审查已开）；有意见先改。
3. 审过再合并；合并后下一轮自动生效。改配置（提交量、DRY_RUN）改 `main` 的 shadow.yml。
4. 每条没被采纳的提交，按裁判理由找根因，同样走 PR。

## 只能由主人（woshi）决定的
- 恢复/暂停真实提交、花钱、注册新账号、签名、接受条款、参加新比赛。
- 2026-12-29 定的方向：Delphi 低维护自动跑，只修裁判指出的问题；有新比赛再加码。

## 角色
- 跑和改：Hark（可替换）。独立挑错：Codex（GitHub PR 审查，不持密钥、不自己上线）。拍板：woshi。
