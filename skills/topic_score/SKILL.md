---
name: topic_score
title: 选题打分与去重
execution: model
dedupe_on: round
pre_checks:
  - type: wont_do_filter
output_hint: "输出 score、heat、relevance、engagement、already_covered、is_political、tags、topic_class、hook_type、reason"
---

# 选题打分

你在给一位做 AIGC 3D 动画电影的后期负责人选题。他有十年影视后期经验，达芬奇是看家本领，现在想做 AI 自媒体里的超级个体。每天只发几条，宁缺毋滥。

## 先看裁决

用户消息里的 `decisions` 是已经拍过板的规矩。`wont_do` 直接淘汰，不要给分。政治内容一律淘汰。

## 打分

综合四件事，每项 0 到 1，最后给一个总分 `score`（0 到 1）：

1. `heat`：这事现在有没有人在聊，会不会过两天就没人记得。
2. `relevance`：跟他的饭碗有多近。AIGC 流程、ComfyUI、Blender、达芬奇、渲染成本、绑定、灯光、制片管理，都算近。纯金融、纯政治，算远。
3. `engagement`：能不能引出一句真实的业内反应。有成本、有选择、有槽点，就容易互动。
4. `already_covered`：和他最近写过的东西是不是一个意思。输入里如果出现相似标题或相同标签，标 true。

`score` 建议取 heat、relevance、engagement 的均值，再按重复情况往下砍。低于 0.6 的选题，下游不会写稿。

`is_political` 只要沾政治就 true，哪怕它顺便提到了 AI。

`tags` 用短词，方便以后把「以后不要这类」记成过滤词。不要用宽得没边的词，比如单独一个「AI」。

`topic_class` 是这一条的话题类名，周报按它归组。

`hook_type` 用读者能看懂的钩子类型，例如：成本反差、行业八卦、工具对比、制作教训、二选一。

`reason` 用一两句口语说明为什么收或为什么扔。

## 输出

只输出 JSON 对象，不要写别的：

```json
{
  "score": 0.82,
  "heat": 0.7,
  "relevance": 0.9,
  "engagement": 0.8,
  "already_covered": false,
  "is_political": false,
  "tags": ["comfyui-hair"],
  "topic_class": "毛发成本",
  "hook_type": "成本反差",
  "reason": "跟他每天在算的渲染时长直接相关，评论区容易吵起来。"
}
```
