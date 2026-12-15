import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

DisplayName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
]


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    display_name: str
    is_admin: bool
    oidc_bound: bool = False
    oidc_issuer: str | None = None


class AuthConfigResponse(BaseModel):
    auth_mode: str = Field(serialization_alias="authMode")
    password_login_enabled: bool = Field(serialization_alias="passwordLoginEnabled")
    oidc_enabled: bool = Field(serialization_alias="oidcEnabled")
    oidc_provider_name: str = Field(serialization_alias="oidcProviderName")


class OidcBindStartRequest(BaseModel):
    return_to: str | None = Field(default="/settings", max_length=512, alias="returnTo")


class OidcBindStartResponse(BaseModel):
    authorization_url: str = Field(serialization_alias="authorizationUrl")


class SetupStatusResponse(BaseModel):
    requires_setup: bool


class BootstrapRequest(BaseModel):
    bootstrap_token: str = Field(min_length=1, alias="bootstrapToken")
    email: EmailStr
    display_name: DisplayName = Field(alias="displayName")
    password: str | None = Field(default=None, min_length=12, max_length=256)
    oidc_subject: str | None = Field(
        default=None, min_length=1, max_length=255, alias="oidcSubject"
    )


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, alias="currentPassword")
    new_password: str = Field(min_length=12, max_length=256, alias="newPassword")


class UpdateProfileRequest(BaseModel):
    display_name: DisplayName = Field(alias="displayName")
