# 外部工人说明

media-hub 自己不编完成结果。没配模型密钥，或者 profile 的 `mode` 是 `external_worker` 时，任务停在 `waiting_worker`，任务包放在 `jobs/pending/<job_id>.json`。

Codex、Claude 或其他本地 agent 都可以当这个工人。你只领取和回写，不替系统发帖。

## 领取

在仓库根目录：

```bash
python hub.py jobs
```

打开对应的 `jobs/pending/<job_id>.json`。包里有这些字段：

| 字段 | 含义 |
| --- | --- |
| `job_id` | 回写文件名要用它 |
| `skill` | 本次技能，例如 `x_post_writer` |
| `model_profile` | `writer` 或 `reviewer`。审查任务不要用写稿的口吻去改稿 |
| `skill_markdown` | 技能 SOP 全文，按它做 |
| `skill_path` | SOP 文件位置，以它为准，包里的拷贝只是方便你读 |
| `input` | 事件、上一轮反馈、以及已经生效的裁决 `decisions` |
| `output_hint` | 期望的 JSON 形状 |
| `round` | 第几轮。返修时要看 `input.feedback` |
| `instructions_zh` | 中文操作说明 |

`input.decisions` 里 `status` 为 `decided` 的是已经拍板的规矩，`wont_do` 是明确不做的。政治类默认是 `wont_do`。

## 完成

把结果写到 `jobs/done/<job_id>.json`，不要改 `jobs/pending` 里的原文件。格式：

```json
{
  "job_id": "job_xxxxxxxxxxxx",
  "model": "codex",
  "usage": {"input_tokens": 800, "output_tokens": 400},
  "output": {}
}
```

`output` 必须是一个 JSON 对象，字段按技能来：

- `topic_score`：`score`（0 到 1）、`heat`、`relevance`、`engagement`、`already_covered`、`is_political`、`tags`、`topic_class`、`hook_type`、`reason`
- `x_post_writer`：`versions` 至少两条，每条有 `id` 和 `text`；另外给 `claims`、`tags`、`topic_class`、`hook_type`
- `cover_prompt`：`aspect`（`16:9` 或 `1:1`）、`title_zh`、`prompts`、`style`
- `fact_check` 和 `reviewer`：只返回 `issues` 和 `verdict`。`severity` 只用 `block`、`important`、`suggestion`。不要返回改写稿

写完后告诉人执行：

```bash
python hub.py complete-job <job_id>
```

`usage` 用来把成本从估算改成实际，单位是人民币，单价在 `config/pricing.json`。没有 token 数就留空，系统保留估算。

做不到就在 `output` 里写 `{"error": "原因"}`，系统会按 `max_attempts` 重试，不会假装成功。

## 不要做的事

- 不要调用 X 的发帖、点赞、关注、回复、私信接口。人选中后系统只生成 `https://x.com/intent/post?text=` 链接。
- 不要在没有密钥的情况下编一条「模型已经写好了」的完成记录。完成只来自你写进 `jobs/done` 的文件，或来自真正配置好的 OpenAI 兼容接口。
- 审查技能是只读的。发现「首先」「其次」「值得注意的是」「综上所述」这类 AI 腔，把 `severity` 设为 `block`。就算你漏了，本地检查仍会拦截。
- 百分数、倍数、金额没有 `http` 开头的出处，事实核查要标 `block`。
- 不要为了通过审查去改政治内容的措辞。政治选题应该在选题阶段就被 `wont_do` 滤掉。
- 不要调用要花钱的图像接口。封面这一轮只写提示词。占位图由系统自己用 Pillow 叠。

## 和人的交接

三轮审查仍不过，任务变成 `waiting_human`，并在 `hub/outbox/` 和 `hub/inbox.html` 放一张「改方向」卡片。日预算不够时是「花钱」卡片。这两种都不要自己替人点批准。
