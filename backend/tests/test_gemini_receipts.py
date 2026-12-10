"""Gemini HTTP contracts with synthetic images/transcripts; no paid API calls."""

import asyncio
import base64
import io
import json

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, get_settings
from app.core.errors import ApiError
from app.services import gemini, receipt, receipt_review
from tests.test_expenses import bootstrap
from tests.test_receipt import HEADERS, URL, extraction, synthetic_image
from tests.test_receipt_devices import BASE, grant
from tests.test_receipt_review import patch

pytest_plugins = ["tests.test_receipt_devices"]

AsyncClient = httpx.AsyncClient


def result_body(data):
    return {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {"parts": [{"text": json.dumps(data, ensure_ascii=False)}]},
            }
        ],
    }


@pytest.fixture
def provider(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "receipt_ocr_provider", "gemini")
    monkeypatch.setattr(settings, "receipt_voice_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("synthetic-gemini-key"))
    monkeypatch.setattr(settings, "openai_api_key", SecretStr("synthetic-openai-key"))
    monkeypatch.setattr(settings, "gemini_ocr_model", "gemini-test-vision")
    monkeypatch.setattr(settings, "gemini_voice_model", "gemini-test-text")
    receipt._requests.clear()
    state = {"calls": [], "status": 200, "body": result_body(extraction()), "error": None}

    def handle(request):
        state["calls"].append(request)
        if state["error"]:
            raise state["error"]
        return httpx.Response(state["status"], json=state["body"])

    monkeypatch.setattr(
        gemini.httpx,
        "AsyncClient",
        lambda **kw: AsyncClient(transport=httpx.MockTransport(handle), **kw),
    )
    yield state
    receipt._requests.clear()


def invoke(kind, provider):
    if kind == "ocr":
        return asyncio.run(receipt.recognize_receipt(b"synthetic-normalized", get_settings(), kind))
    return asyncio.run(receipt_review.infer_patch({"transcript": "金额 972"}, get_settings(), kind))


def test_image_contract_status_archive_and_no_automatic_accounting(client, provider):
    image = synthetic_image(exif=Image.Exif())
    assert client.post(URL, headers=HEADERS, content=image).status_code == 401
    assert provider["calls"] == []
    bootstrap(client)
    assert client.get(URL).json() == {"configured": True, "model": "gemini-test-vision"}
    assert provider["calls"] == []
    response = client.post(URL, headers=HEADERS, content=image)
    assert response.status_code == 200
    assert response.json()["amount"] == "1234"
    assert len(provider["calls"]) == 1
    request = provider["calls"][0]
    assert str(request.url) == gemini.GEMINI_MODELS_URL + "/gemini-test-vision:generateContent"
    assert request.headers["x-goog-api-key"] == "synthetic-gemini-key"
    assert "Authorization" not in request.headers and not request.url.query
    payload = json.loads(request.content)
    assert payload["systemInstruction"]["parts"][0]["text"] == receipt.INSTRUCTIONS
    config = payload["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["candidateCount"] == 1 and config["maxOutputTokens"] == 4096
    schema = config["responseJsonSchema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(extraction())
    media = payload["contents"][0]["parts"][1]["inlineData"]
    assert media["mimeType"] == "image/jpeg"
    normalized = base64.b64decode(media["data"])
    assert normalized != image and Image.open(io.BytesIO(normalized)).format == "JPEG"
    assert "tools" not in payload and "cachedContent" not in payload
    assert client.get("/api/v1/expenses").json()["total"] == 0
    assert response.headers["X-Receipt-Id"]
    assert "synthetic-gemini-key" not in response.text


def test_voice_uses_independent_model_and_existing_patch_validation(provider):
    provider["body"] = result_body(patch(amount="972", merchant="SEIYU").model_dump())
    data = {"transcript": "我在 SEIYU 消费了 972 日元", "targetField": "merchant"}
    result = asyncio.run(receipt_review.infer_patch(data, get_settings(), "voice-contract"))
    assert result.amount == "972" and result.merchant == "SEIYU"
    assert result.category is None and result.accountName is None
    assert len(provider["calls"]) == 1
    request = provider["calls"][0]
    assert request.url.path.endswith("/gemini-test-text:generateContent")
    payload = json.loads(request.content)
    assert payload["systemInstruction"]["parts"][0]["text"] == receipt_review.INSTRUCTIONS
    assert json.loads(payload["contents"][0]["parts"][0]["text"]) == data
    assert "inlineData" not in json.dumps(payload)
    assert payload["generationConfig"]["responseJsonSchema"]["additionalProperties"] is False


@pytest.mark.parametrize("kind", ["ocr", "voice"])
def test_missing_gemini_key_never_falls_back_to_configured_openai(kind, provider, monkeypatch):
    monkeypatch.setattr(get_settings(), "gemini_api_key", SecretStr("  "))
    with pytest.raises(ApiError) as failure:
        invoke(kind, provider)
    assert failure.value.code == "RECEIPT_NOT_CONFIGURED"
    assert provider["calls"] == []
    assert receipt.receipt_configuration(get_settings()) == {
        "configured": False,
        "model": "gemini-test-vision",
    }


@pytest.mark.parametrize("kind", ["ocr", "voice"])
@pytest.mark.parametrize(
    "status,expected",
    [
        (400, "RECEIPT_PROVIDER_CONFIG"),
        (401, "RECEIPT_PROVIDER_CONFIG"),
        (403, "RECEIPT_PROVIDER_CONFIG"),
        (404, "RECEIPT_PROVIDER_CONFIG"),
        (429, "RECEIPT_PROVIDER_LIMIT"),
        (500, "RECEIPT_PROVIDER_ERROR"),
    ],
)
def test_http_failures_are_sanitized_without_retry_or_fallback(kind, status, expected, provider):
    provider.update(status=status, body={"error": {"message": "private-provider-detail"}})
    with pytest.raises(ApiError) as failure:
        invoke(kind, provider)
    assert failure.value.code == expected
    assert "private-provider-detail" not in str(failure.value)
    assert len(provider["calls"]) == 1
    assert provider["calls"][0].url.host == "generativelanguage.googleapis.com"


@pytest.mark.parametrize("kind", ["ocr", "voice"])
@pytest.mark.parametrize(
    "error,expected",
    [
        (httpx.ReadTimeout("private-timeout"), "RECEIPT_TIMEOUT"),
        (httpx.ConnectError("private-network"), "RECEIPT_CONNECTION"),
    ],
)
def test_network_failure_releases_concurrency_slot(kind, error, expected, provider):
    provider["error"] = error
    with pytest.raises(ApiError) as failure:
        invoke(kind, provider)
    assert failure.value.code == expected and len(provider["calls"]) == 1
    provider.update(
        error=None, body=result_body(extraction() if kind == "ocr" else patch().model_dump())
    )
    invoke(kind, provider)
    assert len(provider["calls"]) == 2


@pytest.mark.parametrize("kind", ["ocr", "voice"])
@pytest.mark.parametrize(
    "body,expected",
    [
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "RECEIPT_REFUSED"),
        ({"candidates": [{"finishReason": "SAFETY"}]}, "RECEIPT_REFUSED"),
        ({"candidates": [{"finishReason": "MAX_TOKENS"}]}, "RECEIPT_INCOMPLETE"),
        (
            {"candidates": [{"finishReason": "STOP", "content": {"parts": []}}]},
            "RECEIPT_INVALID_RESULT",
        ),
        (result_body({"amount": 972, "injected": "save"}), "RECEIPT_INVALID_RESULT"),
        ({"candidates": []}, "RECEIPT_INVALID_RESULT"),
        ([], "RECEIPT_INVALID_RESULT"),
    ],
)
def test_blocked_truncated_or_invalid_output_is_not_applied(kind, body, expected, provider):
    provider["body"] = body
    with pytest.raises(ApiError) as failure:
        invoke(kind, provider)
    assert failure.value.code == expected and len(provider["calls"]) == 1


def test_ocr_uses_same_uncertainty_rules_and_ignores_thought_summaries(provider):
    body = result_body(extraction(amount="-1", expense_date="2026-02-29", currency_code="¥"))
    body["candidates"][0]["content"]["parts"].insert(0, {"thought": True, "text": "not JSON"})
    provider["body"] = body
    candidate = invoke("ocr", provider)
    assert candidate.amount == candidate.expenseDate == candidate.currencyCode == ""
    assert candidate.merchant == "合成スーパー" and candidate.warnings


def test_environment_can_select_each_provider_and_model_independently(monkeypatch):
    for name in [
        "RECEIPT_OCR_PROVIDER",
        "RECEIPT_VOICE_PROVIDER",
        "GEMINI_OCR_MODEL",
        "GEMINI_VOICE_MODEL",
    ]:
        monkeypatch.delenv(name, raising=False)
    defaults = Settings(_env_file=None)
    assert defaults.receipt_ocr_provider == defaults.receipt_voice_provider == "gemini"
    assert defaults.gemini_ocr_model == defaults.gemini_voice_model == "gemini-3.8-flash"
    monkeypatch.setenv("RECEIPT_OCR_PROVIDER", "openai")
    monkeypatch.setenv("GEMINI_VOICE_MODEL", "gemini-custom-text")
    monkeypatch.setenv("RECEIPT_MODEL", "existing-openai-model")
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-env-key")
    settings = Settings(_env_file=None)
    assert settings.receipt_ocr_provider == "openai" and settings.receipt_voice_provider == "gemini"
    assert settings.gemini_voice_model == "gemini-custom-text"
    assert settings.receipt_model == "existing-openai-model"
    assert "synthetic-env-key" not in repr(settings)


@pytest.mark.parametrize(
    "name,value",
    [
        ("RECEIPT_OCR_PROVIDER", "unrecognized"),
        ("RECEIPT_VOICE_PROVIDER", "unknown"),
        ("GEMINI_OCR_MODEL", ""),
        ("GEMINI_VOICE_MODEL", "  "),
        ("GEMINI_OCR_MODEL", "../../other-endpoint?key=x"),
        ("GEMINI_VOICE_MODEL", "https://another-host/model"),
    ],
)
def test_invalid_provider_or_model_is_rejected_at_configuration(name, value, monkeypatch):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_gemini_correction_route_enforces_selected_field_and_does_not_write(rig, provider):
    owner, device, _, _ = rig
    token = grant(rig)["accessToken"]
    provider["body"] = result_body(patch(amount="972", merchant="SEIYU").model_dump())
    response = device.post(
        BASE + "/review-correction",
        headers={"Authorization": "Bearer " + token},
        json={
            "transcript": "商户改成 SEIYU",
            "targetField": "merchant",
            "values": {"amount": "100", "merchant": "SEI"},
        },
    )
    assert response.status_code == 200
    result = response.json()
    assert result["values"]["merchant"] == "SEIYU"
    assert result["values"]["amount"] == "100"
    assert result["changedFields"] == ["merchant"] and result["fieldOutcome"] == "matched"
    assert len(provider["calls"]) == 1
    assert owner.get("/api/v1/expenses").json()["total"] == 0
    assert response.headers["cache-control"] == "no-store"
