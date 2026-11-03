# media-hub

自媒体自动化中台。给一位做 AIGC 3D 动画电影的后期负责人用：十年影视后期，达芬奇是看家本领，现在想把内容生产收成「事件进来，人只拍板」。

每天可以有两份输入（AIGC 动态、AI 变现），X 上每天发 3 到 5 条。系统负责选题、写两版文案、写封面提示词、查数字出处、做只读审查。人选中以后，只得到一条 X 的 intent 链接，自己点出去发。

系统不会自动发帖、点赞、关注、回复或发私信。没配模型密钥时，任务停在 `waiting_worker`，不会编一份假完成。

## 架构

```mermaid
flowchart TD
  inbox["inbox_drop 简报"] --> event["统一事件"]
  rss["RSS / Atom"] --> event
  gh["GitHub 公开搜索"] --> event
  video["YouTube / B站公开 feed"] --> event
  xsrc["X 热点 本轮只读 fixture"] --> event
  event --> rules["config/rules.json"]
  rules --> score["topic_score 选题"]
  score --> writer["x_post_writer 两版文案"]
  writer --> cover["cover_prompt 封面提示词"]
  writer --> fact["fact_check 出处"]
  fact --> review["reviewer 另一套模型"]
  review -->|"阻断或重要，未满 3 轮"| writer
  review -->|"满 3 轮"| human["creative_direction 卡片"]
  review -->|"通过"| daily["take_select 今日待发"]
  cover --> daily
  daily --> decide["decide 拍板"]
  decide --> intent["x.com/intent/post 链接"]
  intent --> posts["posts 台账"]
  posts --> csv["手动导入 CSV"]
  csv --> weekly["weekly_review 周报"]
  score -.-> jobs["jobs/pending 外部工人"]
  writer -.-> jobs
  jobs -.-> done["jobs/done 回写"]
```

台账是 SQLite，六张表：`events`、`tasks`、`cards`、`decisions`、`posts`、`costs`。成本用人民币，单价带 `verified`，默认未核实。

人工卡片只有五类：花钱、改方向、删数据、对外发布、选稿。别的事情自己处理。建议级意见只记在风险提示里，不打回重写。

## 安装

需要 Python 3.11 或更高。可以复制的完整命令在下一节「在 Mac 上跑」。

封面中文标题会自动找字体：Noto Sans CJK、文泉驿、Droid Sans Fallback、苹方、黑体、冬青黑。`config/settings.json` 里的 `font_path` 留空就是自动找。要指定的话写成绝对路径，例如：

```text
/System/Library/Fonts/PingFang.ttc
```

单独合成一张占位封面：

```bash
python -m media_hub.image.composite --title "今晚少排一版" --out /tmp/cover.png --aspect 16:9
```

这是占位底图加标题，不是图像模型出的图。

## 在 Mac 上跑

下面每条都可以原样复制。先进入放着本仓库的上一级目录。没配模型密钥时，用仓库里的模拟工人 `tests/support.py` 把待领任务写回，不调用真实模型。

```bash
cd media-hub
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python hub.py init
pytest -q
cp fixtures/inbox/sample.md inbox_drop/today.md
python hub.py daily
python hub.py jobs
python - << 'PY'
from pathlib import Path
from tests.support import drain
drain(Path("."))
PY
python hub.py daily --skip-ingest
python hub.py cards
python hub.py decide "$(python hub.py cards | awk 'NR==1{print $1}')" 1A
python hub.py weekly
```

`decide` 那条会选今日待发里的第 1 条版本 A，并在终端打印 `https://x.com/intent/post?text=` 开头的链接。周报写在 `hub/reports/`。模拟工人写的稿会带上「原文 链接」，数字只保留原文里有的，所以事实核查能过。

## 外部工人写稿

默认 `config/settings.json` 里 `writer.provider` 和 `reviewer.provider` 都是 `external`。选题通过后，系统先把原文抓到 `data/articles/<hash>.txt`（离线则读 `fixtures/articles/`），再把任务写到 `jobs/pending/`。包里的 `input` 有 `source_text`、`key_facts`、`url`、`source_text_status`，`skill_markdown` 是文案规矩。

```bash
python hub.py daily
python hub.py jobs
```

看完 `jobs/pending/<job_id>.json`，把结果写到 `jobs/done/<job_id>.json` 的 `output` 字段，然后：

```bash
python hub.py complete-job <job_id>
python hub.py run-once
```

`source_text_status` 为 `missing` 时，只按摘要写，不要写任何阿拉伯数字。有原文时，每个数字都必须在 `source_text` 里出现，文末写 `原文` 加原始链接。抓不到 x.com 正文时会试 fxtwitter / vxtwitter 的公开 JSON，再不行就退回摘要。

不想接工人、只想在本机看整条流水线，把两个 provider 改成 `mock`，再跑 `python hub.py daily`。mock 不调用任何模型接口。

## 换成 DeepSeek

写稿和审查可以改成 DeepSeek 的 OpenAI 兼容接口，地址是 `https://api.deepseek.com`，模型 `deepseek-chat`。密钥只放在环境变量 `DEEPSEEK_API_KEY`，程序不会把它打出来。

1. 在 DeepSeek 开放平台申请密钥。
2. 写入 `.env`：`DEEPSEEK_API_KEY=你的密钥`。
3. 把 `config/settings.json` 里的 `writer.provider` 和 `reviewer.provider` 改成 `deepseek`。
4. `python hub.py daily`。

费用以官方定价页为准，这里不写单价：<https://api-docs.deepseek.com/quick_start/pricing>。没配密钥时任务会失败并写明未配置，不会假装写完，也不会去打接口。

## 每天怎么用

1. 把简报或链接清单丢进 `inbox_drop/`。Markdown 用二级标题拆条，第一行是标题，正文里放链接。`.txt` 可以一行一个链接。
2. 跑一轮。没配密钥时，生成任务会停在等工人。

```bash
python hub.py daily
python hub.py jobs
```

3. 没配密钥时，不要手填编号。按上一节「在 Mac 上跑」里的模拟工人把全部待领任务写回。单个工单已经写进 `jobs/done/` 时，`complete-job` 后面跟 `jobs` 打印的第一列编号，然后：

```bash
python hub.py daily --skip-ingest
```

4. 打开 `hub/inbox.html`（手机浏览器也能看），或看命令行里的卡片。选一版：

```bash
python hub.py cards
python hub.py decide <card_id> 1A
python hub.py decide <card_id> never2 --note "以后别写这类"
python hub.py decide <card_id> finish
```

`1A` 是第 1 条的版本 A，`1B` 是版本 B，`skip1` 跳过，`never1` 是「以后不要这类」。选中后终端打印 intent 链接，形如 `https://x.com/intent/post?text=` 后面是整段文案的百分号编码。打开链接，在 X 里自己发。

5. 互动数据自己从 X 导出成 CSV，再生成周报：

```bash
python hub.py import-metrics metrics.csv
python hub.py weekly
```

CSV 表头：`post_id,likes,replies,reposts,impressions`。

其他命令：`status`、`tasks`、`watch --interval 30`、`ingest --source inbox_drop`、`run-once`。

`config/settings.json` 里 `daily_post_count` 只能是 3、4 或 5。`offline` 默认 `true`：RSS、GitHub、YouTube、B 站和 X 热点读 `fixtures/`，不会碰网络。准备接真源时把它改成 `false`，填上 `live_urls` 或 GitHub 关键词，再加 `--live`。

## 接 Codex 当外部工人

见 [AGENTS.md](AGENTS.md)。短版本：

1. `config/models.json` 里 writer 和 reviewer 是两个 profile，审查用的模型必须和写稿不同。
2. 没配 `WRITER_API_KEY` / `REVIEWER_API_KEY` 时，任务包写到 `jobs/pending/`。
3. Codex 读包里的 `skill_markdown` 和 `input`，只把 JSON 写到 `jobs/done/<job_id>.json` 的 `output` 字段。
4. 人再运行 `complete-job`。`watch` 和 `run-once` 也会顺手收走已经放进 `jobs/done/` 的回写。

配了密钥则会走 OpenAI 兼容接口（`base_url` + `model` + `api_key_env`）。本仓库的测试把这个调用 mock 掉了，不会真的打到接口。

## 接 AIHOT

AIHOT 是卡兹克的 AI 热点站，匿名只读，不要 Key。字段以 [llms.txt](https://aihot.news/llms.txt) 和 [OpenAPI 2.0.0](https://aihot.news/openapi-v1.json) 为准。

每天一轮，不是轮询：`GET /api/v1/hot-topics`（热点榜 Top 10，`rank` 越靠前越该加分）和 `GET /api/v1/items?mode=selected&window=24h`（最近精选）。请求带 `User-Agent: media-hub/0.4.2`、`Accept-Encoding: gzip`，并保存 ETag，下次带 `If-None-Match`。429 和 5xx 按 `Retry-After` 退避。两个接口都失败时才退回 `https://aihot.news/feed.xml`。不抓全文，也不把 `links.story` 当成接口去请求。

事件里只留标题、摘要、链接。`payload.attribution` 是「来源：AIHOT」，`url` 和 `payload.original_url` 是第三方原文。写帖必须带上这个原文链接，事实核查对不上就阻断。

`config/settings.json` 里 `sources.aihot.enabled` 可以关掉。`offline: true`（默认）读 `fixtures/aihot/`。要抓线上：

```bash
python - << 'PY'
import json
from pathlib import Path
path = Path("config/settings.json")
data = json.loads(path.read_text())
data["offline"] = False
path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
PY
python hub.py ingest --source aihot
```

同一天再跑会跳过，避免把公开接口打爆。想强制再抓，删掉 `data/aihot-state.json`。

## 接 Notion

卡片可以双向进 Notion，替代飞书。没配 `NOTION_TOKEN` 和 `NOTION_DATABASE_ID` 时，仍然只用本地 `hub/inbox.html` 和 `decide`。

版本按 Notion 官方当前稳定版 `Notion-Version: 2026-03-11`（见 [Versioning](https://developers.notion.com/reference/versioning)）。2025-09-03 起数据库和 data source 分开了，程序会先读数据库，再用里面的 `data_source_id` 查询和建行。

按官方 [Authorization](https://developers.notion.com/guides/get-started/authorization)：

1. 在 Notion 创建一个内部集成，复制 integration secret，只写进本机 `.env` 的 `NOTION_TOKEN`。创建入口以该文档里的 My integrations / Developer portal 为准，目前是 <https://www.notion.so/profile/integrations>。
2. 新建一个数据库，字段名和类型必须和下表一致。终端里也可以看：

```bash
python hub.py notion-schema
```

| 属性名 | Notion 类型 | 说明 |
| --- | --- | --- |
| 标题 | title | 这一条的标题 |
| 卡片ID | rich_text | 本地卡片 id |
| 序号 | number | 从 1 开始 |
| 版本A | rich_text | 第一版文案 |
| 版本B | rich_text | 第二版文案 |
| 封面提示词 | rich_text | 提示词，不是图片 |
| 风险 | rich_text | 风险提示 |
| 原文要点 | rich_text | 可选。原文短要点；数据库里没有这一列时，推送会跳过，不报错 |
| 来源 | url | 原始出处 |
| 发A链接 | url | 版本 A 的 `https://x.com/intent/post?text=` 链接 |
| 发B链接 | url | 版本 B 的 intent 链接 |
| 选择 | select | 待定、发A、发B、跳过、以后别出这类、写长文 |
| 状态 | select | 待选、已记录 |
| 日期 | date | 当天日期 |

3. 打开这个数据库，点右上角 •••，选 **Add connections**，把刚才的集成加进来。官方说明：没共享的话接口返回 404。
4. 浏览器地址里，数据库页面那串 32 位 id 填进 `NOTION_DATABASE_ID`。

```bash
python hub.py notion-push
python hub.py notion-pull
```

`notion-push` 按「卡片ID + 序号」幂等。已经存在、而且「状态」还是待选、「选择」还是待定的行，会就地更新标题和文案，不会另起一行，也不会把你已经改过的选择盖掉。数据库里如果有「原文要点」，会写入抓到的要点；没有这一列就跳过。`notion-pull` 只读「选择」不是待定、且「状态」仍是待选的行，写成已有的 `1A` / `1B` / `skip1` / `never1`。选「写长文」会按这一行的来源链接开一篇长文，再把状态改成已记录。这一张卡片上的每一行都选完后，本地卡片会自动变成已裁决，不用再跑 `finish`。还剩待定的行时，卡片保持打开。配了这两个环境变量之后，`daily` 会先 pull 再 push。发 A、发 B 链接只是给你在手机上点开自己发，系统不会替你发帖。

「选择」里要有「写长文」这一项。你在 Notion 里自己加，或者让 `notion-push` 去补：它读得到现有选项时，会用 data source 的 schema 更新补上；读不到选项列表时不会乱改，需要你手动加。

## 飞书

`.env` 里设置：

```bash
FEISHU_BOT_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/...
```

有新卡片时推一条文本摘要，告诉你去看本地 `hub/inbox.html`，以及 `decide` 命令。没有回调按钮，飞书里点不了通过或拒绝。推送失败不影响台账。

## 文案和封面规矩

已经写进 `skills/x_post_writer/SKILL.md`、`skills/reviewer/SKILL.md`、`skills/cover_prompt/SKILL.md` 和 `config/decisions.json`：

- 口语，可以有哈哈、卧槽、真的、离谱。禁止「首先、其次、值得注意的是、综上所述」这类 AI 腔。审查技能会拦截。
- 结构是：一句热点钩子，一句带证据或成本的专业判断，一个具体问题。
- 不碰政治。`decisions.json` 里这条是 `wont_do`，选题入口直接过滤。
- 百分数、倍数、金额没有出处，事实核查标阻断。
- 封面 16:9 优先，粗体中文标题，日式 3D、真实光照和材质。本轮只出提示词，再用 Pillow 在占位底上叠标题。
- 要花钱的图像后端必须先过一张 `spend` 卡片。默认后端是 mock，不会外呼。

改流程就改 `skills/<名字>/SKILL.md` 或 `config/rules.json`，不要先改引擎。禁词和数字正则都在技能文首。

## 写长文

一条高分选题可以铺成一篇母稿，再拆成 X Articles、微信公众号、知乎、小红书。系统不发到任何平台。数字必须出现在资料包原文里，政治选题直接拒绝。

母稿口吻按 AIGC 3D 动画电影负责人来写：口语，但要写流程和成本。不用「首先 / 其次 / 值得注意的是」。

```bash
python hub.py notion-schema --longform
python hub.py longform --suggest
python hub.py longform https://example.com/original-article
python hub.py longform --approve 大纲通过 lf_替换成上一步打印的id
python hub.py longform --approve 重写 lf_替换成上一步打印的id
python hub.py longform --title lf_替换成id 改成这个标题
python hub.py notion-push
python hub.py notion-pull
python hub.py redraft 卡片id
```

`longform --suggest` 和周报会从高分条目里提 1 到 2 条，只列出，不开写。`longform <事件id或链接>` 才立项。发帖库的「选择」设成「写长文」时，`notion-pull` 会按来源链接立项。

写稿通道和短帖一样，改 `config/settings.json`：

- `writer.provider` 为 `external`（默认）：大纲、母稿、以及四个平台各落一张 `jobs/pending`。写回 `jobs/done/<job_id>.json` 的 `output.outline`、`output.master`，或平台稿的 `output.markdown` / `output.slides`，再 `python hub.py complete-job <job_id>`。平台稿按对应 `skills/` 来写，不要从句子中间切断。
- `mock`：本地按资料包拼一版，方便离线看流程。
- `deepseek`：要本机 `.env` 里的 `DEEPSEEK_API_KEY`。没密钥就停，不会打接口。

人要先看大纲。状态是「待审大纲」时，在 Notion 长文库把「状态」改成「大纲通过」或「重写」，再 `notion-pull`。也可以用上面的 `--approve`。通过之后才写 2000 到 4000 字的母稿。母稿回来以后，每个平台再单独写一版：

| 平台 | 技能 | 成稿 |
| --- | --- | --- |
| X Articles | `skills/x_article` | 判断开头，16:9 |
| 微信公众号 | `skills/wechat` | 约 3000 字、小标题、Markdown 和一份简单 HTML |
| 知乎 | `skills/zhihu` | 先给结论，引用最密 |
| 小红书 | `skills/xiaohongshu` | 6 到 9 张 1080×1440 竖卡、约 300 字配文和标签 |

资料包会抓主原文（复用短帖那套文章缓存），再跟原文里的 2 到 4 个相关链接，优先 GitHub、论文和 PDF。`longform.search_provider` 默认 `none`，不搜网。审查看引用、数字是否在资料包里、以及各平台篇幅。`reviewer.provider` 为 `deepseek` 且有密钥时才多打一轮模型；没密钥不调用。

图分两种。解释图由代码画：流程图、对照表、只用资料包数字的柱状图，以及小红书卡片。氛围图默认 `longform.image_provider` 为 `none`，只把提示词写进 `cover-prompt.txt`（日式 3D、真实光照和材质、粗体中文标题）。设成 `runninghub` 时读 `RUNNINGHUB_API_KEY`；没有密钥或没有注入传输函数就拒绝外呼。测试里只走这个拒绝路径和假的传输函数，不打 RunningHub。不把别人的图当成自己的图。截图如果出现，只能作为带出处的引用。

长文 Notion 库和发帖库分开。`.env` 增加 `NOTION_LONGFORM_DATABASE_ID`。字段：

| 属性名 | Notion 类型 | 说明 |
| --- | --- | --- |
| 标题 | title | 长文标题 |
| 长文ID | rich_text | 本地 id，用来幂等 |
| 状态 | select | 待审大纲、大纲通过、重写、写作中、待发、已发 |
| 平台 | multi_select | x_article、wechat、zhihu、xiaohongshu |
| 来源 | url | 主原文 |
| 日期 | date | 立项日期 |

一篇一页。顺序是封面、大纲、母稿（折叠）、每个平台一个折叠。解释图只上传一次，小红书卡片只出现在小红书那一节。Markdown 会收成标题、列表、加粗、链接和引用，不再整段粘贴。再次推送只替换中台自己写过的块，不会删掉你后来加的块。图片上传失败就在段落里写本地路径 `hub/longform/<id>/`。数据库没共享给集成时，命令会以非 0 退出，并提示在 Notion 里 ••• → Connections 加上集成。把状态改成「已发」只记一笔，不会真的发出去。

直接 `longform <链接>` 而本地没有这条选题时，标题用页面 `<title>`，不用链接本身。封面提示词按母稿的判断来写，不按资料标题原句。柱状图只画带标签的数字；资料里没有这种数字就不画。

成稿在 `hub/longform/<长文ID>/`。某张待发卡片想整卡重写时：

```bash
python hub.py redraft 卡片id
```

它会按下一轮再排队写稿，并重画封面。下一轮已经排上的不会再排一次。

## 测试

```bash
pytest -q
```

测试不访问网络，也不调用真实模型。端到端用离线工人回写：简报去重、政治选题过滤、无密钥进入 `waiting_worker`、带「首先」的稿打满 3 轮、无出处百分比被阻断、今日待发和 `inbox.html`、intent 链接编码、「以后不要这类」写入 `wont_do` 并在下一轮过滤、预算超限出花钱卡片、导入 CSV 后出周报。

## 已知限制

- 未真实调用模型。密钥留空时只产生外部工人任务。长文审查的数字和篇幅在本地判定；`reviewer.provider` 为 deepseek 且有密钥时才追加一轮模型。
- 未真实抓取线上源。默认 `offline: true`，读的是 fixture。`--live` 的代码在，测试里被 mock。
- RunningHub 没有注入传输函数时拒绝外呼。测试不打这个接口。解释图和小红书卡片是代码画的。
- 飞书只有单向摘要，回调按钮没做。
- 未生成真实封面图。只有提示词，和 Pillow 画的占位图。
- X 热点源只有 TODO 和 fixture，没有接搜索或时间线。
- 不自动发帖、点赞、关注、回复、私信。
- 删数据和对外发布这两类卡片只是白名单里的预留，本轮业务流程不会主动真的删库或外发。
- `pricing.json` 里的单价 `verified` 默认是 `false`，数字只供预算闸门使用，不是账单。
