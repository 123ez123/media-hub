---
name: xiaohongshu
title: 小红书
execution: local
limits:
  slides_min: 6
  slides_max: 9
  caption_chars: 300
  image: "1080x1440"
output_hint: "只输出 JSON：{\"slides\": [\"卡片大字，6 到 9 条\"], \"caption\": \"约 300 字\", \"hashtags\": \"#话题\"}"
---

# 小红书

- 6 到 9 张竖图，比例 3:4，像素 1080×1440。
- 每张卡片用大字写一个要点，字从母稿和资料包来，不新编数字。
- 卡片由代码绘制，不拿别人的图片当封面。
- 配文大约 300 字，再加话题标签。
- 不自动发布。
