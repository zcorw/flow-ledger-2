# Receipt OCR and voice AI providers

[简体中文](receipt-ai-providers.zh-CN.md) | [Project README](../README.md)

## Configuration

Receipt photos and voice correction analysis default to the Google AI Studio Gemini API. Both continue to produce the existing validated candidate/patch schemas. The OpenAI code is retained and selectable without code changes. This change does not replace the glasses speech-to-text service: only its transcript is sent for voice analysis, never microphone audio.

Set these server environment variables in the root `.env` locally or `deploy/.env.production` in production. Both examples include them. With custom deployment files, use the existing `ENV_FILE` location.

| Variable | Default | Purpose |
| --- | --- | --- |
| `RECEIPT_OCR_PROVIDER` | `gemini` | Receipt image provider: `gemini` or `openai` |
| `RECEIPT_VOICE_PROVIDER` | `gemini` | Voice transcript analysis provider: `gemini` or `openai` |
| `GEMINI_API_KEY` | empty | Backend-only Google AI Studio key, shared by the Gemini paths |
| `GEMINI_OCR_MODEL` | `gemini-3.8-flash` | Gemini receipt model; must support image input and structured JSON |
| `GEMINI_VOICE_MODEL` | `gemini-3.8-flash` | Gemini transcript model; must support text and structured JSON |
| `OPENAI_API_KEY` | empty | Retained OpenAI backend key |
| `RECEIPT_MODEL` | `gpt-6-luna` | Retained OpenAI model for either OpenAI path |
| `RECEIPT_TIMEOUT_SECONDS` | `45` | Shared request timeout, 1–50 seconds |
| `RECEIPT_REQUESTS_PER_MINUTE` | `6` | Per-user request budget, 1–30 |

Create a key in [Google AI Studio](https://aistudio.google.com/apikey), then configure:

```dotenv
RECEIPT_OCR_PROVIDER=gemini
RECEIPT_VOICE_PROVIDER=gemini
GEMINI_API_KEY=your-server-gemini-key
GEMINI_OCR_MODEL=gemini-3.8-flash
GEMINI_VOICE_MODEL=gemini-3.8-flash
RECEIPT_TIMEOUT_SECONDS=45
RECEIPT_REQUESTS_PER_MINUTE=6
```

The model name is configurable, not a URL or `models/` path. Unsupported providers, blank models and path/query characters are rejected at startup. Availability and billing depend on the selected Google project. The default model supports image/text input and structured output; see [Google's model documentation](https://aistudio.google.com/docs/models/gemini-3.8-flash).

For OpenAI OCR with Gemini voice analysis, use:

```dotenv
RECEIPT_OCR_PROVIDER=openai
RECEIPT_VOICE_PROVIDER=gemini
OPENAI_API_KEY=your-server-openai-key
RECEIPT_MODEL=gpt-6-luna
GEMINI_API_KEY=your-server-gemini-key
GEMINI_VOICE_MODEL=gemini-3.8-flash
```

Set both providers to `openai` to keep the previous deployment behavior. Either selection needs its own provider key; a configured OpenAI key never substitutes for a missing Gemini key. No automatic retry or provider fallback is performed.

## Apply and verify

After deploying the new code, recreate the local backend:

```sh
docker compose up -d --build --no-deps --force-recreate backend
```

For an already updated production backend image:

```sh
sh deploy/compose.sh up -d --no-deps --force-recreate backend
```

Direct Python deployments must restart the backend process. Environment-only changes need no frontend rebuild, migration or new Rokid Agent package. The initial release must deploy the changed backend image and the updated website's provider notice.

After signing in, `GET /api/v1/expenses/receipt-recognition` reports `configured` and the selected OCR `model`, without contacting a paid API or revealing the key. `configured=true` means a nonblank key is present, not that provider access was verified. A real recognition request is required to verify the key, model permissions, quota and network.

`RECEIPT_NOT_CONFIGURED` means the selected provider key is missing; `RECEIPT_PROVIDER_CONFIG` indicates an unavailable key/model or an unsupported Gemini request; `RECEIPT_PROVIDER_LIMIT` indicates quota/rate limits. Network, timeout, blocked, incomplete and invalid results return sanitized errors. No partial patch is applied and no expense is automatically created. Gemini and OpenAI share the existing two-request concurrency guard; OCR and voice retain separate per-user rate buckets.

## Behavior and data

Gemini uses the native [`generateContent` REST API](https://aistudio.google.com/api-reference/generate-content/generate-content), inline normalized JPEG images or transcript text, and JSON schema responses. Keys are sent in the `x-goog-api-key` header only. No SDK dependency, Files upload, conversation history or tools are added. Provider output is validated again by the existing Pydantic schemas and field rules. Target-field isolation, fuzzy choice matching, account eligibility and explicit save confirmation remain in place; category/currency/account choice matching can finish locally without an AI request.

Only a separate normalized OCR copy is sent; original receipt storage and ownership checks are unchanged. Raw provider responses and audio are not persisted or logged by this integration. Photos and transcript/candidate context are processed by the selected external provider and can incur costs. Do not put either key in `VITE_` variables or the glasses package. Google data handling depends on the service tier; consult its [terms](https://aistudio.google.com/docs/terms). OpenAI-specific controls remain documented in [the retained implementation](10-openai-receipts.md).

Automated tests use synthetic data and mocked HTTP. Passing them does not establish real Gemini recognition quality, deployment or glasses acceptance.
