# BananaHub

[English](README.md) · [内置模板](references/templates/README.md) · [设计与维护](BANANAHUB.zh-CN.md)

BananaHub 帮你用指定模型生成、编辑图片，检查文件是否符合交付要求，并把成功的调图过程存成模板。日常画图直接用宿主工具就好。需要指定接口、控制调用次数、检查透明背景或复用已确认的版本时，再用 BananaHub。

## 在对话里使用

```bash
npx skills add https://github.com/bananahub-ai/bananahub-skill --skill bananahub
```

安装后，在支持 Skill 的客户端里输入以下任意一条。

```text
/bananahub 一只橘猫趴在键盘上打盹
/bananahub edit 只换成浅灰背景，保留原包装文字 --input product.png
/bananahub optimize 给咖啡店首页做一张左侧留白的横幅
/bananahub use info-diagram 画出草稿、校对、发布三个环节
/bananahub capture-workflow 把刚确认的白底图流程整理成模板
```

`optimize` 只返回提示词。已提供可用描述时直接使用原文，保留语言和引号中的文字。`templates` 查看本地模板，`discover` 才搜索远程目录。`/bananahub test-host-imagegen` 会实际调用宿主工具一次。宿主出图无需配置 API 密钥。

## 在命令行里使用

从仓库根目录运行。Python 路径需要 Pillow，Google SDK 路径还需要 `google-genai`。第一次接入 API 时按[配置说明](references/init-guide.md)选择服务商。已有配置可继续使用。

```bash
python -m pip install pillow
python scripts/bananahub.py config doctor --json
python scripts/bananahub.py generate "陶瓷咖啡杯，右侧留白" --aspect 4:3 -o cup.png --dry-run
```

`--dry-run` 在本地检查配置、输入与参数，显示最终请求和调用次数上限 `max_provider_calls`。去掉它才会向服务商发出请求。下面前两条会实际调用 API，第三条只做本地纯色抠图。

```bash
python scripts/bananahub.py generate "一枚叶片胸针" --background transparent -o pin.png
python scripts/bananahub.py edit "把外壳换成蓝色" -i case.png --must-keep "接缝和标志" --strict-acceptance -o blue.png
python scripts/bananahub.py transparent -i matte.png --matte-color "#00FF00" -o cutout.png
```

可用 `--provider` 和 `--model` 为本次请求选择 [OpenAI Images](references/providers/openai-gpt-image.md)、[Gemini / Nano Banana 或 Vertex AI](references/providers/gemini.md) 和兼容网关。已有配置继续生效。

## 查画廊和模型

[打开九图画廊](references/templates/README.md)，点图查看对应的历史提示词、后续改写和复用建议。`gallery` 与以下模型查询都可以离线运行，无需密钥。

```bash
python scripts/bananahub.py gallery --template product-white-bg
python scripts/bananahub.py gallery headphones
python scripts/bananahub.py models --local --provider google-ai-studio
python scripts/bananahub.py models --requires native_transparency --requires mask
python scripts/bananahub.py models --model nano-banana-3
```

画廊保留历史型号。复用时按当前配置执行，也可以用 `--var "product=白色陶瓷杯"` 填写[模板变量](references/template-system.md)。同一接口新增型号通常只需编辑[模型注册表](references/model-registry.json)。已安装的 Skill 可以通过 `models --refresh` 从指定的 JSON 文件或可信 HTTPS 地址[独立更新](references/capability-registry.md#updating-models)。仅运行 `models` 会尝试查询配置的服务商。

## 交付与升级说明

- 每次默认只尝试一次，不自动切换模型。`--retries N` 允许临时故障重试，`--quality-retries N` 允许在可恢复的质量问题后重新出图，`--fallback` 允许在同一服务商和接口内换模型。额外调用可能收费。
- 普通成功请求默认只保存图片。`--save-prompt` 保存实际提示词，`--save-manifest` 保存运行记录。`--spec` 默认为成功交付写入 `<图片文件名>.bananahub.json`，可用 `--no-manifest` 关闭。共享前检查其中的提示词和路径。
- 尺寸、格式、数量或透明度等硬性检查失败时，保留原文件，返回 `rejected` 和退出码 2。请求或执行错误返回 1。
- 逐字校对、主体一致性和事实核查需要人工判断。普通模式保存图片并返回 `review_required` 和退出码 0。加 `--strict-acceptance` 后，候选图另存至 `review_files`，保留原文件，退出码为 2。自动化调用请检查 JSON 中的 `status`。
- 模板使用遥测默认关闭。`BANANAHUB_TELEMETRY=1` 显式启用，`BANANAHUB_DISABLE_TELEMETRY=1` 优先关闭。

## 复用与验证

[精简模板格式](references/template-format-spec.md)只需名称、标题和提示词或步骤。保留旧版 v3 支持。需要复现时，按[工作流说明](references/template-system.md)把已填写的提示词与模板编译为 `--spec`。首次草稿无需已批准的基准图。

```bash
python scripts/validate_templates.py
uv run --with pytest --with pillow python -m pytest -q
```

[36 个对照场景](evals/README.md)用于比较原始提示词、旧版优化和当前流程。离线测试检查执行和文件交付，实际出图质量需要另行评审。

代码和文档采用 [MIT](LICENSE)，内置模板内容采用 [CC BY 4.0](references/templates/LICENSE)，另有说明的除外。参见[贡献指南](CONTRIBUTING.md)。
