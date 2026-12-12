---
name: info-diagram
title: 信息图一页卡
type: prompt
input: either
aspect: "4:3"
background: opaque
review: [exact_text_matches, relationships_correct]
tags: [信息图, 一页图, 流程图, 知识卡片, infographic, diagram, one-pager]
author: bananahub
license: CC-BY-4.0
---

## Prompt

把{{topic}}画成一张读者能一眼看懂的信息图。图上只写{{labels}}，关系与顺序遵循“{{relationships}}”。流程用箭头表示先后，对比项并排放置。

## Example

咖啡从采收到上桌。只写“采收”“烘焙”“研磨”“冲泡”“享用”。五步从上到下排列，每步旁边配一个小图标。

## Delivery

对照输入检查标签、箭头方向和遗漏。精确排版优先使用可编辑文字或矢量图。

[查看样图和历史提示词](README.md)
