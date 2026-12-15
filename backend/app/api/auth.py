from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.api.dependencies import CurrentAuthDependency
from app.core.config import Settings, get_settings
from app.core.errors import ApiError
from app.core.security import SESSION_COOKIE_NAME, hash_password, verify_password
from app.db.session import get_db
from app.models.audit import AuditLog
from app.models.auth import AuthSession
from app.models.user import User
from app.schemas.auth import (
    AuthConfigResponse,
    ChangePasswordRequest,
    LoginRequest,
    OidcBindStartRequest,
    OidcBindStartResponse,
    UpdateProfileRequest,
    UserResponse,
)
from app.services.auth import (
    clear_session_cookie,
    create_session,
    revoke_session,
    set_session_cookie,
)
from app.services.oidc import (
    build_user_response,
    complete_oidc_callback,
    get_user_oidc_identity,
    start_oidc_flow,
)

router = APIRouter()
DbDependency = Annotated[Session, Depends(get_db)]
SettingsDependency = Annotated[Settings, Depends(get_settings)]


@router.get("/config", response_model=AuthConfigResponse)
def auth_config(response: Response, settings: SettingsDependency) -> AuthConfigResponse:
    response.headers["Cache-Control"] = "no-store"
    return AuthConfigResponse(
        auth_mode=settings.auth_mode,
        password_login_enabled=settings.password_login_enabled,
        oidc_enabled=settings.oidc_enabled,
        oidc_provider_name=settings.oidc_provider_name,
    )


@router.get("/oidc/login")
def oidc_login(
    db: DbDependency,
    settings: SettingsDependency,
    return_to: str | None = Query(default="/", alias="returnTo"),
) -> RedirectResponse:
    redirect_response = RedirectResponse(url="/login", status_code=302)
    redirect_response.headers["Cache-Control"] = "no-store"
    authorization_url = start_oidc_flow(
        db,
        settings,
        redirect_response,
        intent="login",
        return_to=return_to,
    )
    redirect_response.headers["location"] = authorization_url
    return redirect_response


@router.post("/oidc/bind", response_model=OidcBindStartResponse)
def oidc_bind_start(
    payload: OidcBindStartRequest,
    response: Response,
    auth: CurrentAuthDependency,
    db: DbDependency,
    settings: SettingsDependency,
) -> OidcBindStartResponse:
    response.headers["Cache-Control"] = "no-store"
    authorization_url = start_oidc_flow(
        db,
        settings,
        response,
        intent="bind",
        return_to=payload.return_to,
        bind_user_id=auth.user.id,
    )
    return OidcBindStartResponse(authorization_url=authorization_url)


@router.delete("/oidc/binding", response_model=UserResponse)
def oidc_unbind(
    request: Request,
    auth: CurrentAuthDependency,
    db: DbDependency,
    settings: SettingsDependency,
) -> UserResponse:
    if settings.auth_mode == "oidc":
        raise ApiError(
            409,
            "OIDC_UNBIND_FORBIDDEN",
            "纯 OIDC 模式下禁止解绑身份，请先切换为 hybrid 模式后再操作",
        )
    identity = get_user_oidc_identity(db, auth.user.id)
    if identity is None:
        return build_user_response(db, auth.user)

    previous_issuer = identity.issuer
    db.delete(identity)
    db.add(
        AuditLog(
            user_id=auth.user.id,
            action="auth.oidc_unbound",
            entity_type="user",
            entity_id=auth.user.id,
            before_data={"issuer": previous_issuer},
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
    )
    db.commit()
    return build_user_response(db, auth.user)


@router.get("/oidc/callback")
def oidc_callback(
    request: Request,
    db: DbDependency,
    settings: SettingsDependency,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    redirect_response = RedirectResponse(url="/login", status_code=302)
    redirect_response.headers["Cache-Control"] = "no-store"
    target_url = complete_oidc_callback(
        db,
        settings,
        request,
        redirect_response,
        code=code,
        state=state,
        error=error,
    )
    redirect_response.headers["location"] = target_url
    return redirect_response


@router.post("/sessions/revoke-all", status_code=204)
def revoke_all_sessions(
    request: Request,
    response: Response,
    auth: CurrentAuthDependency,
    db: DbDependency,
) -> None:
    db.execute(delete(AuthSession).where(AuthSession.user_id == auth.user.id))
    db.add(
        AuditLog(
            user_id=auth.user.id,
            action="auth.sessions_revoked",
            entity_type="user",
            entity_id=auth.user.id,
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
    )
    db.commit()
    clear_session_cookie(response)


@router.post("/login", response_model=UserResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: DbDependency,
    settings: SettingsDependency,
) -> UserResponse:
    if not settings.password_login_enabled:
        raise ApiError(403, "PASSWORD_AUTH_DISABLED", "已禁用本地密码登录，请使用单点登录")
    user = db.scalar(select(User).where(User.email == str(payload.email).casefold()))
    if user is None or not verify_password(payload.password, user.password_hash):
        db.add(
            AuditLog(
                user_id=user.id if user else None,
                action="auth.login_failed",
                ip_address=request.client.host if request.client else None,
                user_agent=request.headers.get("user-agent"),
            )
        )
        db.commit()
        raise ApiError(401, "INVALID_CREDENTIALS", "邮箱或密码错误")

    token = create_session(db, user)
    db.add(
        AuditLog(
            user_id=user.id,
            action="auth.login",
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
        )
    )
    db.commit()
    set_session_cookie(response, token, settings)
    return build_user_response(db, user)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: DbDependency) -> None:
    revoke_session(db, request.cookies.get(SESSION_COOKIE_NAME))
    db.commit()
    clear_session_cookie(response)


@router.get("/me", response_model=UserResponse)
def me(auth: CurrentAuthDependency, db: DbDependency) -> UserResponse:
    db.commit()
    return build_user_response(db, auth.user)


@router.patch("/profile", response_model=UserResponse)
def update_profile(
    payload: UpdateProfileRequest,
    auth: CurrentAuthDependency,
    db: DbDependency,
) -> UserResponse:
    previous_name = auth.user.display_name
    auth.user.display_name = payload.display_name
    db.add(
        AuditLog(
            user_id=auth.user.id,
            action="auth.profile_updated",
            entity_type="user",
            entity_id=auth.user.id,
            before_data={"displayName": previous_name},
            after_data={"displayName": auth.user.display_name},
        )
    )
    db.commit()
    db.refresh(auth.user)
    return build_user_response(db, auth.user)


@router.post("/change-password", response_model=UserResponse)
def change_password(
    payload: ChangePasswordRequest,
    response: Response,
    auth: CurrentAuthDependency,
    db: DbDependency,
    settings: SettingsDependency,
) -> UserResponse:
    if not settings.password_login_enabled:
        raise ApiError(403, "PASSWORD_AUTH_DISABLED", "纯 OIDC 模式下不可修改本地密码")
    if not verify_password(payload.current_password, auth.user.password_hash):
        raise ApiError(400, "INVALID_CURRENT_PASSWORD", "当前密码不正确")
    if verify_password(payload.new_password, auth.user.password_hash):
        raise ApiError(400, "PASSWORD_UNCHANGED", "新密码不能与当前密码相同")

    auth.user.password_hash = hash_password(payload.new_password)
    db.execute(delete(AuthSession).where(AuthSession.user_id == auth.user.id))
    token = create_session(db, auth.user)
    db.add(
        AuditLog(
            user_id=auth.user.id,
            action="auth.password_changed",
            entity_type="user",
            entity_id=auth.user.id,
        )
    )
    db.commit()
    set_session_cookie(response, token, settings)
    return build_user_response(db, auth.user)
