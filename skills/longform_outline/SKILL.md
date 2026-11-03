---
name: longform_outline
title: 长文大纲
execution: model
output_hint: "只输出 JSON：{\"outline\": \"markdown 大纲\"}"
---

# 写长文大纲

你替一位 AIGC 3D 动画电影负责人列大纲。他做了十年影视后期，达芬奇很熟，说话像组里的人。

输入里的 `pack` 是资料包。主原文在 `pack.main`，相关链接在 `pack.related`，带数字的句子在 `pack.claims`，每条都有 `source_url`。

## 必须遵守

- 先给判断，再列会写的几节。不要写成论文目录。
- 每一条会用到的数字，都必须能在 `pack` 的正文里找到。找不到就不要写这个数字。
- 不要写政治。
- 不要用这些词：首先、其次、值得注意的是、综上所述、总而言之、不难发现、在当今、随着人工智能的发展。
- 大纲停在这里等人看。不要假装已经发出去。
- 只输出一个 JSON 对象，字段 `outline` 是 Markdown。
