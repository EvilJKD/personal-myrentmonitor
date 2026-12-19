"""Offline unit tests for `myrentmonitor.doctor` diagnostic checks."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx

from myrentmonitor.config import Settings
from myrentmonitor.db import init_db
from myrentmonitor.doctor import (
    check_database,
    check_gemini,
    check_public_connectors,
    check_supabase_auth,
    check_telegram,
    run_doctor_checks,
)


def test_check_database_ok(tmp_path: Path) -> None:
    db_file = tmp_path / "doctor_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = init_db(db_url)
    engine.dispose()

    settings = Settings(database_url=db_url)
    res = check_database(settings)
    assert res.status == "ok"
    assert "sqlite" in res.detail
    assert "tablas" in res.detail


def test_optional_checks_return_skipped_when_unset(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{(tmp_path / 'empty.db').as_posix()}",
    )

    assert check_supabase_auth(settings).status == "skipped"
    assert check_gemini(settings).status == "skipped"
    assert check_telegram(settings).status == "skipped"


def test_check_supabase_auth_ok_and_unauthorized() -> None:
    settings = Settings(
        _env_file=None,
        supabase_url="https://demo-proj.supabase.co",
        supabase_anon_key="sb_publishable_secret_value",
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://demo-proj.supabase.co/auth/v1/settings").mock(
            return_value=httpx.Response(200, json={"external": {"email": True}})
        )
        ok_res = check_supabase_auth(settings)
        assert ok_res.status == "ok"

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://demo-proj.supabase.co/auth/v1/settings").mock(
            return_value=httpx.Response(401, json={"message": "Invalid API key"})
        )
        fail_res = check_supabase_auth(settings)
        assert fail_res.status == "fail"
        assert "401" in fail_res.detail
        assert "sb_publishable_secret_value" not in fail_res.detail


def test_check_telegram_ok_and_no_token_leak_on_fail() -> None:
    secret_token = "9988776655:AAFakeSecretTelegramTokenValue"
    settings = Settings(
        _env_file=None,
        telegram_bot_token=secret_token,
        telegram_chat_id="12345",
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.get(f"https://api.telegram.org/bot{secret_token}/getMe").mock(
            return_value=httpx.Response(
                200,
                json={"ok": True, "result": {"id": 1, "username": "myrent_bot"}},
            )
        )
        ok_res = check_telegram(settings)
        assert ok_res.status == "ok"
        assert "@myrent_bot" in ok_res.detail
        assert secret_token not in ok_res.detail

    with respx.mock(assert_all_called=True) as mock:
        mock.get(f"https://api.telegram.org/bot{secret_token}/getMe").mock(
            return_value=httpx.Response(401, json={"ok": False})
        )
        fail_res = check_telegram(settings)
        assert fail_res.status == "fail"
        assert secret_token not in fail_res.detail


def _mock_new_six_connectors_ok(mock: respx.MockRouter) -> dict[str, respx.Route]:
    """Register default 200 OK respx routes for connectors #7-#12."""
    hh_route = mock.post("https://www.helphousing.com/api/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "id": 101,
                        "code": "HH-101",
                        "name": "Habitación en Malasaña",
                        "type": "room",
                        "city": "hm-madrid",
                        "price_rental": 550,
                        "flat_area": "Malasaña",
                        "flat_address": "Calle Pez 12, Madrid",
                        "available_item": True,
                    },
                    {
                        "id": 102,
                        "code": "HH-102",
                        "name": "Habitación en Barcelona",
                        "type": "room",
                        "city": "hb-barcelona",
                        "price_rental": 500,
                        "available_item": True,
                    },
                ]
            },
        )
    )
    bc_route = mock.get(
        "https://www.becasaapartments.com/wp-json/wp/v2/subvivienda",
        params={"per_page": "100", "lang": "es"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {"id": 5001, "slug": "alcobendas-studio-1", "lang": "es"},
                {"id": 5002, "slug": "valdebebas-1br-2", "lang": "es"},
            ],
        )
    )
    av_route = mock.get("https://www.vivetuavalon.com/promotions/").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "_id": "42",
                        "_source": {
                            "pk": "42",
                            "title": "Avalon Valdebebas",
                            "content_type": ["promotion.PromotionPage", "wagtailcore.Page"],
                            "promotion_promotionpage__promotion_state_filter": "Madrid",
                            "promotion_promotionpage__promotion_city_filter": "Madrid (Valdebebas)",
                            "promotion_promotionpage__promotion_municipality": "Madrid",
                            "promotion_promotionpage__is_promotion_available_filter": True,
                            "promotion_promotionpage__min_price_available": 1050,
                            "promotion_promotionpage__typology_availability_and_rooms_filter": [
                                {"sf_id": "T1", "rooms": "1D", "availability": 2}
                            ],
                        },
                    },
                    {
                        "_id": "99",
                        "_source": {
                            "pk": "99",
                            "title": "Alovera",
                            "content_type": ["planvive.Municipality", "wagtailcore.Page"],
                            "planvive_municipality__promotion_state_filter": "Guadalajara",
                            "planvive_municipality__promotion_city_filter": "Alovera",
                            "planvive_municipality__promotion_municipality": "Alovera",
                            "planvive_municipality__is_promotion_available_filter": True,
                            "planvive_municipality__min_price_available": 800,
                            "planvive_municipality__typology_availability_and_rooms_filter": [],
                        },
                    },
                ]
            },
        )
    )
    vv_route = mock.post("https://www.vivenio.com/api/getSearchResults.php").mock(
        return_value=httpx.Response(
            200,
            json={
                "result": True,
                "data": (
                    "<div class='miniCard'>"
                    "<a href='/edificio/vallecas-1'>Vallecas I</a>"
                    "<span class='miniCard__status'>Disponible</span>"
                    "<span class='miniCard__locality'>Madrid ciudad (Villa de Vallecas)</span>"
                    "<span class='miniCard__price'>desde 980€</span>"
                    "<p>1 y 2 dormitorios</p>"
                    "</div>"
                    "<div class='miniCard'>"
                    "<a href='/edificio/getafe-2'>Getafe II</a>"
                    "<span class='miniCard__status'>No disponible</span>"
                    "<span class='miniCard__price'>desde 900€</span>"
                    "</div>"
                ),
            },
        )
    )
    ts_route = mock.get(
        "https://www.testahomes.com/wp-json/wp/v2/promo",
        params={"per_page": "100"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": 301,
                    "localizaciones": [20],
                    "class_list": ["localizaciones-madrid"],
                    "acf": {"promo_disponible": False, "promo_subtitle": "Madrid"},
                },
                {
                    "id": 302,
                    "localizaciones": [25],
                    "class_list": ["localizaciones-madrid-capital"],
                    "acf": {"promo_disponible": False, "promo_subtitle": "Madrid Capital"},
                },
            ],
        )
    )
    ns_route = mock.post("https://www.nestarhomes.es/api/flats").mock(
        return_value=httpx.Response(
            200,
            json={"hits": [], "nbHits": 0, "nbPages": 0},
        )
    )
    return {
        "helphousing": hh_route,
        "becasa": bc_route,
        "avalon": av_route,
        "vivenio": vv_route,
        "testa": ts_route,
        "nestar": ns_route,
    }


def _mock_round2_four_connectors_ok(mock: respx.MockRouter) -> None:
    mock.get("https://www.inlifehousing.com/api/map/query").mock(
        return_value=httpx.Response(200, json={"total": 2080, "hits": []})
    )
    mock.get("https://live4life.com/api/v1/property/cards/").mock(
        return_value=httpx.Response(200, json={"count": 731, "next": None, "results": []})
    )
    mock.get("https://muppy-proxy.muppy.workers.dev").mock(
        return_value=httpx.Response(
            200, json={"meta": {"total_count": 187}, "homes": [], "rooms": []}
        )
    )
    mock.post("https://www.dflatmadrid.com/WebService.asmx/Catalog").mock(
        return_value=httpx.Response(
            200,
            json={
                "d": '{"Catalog":[{"lodging_id":"1610","city":"Madrid","region":"Retiro","headline":"Piso 1 hab","minimum_monthly_rate":"1150.00","number_of_rooms":"1","surface":"45"}]}'
            },
        )
    )


def test_check_public_connectors_ok_and_antibot_warn() -> None:
    settings = Settings(_env_file=None)

    cm_ajax_payload = [
        {
            "command": "settings",
            "settings": {
                "facets": {
                    "map": {
                        "results": [[40.40, -3.60], [40.31, -3.72]],
                        "items": {
                            "parent_id": ["40908", "47004"],
                            "price": ["489", "1590"],
                            "characteristic": ["", ""],
                            "address": ["Madrid, España", "Getafe, Madrid"],
                            "path": ["", ""],
                            "type": ["Habitación individual (en piso compartido)", "Pisos"],
                        },
                    }
                }
            },
        }
    ]

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://homiii.com/wp-json/homiii/v1/habitaciones_ver").mock(
            return_value=httpx.Response(200, json=[{"id": "1"}, {"id": "2"}])
        )
        mock.get("https://badi.com/es/s/Madrid--Espa%C3%B1a").mock(
            return_value=httpx.Response(403, text="Attention Required! | Cloudflare")
        )
        mock.get("https://madrideasy.com/es/search").mock(
            return_value=httpx.Response(200, json={"paging": {"count": 624}})
        )
        mock.get("https://erasmusplay.com/proxy/back/v1/accommodations/count").mock(
            return_value=httpx.Response(200, text="28534")
        )
        mock.post("https://www.aluni.net/es/buscador/crear-consulta").mock(
            return_value=httpx.Response(200, json={"totalHabitaciones": 3578})
        )
        mock.get(
            "https://www.comunidad.madrid/info/universidades/alojamiento-estudiantes-universitarios",
            params={"_wrapper_format": "drupal_ajax"},
        ).mock(return_value=httpx.Response(200, json=cm_ajax_payload))
        new_routes = _mock_new_six_connectors_ok(mock)
        _mock_round2_four_connectors_ok(mock)

        results = {r.service: r for r in check_public_connectors(settings)}

    assert len(results) == 16
    assert results["Conector Homiii"].status == "ok"
    assert "2 habitaciones" in results["Conector Homiii"].detail
    assert results["Conector Badi"].status == "warn"
    assert "anti-bot" in results["Conector Badi"].detail.lower()
    assert results["Conector MadridEasy"].status == "ok"
    assert "624 anuncios" in results["Conector MadridEasy"].detail
    assert results["Conector Erasmus Play"].status == "ok"
    assert "28534 anuncios" in results["Conector Erasmus Play"].detail
    assert results["Conector Aluni"].status == "ok"
    assert "3578 habitaciones" in results["Conector Aluni"].detail
    assert results["Conector Comunidad de Madrid"].status == "ok"
    assert "API JSON accesible (2 anuncios" in results["Conector Comunidad de Madrid"].detail

    assert results["Conector helpHousing"].status == "ok"
    assert "1 alojamientos activos en Madrid" in results["Conector helpHousing"].detail
    assert new_routes["helphousing"].calls[0].request.content == b'{"city":"madrid"}'

    assert results["Conector Be Casa"].status == "ok"
    assert "2 subviviendas ES" in results["Conector Be Casa"].detail

    assert results["Conector Avalon"].status == "ok"
    assert "1 promociones en Madrid, 1 tipologías disponibles" in results["Conector Avalon"].detail

    assert results["Conector Vivenio"].status == "ok"
    assert "1 disponibles de 2 edificios en Madrid" in results["Conector Vivenio"].detail
    vv_body = new_routes["vivenio"].calls[0].request.content
    assert b'name="idProvince"' in vv_body
    assert b"filename=" not in vv_body

    # Radar connectors remain status="ok" even with 0 active/available units
    assert results["Conector Testa Homes"].status == "ok"
    assert "2 promociones en Madrid, 0 disponibles" in results["Conector Testa Homes"].detail

    assert results["Conector Nestar Homes"].status == "ok"
    assert "0 viviendas activas en Madrid, 0 hits" in results["Conector Nestar Homes"].detail
    assert results["Conector Inlife Housing"].status == "ok"
    assert "2080 anuncios" in results["Conector Inlife Housing"].detail
    assert results["Conector Live4Life"].status == "ok"
    assert "731 anuncios" in results["Conector Live4Life"].detail
    assert results["Conector Muppy"].status == "ok"
    assert "187 habitaciones" in results["Conector Muppy"].detail
    assert results["Conector DFLAT Madrid"].status == "ok"
    assert "1 alojamientos" in results["Conector DFLAT Madrid"].detail


def test_check_public_connectors_badi_json_ok() -> None:
    settings = Settings(_env_file=None)
    bootstrap_html = (
        '<script>window.$REACTBASE_STATE = {"Auth":{"access_token":"tok_ok"}};</script>'
    )
    badi_payload = {
        "data": {
            "results": [
                {
                    "type": "room_card",
                    "attributes": {
                        "room_id": 1001,
                        "marker": {"lat": 40.42, "lng": -3.70, "label": {"content": "650 €"}},
                        "headline": {"content": "Habitación en Sol"},
                        "subheading": {"content": "HABITACIÓN PRIVADA · 2 COMPAÑEROS DE PISO"},
                    },
                }
            ]
        }
    }

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://homiii.com/wp-json/homiii/v1/habitaciones_ver").mock(
            return_value=httpx.Response(200, json=[{"id": "1"}])
        )
        mock.get("https://badi.com/es/s/Madrid--Espa%C3%B1a").mock(
            return_value=httpx.Response(200, text=bootstrap_html)
        )
        mock.get("https://api.badiapp.com/v1/application/search/rooms").mock(
            return_value=httpx.Response(200, json=badi_payload)
        )
        mock.get("https://madrideasy.com/es/search").mock(
            return_value=httpx.Response(200, json={"paging": {"count": 10}})
        )
        mock.get("https://erasmusplay.com/proxy/back/v1/accommodations/count").mock(
            return_value=httpx.Response(200, text="1234")
        )
        mock.post("https://www.aluni.net/es/buscador/crear-consulta").mock(
            return_value=httpx.Response(200, json={"totalHabitaciones": 900})
        )
        mock.get(
            "https://www.comunidad.madrid/info/universidades/alojamiento-estudiantes-universitarios",
            params={"_wrapper_format": "drupal_ajax"},
        ).mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "command": "settings",
                        "settings": {
                            "facets": {
                                "map": {
                                    "results": [[40.40, -3.60]],
                                    "items": {
                                        "parent_id": ["40908"],
                                        "price": ["489"],
                                        "characteristic": [""],
                                        "address": ["Madrid"],
                                        "path": [""],
                                        "type": ["Habitación individual (en piso compartido)"],
                                    },
                                }
                            }
                        },
                    }
                ],
            )
        )
        _mock_new_six_connectors_ok(mock)
        _mock_round2_four_connectors_ok(mock)

        results = {r.service: r for r in check_public_connectors(settings)}

    assert len(results) == 16
    assert results["Conector Badi"].status == "ok"
    assert "1 anuncios" in results["Conector Badi"].detail
    assert results["Conector Erasmus Play"].status == "ok"
    assert results["Conector Aluni"].status == "ok"
    assert results["Conector Comunidad de Madrid"].status == "ok"
    assert results["Conector helpHousing"].status == "ok"
    assert results["Conector Be Casa"].status == "ok"
    assert results["Conector Avalon"].status == "ok"
    assert results["Conector Vivenio"].status == "ok"
    assert results["Conector Testa Homes"].status == "ok"
    assert results["Conector Nestar Homes"].status == "ok"


def test_check_public_connectors_new_connector_warns_on_errors_and_bad_shapes() -> None:
    settings = Settings(_env_file=None)

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://homiii.com/wp-json/homiii/v1/habitaciones_ver").mock(
            return_value=httpx.Response(500)
        )
        mock.get("https://badi.com/es/s/Madrid--Espa%C3%B1a").mock(
            return_value=httpx.Response(503)
        )
        mock.get("https://madrideasy.com/es/search").mock(
            return_value=httpx.Response(502)
        )
        mock.get("https://erasmusplay.com/proxy/back/v1/accommodations/count").mock(
            return_value=httpx.Response(500)
        )
        mock.post("https://www.aluni.net/es/buscador/crear-consulta").mock(
            return_value=httpx.Response(500)
        )
        mock.get(
            "https://www.comunidad.madrid/info/universidades/alojamiento-estudiantes-universitarios",
            params={"_wrapper_format": "drupal_ajax"},
        ).mock(return_value=httpx.Response(500))

        # Unexpected shapes / HTTP errors for #7-#12
        mock.post("https://www.helphousing.com/api/search").mock(
            return_value=httpx.Response(200, json={"unexpected": True})
        )
        mock.get(
            "https://www.becasaapartments.com/wp-json/wp/v2/subvivienda",
            params={"per_page": "100", "lang": "es"},
        ).mock(return_value=httpx.Response(200, json={"not": "a list"}))
        mock.get("https://www.vivetuavalon.com/promotions/").mock(
            return_value=httpx.Response(429)
        )
        mock.post("https://www.vivenio.com/api/getSearchResults.php").mock(
            return_value=httpx.Response(500)
        )
        mock.get(
            "https://www.testahomes.com/wp-json/wp/v2/promo",
            params={"per_page": "100"},
        ).mock(return_value=httpx.Response(404))
        mock.post("https://www.nestarhomes.es/api/flats").mock(
            return_value=httpx.Response(200, json={"message": "error"})
        )
        mock.get("https://www.inlifehousing.com/api/map/query").mock(
            return_value=httpx.Response(500)
        )
        mock.get("https://live4life.com/api/v1/property/cards/").mock(
            return_value=httpx.Response(503)
        )
        mock.get("https://muppy-proxy.muppy.workers.dev").mock(
            return_value=httpx.Response(502)
        )
        mock.post("https://www.dflatmadrid.com/WebService.asmx/Catalog").mock(
            return_value=httpx.Response(500)
        )

        results = {r.service: r for r in check_public_connectors(settings)}

    assert len(results) == 16
    for service in (
        "Conector helpHousing",
        "Conector Be Casa",
        "Conector Avalon",
        "Conector Vivenio",
        "Conector Testa Homes",
        "Conector Nestar Homes",
        "Conector Inlife Housing",
        "Conector Live4Life",
        "Conector Muppy",
        "Conector DFLAT Madrid",
    ):
        assert results[service].status == "warn"
    assert "sin lista 'results'" in results["Conector helpHousing"].detail
    assert "se esperaba lista" in results["Conector Be Casa"].detail
    assert "HTTP 429" in results["Conector Avalon"].detail
    assert "HTTP 500" in results["Conector Vivenio"].detail
    assert "HTTP 404" in results["Conector Testa Homes"].detail
    assert "sin lista 'hits'" in results["Conector Nestar Homes"].detail


def test_run_doctor_checks_without_public_scrapers(tmp_path: Path) -> None:
    db_file = tmp_path / "doctor_full.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    init_db(db_url).dispose()

    settings = Settings(
        _env_file=None,
        database_url=db_url,
        overpass_url="https://overpass-api.de/api/interpreter",
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://overpass-api.de/api/status").mock(
            return_value=httpx.Response(200, text="Connected as: 123")
        )
        results = run_doctor_checks(settings, include_public_scrapers=False)

    assert len(results) == 5
    by_service = {r.service: r for r in results}
    assert by_service["Base de datos"].status == "ok"
    assert by_service["Overpass API (Transporte)"].status == "ok"
    assert by_service["Google Gemini"].status == "skipped"
