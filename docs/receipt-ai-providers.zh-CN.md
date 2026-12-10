# 票据 OCR 与语音 AI 统一配置

[English](receipt-ai-providers.md) | [项目说明](../README.zh-CN.md)

## 两家服务使用同一套配置

票据 OCR 与语音修正解析共用一个服务商和一个 API Key，分别指定 OCR、语音修正模型，变量名不包含厂商名称。Gemini 和原有 OpenAI 实现均保留。眼镜沿用现有语音转写，后端分析转写文字，不上传麦克风音频。

本地配置根目录 `.env`，生产配置 `deploy/.env.production`。自定义部署文件时沿用原有 `ENV_FILE` 路径。

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `AI_PROVIDER` | `gemini` | OCR 与语音修正共用的服务商：`gemini` 或 `openai` |
| `AI_API_KEY` | 空 | 所选服务商的后端密钥，两条链路共用 |
| `OCR_MODEL` | `gemini-3.8-flash` | OCR 模型，需支持图片输入和结构化 JSON |
| `VOICE_CORRECTION_MODEL` | `gemini-3.8-flash` | 语音修正模型，需支持文本输入和结构化 JSON |
| `RECEIPT_TIMEOUT_SECONDS` | `45` | 共用请求超时，范围 1–50 秒 |
| `RECEIPT_REQUESTS_PER_MINUTE` | `6` | 每用户请求额度，范围 1–30 |

使用 Google AI Studio Gemini 时，在 [AI Studio](https://aistudio.google.com/apikey) 创建密钥并配置：

```dotenv
AI_PROVIDER=gemini
AI_API_KEY=your-server-gemini-key
OCR_MODEL=gemini-3.8-flash
VOICE_CORRECTION_MODEL=gemini-3.8-flash
```

使用保留的 OpenAI 实现时，仍使用相同四个变量名：

```dotenv
AI_PROVIDER=openai
AI_API_KEY=your-server-openai-key
OCR_MODEL=gpt-6-luna
VOICE_CORRECTION_MODEL=gpt-6-luna
```

切换服务商时，同时填写该服务商的密钥和兼容模型。默认模型值面向 Gemini，仅修改为 OpenAI 服务商不会自动替换模型。填写模型名，不填写 URL 或 `models/` 路径。不支持的服务商、空模型名及路径/查询字符会在启动时拒绝。模型可用性和费用取决于所选服务商账号。

## 迁移之前的配置

旧变量不再读取，也不提供旧名别名或按厂商覆盖的模型/密钥配置。已有环境文件应在部署前更新：

| 原变量 | 替换为 |
| --- | --- |
| `RECEIPT_OCR_PROVIDER`、`RECEIPT_VOICE_PROVIDER` | 选择一个共用的 `AI_PROVIDER` |
| `GEMINI_API_KEY`、`OPENAI_API_KEY` | 将所选服务商密钥填入 `AI_API_KEY` |
| `GEMINI_OCR_MODEL` | `OCR_MODEL` |
| `GEMINI_VOICE_MODEL` | `VOICE_CORRECTION_MODEL` |
| `RECEIPT_MODEL` | OpenAI 模式下明确配置 `OCR_MODEL` 和 `VOICE_CORRECTION_MODEL` 两项 |

未填写 `AI_API_KEY` 时，AI 请求返回配置错误，手工录入继续可用。不自动跨服务商回退或重试。

## 生效与验证

部署新代码后，本地重新创建后端：

```sh
docker compose up -d --build --no-deps --force-recreate backend
```

生产后端镜像已更新后执行：

```sh
sh deploy/compose.sh up -d --no-deps --force-recreate backend
```

直接运行 Python 时重启后端。仅环境变量修改不需要重新构建前端、数据库迁移或新 Rokid 资源包；首次上线代码仍需更新后端镜像。生产 Compose 仅将统一变量传给后端。

登录后，`GET /api/v1/expenses/receipt-recognition` 返回 `configured` 和当前 `OCR_MODEL`，不会调用付费 API 或暴露 `AI_API_KEY`。`configured=true` 仅表示密钥非空，服务权限、额度与识别效果需要实际请求验证。

`RECEIPT_NOT_CONFIGURED` 表示缺少密钥，`RECEIPT_PROVIDER_CONFIG` 表示密钥/模型不可用或 Gemini 请求不受支持，`RECEIPT_PROVIDER_LIMIT` 表示额度/速率限制。网络、超时、拒绝、不完整和无效结果继续返回脱敏错误，不应用部分修改，不自动记账。两家服务均保留共用的两请求并发保护，OCR/语音分别按用户限流。

## 行为与数据

Gemini 使用原生 `generateContent`，输入内联规范化 JPEG 或转写文字并要求 JSON Schema；OpenAI 保留 Responses 严格结构化输出。`AI_API_KEY` 通过所选服务商要求的认证请求头发送。不新增 SDK、Files 上传、会话历史或工具。原有校验、指定字段隔离、备选值模糊匹配、支付账户资格和明确保存继续有效，有限选项匹配可能不调用 AI 即可完成。

原图保存与所属用户鉴权保持原有行为，不持久化或记录供应商原始响应和音频。图片或转写/候选上下文会发送给所选服务商，可能产生 API 费用。`AI_API_KEY` 不得放入前端 `VITE_` 变量或眼镜资源包。参见 [Google 数据条款](https://aistudio.google.com/docs/terms)和[保留的 OpenAI 实现说明](10-openai-receipts.md)。

测试使用合成数据和模拟 HTTP，通过不代表真实 API 可用、部署完成或眼镜验收通过。
