"""Live configuration and connectivity diagnostics for MyRentMonitor."""

from __future__ import annotations

import imaplib
import smtplib
from typing import Literal

import httpx
from pydantic import BaseModel
from sqlalchemy import inspect, text

from myrentmonitor.auth import SupabaseAuthClient
from myrentmonitor.config import Settings
from myrentmonitor.connectors.direct_scrapers import _is_blocked_response, _polite_headers
from myrentmonitor.db import get_engine

CheckStatus = Literal["ok", "warn", "fail", "skipped"]


class CheckResult(BaseModel):
    """Single diagnostic check outcome."""

    service: str
    status: CheckStatus
    detail: str


def _sanitize_error(exc: Exception, *secrets: str | None) -> str:
    """Format an exception message while redacting any sensitive secret values."""
    msg = str(exc).strip() or type(exc).__name__
    for secret in secrets:
        if secret and secret.strip():
            msg = msg.replace(secret.strip(), "***")
    if len(msg) > 220:
        msg = msg[:217] + "..."
    return f"{type(exc).__name__}: {msg}" if msg != type(exc).__name__ else msg


def check_database(settings: Settings) -> CheckResult:
    """Verify database connectivity and inspect existing tables."""
    engine = None
    try:
        engine = get_engine(settings.database_url)
        backend = engine.url.get_backend_name()
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        tables = inspect(engine).get_table_names()
        return CheckResult(
            service="Base de datos",
            status="ok",
            detail=f"Conectada ({backend}, {len(tables)} tablas)",
        )
    except Exception as exc:
        return CheckResult(
            service="Base de datos",
            status="fail",
            detail=_sanitize_error(exc, settings.database_url),
        )
    finally:
        if engine is not None:
            engine.dispose()


def check_supabase_auth(settings: Settings) -> CheckResult:
    """Verify Supabase GoTrue settings endpoint using the anon/publishable key."""
    if not SupabaseAuthClient.is_supabase_configured(settings):
        return CheckResult(
            service="Supabase Auth",
            status="skipped",
            detail="No configurado (modo cuenta local activo)",
        )

    base_url = (settings.supabase_url or "").rstrip("/")
    anon_key = (settings.supabase_anon_key or "").strip()
    url = f"{base_url}/auth/v1/settings"

    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(url, headers={"apikey": anon_key})
        if resp.status_code == 200:
            return CheckResult(
                service="Supabase Auth",
                status="ok",
                detail=f"Endpoint activo ({base_url})",
            )
        if resp.status_code in (401, 403):
            return CheckResult(
                service="Supabase Auth",
                status="fail",
                detail=f"Clave anon/publishable rechazada (HTTP {resp.status_code})",
            )
        return CheckResult(
            service="Supabase Auth",
            status="fail",
            detail=f"Respuesta inesperada de Supabase Auth (HTTP {resp.status_code})",
        )
    except Exception as exc:
        return CheckResult(
            service="Supabase Auth",
            status="fail",
            detail=_sanitize_error(exc, anon_key),
        )


def check_gemini(settings: Settings) -> CheckResult:
    """Verify Google Gemini API key and configured model metadata (0 generation tokens)."""
    api_key = (settings.gemini_api_key or "").strip()
    if not api_key:
        return CheckResult(
            service="Google Gemini",
            status="skipped",
            detail="Sin GEMINI_API_KEY (usará evaluador heurístico local)",
        )

    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        client.models.get(model=settings.gemini_model)
        return CheckResult(
            service="Google Gemini",
            status="ok",
            detail=(
                f"Modelo '{settings.gemini_model}' accesible "
                f"(lote={settings.gemini_batch_size}, máx={settings.gemini_max_requests_per_run} req/corrida)"
            ),
        )
    except Exception as exc:
        return CheckResult(
            service="Google Gemini",
            status="fail",
            detail=_sanitize_error(exc, api_key),
        )


def check_telegram(settings: Settings) -> CheckResult:
    """Verify Telegram bot token via Bot API getMe."""
    token = (settings.telegram_bot_token or "").strip()
    if not token:
        return CheckResult(
            service="Telegram Bot",
            status="skipped",
            detail="Sin TELEGRAM_BOT_TOKEN",
        )

    url = f"https://api.telegram.org/bot{token}/getMe"
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(url)
        if resp.status_code == 200:
            payload = resp.json()
            if isinstance(payload, dict) and payload.get("ok") is True:
                username = (payload.get("result") or {}).get("username") or "bot"
                chat_note = (
                    "TELEGRAM_CHAT_ID configurado"
                    if settings.telegram_chat_id
                    else "sin TELEGRAM_CHAT_ID global (usará chat_id por usuario)"
                )
                return CheckResult(
                    service="Telegram Bot",
                    status="ok",
                    detail=f"Bot @{username} activo ({chat_note})",
                )
        return CheckResult(
            service="Telegram Bot",
            status="fail",
            detail=f"Token inválido o rechazado por Telegram (HTTP {resp.status_code})",
        )
    except Exception as exc:
        return CheckResult(
            service="Telegram Bot",
            status="fail",
            detail=_sanitize_error(exc, token),
        )


def check_imap(settings: Settings) -> CheckResult:
    """Verify IMAP login and mailbox folder access for alert email ingestion."""
    if not (settings.imap_host and settings.imap_user and settings.imap_password):
        return CheckResult(
            service="Email IMAP",
            status="skipped",
            detail="IMAP no configurado",
        )

    imap: imaplib.IMAP4_SSL | None = None
    try:
        imap = imaplib.IMAP4_SSL(settings.imap_host, timeout=10)
        imap.login(settings.imap_user, settings.imap_password)
        status, _ = imap.select(settings.imap_folder, readonly=True)
        if status != "OK":
            return CheckResult(
                service="Email IMAP",
                status="fail",
                detail=f"No se pudo seleccionar la carpeta '{settings.imap_folder}'",
            )
        search_status, msg_nums = imap.search(None, "UNSEEN")
        unseen_count = (
            len(msg_nums[0].split())
            if search_status == "OK" and msg_nums and msg_nums[0]
            else 0
        )
        return CheckResult(
            service="Email IMAP",
            status="ok",
            detail=(
                f"Login correcto en {settings.imap_host} "
                f"(carpeta '{settings.imap_folder}', {unseen_count} sin leer)"
            ),
        )
    except Exception as exc:
        return CheckResult(
            service="Email IMAP",
            status="fail",
            detail=_sanitize_error(exc, settings.imap_password),
        )
    finally:
        if imap is not None:
            try:
                imap.logout()
            except Exception:
                pass


def check_smtp(settings: Settings) -> CheckResult:
    """Verify SMTP STARTTLS handshake and credentials for email notifications."""
    if not (settings.smtp_host and settings.smtp_user and settings.smtp_password):
        return CheckResult(
            service="Email SMTP",
            status="skipped",
            detail="SMTP no configurado",
        )

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
        return CheckResult(
            service="Email SMTP",
            status="ok",
            detail=f"Autenticación STARTTLS correcta en {settings.smtp_host}:{settings.smtp_port}",
        )
    except Exception as exc:
        return CheckResult(
            service="Email SMTP",
            status="fail",
            detail=_sanitize_error(exc, settings.smtp_password),
        )


def check_scrapingbee(settings: Settings) -> CheckResult:
    """Verify ScrapingBee API key and remaining credits (0 credits consumed)."""
    api_key = (settings.scrapingbee_api_key or "").strip()
    if not api_key:
        return CheckResult(
            service="ScrapingBee (Idealista)",
            status="skipped",
            detail="Sin SCRAPINGBEE_API_KEY",
        )

    url = "https://app.scrapingbee.com/api/v1/usage"
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(url, params={"api_key": api_key})
        if resp.status_code == 200:
            data = resp.json()
            max_credits = data.get("max_api_credit")
            used_credits = data.get("used_api_credit")
            if max_credits is not None and used_credits is not None:
                remaining = int(max_credits) - int(used_credits)
                credit_info = f"créditos restantes: {remaining}/{int(max_credits)}"
            else:
                credit_info = "clave válida"
            return CheckResult(
                service="ScrapingBee (Idealista)",
                status="ok",
                detail=f"Conectado ({credit_info})",
            )
        if resp.status_code in (401, 403):
            return CheckResult(
                service="ScrapingBee (Idealista)",
                status="fail",
                detail=f"API key inválida o rechazada (HTTP {resp.status_code})",
            )
        return CheckResult(
            service="ScrapingBee (Idealista)",
            status="fail",
            detail=f"Respuesta inesperada de ScrapingBee (HTTP {resp.status_code})",
        )
    except Exception as exc:
        return CheckResult(
            service="ScrapingBee (Idealista)",
            status="fail",
            detail=_sanitize_error(exc, api_key),
        )


def check_overpass(settings: Settings) -> CheckResult:
    """Verify reachability of the OpenStreetMap Overpass API status endpoint."""
    overpass_url = settings.overpass_url.strip()
    if overpass_url.endswith("/interpreter"):
        status_url = overpass_url[: -len("/interpreter")] + "/status"
    else:
        status_url = overpass_url

    try:
        with httpx.Client(timeout=8.0, headers={"User-Agent": settings.user_agent}) as client:
            resp = client.get(status_url)
        if resp.status_code == 200:
            return CheckResult(
                service="Overpass API (Transporte)",
                status="ok",
                detail=f"Disponible ({status_url})",
            )
        if resp.status_code in (429, 503):
            return CheckResult(
                service="Overpass API (Transporte)",
                status="warn",
                detail=f"Limitado temporalmente (HTTP {resp.status_code}; usará caché/fallback texto)",
            )
        return CheckResult(
            service="Overpass API (Transporte)",
            status="warn",
            detail=f"Respuesta HTTP {resp.status_code} (usará caché/fallback texto)",
        )
    except Exception as exc:
        return CheckResult(
            service="Overpass API (Transporte)",
            status="warn",
            detail=f"Sin acceso de red ({_sanitize_error(exc)}; usará caché/fallback texto)",
        )


def check_public_connectors(settings: Settings) -> list[CheckResult]:
    """Probe public HTTP reachability for Badi, Pisos.com, and Fotocasa."""
    probes = [
        (
            "Conector Badi",
            "https://badi.com/es/s/Madrid--Espa%C3%B1a",
        ),
        (
            "Conector Pisos.com",
            "https://www.pisos.com/alquiler/pisos-madrid_capital_zona_urbana/",
        ),
        (
            "Conector Fotocasa",
            "https://www.fotocasa.es/es/alquiler/viviendas/madrid-capital/todas-las-zonas/l",
        ),
    ]
    headers = _polite_headers(settings)
    results: list[CheckResult] = []

    with httpx.Client(timeout=10.0, follow_redirects=True, headers=headers) as client:
        for service_name, url in probes:
            try:
                resp = client.get(url)
                if resp.status_code == 200 and not _is_blocked_response(
                    resp.status_code, resp.text
                ):
                    results.append(
                        CheckResult(
                            service=service_name,
                            status="ok",
                            detail="Accesible sin bloqueo anti-bot (HTTP 200)",
                        )
                    )
                elif _is_blocked_response(resp.status_code, resp.text):
                    results.append(
                        CheckResult(
                            service=service_name,
                            status="warn",
                            detail=f"Bloqueo anti-bot detectado (HTTP {resp.status_code}); usa alertas IMAP o Apify",
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            service=service_name,
                            status="warn",
                            detail=f"Respuesta HTTP {resp.status_code}",
                        )
                    )
            except Exception as exc:
                results.append(
                    CheckResult(
                        service=service_name,
                        status="warn",
                        detail=f"No accesible ({_sanitize_error(exc)})",
                    )
                )

    return results


def run_doctor_checks(
    settings: Settings,
    include_public_scrapers: bool = True,
) -> list[CheckResult]:
    """Run all configured diagnostic checks and return ordered results."""
    results = [
        check_database(settings),
        check_supabase_auth(settings),
        check_gemini(settings),
        check_scrapingbee(settings),
        check_telegram(settings),
        check_imap(settings),
        check_smtp(settings),
        check_overpass(settings),
    ]
    if include_public_scrapers:
        results.extend(check_public_connectors(settings))
    return results
