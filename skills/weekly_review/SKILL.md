---
name: weekly_review
title: 周复盘
execution: local
weights:
  likes: 1
  replies: 3
  reposts: 3
  impressions: 0.01
group_by:
  - topic_class
  - hook_type
sections:
  - 本周发了什么
  - 哪类话题互动高
  - 哪种钩子互动高
  - 成本
  - 下周怎么收着写
output_hint: "本地按台账渲染周报，不调用模型"
---

# 周复盘

这份周报只认台账，不靠感觉。

互动分按本文件的权重算：点赞 1 分，回复 3 分，转发 3 分，曝光 0.01 分。回复和转发比点赞贵，因为这个号要的是对话，不是路过。

分组只按 `group_by` 里的字段：话题类 `topic_class`，钩子类型 `hook_type`。哪一组平均互动分高，下周就多留类似的题；哪一组没人理，就少写，不要在周报里空喊「继续加油」。

没有配模型密钥时，周报就停在这份统计上，不要编一段看起来像模型写的点评。

人要看的是：哪类话题值得继续，哪种钩子真的有人接话，这周模型大概花了多少人民币。
