"""Live configuration and connectivity diagnostics for MyRentMonitor."""

from __future__ import annotations

from typing import Literal

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel
from sqlalchemy import inspect, text

from myrentmonitor.auth import SupabaseAuthClient
from myrentmonitor.config import Settings
from myrentmonitor.connectors.aluni import (
    ALUNI_SEARCH_API_URL,
    build_aluni_search_payload,
)
from myrentmonitor.connectors.avalon import (
    AVALON_PROMOTIONS_API_URL,
    _avalon_headers,
    _is_madrid_promotion,
    parse_avalon_response,
)
from myrentmonitor.connectors.badi import (
    _BADI_API_URL,
    _BADI_BOOTSTRAP_URL,
    _MADRID_BOUNDS_PARAMS,
    _is_blocked_response,
    _polite_headers,
    extract_badi_guest_token,
    parse_badi_search_response,
)
from myrentmonitor.connectors.becasa import (
    BECASA_SUBVIVIENDA_API_URL,
    _becasa_headers,
)
from myrentmonitor.connectors.comunidad_madrid import (
    COMUNIDAD_MADRID_AJAX_PARAMS,
    COMUNIDAD_MADRID_SEARCH_URL,
    parse_comunidad_madrid_ajax_response,
)
from myrentmonitor.connectors.dflat import (
    DFLAT_CATALOG_API_URL,
    DFLAT_CATALOG_PAYLOAD,
    _dflat_headers,
    parse_dflat_catalog_response,
)
from myrentmonitor.connectors.erasmusplay import ERASMUSPLAY_COUNT_API_URL
from myrentmonitor.connectors.helphousing import (
    HELPHOUSING_SEARCH_API_URL,
    _helphousing_headers,
    build_helphousing_search_payload,
    parse_helphousing_response,
)
from myrentmonitor.connectors.homiii import HOMIII_API_URL
from myrentmonitor.connectors.inlife import (
    INLIFE_SEARCH_API_URL,
    _inlife_headers,
    parse_inlife_response,
)
from myrentmonitor.connectors.live4life import (
    LIVE4LIFE_CARDS_API_URL,
    _l4l_headers,
    parse_live4life_response,
)
from myrentmonitor.connectors.madrideasy import MADRIDEASY_SEARCH_API_URL
from myrentmonitor.connectors.muppy import (
    MUPPY_API_URL,
    _muppy_headers,
    parse_muppy_response,
)
from myrentmonitor.connectors.nestar import (
    NESTAR_FLATS_API_URL,
    _nestar_headers,
    build_nestar_search_payload,
    parse_nestar_response,
)
from myrentmonitor.connectors.testa import (
    TESTA_PROMOS_API_URL,
    _clean_html_text,
    _is_testa_madrid_promo,
    _testa_headers,
    parse_testa_response,
)
from myrentmonitor.connectors.vivenio import (
    VIVENIO_SEARCH_API_URL,
    _vivenio_headers,
    build_vivenio_search_form,
    parse_vivenio_search_html,
)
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
    """Probe public HTTP reachability for all twelve public rental connectors."""
    headers = _polite_headers(
        settings,
        "application/json,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    )
    results: list[CheckResult] = []

    with httpx.Client(timeout=15.0, follow_redirects=True, headers=headers) as client:
        # 1. Homiii public REST JSON API
        try:
            resp = client.get(HOMIII_API_URL)
            if resp.status_code == 200:
                payload = resp.json()
                count = len(payload) if isinstance(payload, list) else 0
                results.append(
                    CheckResult(
                        service="Conector Homiii",
                        status="ok",
                        detail=f"Accesible ({count} habitaciones activas en JSON)",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        service="Conector Homiii",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Homiii",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 2. Badi guest token bootstrap + JSON search API
        try:
            resp = client.get(_BADI_BOOTSTRAP_URL)
            if _is_blocked_response(resp.status_code, resp.text):
                results.append(
                    CheckResult(
                        service="Conector Badi",
                        status="warn",
                        detail=f"Bloqueo anti-bot detectado (HTTP {resp.status_code})",
                    )
                )
            elif resp.status_code != 200:
                results.append(
                    CheckResult(
                        service="Conector Badi",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
            else:
                guest_token, _ = extract_badi_guest_token(resp.text)
                if not guest_token:
                    results.append(
                        CheckResult(
                            service="Conector Badi",
                            status="warn",
                            detail="Página accesible pero sin token invitado en $REACTBASE_STATE",
                        )
                    )
                else:
                    api_resp = client.get(
                        _BADI_API_URL,
                        params=_MADRID_BOUNDS_PARAMS,
                        headers={
                            **_polite_headers(settings, "application/json"),
                            "Authorization": f"Bearer {guest_token}",
                        },
                    )
                    if api_resp.status_code == 200:
                        cards, _ = parse_badi_search_response(api_resp.json())
                        results.append(
                            CheckResult(
                                service="Conector Badi",
                                status="ok",
                                detail=f"API JSON accesible ({len(cards)} anuncios en 1ª página de Madrid)",
                            )
                        )
                    else:
                        results.append(
                            CheckResult(
                                service="Conector Badi",
                                status="warn",
                                detail=f"API JSON respondió HTTP {api_resp.status_code}",
                            )
                        )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Badi",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 3. MadridEasy JSON search API
        try:
            resp = client.get(
                MADRIDEASY_SEARCH_API_URL,
                params={"output": "json", "type[]": "AP,RM", "page": "1"},
                headers={
                    **_polite_headers(settings, "application/json, text/plain, */*"),
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            if resp.status_code == 200:
                payload = resp.json()
                paging = payload.get("paging") if isinstance(payload, dict) else {}
                total_count = paging.get("count") if isinstance(paging, dict) else None
                detail = (
                    f"API JSON accesible ({total_count} anuncios activos)"
                    if total_count is not None
                    else "API JSON accesible (HTTP 200)"
                )
                results.append(
                    CheckResult(
                        service="Conector MadridEasy",
                        status="ok",
                        detail=detail,
                    )
                )
            else:
                results.append(
                    CheckResult(
                        service="Conector MadridEasy",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector MadridEasy",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 4. Erasmus Play JSON search API
        try:
            resp = client.get(
                ERASMUSPLAY_COUNT_API_URL,
                params={"language": "es", "area": "madrid"},
                headers={
                    **_polite_headers(settings, "application/json, text/plain, */*"),
                    "Referer": "https://erasmusplay.com/es/search/madrid.html",
                },
            )
            if resp.status_code == 200:
                raw_text = resp.text.strip()
                detail = (
                    f"API JSON accesible ({raw_text} anuncios activos en Madrid)"
                    if raw_text.isdigit()
                    else "API JSON accesible (HTTP 200)"
                )
                results.append(
                    CheckResult(
                        service="Conector Erasmus Play",
                        status="ok",
                        detail=detail,
                    )
                )
            else:
                results.append(
                    CheckResult(
                        service="Conector Erasmus Play",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Erasmus Play",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 5. Aluni JSON search API
        try:
            resp = client.post(
                ALUNI_SEARCH_API_URL,
                json=build_aluni_search_payload(todas=False),
                headers={
                    **_polite_headers(settings, "application/json, text/plain, */*"),
                    "Referer": "https://www.aluni.net/es/buscar/madrid",
                },
            )
            if resp.status_code == 200:
                payload = resp.json()
                total_habs = (
                    payload.get("totalHabitaciones")
                    if isinstance(payload, dict)
                    else None
                )
                detail = (
                    f"API JSON accesible ({total_habs} habitaciones activas en Madrid)"
                    if isinstance(total_habs, int)
                    else "API JSON accesible (HTTP 200)"
                )
                results.append(
                    CheckResult(
                        service="Conector Aluni",
                        status="ok",
                        detail=detail,
                    )
                )
            else:
                results.append(
                    CheckResult(
                        service="Conector Aluni",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Aluni",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 6. Comunidad de Madrid (Vivienda Virtual Drupal AJAX JSON)
        try:
            resp = client.get(
                COMUNIDAD_MADRID_SEARCH_URL,
                params=COMUNIDAD_MADRID_AJAX_PARAMS,
                headers={
                    **_polite_headers(settings, "application/json, text/plain, */*"),
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            if resp.status_code == 200:
                items = parse_comunidad_madrid_ajax_response(resp.json())
                results.append(
                    CheckResult(
                        service="Conector Comunidad de Madrid",
                        status="ok",
                        detail=f"API JSON accesible ({len(items)} anuncios activos)",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        service="Conector Comunidad de Madrid",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Comunidad de Madrid",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 7. helpHousing JSON search API
        try:
            resp = client.post(
                HELPHOUSING_SEARCH_API_URL,
                json=build_helphousing_search_payload(),
                headers=_helphousing_headers(settings),
            )
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and isinstance(payload.get("results"), list):
                    listings = parse_helphousing_response(payload)
                    results.append(
                        CheckResult(
                            service="Conector helpHousing",
                            status="ok",
                            detail=f"API JSON accesible ({len(listings)} alojamientos activos en Madrid)",
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            service="Conector helpHousing",
                            status="warn",
                            detail="Respuesta JSON inesperada (sin lista 'results')",
                        )
                    )
            else:
                results.append(
                    CheckResult(
                        service="Conector helpHousing",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector helpHousing",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 8. Be Casa Apartments WordPress REST catalog API
        try:
            resp = client.get(
                BECASA_SUBVIVIENDA_API_URL,
                params={"per_page": 100, "lang": "es"},
                headers=_becasa_headers(settings),
            )
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, list):
                    results.append(
                        CheckResult(
                            service="Conector Be Casa",
                            status="ok",
                            detail=f"API JSON accesible ({len(payload)} subviviendas ES en catálogo)",
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            service="Conector Be Casa",
                            status="warn",
                            detail="Respuesta JSON inesperada (se esperaba lista)",
                        )
                    )
            else:
                results.append(
                    CheckResult(
                        service="Conector Be Casa",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Be Casa",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 9. Avalon JSON promotions API
        try:
            resp = client.get(
                AVALON_PROMOTIONS_API_URL,
                headers=_avalon_headers(settings, accept="application/json"),
            )
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                    madrid_promos = [
                        item
                        for item in payload["data"]
                        if isinstance(item, dict)
                        and _is_madrid_promotion(
                            item["_source"]
                            if isinstance(item.get("_source"), dict)
                            else item
                        )
                    ]
                    avail_listings = parse_avalon_response(payload)
                    results.append(
                        CheckResult(
                            service="Conector Avalon",
                            status="ok",
                            detail=(
                                f"API JSON accesible ({len(madrid_promos)} promociones en Madrid, "
                                f"{len(avail_listings)} tipologías disponibles)"
                            ),
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            service="Conector Avalon",
                            status="warn",
                            detail="Respuesta JSON inesperada (sin lista 'data')",
                        )
                    )
            else:
                results.append(
                    CheckResult(
                        service="Conector Avalon",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Avalon",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 10. Vivenio multipart search API
        try:
            resp = client.post(
                VIVENIO_SEARCH_API_URL,
                files=build_vivenio_search_form(id_province="28"),
                headers=_vivenio_headers(settings, accept="application/json, */*"),
            )
            if resp.status_code == 200:
                payload = resp.json()
                html_data = payload.get("data") if isinstance(payload, dict) else None
                if isinstance(html_data, str):
                    avail_buildings = parse_vivenio_search_html(html_data)
                    total_buildings = len(
                        BeautifulSoup(html_data, "html.parser").select(".miniCard")
                    )
                    results.append(
                        CheckResult(
                            service="Conector Vivenio",
                            status="ok",
                            detail=(
                                f"API accesible ({len(avail_buildings)} disponibles "
                                f"de {total_buildings} edificios en Madrid)"
                            ),
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            service="Conector Vivenio",
                            status="warn",
                            detail="Respuesta JSON inesperada (sin HTML 'data')",
                        )
                    )
            else:
                results.append(
                    CheckResult(
                        service="Conector Vivenio",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Vivenio",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 11. Testa Homes WordPress REST radar API
        try:
            resp = client.get(
                TESTA_PROMOS_API_URL,
                params={"per_page": 100},
                headers=_testa_headers(settings),
            )
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, list):
                    madrid_count = sum(
                        1
                        for item in payload
                        if isinstance(item, dict)
                        and _is_testa_madrid_promo(
                            item,
                            _clean_html_text(
                                item["acf"].get("promo_subtitle")
                                if isinstance(item.get("acf"), dict)
                                else ""
                            ),
                        )
                    )
                    active_listings = parse_testa_response(payload)
                    results.append(
                        CheckResult(
                            service="Conector Testa Homes",
                            status="ok",
                            detail=(
                                f"API JSON accesible ({madrid_count} promociones en Madrid, "
                                f"{len(active_listings)} disponibles)"
                            ),
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            service="Conector Testa Homes",
                            status="warn",
                            detail="Respuesta JSON inesperada (se esperaba lista)",
                        )
                    )
            else:
                results.append(
                    CheckResult(
                        service="Conector Testa Homes",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Testa Homes",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 12. Nestar Homes Next.js Algolia proxy radar API
        try:
            resp = client.post(
                NESTAR_FLATS_API_URL,
                json=build_nestar_search_payload(),
                headers=_nestar_headers(settings),
            )
            if resp.status_code == 200:
                payload = resp.json()
                hits = payload.get("hits") if isinstance(payload, dict) else None
                if isinstance(hits, list):
                    active_listings = parse_nestar_response(payload)
                    results.append(
                        CheckResult(
                            service="Conector Nestar Homes",
                            status="ok",
                            detail=(
                                f"API JSON accesible ({len(active_listings)} viviendas activas en Madrid, "
                                f"{len(hits)} hits)"
                            ),
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            service="Conector Nestar Homes",
                            status="warn",
                            detail="Respuesta JSON inesperada (sin lista 'hits')",
                        )
                    )
            else:
                results.append(
                    CheckResult(
                        service="Conector Nestar Homes",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Nestar Homes",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 13. Inlife Housing JSON search API
        try:
            resp = client.get(
                INLIFE_SEARCH_API_URL,
                params={
                    "city": "Madrid",
                    "budgetMax": "1600",
                    "numTenants": "1",
                    "sort": "recommended",
                    "type": "all",
                    "bounds": "MOBILE",
                    "page": "0",
                },
                headers=_inlife_headers(settings),
            )
            if resp.status_code == 200:
                items, total = parse_inlife_response(resp.json())
                results.append(
                    CheckResult(
                        service="Conector Inlife Housing",
                        status="ok",
                        detail=f"API JSON accesible ({total or len(items)} anuncios en Madrid)",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        service="Conector Inlife Housing",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Inlife Housing",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 14. Live4Life REST JSON API
        try:
            resp = client.get(
                LIVE4LIFE_CARDS_API_URL,
                params={"zone": "Madrid", "exclude": "IN", "media": "true", "page": "1"},
                headers=_l4l_headers(settings),
            )
            if resp.status_code == 200:
                items, _, total = parse_live4life_response(resp.json())
                results.append(
                    CheckResult(
                        service="Conector Live4Life",
                        status="ok",
                        detail=f"API JSON accesible ({total or len(items)} anuncios en Madrid)",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        service="Conector Live4Life",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Live4Life",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 15. Muppy Coliving Worker JSON API
        try:
            resp = client.get(
                MUPPY_API_URL,
                params={"city": "Madrid", "page": "1"},
                headers=_muppy_headers(settings),
            )
            if resp.status_code == 200:
                items, _, total = parse_muppy_response(resp.json())
                results.append(
                    CheckResult(
                        service="Conector Muppy",
                        status="ok",
                        detail=f"API JSON accesible ({total or len(items)} habitaciones en Madrid)",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        service="Conector Muppy",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector Muppy",
                    status="warn",
                    detail=f"No accesible ({_sanitize_error(exc)})",
                )
            )

        # 16. DFLAT Madrid ASMX JSON API
        try:
            resp = client.post(
                DFLAT_CATALOG_API_URL,
                json=DFLAT_CATALOG_PAYLOAD,
                headers=_dflat_headers(settings),
            )
            if resp.status_code == 200:
                items = parse_dflat_catalog_response(resp.json())
                results.append(
                    CheckResult(
                        service="Conector DFLAT Madrid",
                        status="ok",
                        detail=f"API JSON accesible ({len(items)} alojamientos en Madrid)",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        service="Conector DFLAT Madrid",
                        status="warn",
                        detail=f"Respuesta HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    service="Conector DFLAT Madrid",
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
        check_telegram(settings),
        check_overpass(settings),
    ]
    if include_public_scrapers:
        results.extend(check_public_connectors(settings))

    return results
