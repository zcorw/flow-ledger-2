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
    monkeypatch.setattr(settings, "ai_provider", "gemini")
    monkeypatch.setattr(settings, "ai_api_key", SecretStr("synthetic-gemini-key"))
    monkeypatch.setattr(settings, "ocr_model", "gemini-test-vision")
    monkeypatch.setattr(settings, "voice_correction_model", "gemini-test-text")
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
    assert config["mediaResolution"] == "MEDIA_RESOLUTION_HIGH"
    user_text = payload["contents"][0]["parts"][0]["text"]
    assert "当前参考日期：" in user_text and "不要在票据未印日期时用今天代替" in user_text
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
    assert "mediaResolution" not in payload["generationConfig"]
    assert payload["generationConfig"]["responseJsonSchema"]["additionalProperties"] is False


@pytest.mark.parametrize("kind", ["ocr", "voice"])
@pytest.mark.parametrize("vendor", ["gemini", "openai"])
def test_missing_shared_key_never_contacts_a_provider(kind, vendor, provider, monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_provider", vendor)
    monkeypatch.setattr(get_settings(), "ai_api_key", SecretStr("  "))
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


@pytest.mark.parametrize("vendor", ["gemini", "openai"])
def test_environment_uses_one_provider_and_key_for_both_models(vendor, monkeypatch):
    for name in ["AI_PROVIDER", "AI_API_KEY", "OCR_MODEL", "VOICE_CORRECTION_MODEL"]:
        monkeypatch.delenv(name, raising=False)
    defaults = Settings(_env_file=None)
    assert defaults.ai_provider == "gemini"
    assert defaults.ai_api_key.get_secret_value() == ""
    assert defaults.ocr_model == defaults.voice_correction_model == "gemini-3.8-flash"
    monkeypatch.setenv("AI_PROVIDER", vendor)
    monkeypatch.setenv("AI_API_KEY", "synthetic-env-key")
    monkeypatch.setenv("OCR_MODEL", vendor + "-custom-vision")
    monkeypatch.setenv("VOICE_CORRECTION_MODEL", vendor + "-custom-text")
    settings = Settings(_env_file=None)
    assert settings.ai_provider == vendor
    assert settings.ai_api_key.get_secret_value() == "synthetic-env-key"
    assert settings.ocr_model == vendor + "-custom-vision"
    assert settings.voice_correction_model == vendor + "-custom-text"
    assert receipt.receipt_configuration(settings) == {
        "configured": True,
        "model": vendor + "-custom-vision",
    }
    assert "synthetic-env-key" not in repr(settings)


@pytest.mark.parametrize(
    "name,value",
    [
        ("AI_PROVIDER", "unrecognized"),
        ("AI_PROVIDER", ""),
        ("OCR_MODEL", ""),
        ("VOICE_CORRECTION_MODEL", "  "),
        ("OCR_MODEL", "../../other-endpoint?key=x"),
        ("VOICE_CORRECTION_MODEL", "https://another-host/model"),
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


@pytest.mark.parametrize("kind", ["ocr", "voice"])
@pytest.mark.parametrize("vendor", ["gemini", "openai"])
def test_shared_provider_and_key_route_each_task_to_its_model(kind, vendor, provider, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "ai_provider", vendor)
    monkeypatch.setattr(settings, "ai_api_key", SecretStr("shared-synthetic-key"))
    monkeypatch.setattr(settings, "ocr_model", vendor + "-image-model")
    monkeypatch.setattr(settings, "voice_correction_model", vendor + "-correction-model")
    data = extraction() if kind == "ocr" else patch(amount="972").model_dump()
    provider["body"] = (
        result_body(data)
        if vendor == "gemini"
        else {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(data),
                        }
                    ],
                }
            ],
        }
    )
    invoke(kind, provider)
    assert len(provider["calls"]) == 1
    request = provider["calls"][0]
    expected = settings.ocr_model if kind == "ocr" else settings.voice_correction_model
    if vendor == "gemini":
        assert request.url.path.endswith("/" + expected + ":generateContent")
        assert request.headers["x-goog-api-key"] == "shared-synthetic-key"
        assert "Authorization" not in request.headers
    else:
        assert str(request.url) == receipt.OPENAI_URL
        assert json.loads(request.content)["model"] == expected
        assert request.headers["Authorization"] == "Bearer shared-synthetic-key"
        assert "x-goog-api-key" not in request.headers


def test_legacy_vendor_variables_do_not_override_shared_configuration(monkeypatch):
    for name in [
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "RECEIPT_MODEL",
        "RECEIPT_OCR_PROVIDER",
        "RECEIPT_VOICE_PROVIDER",
        "GEMINI_OCR_MODEL",
        "GEMINI_VOICE_MODEL",
    ]:
        monkeypatch.setenv(name, "legacy-value")
    settings = Settings(_env_file=None)
    assert settings.ai_provider == "gemini"
    assert settings.ai_api_key.get_secret_value() == ""
    assert settings.ocr_model == settings.voice_correction_model == "gemini-3.8-flash"
