"""Public login settings, so the frontend does not need its own copy of the Zitadel IDs."""

from fastapi import APIRouter

from core.config import settings
from features.auth.dtos import AuthConfigResponse
from features.auth.zitadel import LOGIN_SCOPES

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/config", response_model=AuthConfigResponse)
async def get_auth_config():
    return AuthConfigResponse(
        issuer=settings.ZITADEL_ISSUER,
        client_id=settings.ZITADEL_CLIENT_ID,
        scope=LOGIN_SCOPES,
    )
