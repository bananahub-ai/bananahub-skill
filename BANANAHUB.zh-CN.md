# BananaHub 设计与维护

[使用说明](README.zh-CN.md) · [English](BANANAHUB.md)

## 产品范围

用户知道要画什么时，保持原话并尽快交付。项目重点解决三个重复出现的问题。

1. **执行前确认能否交付。** 模型是否支持指定尺寸、蒙版、透明通道和参考图数量？最多会发生多少次调用？
2. **保护已确认的文件。** 先在暂存文件上检查。需要人判断的内容单独标出，严格模式保留可查看的候选图。
3. **复用成功的操作。** 保存必要的提示词、素材角色和验收条件，下一次只填变化的内容。

## 代码入口

| 关注点 | 维护位置 |
|---|---|
| 对话入口、宿主工具和模板使用 | [SKILL.md](SKILL.md) 和[模板说明](references/template-system.md) |
| 配置、请求与发布 | [config_store.py](scripts/config_store.py) 和 [bananahub.py](scripts/bananahub.py) |
| 普通命令和模板共用的请求结构 | [generation_spec.py](scripts/generation_spec.py) 和 [template_contract.py](scripts/template_contract.py) |
| 模型限制与请求编译 | [注册表](references/model-registry.json)、[校验](scripts/model_registry.py) 和[参数编译](scripts/execution_contract.py) |
| 文件检查、抠图和留档 | [image_eval.py](scripts/image_eval.py)、[image_postprocess.py](scripts/image_postprocess.py) 和 [run_manifest.py](scripts/run_manifest.py) |

## 如何决定是否增加规则

先找可复现的失败。接口限制放在注册表和测试里，项目特有的要求放在模板里，具体任务的要求随本次请求传入。只有跨场景反复有效的做法才进入 Skill 主流程。

维护模型时依据[官方接口资料](references/official-sources.md)更新能力，分别测试预检、实际请求结构和文件交付。兼容网关单独验证。新型号先供显式选择，切换默认值前用[对照场景](evals/README.md)检查首次可用率、耗时和费用。保留原始请求和相同输入，避免把模型变更的效果误算到提示词上。

远程模板库、目录站点和安装工具分别维护。此仓库包含本地 Skill、Python 运行时和少量示例。外部目录的兼容性需要在发布前单独验证。
