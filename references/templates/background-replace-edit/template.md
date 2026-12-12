---
name: background-replace-edit
title: 背景替换编辑
type: prompt
input: image
aspect: "source"
background: any
review: [subject_identity_preserved, requested_background_only]
tags: [背景替换, 图片编辑, 商品编辑, 人像编辑, background, edit, retouch]
author: bananahub
license: CC-BY-4.0
---

## Prompt

只将图一中主体背后的场景换成{{new_background}}。保留主体的轮廓、姿态、颜色、文字和标志。让背景的透视、光向与接触阴影配合原图。

## Example

以白底耳机照片为源图，只把背景换成傍晚的浅木书桌。保留黑色耳垫、头梁内圈和原始角度，让桌面阴影沿用原图光向。

## Delivery

需要源图。要求像素级保留时使用蒙版和原主体合成。检查发丝、透明材质、边缘色溢和文字。

[查看样图和历史提示词](README.md)
