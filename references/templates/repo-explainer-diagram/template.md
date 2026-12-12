---
name: repo-explainer-diagram
title: 代码库讲解图
type: workflow
input: either
aspect: "4:3"
background: opaque
review: [blocks_source_grounded, relationship_directions_correct, exact_text_matches]
tags: [代码库, 项目结构, 架构图, README, repo, codebase, architecture, explainer]
author: bananahub
license: CC-BY-4.0
---

## Steps

1. 从仓库说明和入口代码提取{{goal}}的模块与调用方向。若只收到项目名，先取得源码或经确认的结构摘要。排除凭据、私有地址和无关实现。
2. 用已核实的模块名与关系构图。需要严格拓扑时优先使用图表代码或 SVG。
3. 检查图中每条边和标签的来源。用户接受后可按指定改动继续编辑。

## Prompt

为{{audience}}绘制{{goal}}。用{{blocks}}里的原名标注模块，按{{edges}}连接。每条箭头从调用方指向被调用方，互不调用的模块不连线。

## Example

给新同事介绍订单查询路径。只画“网页 → 订单服务 → 数据库”。两条箭头依次标注“请求订单”和“读取记录”。

[查看样图和历史提示词](README.md)
