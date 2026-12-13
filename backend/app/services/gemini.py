"""Google AI Studio REST adapter. One request, no automatic provider fallback."""

import httpx

from app.core.errors import ApiError

GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"


def response_text(body: dict) -> str:
    """Accept only a complete, unblocked JSON response; never expose provider details."""
    block = body.get("promptFeedback", {}).get("blockReason")
    if block and block != "BLOCK_REASON_UNSPECIFIED":
        raise ApiError(422, "RECEIPT_REFUSED", "AI 无法处理此内容，请重新输入或手工修改")
    candidates = body.get("candidates", [])
    if len(candidates) != 1:
        raise ValueError("Expected one candidate")
    candidate = candidates[0]
    reason = candidate.get("finishReason")
    if reason in {
        "SAFETY",
        "RECITATION",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
    }:
        raise ApiError(422, "RECEIPT_REFUSED", "AI 无法处理此内容，请重新输入或手工修改")
    if reason != "STOP":
        raise ApiError(502, "RECEIPT_INCOMPLETE", "AI 返回内容不完整，请重试或手工修改")
    parts = candidate.get("content", {}).get("parts", [])
    # Thinking summaries are not user-facing JSON and must not enter schema validation.
    text = "".join(part["text"] for part in parts if not part.get("thought") and "text" in part)
    if not text.strip():
        raise ValueError("Missing result text")
    return text


async def generate_json(
    *,
    key: str,
    model: str,
    instructions: str,
    parts: list[dict],
    schema: dict,
    timeout: float,
    media_resolution: str | None = None,
) -> str:
    generation_config: dict = {
        "candidateCount": 1,
        "maxOutputTokens": 4096,
        "responseMimeType": "application/json",
        "responseJsonSchema": schema,
    }
    if media_resolution is not None:
        generation_config["mediaResolution"] = media_resolution
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            f"{GEMINI_MODELS_URL}/{model}:generateContent",
            headers={"x-goog-api-key": key},
            json={
                "systemInstruction": {"parts": [{"text": instructions}]},
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": generation_config,
            },
        )
    if response.status_code in {400, 401, 403, 404}:
        raise ApiError(503, "RECEIPT_PROVIDER_CONFIG", "AI 服务密钥或模型配置不可用，请联系管理员")
    if response.status_code == 429:
        raise ApiError(429, "RECEIPT_PROVIDER_LIMIT", "AI 服务额度或速率受限，请稍后再试")
    if response.is_error:
        raise ApiError(502, "RECEIPT_PROVIDER_ERROR", "AI 服务暂不可用，请稍后再试或手工修改")
    return response_text(response.json())
