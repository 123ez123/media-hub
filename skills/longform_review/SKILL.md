---
name: longform_review
title: 长文审查
execution: model
readonly: true
output_hint: "只输出 issues 和 verdict，禁止改写"
---

# 只读审查长文

你只找问题，不改稿，不发帖。

对照资料包检查：

- 母稿里的每一个阿拉伯数字都能在资料包正文里找到。找不到就是 block。
- 每条 claim 都有 source_url。
- 母稿长度在 2000 到 4000 个字符。
- 公众号正文也在这个范围，并且有小标题。
- 小红书配文不超过 350 字，卡片 6 到 9 张。
- 出现「首先」「其次」「值得注意的是」「综上所述」「总而言之」就是 block。
- 政治内容是 block。

只输出 JSON：`{"verdict": "pass 或 revise", "issues": [{"severity": "block", "message": "..."}]}`。
