import base64
import hashlib
import json
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from alembic.config import Config
from joserfc import jwt
from joserfc.jwk import RSAKey
from sqlalchemy import create_engine, select, text

from alembic import command
from app.core.config import Settings, get_settings
from app.core.security import SESSION_COOKIE_NAME
from app.db.session import get_session_factory
from app.main import app
from app.models.audit import AuditLog
from app.models.auth import AuthSession, UserOidcIdentity
from app.models.user import User
from app.services import oidc as oidc_service

ISSUER = "https://id.example.com"
CLIENT_ID = "flow-ledger-client"
CLIENT_SECRET = "super-secret-oidc-client-secret-value"
REDIRECT_URI = "http://testserver/api/v1/auth/oidc/callback"


class MockOidcProvider:
    def __init__(self) -> None:
        self.key = RSAKey.generate_key(
            2048,
            parameters={"kid": "pocket-key-1", "use": "sig", "alg": "RS256"},
        )
        self.other_key = RSAKey.generate_key(
            2048,
            parameters={"kid": "other-key", "use": "sig", "alg": "RS256"},
        )
        self.next_id_token_override: str | None = None
        self.next_claims_override: dict | None = None
        self.fail_discovery = False
        self.fail_token_status: int | None = None
        self.issued_codes: dict[str, dict[str, str]] = {}
        self.last_token_form: dict[str, str] | None = None

    def make_id_token(
        self,
        *,
        sub: str = "pocket-sub-001",
        nonce: str = "test-nonce",
        iss: str = ISSUER,
        aud: str | list[str] = CLIENT_ID,
        exp: int | None = None,
        email: str = "admin@example.com",
        azp: str | None = None,
        key: RSAKey | None = None,
    ) -> str:
        now = int(time.time())
        claims: dict = {
            "iss": iss,
            "sub": sub,
            "aud": aud,
            "iat": now,
            "exp": exp if exp is not None else now + 300,
            "nonce": nonce,
            "email": email,
        }
        if azp is not None:
            claims["azp"] = azp
        signing_key = key or self.key
        return jwt.encode(
            {"alg": "RS256", "kid": signing_key.kid},
            claims,
            signing_key,
        )

    def authorize_from_url(
        self,
        authorization_url: str,
        *,
        sub: str = "pocket-sub-001",
        email: str = "admin@example.com",
    ) -> tuple[str, str]:
        parsed = urlsplit(authorization_url)
        query = parse_qs(parsed.query)
        state = query["state"][0]
        nonce = query["nonce"][0]
        challenge = query["code_challenge"][0]
        code = f"code-{len(self.issued_codes) + 1}"
        self.issued_codes[code] = {
            "nonce": nonce,
            "challenge": challenge,
            "sub": sub,
            "email": email,
        }
        return code, state

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"{ISSUER}/.well-known/openid-configuration":
            if self.fail_discovery:
                raise httpx.ConnectError("provider unreachable")
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/api/oidc/token",
                    "jwks_uri": f"{ISSUER}/.well-known/jwks.json",
                },
            )
        if url == f"{ISSUER}/.well-known/jwks.json":
            return httpx.Response(
                200,
                json={"keys": [self.key.as_dict(private=False)]},
            )
        if url == f"{ISSUER}/api/oidc/token":
            if self.fail_token_status is not None:
                return httpx.Response(self.fail_token_status, json={"error": "server_error"})
            form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            self.last_token_form = form
            if (
                form.get("client_id") != CLIENT_ID
                or form.get("client_secret") != CLIENT_SECRET
                or form.get("redirect_uri") != REDIRECT_URI
            ):
                return httpx.Response(401, json={"error": "invalid_client"})
            code_record = self.issued_codes.get(form.get("code", ""))
            if code_record is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            verifier = form.get("code_verifier", "")
            computed_challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            if computed_challenge != code_record["challenge"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            if self.next_id_token_override is not None:
                id_token = self.next_id_token_override
                self.next_id_token_override = None
            else:
                kwargs = {
                    "sub": code_record["sub"],
                    "nonce": code_record["nonce"],
                    "email": code_record["email"],
                }
                if self.next_claims_override:
                    kwargs.update(self.next_claims_override)
                    self.next_claims_override = None
                id_token = self.make_id_token(**kwargs)
            return httpx.Response(
                200,
                json={
                    "access_token": "mock-access-token",
                    "token_type": "Bearer",
                    "id_token": id_token,
                },
            )
        return httpx.Response(404, json={"error": "not_found"})


def _make_settings(auth_mode: str = "hybrid") -> Settings:
    return Settings(
        app_env="test",
        app_base_url="http://testserver",
        database_url="sqlite+pysqlite:///:memory:",
        secret_key="test-secret-key-that-is-long-enough",
        bootstrap_token="test-bootstrap-token",
        auth_mode=auth_mode,  # type: ignore[arg-type]
        oidc_issuer=ISSUER if auth_mode != "local" else "",
        oidc_client_id=CLIENT_ID if auth_mode != "local" else "",
        oidc_client_secret=CLIENT_SECRET if auth_mode != "local" else "",
        oidc_redirect_uri=REDIRECT_URI if auth_mode != "local" else "",
        oidc_provider_name="Pocket ID",
    )


def _bootstrap_admin(client) -> dict:
    resp = client.post(
        "/api/v1/setup/bootstrap",
        json={
            "bootstrapToken": "test-bootstrap-token",
            "email": "admin@example.com",
            "displayName": "Admin",
            "password": "StrongPassword123!",
        },
    )
    assert resp.status_code == 201
    return resp.json()


@pytest.fixture
def mock_oidc():
    provider = MockOidcProvider()
    oidc_service.clear_oidc_caches()
    oidc_service.set_http_transport_override(httpx.MockTransport(provider.handler))
    yield provider
    oidc_service.set_http_transport_override(None)
    oidc_service.clear_oidc_caches()
    app.dependency_overrides.clear()


def test_settings_oidc_validation():
    with pytest.raises(ValueError, match="OIDC_ISSUER"):
        Settings(app_env="test", auth_mode="hybrid")
    with pytest.raises(ValueError, match="HTTP"):
        Settings(
            app_env="production",
            secret_key="a" * 40,
            bootstrap_token="b" * 32,
            auth_mode="oidc",
            oidc_issuer="http://insecure.example.com",
            oidc_client_id="cid",
            oidc_client_secret="csec",
        )
    with pytest.raises(ValueError, match="openid"):
        Settings(
            app_env="test",
            auth_mode="hybrid",
            oidc_issuer=ISSUER,
            oidc_client_id="cid",
            oidc_client_secret="csec",
            oidc_scopes="profile email",
        )
    valid = _make_settings("oidc")
    assert valid.oidc_enabled is True
    assert valid.password_login_enabled is False


def test_auth_config_default_local_and_disabled_oidc(client):
    resp = client.get("/api/v1/auth/config")
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store"
    body = resp.json()
    assert body == {
        "authMode": "local",
        "passwordLoginEnabled": True,
        "oidcEnabled": False,
        "oidcProviderName": "Pocket ID",
    }
    assert CLIENT_SECRET not in resp.text

    login_resp = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    assert login_resp.status_code == 403
    assert login_resp.json()["error"]["code"] == "OIDC_DISABLED"


def test_hybrid_explicit_bind_login_session_rotation_and_ledger_preservation(client, mock_oidc):
    app.dependency_overrides[get_settings] = lambda: _make_settings("hybrid")
    admin = _bootstrap_admin(client)
    original_user_id = admin["id"]

    # Create a ledger institution & expense before binding OIDC
    inst = client.post(
        "/api/v1/institutions",
        json={"name": "Main Bank", "institutionType": "bank", "displayColor": "#1b7f68"},
    )
    assert inst.status_code == 201
    institution_id = inst.json()["id"]

    # Start explicit OIDC bind while authenticated
    bind_start = client.post("/api/v1/auth/oidc/bind", json={"returnTo": "/settings"})
    assert bind_start.status_code == 200
    auth_url = bind_start.json()["authorizationUrl"]
    assert auth_url.startswith(f"{ISSUER}/authorize?")
    assert "code_challenge_method=S256" in auth_url
    assert oidc_service.OIDC_TX_COOKIE_NAME in client.cookies

    code, state = mock_oidc.authorize_from_url(auth_url, sub="pocket-admin-sub")
    cb = client.get(
        f"/api/v1/auth/oidc/callback?code={code}&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert cb.headers["location"] == "/settings?oidcBound=1"

    me = client.get("/api/v1/auth/me").json()
    assert me["id"] == original_user_id
    assert me["oidc_bound"] is True
    assert me["oidc_issuer"] == ISSUER

    # Record old session cookie before SSO login rotation
    old_session_cookie = client.cookies.get(SESSION_COOKIE_NAME)
    assert old_session_cookie

    # Initiate OIDC login with returnTo=/expenses
    login_start = client.get("/api/v1/auth/oidc/login?returnTo=/expenses", follow_redirects=False)
    assert login_start.status_code == 302
    code2, state2 = mock_oidc.authorize_from_url(
        login_start.headers["location"], sub="pocket-admin-sub"
    )
    login_cb = client.get(
        f"/api/v1/auth/oidc/callback?code={code2}&state={state2}",
        follow_redirects=False,
    )
    assert login_cb.status_code == 302
    assert login_cb.headers["location"] == "/expenses"

    new_session_cookie = client.cookies.get(SESSION_COOKIE_NAME)
    assert new_session_cookie and new_session_cookie != old_session_cookie

    # Verify old session was revoked and ledger data is preserved
    with get_session_factory()() as db:
        sessions = db.scalars(select(AuthSession)).all()
        assert len(sessions) == 1
        audit_actions = [row.action for row in db.scalars(select(AuditLog)).all()]
        assert "auth.oidc_bound" in audit_actions
        assert "auth.oidc_login" in audit_actions

    me_after = client.get("/api/v1/auth/me").json()
    assert me_after["id"] == original_user_id
    institutions = client.get("/api/v1/institutions").json()
    assert any(item["id"] == institution_id for item in institutions)

    # Unbind works in hybrid mode
    unbind_resp = client.delete("/api/v1/auth/oidc/binding")
    assert unbind_resp.status_code == 200
    assert unbind_resp.json()["oidc_bound"] is False


def test_oidc_rejects_unmapped_even_with_matching_email(client, mock_oidc):
    app.dependency_overrides[get_settings] = lambda: _make_settings("hybrid")
    _bootstrap_admin(client)
    client.post("/api/v1/auth/logout")

    start = client.get("/api/v1/auth/oidc/login?returnTo=/", follow_redirects=False)
    code, state = mock_oidc.authorize_from_url(
        start.headers["location"],
        sub="unbound-sub-999",
        email="admin@example.com",
    )
    cb = client.get(
        f"/api/v1/auth/oidc/callback?code={code}&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert cb.headers["location"] == "/login?oidcError=unmapped"
    assert client.get("/api/v1/auth/me").status_code == 401

    with get_session_factory()() as db:
        assert len(db.scalars(select(User)).all()) == 1
        actions = [row.action for row in db.scalars(select(AuditLog)).all()]
        assert "auth.oidc_unmapped" in actions


def _bind_user_in_db(user_id: str, sub: str = "pocket-sub-001") -> None:
    with get_session_factory()() as db:
        db.add(
            UserOidcIdentity(
                user_id=uuid.UUID(user_id),
                issuer=ISSUER,
                subject=sub,
            )
        )
        db.commit()


@pytest.mark.parametrize(
    "claims_override",
    [
        {"iss": "https://evil-issuer.example.com"},
        {"aud": "different-client-id"},
        {"aud": ["different-client", CLIENT_ID], "azp": "different-client"},
        {"exp": int(time.time()) - 3600},
        {"nonce": "wrong-nonce"},
    ],
)
def test_oidc_rejects_invalid_id_token_claims(client, mock_oidc, claims_override):
    app.dependency_overrides[get_settings] = lambda: _make_settings("hybrid")
    admin = _bootstrap_admin(client)
    _bind_user_in_db(admin["id"])
    client.post("/api/v1/auth/logout")

    start = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    code, state = mock_oidc.authorize_from_url(start.headers["location"], sub="pocket-sub-001")
    mock_oidc.next_claims_override = claims_override

    cb = client.get(
        f"/api/v1/auth/oidc/callback?code={code}&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert cb.headers["location"] == "/login?oidcError=callback_failed"
    assert client.get("/api/v1/auth/me").status_code == 401


def test_oidc_rejects_bad_signature_alg_none_replay_csrf_and_bad_return_to(client, mock_oidc):
    app.dependency_overrides[get_settings] = lambda: _make_settings("hybrid")
    admin = _bootstrap_admin(client)
    _bind_user_in_db(admin["id"])
    client.post("/api/v1/auth/logout")

    # 1. alg=none token rejected
    start = client.get("/api/v1/auth/oidc/login?returnTo=https://evil.com", follow_redirects=False)
    code, state = mock_oidc.authorize_from_url(start.headers["location"], sub="pocket-sub-001")
    header = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).rstrip(b"=").decode()
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "iss": ISSUER,
                    "sub": "pocket-sub-001",
                    "aud": CLIENT_ID,
                    "exp": int(time.time()) + 300,
                    "nonce": mock_oidc.issued_codes[code]["nonce"],
                }
            ).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    mock_oidc.next_id_token_override = f"{header}.{payload}."
    cb = client.get(f"/api/v1/auth/oidc/callback?code={code}&state={state}", follow_redirects=False)
    assert cb.headers["location"] == "/login?oidcError=callback_failed"

    # 2. Replay same code/state rejected
    cb_replay = client.get(
        f"/api/v1/auth/oidc/callback?code={code}&state={state}", follow_redirects=False
    )
    assert cb_replay.headers["location"] == "/login?oidcError=invalid_state"

    # 3. Wrong signing key rejected
    start2 = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    code2, state2 = mock_oidc.authorize_from_url(start2.headers["location"], sub="pocket-sub-001")
    mock_oidc.next_claims_override = {"key": mock_oidc.other_key}
    cb2 = client.get(
        f"/api/v1/auth/oidc/callback?code={code2}&state={state2}", follow_redirects=False
    )
    assert cb2.headers["location"] == "/login?oidcError=callback_failed"

    # 4. Missing tx cookie (CSRF) rejected
    start3 = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    code3, state3 = mock_oidc.authorize_from_url(start3.headers["location"], sub="pocket-sub-001")
    client.cookies.delete(oidc_service.OIDC_TX_COOKIE_NAME)
    cb3 = client.get(
        f"/api/v1/auth/oidc/callback?code={code3}&state={state3}", follow_redirects=False
    )
    assert cb3.headers["location"] == "/login?oidcError=invalid_state"

    # 5. access_denied from IdP handled gracefully
    cb_denied = client.get(
        "/api/v1/auth/oidc/callback?error=access_denied", follow_redirects=False
    )
    assert cb_denied.headers["location"] == "/login?oidcError=access_denied"

    # 6. Malicious returnTo sanitized to /
    start4 = client.get("/api/v1/auth/oidc/login?returnTo=//evil.com/phish", follow_redirects=False)
    code4, state4 = mock_oidc.authorize_from_url(start4.headers["location"], sub="pocket-sub-001")
    cb4 = client.get(
        f"/api/v1/auth/oidc/callback?code={code4}&state={state4}", follow_redirects=False
    )
    assert cb4.status_code == 302
    assert cb4.headers["location"] == "/"

    # 7. Provider unreachable -> 502 on login start
    oidc_service.clear_oidc_caches()
    mock_oidc.fail_discovery = True
    failed_start = client.get("/api/v1/auth/oidc/login", follow_redirects=False)
    assert failed_start.status_code == 502
    assert failed_start.json()["error"]["code"] == "OIDC_PROVIDER_UNAVAILABLE"


def test_oidc_only_mode_blocks_password_routes_and_keeps_rokid_device_working(client, mock_oidc):
    # First bootstrap in local mode and pair a Rokid device
    admin = _bootstrap_admin(client)
    pair = client.post("/api/v1/receipt-devices/pairings", json={"deviceName": "Rokid Glasses"})
    assert pair.status_code == 201
    pairing = pair.json()
    approve = client.post(
        "/api/v1/receipt-devices/pairings/approve",
        json={"userCode": pairing["userCode"]},
        headers={"X-Device-Approval": "1"},
    )
    assert approve.status_code == 200
    exchange = client.post(
        "/api/v1/receipt-devices/pairings/token",
        json={"deviceCode": pairing["deviceCode"]},
    )
    assert exchange.status_code == 200
    device_token = exchange.json()["accessToken"]

    # Bind OIDC identity and switch to AUTH_MODE=oidc
    _bind_user_in_db(admin["id"])
    app.dependency_overrides[get_settings] = lambda: _make_settings("oidc")

    # Password login & password change & unbind are all blocked
    assert client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "StrongPassword123!"},
    ).status_code == 403
    assert client.post(
        "/api/v1/auth/change-password",
        json={"currentPassword": "StrongPassword123!", "newPassword": "NewStrongPassword456!"},
    ).status_code == 403
    assert client.delete("/api/v1/auth/oidc/binding").status_code == 409

    # Rokid device auth continues working unaffected (authenticates device and returns 404, not 401)
    device_resp = client.delete(
        f"/api/v1/receipt-devices/receipts/{uuid.uuid4()}",
        headers={"Authorization": f"Bearer {device_token}"},
    )
    assert device_resp.status_code == 404
    assert device_resp.json()["error"]["code"] == "RECEIPT_NOT_FOUND"

    # Emergency revoke-all invalidates all browser sessions
    revoke_resp = client.post("/api/v1/auth/sessions/revoke-all")
    assert revoke_resp.status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401


def test_oidc_only_bootstrap_requires_explicit_oidc_subject(client, mock_oidc):
    app.dependency_overrides[get_settings] = lambda: _make_settings("oidc")

    blocked = client.post(
        "/api/v1/setup/bootstrap",
        json={
            "bootstrapToken": "test-bootstrap-token",
            "email": "admin@example.com",
            "displayName": "Admin",
            "password": "StrongPassword123!",
        },
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "PASSWORD_AUTH_DISABLED"

    allowed = client.post(
        "/api/v1/setup/bootstrap",
        json={
            "bootstrapToken": "test-bootstrap-token",
            "email": "admin@example.com",
            "displayName": "Admin",
            "oidcSubject": "pocket-bootstrap-sub",
        },
    )
    assert allowed.status_code == 201
    body = allowed.json()
    assert body["oidc_bound"] is True
    assert body["oidc_issuer"] == ISSUER


def test_alembic_0017_oidc_identities_upgrade_and_downgrade_roundtrip(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "migration_test.db"
    db_url = f"sqlite+pysqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    # Upgrade to 0016, insert a pre-existing user row, upgrade to head (0017), then downgrade back
    command.upgrade(alembic_cfg, "0016_institution_payment")
    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users "
                "(id, email, password_hash, display_name, is_admin, created_at, updated_at) "
                "VALUES ('11111111111111111111111111111111', 'keep@example.com', "
                "'hash', 'Keep', 1, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            )
        )

    command.upgrade(alembic_cfg, "head")
    with engine.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            ).all()
        }
        assert "user_oidc_identities" in tables
        assert "oidc_auth_states" in tables
        row = conn.execute(text("SELECT email FROM users WHERE email='keep@example.com'")).one()
        assert row == ("keep@example.com",)

    command.downgrade(alembic_cfg, "0016_institution_payment")
    with engine.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            ).all()
        }
        assert "user_oidc_identities" not in tables
        assert "oidc_auth_states" not in tables
        row = conn.execute(text("SELECT email FROM users WHERE email='keep@example.com'")).one()
        assert row == ("keep@example.com",)

    engine.dispose()
    get_settings.cache_clear()
