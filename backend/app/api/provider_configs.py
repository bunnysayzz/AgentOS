"""Provider Config API routes - manage LLM API keys, test connections."""

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_current_active_user
from app.core import deployment
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.enums import LLMProvider
from app.core.rows import UserRow
from app.schemas.mcp import (
    DetectProviderRequest,
    FetchModelsRequest,
    ProviderConfigCreate,
    ProviderConfigResponse,
    ProviderModelsResponse,
)
from app.services import provider_service
from app.services.health_state import health_state


def _require_provider_write(db, current_user) -> None:
    """Block non-superusers from instance provider keys when the operator
    has not allowed user provider keys (default off). Superusers always
    pass; workspace overrides are a separate route and are not gated."""
    if deployment.user_may_write_provider_keys(db, current_user):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=(
            # Kept under 200 chars on purpose: the frontend only displays
            # server details shorter than that, anything longer degrades
            # to a generic "Failed to save" and the user never learns the
            # fix (admin toggle, or a workspace provider override).
            "Only admins can change instance provider keys. Ask an admin "
            "to allow user provider keys, or use a workspace provider "
            "override instead."
        ),
    )

router = APIRouter(prefix="/mcp/providers", tags=["MCP Provider Configs"], redirect_slashes=False)


# ─── Route ORDER IS IMPORTANT: Static routes MUST come before path-parameter routes ──
# /detect must be defined BEFORE /{provider} or FastAPI will try to match 'detect' as a provider enum value

@router.get("/detect", description="Detect provider from API key prefix")
async def detect_provider(
    api_key: str = Query(..., min_length=3),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Detect the provider from an API key prefix.

    Kept for back-compat: prefer POST /detect, which carries the key in
    the body instead of the query string (query strings land the key in
    server access logs, proxy logs and browser history).
    """
    return provider_service.detect_provider_from_key(api_key)


@router.post("/detect", description="Detect provider from API key (key in body)")
async def detect_provider_post(
    body: DetectProviderRequest,
    current_user: UserRow = Depends(get_current_active_user),
):
    """Detect the provider from an API key prefix.

    Same detection as GET /detect, but the key rides in the JSON body:
    the paste-key flow must never put key material in a URL.
    """
    return provider_service.detect_provider_from_key(body.api_key)


@router.get("", response_model=list[ProviderConfigResponse])
@router.get("/", response_model=list[ProviderConfigResponse])
async def list_providers(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """List all configured LLM providers."""
    configs = await provider_service.list_provider_configs(db)
    return [
        ProviderConfigResponse(
            provider=c["provider"],
            default_model=c.get("default_model"),
            display_name=c.get("display_name"),
            key_hint=provider_service.masked_key_hint(c.get("encrypted_api_key")),
            is_configured=c.get("is_active", False),
            base_url=c.get("base_url"),
            health=health_state(c.get("last_tested_at"), c.get("last_error")),
            last_tested_at=c.get("last_tested_at"),
            last_error=c.get("last_error"),
            created_at=c.get("created_at"),
        )
        for c in configs
    ]


@router.post("/{provider}/fetch-models", response_model=ProviderModelsResponse)
async def fetch_provider_models(
    provider: LLMProvider,
    body: FetchModelsRequest | None = None,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Fetch the live model list from a provider's /models endpoint.

    With a body (base URL + key) nothing is stored: the custom-provider
    form uses this to fill the model picker before saving. Without a
    body the stored config is used.
    """
    # Probing with the stored key is a provider-admin action; a
    # caller-supplied key+URL pair only spends the caller's own key.
    if not (body and body.api_key and body.base_url):
        _require_provider_write(db, current_user)
    try:
        models = await provider_service.fetch_provider_models(
            db,
            provider,
            api_key=(body.api_key if body else None),
            base_url=(body.base_url if body else None),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return ProviderModelsResponse(provider=provider, models=models)


@router.get("/{provider}", response_model=ProviderConfigResponse | None)
async def get_provider(
    provider: LLMProvider,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Get config for a specific provider."""
    config = await provider_service.get_provider_config(db, provider)
    if config is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Provider '{provider.value}' not configured",
        )
    return ProviderConfigResponse(
        provider=config.provider,
        default_model=config.default_model,
        display_name=config.get("display_name"),
        key_hint=provider_service.masked_key_hint(config.get("encrypted_api_key")),
        is_configured=config.is_active,
        base_url=config.base_url,
        health=health_state(config.get("last_tested_at"), config.get("last_error")),
        last_tested_at=config.get("last_tested_at"),
        last_error=config.get("last_error"),
        created_at=config.created_at,
    )


@router.put("/{provider}", response_model=ProviderConfigResponse)
async def upsert_provider(
    provider: LLMProvider,
    config_in: ProviderConfigCreate,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Create or update an LLM provider config (API key, base URL, etc.)."""
    _require_provider_write(db, current_user)
    # Ensure the provider in the URL matches the body
    if config_in.provider != provider:
        config_in.provider = provider

    try:
        config = await provider_service.upsert_provider_config(db, config_in)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    return ProviderConfigResponse(
        provider=config.provider,
        default_model=config.default_model,
        display_name=config.get("display_name"),
        key_hint=provider_service.masked_key_hint(config.get("encrypted_api_key")),
        is_configured=config.is_active,
        base_url=config.base_url,
        health=health_state(config.get("last_tested_at"), config.get("last_error")),
        last_tested_at=config.get("last_tested_at"),
        last_error=config.get("last_error"),
        created_at=config.created_at,
    )


@router.delete("/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(
    provider: LLMProvider,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Delete a provider config."""
    _require_provider_write(db, current_user)
    deleted = await provider_service.delete_provider_config(db, provider)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Provider '{provider.value}' not configured",
        )
    return None


@router.post("/{provider}/test")
async def test_provider_connection(
    provider: LLMProvider,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Test the connection to a configured provider."""
    _require_provider_write(db, current_user)
    success, message = await provider_service.test_connection(db, provider)
    return {
        "provider": provider.value,
        "success": success,
        "message": message,
    }
