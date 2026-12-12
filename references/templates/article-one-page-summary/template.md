---
name: article-one-page-summary
title: 文章一图流解读
type: workflow
input: either
aspect: "4:3"
background: opaque
review: [facts_source_grounded, exact_text_matches]
tags: [文章解读, 一图流, 长文总结, 知识卡片, article, summary, infographic, one-pager]
author: bananahub
license: CC-BY-4.0
---

## Steps

1. 从{{article}}提取文章的结论、证据和必要限定。缺失原文时索取材料。
2. 依据{{audience}}整理标题和短文案，明确数字、单位和引语来源。
3. 用下方提示生成，按原文复核。需要逐字准确时将正文单独排版。

## Prompt

用一句醒目的主标题呈现{{conclusion}}。把{{evidence}}分成便于扫读的要点，数字紧邻单位与适用范围。只使用核实过的文案{{copy}}。

## Example

标题“上海试点中，更多人选择 A”。并排展示“A 方案 12 人”和“B 方案 8 人”，下方标明“上海试点 · 共 20 人”。

[查看样图和历史提示词](README.md)
