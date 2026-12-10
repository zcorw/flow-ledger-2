# 票据 OCR 与语音 AI 服务商

[English](receipt-ai-providers.md) | [项目说明](../README.zh-CN.md)

## 配置

票据图片识别和语音修改解析默认使用 Google AI Studio Gemini API，继续返回原有且经过校验的候选/修改结构。保留 OpenAI 代码，可通过配置切换。本次不替换眼镜的语音转写服务：语音修改只将转写文字发送给后端分析，不上传麦克风音频。

本地配置根目录 `.env`，生产配置 `deploy/.env.production`，两份示例均已包含相关变量。自定义部署环境文件时使用原有 `ENV_FILE` 路径。

| 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `RECEIPT_OCR_PROVIDER` | `gemini` | 票据图片服务商：`gemini` 或 `openai` |
| `RECEIPT_VOICE_PROVIDER` | `gemini` | 语音转写解析服务商：`gemini` 或 `openai` |
| `GEMINI_API_KEY` | 空 | 仅后端使用的 Google AI Studio 密钥，两条 Gemini 链路共用 |
| `GEMINI_OCR_MODEL` | `gemini-3.8-flash` | Gemini 票据模型，需支持图片输入和结构化 JSON |
| `GEMINI_VOICE_MODEL` | `gemini-3.8-flash` | Gemini 转写解析模型，需支持文本及结构化 JSON |
| `OPENAI_API_KEY` | 空 | 保留的 OpenAI 后端密钥 |
| `RECEIPT_MODEL` | `gpt-6-luna` | 任一 OpenAI 链路使用的原有模型 |
| `RECEIPT_TIMEOUT_SECONDS` | `45` | 共用请求超时，范围 1–50 秒 |
| `RECEIPT_REQUESTS_PER_MINUTE` | `6` | 每用户请求额度，范围 1–30 |

在 [Google AI Studio](https://aistudio.google.com/apikey) 创建密钥后配置：

```dotenv
RECEIPT_OCR_PROVIDER=gemini
RECEIPT_VOICE_PROVIDER=gemini
GEMINI_API_KEY=your-server-gemini-key
GEMINI_OCR_MODEL=gemini-3.8-flash
GEMINI_VOICE_MODEL=gemini-3.8-flash
RECEIPT_TIMEOUT_SECONDS=45
RECEIPT_REQUESTS_PER_MINUTE=6
```

模型配置填写模型名，不填写 URL 或 `models/` 路径。不支持的服务商、空模型名和路径/查询字符会在启动时拒绝。可用性与计费取决于所选 Google 项目。默认模型支持图片/文本输入和结构化输出，参见 [Google 模型文档](https://aistudio.google.com/docs/models/gemini-3.8-flash)。

例如，OCR 使用 OpenAI，语音解析使用 Gemini：

```dotenv
RECEIPT_OCR_PROVIDER=openai
RECEIPT_VOICE_PROVIDER=gemini
OPENAI_API_KEY=your-server-openai-key
RECEIPT_MODEL=gpt-6-luna
GEMINI_API_KEY=your-server-gemini-key
GEMINI_VOICE_MODEL=gemini-3.8-flash
```

两个服务商均设置为 `openai` 可维持原有部署行为。各链路需要对应服务商的密钥；即使配置了 OpenAI 密钥，缺少 Gemini 密钥也不会替代使用。不自动重试或跨供应商回退。

## 生效与验证

部署新代码后，本地重新创建后端：

```sh
docker compose up -d --build --no-deps --force-recreate backend
```

生产后端镜像已更新后执行：

```sh
sh deploy/compose.sh up -d --no-deps --force-recreate backend
```

直接运行 Python 时重启后端进程。仅环境变量修改不需要重新构建前端、数据库迁移或新 Rokid Agent 资源包。首次上线本次代码时需要部署新后端镜像及包含服务商提示的新网站。

登录后，`GET /api/v1/expenses/receipt-recognition` 返回是否 `configured` 以及所选 OCR `model`，不会调用付费 API 或泄露密钥。`configured=true` 仅表示已填入非空密钥，不代表已经验证服务权限；实际识别才能检查密钥、模型权限、额度和网络。

`RECEIPT_NOT_CONFIGURED` 表示缺少所选服务商密钥；`RECEIPT_PROVIDER_CONFIG` 表示密钥/模型不可用或 Gemini 请求不受支持；`RECEIPT_PROVIDER_LIMIT` 表示额度或速率限制。网络异常、超时、拒绝、不完整或无效输出均返回脱敏错误，不应用部分修改、不自动创建开销。Gemini 与 OpenAI 共用现有两请求并发保护，OCR 和语音仍分别使用每用户限流桶。

## 行为与数据

Gemini 使用原生 [`generateContent` REST API](https://aistudio.google.com/api-reference/generate-content/generate-content)，输入内联规范化 JPEG 或转写文字，并要求 JSON Schema 输出。密钥仅通过 `x-goog-api-key` 请求头传递。不新增 SDK 依赖、Files 上传、会话历史或工具。响应继续通过原有 Pydantic 结构与字段规则校验。指定字段隔离、备选值模糊匹配、支付账户资格和明确保存流程继续有效；分类/币种/账户的备选值匹配可能直接完成而不调用 AI。

只向模型发送单独的规范化 OCR 副本，原图保存与所属用户鉴权保持原有行为。本次接入不持久化或记录供应商原始响应和音频。所选外部服务商会处理图片或转写/候选上下文，可能产生费用。两种密钥都不得放入 `VITE_` 变量或眼镜资源包。Google 数据处理方式取决于服务层级，参见[服务条款](https://aistudio.google.com/docs/terms)；OpenAI 专属控制仍见[保留实现说明](10-openai-receipts.md)。

自动化测试使用合成数据与模拟 HTTP，通过不代表真实 Gemini 识别效果、生产部署或眼镜验收通过。
