# Receipt OCR and voice AI configuration

[简体中文](receipt-ai-providers.zh-CN.md) | [Project README](../README.md)

## One configuration for both providers

Receipt OCR and voice correction analysis share one provider and one API key. The OCR and voice correction models are configured independently with provider-neutral variable names. Both the Gemini and existing OpenAI implementations remain available. Glasses still use their existing speech-to-text service; the backend analyzes the transcript rather than microphone audio.

Set the following in the root `.env` locally or `deploy/.env.production` in production. With custom deployment files, use the existing `ENV_FILE` location.

| Variable | Default | Purpose |
| --- | --- | --- |
| `AI_PROVIDER` | `gemini` | Shared provider for OCR and voice correction: `gemini` or `openai` |
| `AI_API_KEY` | empty | Backend-only key for the selected provider, shared by both tasks |
| `OCR_MODEL` | `gemini-3.8-flash` | OCR model; requires image input and structured JSON |
| `VOICE_CORRECTION_MODEL` | `gemini-3.8-flash` | Voice correction model; requires text input and structured JSON |
| `RECEIPT_TIMEOUT_SECONDS` | `45` | Shared request timeout, 1–50 seconds |
| `RECEIPT_REQUESTS_PER_MINUTE` | `6` | Per-user request budget, 1–30 |

For Google AI Studio Gemini, create a key in [AI Studio](https://aistudio.google.com/apikey) and configure:

```dotenv
AI_PROVIDER=gemini
AI_API_KEY=your-server-gemini-key
OCR_MODEL=gemini-3.8-flash
VOICE_CORRECTION_MODEL=gemini-3.8-flash
```

For the retained OpenAI implementation, use the same four variable names:

```dotenv
AI_PROVIDER=openai
AI_API_KEY=your-server-openai-key
OCR_MODEL=gpt-6-luna
VOICE_CORRECTION_MODEL=gpt-6-luna
```

Changing provider also requires its matching API key and compatible models. The default model values target Gemini; selecting OpenAI alone does not replace them. Use model names, not URLs or `models/` paths. Unsupported providers, blank models and path/query characters are rejected at startup. Model availability and billing depend on the selected provider account.

## Migrate the previous configuration

The previous variables are no longer read; there are no legacy aliases or per-provider model/key overrides. Update existing environment files before deploying:

| Previous variable | Replacement |
| --- | --- |
| `RECEIPT_OCR_PROVIDER`, `RECEIPT_VOICE_PROVIDER` | Choose one shared `AI_PROVIDER` |
| `GEMINI_API_KEY`, `OPENAI_API_KEY` | Put the selected provider's key in `AI_API_KEY` |
| `GEMINI_OCR_MODEL` | `OCR_MODEL` |
| `GEMINI_VOICE_MODEL` | `VOICE_CORRECTION_MODEL` |
| `RECEIPT_MODEL` | For OpenAI, set both `OCR_MODEL` and `VOICE_CORRECTION_MODEL` explicitly |

A missing `AI_API_KEY` disables AI requests with a configuration error; manual entry remains available. No automatic provider fallback or retry is performed.

## Apply and verify

After deploying the new code, recreate the local backend:

```sh
docker compose up -d --build --no-deps --force-recreate backend
```

For an already updated production backend image:

```sh
sh deploy/compose.sh up -d --no-deps --force-recreate backend
```

Direct Python deployments must restart the backend process. Environment-only changes require no frontend rebuild, database migration or new Rokid resource package. The initial code release still needs the updated backend image. Production Compose forwards the unified variables only to the backend.

After signing in, `GET /api/v1/expenses/receipt-recognition` reports `configured` and the current `OCR_MODEL`, without calling a paid API or exposing `AI_API_KEY`. `configured=true` only means a nonblank key is present; provider access, quota and recognition quality require a real request.

`RECEIPT_NOT_CONFIGURED` indicates a missing key, `RECEIPT_PROVIDER_CONFIG` indicates an unavailable key/model or unsupported Gemini request, and `RECEIPT_PROVIDER_LIMIT` indicates quota/rate limits. Network errors, timeouts, blocked, incomplete and invalid results remain sanitized. No partial patch or automatic accounting is performed. Both providers retain the shared two-request concurrency guard and separate OCR/voice per-user rate buckets.

## Behavior and data

Gemini uses native `generateContent` with inline normalized JPEG or transcript text and a JSON schema; OpenAI retains Responses with strict structured output. `AI_API_KEY` is sent in the selected provider's required authentication header. No SDK, Files upload, history or tools are added. Existing validation, target-field isolation, fuzzy choice matching, account eligibility and explicit save confirmation remain. Enumerated field matching may finish locally without an AI call.

Original photo storage and ownership checks remain unchanged. The integration does not persist/log raw provider responses or audio. Photos or transcript/candidate context are sent to the selected provider and may incur API charges. Keep `AI_API_KEY` out of frontend `VITE_` variables and the glasses package. See [Google data terms](https://aistudio.google.com/docs/terms) and the [retained OpenAI implementation](10-openai-receipts.md).

Tests use synthetic data and mocked HTTP. Passing tests does not establish real API access, deployment or glasses acceptance.
