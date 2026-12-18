"""Supabase GoTrue REST authentication client with deterministic local fallback."""

from __future__ import annotations

import os
import uuid
from collections.abc import Mapping
from typing import Any, Literal

import httpx
from pydantic import BaseModel

from myrentmonitor.config import Settings

AuthMode = Literal["supabase", "local"]

_LOCAL_NAMESPACE = uuid.NAMESPACE_DNS

_LOCAL_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})
_DEPLOYED_ENV_VARS = (
    "STREAMLIT_SHARING_MODE",
    "STREAMLIT_CLOUD",
    "RENDER",
    "FLY_APP_NAME",
    "RAILWAY_ENVIRONMENT",
    "VERCEL",
    "K_SERVICE",
    "DYNO",
    "HEROKU_APP_NAME",
    "GITHUB_ACTIONS",
    "CI",
)


def _extract_hostname(host_header: str) -> str:
    """Extract normalized lowercase hostname from an HTTP Host header."""
    cleaned = host_header.strip().lower()
    if not cleaned:
        return ""
    if cleaned.startswith("["):
        end = cleaned.find("]")
        return cleaned[1:end] if end != -1 else cleaned
    return cleaned.rsplit(":", 1)[0]


def is_local_auth_bypass_allowed(
    settings: Settings,
    request_host: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return True only when running strictly on localhost (never in deployed environments).

    Defense in depth:
    1. Always False if any standard cloud/deployment environment variable is set.
    2. Always False if an HTTP Host header is present and is not localhost/127.0.0.1/::1.
    3. Allowed only if `ALLOW_LOCAL_AUTH_BYPASS=true` or Supabase Auth is unconfigured.
    """
    env = os.environ if environ is None else environ
    if any(str(env.get(var, "")).strip() for var in _DEPLOYED_ENV_VARS):
        return False

    if request_host is not None and request_host.strip():
        hostname = _extract_hostname(request_host)
        if hostname not in _LOCAL_HOSTNAMES:
            return False

    if settings.allow_local_auth_bypass:
        return True
    return not SupabaseAuthClient.is_supabase_configured(settings)


class AuthUser(BaseModel):
    """Authenticated user identity returned by Supabase or local auth."""

    id: str
    email: str
    display_name: str | None = None
    access_token: str | None = None
    mode: AuthMode = "local"


def _extract_error_message(response: httpx.Response) -> str:
    try:
        payload: Any = response.json()
        if isinstance(payload, dict):
            for key in ("error_description", "msg", "message", "error"):
                val = payload.get(key)
                if val:
                    return str(val)
    except ValueError:
        pass
    return f"Authentication request failed (HTTP {response.status_code})."


class SupabaseAuthClient:
    """Lightweight client for Supabase Auth REST API with local UUID5 fallback."""

    @staticmethod
    def is_supabase_configured(settings: Settings) -> bool:
        """Return True when both SUPABASE_URL and SUPABASE_ANON_KEY are set."""
        return bool(
            settings.supabase_url
            and settings.supabase_url.strip()
            and settings.supabase_anon_key
            and settings.supabase_anon_key.strip()
        )

    @classmethod
    def sign_in(
        cls,
        email: str,
        password: str,
        settings: Settings,
    ) -> tuple[AuthUser | None, str | None]:
        """Sign in an existing user via Supabase password grant."""
        if not cls.is_supabase_configured(settings):
            return None, "Supabase Auth is not configured."

        base_url = (settings.supabase_url or "").rstrip("/")
        anon_key = (settings.supabase_anon_key or "").strip()
        normalized_email = email.strip().lower()

        url = f"{base_url}/auth/v1/token?grant_type=password"
        headers = {
            "apikey": anon_key,
            "Content-Type": "application/json",
        }
        body = {"email": normalized_email, "password": password}

        try:
            with httpx.Client(timeout=15.0) as client:
                response = client.post(url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            return None, f"Could not reach Supabase Auth: {exc}"

        if response.status_code >= 400:
            return None, _extract_error_message(response)

        try:
            data = response.json()
        except ValueError:
            return None, "Invalid JSON response from Supabase Auth."

        user_obj = data.get("user") if isinstance(data, dict) else None
        if not isinstance(user_obj, dict) or not user_obj.get("id"):
            return None, "Supabase Auth response did not include a user record."

        metadata = user_obj.get("user_metadata") or {}
        display_name = (
            metadata.get("display_name") if isinstance(metadata, dict) else None
        )

        return (
            AuthUser(
                id=str(user_obj["id"]),
                email=str(user_obj.get("email") or normalized_email).lower(),
                display_name=str(display_name) if display_name else None,
                access_token=data.get("access_token"),
                mode="supabase",
            ),
            None,
        )

    @classmethod
    def sign_up(
        cls,
        email: str,
        password: str,
        display_name: str | None,
        settings: Settings,
    ) -> tuple[AuthUser | None, str | None]:
        """Register a new user via Supabase Auth signup endpoint."""
        if not cls.is_supabase_configured(settings):
            return None, "Supabase Auth is not configured."

        base_url = (settings.supabase_url or "").rstrip("/")
        anon_key = (settings.supabase_anon_key or "").strip()
        normalized_email = email.strip().lower()
        clean_name = display_name.strip() if display_name else None

        url = f"{base_url}/auth/v1/signup"
        headers = {
            "apikey": anon_key,
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "email": normalized_email,
            "password": password,
        }
        if clean_name:
            body["data"] = {"display_name": clean_name}

        try:
            with httpx.Client(timeout=15.0) as client:
                response = client.post(url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            return None, f"Could not reach Supabase Auth: {exc}"

        if response.status_code >= 400:
            return None, _extract_error_message(response)

        try:
            data = response.json()
        except ValueError:
            return None, "Invalid JSON response from Supabase Auth."

        if not isinstance(data, dict):
            return None, "Unexpected response from Supabase Auth."

        # GoTrue returns either {"access_token": ..., "user": {...}} (auto-confirmed)
        # or the user object directly {"id": ..., "email": ...} (confirmation required).
        user_obj = data.get("user") if isinstance(data.get("user"), dict) else data
        user_id = user_obj.get("id") if isinstance(user_obj, dict) else None
        if not user_id:
            return None, "Supabase Auth signup did not return a user ID."

        metadata = user_obj.get("user_metadata") or {}
        meta_name = (
            metadata.get("display_name") if isinstance(metadata, dict) else None
        )

        return (
            AuthUser(
                id=str(user_id),
                email=str(user_obj.get("email") or normalized_email).lower(),
                display_name=str(meta_name or clean_name)
                if (meta_name or clean_name)
                else None,
                access_token=data.get("access_token"),
                mode="supabase",
            ),
            None,
        )

    @staticmethod
    def local_sign_in(email: str, display_name: str | None = None) -> AuthUser:
        """Create a deterministic local multi-user identity (UUID5 from email)."""
        normalized_email = email.strip().lower()
        if not normalized_email:
            raise ValueError("Email must not be empty.")
        user_id = str(uuid.uuid5(_LOCAL_NAMESPACE, f"myrentmonitor:{normalized_email}"))
        clean_name = display_name.strip() if display_name else None
        return AuthUser(
            id=user_id,
            email=normalized_email,
            display_name=clean_name,
            access_token=None,
            mode="local",
        )
