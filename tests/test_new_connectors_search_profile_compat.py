"""End-to-end offline compatibility tests for the 6 new connectors.

Verifies:
1. SNAPSHOT_CONNECTORS / get_enabled_connectors registration consistency (12 portals).
2. RawListing -> upsert_listing (no fingerprint collision for distinct units in same complex)
   -> evaluate_listing_heuristic -> matches_search_profile against `config/searches.yaml`
   and v2 SearchProfile filters across helphousing, becasa, avalon, vivenio, testa, nestar.
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from myrentmonitor.analysis.gemini_evaluator import (
    HEURISTIC_MODEL_NAME,
    evaluate_listing_heuristic,
)
from myrentmonitor.config import SearchProfile, Settings, load_searches
from myrentmonitor.connectors import (
    get_enabled_connectors,
    parse_avalon_promotion,
    parse_becasa_contratacion_item,
    parse_helphousing_item,
    parse_nestar_hit,
    parse_testa_promo_item,
    parse_vivenio_search_html,
)
from myrentmonitor.db import upsert_listing
from myrentmonitor.models import AIEvaluation, Listing, RawListing, TransitInfo
from myrentmonitor.notifications.dispatcher import matches_search_profile
from myrentmonitor.pipeline import SNAPSHOT_CONNECTORS

REPO_ROOT = Path(__file__).resolve().parent.parent


def _to_ai_eval(listing: Listing, transit: TransitInfo | None) -> AIEvaluation:
    opp = evaluate_listing_heuristic(listing, benchmark=None, transit=transit)
    return AIEvaluation(
        listing_id=listing.id,
        opportunity_score=opp.opportunity_score,
        is_seasonal=opp.is_seasonal,
        utilities_included=opp.utilities_included,
        agency_fee_mentioned=opp.agency_fee_mentioned,
        price_vs_zone_pct=opp.price_vs_zone_pct,
        pros=json.dumps(opp.pros, ensure_ascii=False),
        cons=json.dumps(opp.cons, ensure_ascii=False),
        summary=opp.summary,
        model_used=HEURISTIC_MODEL_NAME,
    )


def _persist_with_eval(
    db_session: Session,
    raw: RawListing,
    *,
    transit_score: int = 85,
) -> tuple[Listing, AIEvaluation, TransitInfo]:
    listing, is_new, _ = upsert_listing(db_session, raw)
    assert is_new is True
    db_session.flush()

    transit = TransitInfo(
        listing_id=listing.id,
        transit_score=transit_score,
        nearest_metro_name="Metro Test",
        nearest_metro_distance_m=200.0,
        summary="Metro a 2 min",
        source="heuristic",
    )
    ai_eval = _to_ai_eval(listing, transit)
    db_session.add(transit)
    db_session.add(ai_eval)
    db_session.flush()
    return listing, ai_eval, transit


def test_pipeline_snapshot_connectors_and_registry_match_16_sources() -> None:
    expected = {
        "homiii",
        "badi",
        "madrideasy",
        "erasmusplay",
        "aluni",
        "comunidad_madrid",
        "helphousing",
        "becasa",
        "avalon",
        "vivenio",
        "testa",
        "nestar",
        "inlife",
        "live4life",
        "muppy",
        "dflat",
    }
    assert set(SNAPSHOT_CONNECTORS) == expected
    assert {c.name for c in get_enabled_connectors(Settings(_env_file=None))} == expected


def test_same_building_distinct_units_do_not_collide_on_fingerprint(
    db_session: Session,
) -> None:
    # 1) Be Casa: two units in the same building with identical address/area/bedrooms/floor=None
    bc_a = parse_becasa_contratacion_item(
        {
            "id": 91001,
            "zona": "Madrid",
            "edificio": "Be Casa Alcobendas",
            "title": "Apartamento 1 dormitorio",
            "address": "Av. de Europa 12",
            "bedrooms": 1,
            "bathrooms": 1,
            "area_m2": 48.0,
            "floor": None,
            "price_long": 1050.0,
            "stay_label": "Larga estancia",
            "first_char_label": "Amueblado",
        }
    )
    bc_b = parse_becasa_contratacion_item(
        {
            "id": 91002,
            "zona": "Madrid",
            "edificio": "Be Casa Alcobendas",
            "title": "Apartamento 1 dormitorio",
            "address": "Av. de Europa 12",
            "bedrooms": 1,
            "bathrooms": 1,
            "area_m2": 48.0,
            "floor": None,
            "price_long": 1080.0,
            "stay_label": "Larga estancia",
            "first_char_label": "Amueblado",
        }
    )
    assert bc_a is not None and bc_b is not None
    l_bc_a, new_a, _ = upsert_listing(db_session, bc_a)
    l_bc_b, new_b, _ = upsert_listing(db_session, bc_b)
    assert new_a is True and new_b is True
    assert l_bc_a.id != l_bc_b.id

    # 2) Avalon: two typologies in the same promotion with size_sqm=None
    av_items = parse_avalon_promotion(
        {
            "_id": "promotion_promotionpage__555",
            "_source": {
                "pk": 555,
                "title": "Avalon Tetuan",
                "state": "Madrid",
                "city": "Madrid",
                "address": "Calle de Bravo Murillo 200",
                "is_promotion_available_filter": True,
                "typologies": [
                    {"sf_id": "ST1", "rooms": "Studio", "availability": 2, "min_price_available": 920},
                    {"sf_id": "1D1", "rooms": "1D", "availability": 2, "min_price_available": 1090},
                ],
            },
        }
    )
    assert len(av_items) == 2
    l_av_a, new_av_a, _ = upsert_listing(db_session, av_items[0])
    l_av_b, new_av_b, _ = upsert_listing(db_session, av_items[1])
    assert new_av_a is True and new_av_b is True
    assert l_av_a.id != l_av_b.id

    # 3) helpHousing: two rooms in the exact same flat
    hh_a = parse_helphousing_item(
        {
            "id": 88001,
            "code": "HH-88001",
            "name": "Habitación A en Tetuán",
            "type": "room",
            "city": "hm-madrid",
            "price_rental": 550,
            "flat_expenses": "0",
            "flat_floor": "2",
            "flat_area": "Cuatro Caminos",
            "flat_address": "Calle de Alvarado 15, Madrid",
            "room_size": "12",
            "rooms_in_flat": 3,
            "available_item": True,
        }
    )
    hh_b = parse_helphousing_item(
        {
            "id": 88002,
            "code": "HH-88002",
            "name": "Habitación B en Tetuán",
            "type": "room",
            "city": "hm-madrid",
            "price_rental": 560,
            "flat_expenses": "0",
            "flat_floor": "2",
            "flat_area": "Cuatro Caminos",
            "flat_address": "Calle de Alvarado 15, Madrid",
            "room_size": "12",
            "rooms_in_flat": 3,
            "available_item": True,
        }
    )
    assert hh_a is not None and hh_b is not None
    l_hh_a, new_hh_a, _ = upsert_listing(db_session, hh_a)
    l_hh_b, new_hh_b, _ = upsert_listing(db_session, hh_b)
    assert new_hh_a is True and new_hh_b is True
    assert l_hh_a.id != l_hh_b.id

    # 4) Nestar: two units in the same building
    ns_base = {
        "tipoDeUsoDescription": "Vivienda",
        "ventaAlquiler": "ALQUILER",
        "isDisponible": "X",
        "codigoEstadoOcuacion": "02",
        "codigoProvincia": "28",
        "provincia": "Madrid",
        "ciudad": "Getafe",
        "STREET": "Calle Madrid",
        "houseNumber1": "10",
        "nombreAmigableUA": "B-P2",
        "habitaciones": 1,
        "banos": 1,
        "metrosUtiles": 50.0,
        "importeRecibofinal": 950.0,
    }
    ns_a = parse_nestar_hit({**ns_base, "codigoUnidadAlquiler": "UA/GET/01"})
    ns_b = parse_nestar_hit({**ns_base, "codigoUnidadAlquiler": "UA/GET/02"})
    assert ns_a is not None and ns_b is not None
    l_ns_a, new_ns_a, _ = upsert_listing(db_session, ns_a)
    l_ns_b, new_ns_b, _ = upsert_listing(db_session, ns_b)
    assert new_ns_a is True and new_ns_b is True
    assert l_ns_a.id != l_ns_b.id

    db_session.commit()
    total_rows = len(db_session.scalars(select(Listing)).all())
    assert total_rows == 8


def test_new_connectors_match_real_searches_yaml_profiles_and_v2_filters(
    db_session: Session,
) -> None:
    cfg = load_searches(REPO_ROOT / "config" / "searches.yaml")
    profiles = {p.id: p for p in cfg.searches}
    p_rooms = profiles["madrid_centro_rooms"]
    p_cap_studios = profiles["madrid_capital_studios_1br"]
    p_surr = profiles["madrid_surroundings_1br_2br"]

    # --- 1. helpHousing room in Tetuan -> matches madrid_centro_rooms ---
    hh_room_raw = parse_helphousing_item(
        {
            "id": 60101,
            "code": "HH-TET-60101",
            "name": "Habitación luminosa en Cuatro Caminos",
            "type": "room",
            "city": "hm-madrid",
            "price_rental": 560,
            "flat_expenses": "0",
            "flat_area": "Cuatro Caminos",
            "flat_address": "Calle de Raimundo Fernández Villaverde 12, Madrid",
            "room_size": "15",
            "rooms_in_flat": 3,
            "flat_services": ["Elevator"],
            "room_services": ["Private bathroom", "Furnished", "Terrace"],
            "room_descriptions": {
                "es_ES": "Habitación exterior recién reformada con baño privado y ascensor, sin comisión."
            },
            "available_item": True,
        }
    )
    assert hh_room_raw is not None
    hh_listing, hh_eval, hh_transit = _persist_with_eval(db_session, hh_room_raw, transit_score=85)
    assert hh_eval.utilities_included is True
    assert hh_eval.is_seasonal is False
    assert matches_search_profile(hh_listing, hh_eval, hh_transit, p_rooms) is True
    assert matches_search_profile(hh_listing, hh_eval, hh_transit, p_cap_studios) is False

    # Seasonal helpHousing room must be rejected by exclude_seasonal=True
    hh_seasonal_raw = parse_helphousing_item(
        {
            "id": 60102,
            "code": "HH-TET-60102",
            "name": "Habitación en Malasaña - alquiler de temporada",
            "type": "room",
            "city": "hm-madrid",
            "price_rental": 540,
            "flat_expenses": "0",
            "flat_area": "Malasaña",
            "flat_address": "Calle de San Bernardo 40, Madrid",
            "room_size": "14",
            "rooms_in_flat": 2,
            "room_descriptions": {"es_ES": "Estancia temporal máximo 6 meses para estudiantes."},
            "available_item": True,
        }
    )
    assert hh_seasonal_raw is not None
    hh_s_listing, hh_s_eval, hh_s_transit = _persist_with_eval(db_session, hh_seasonal_raw)
    assert hh_s_eval.is_seasonal is True
    assert matches_search_profile(hh_s_listing, hh_s_eval, hh_s_transit, p_rooms) is False

    # --- 2. Be Casa Alcobendas 1BR -> matches madrid_surroundings_1br_2br ---
    bc_alcobendas_raw = parse_becasa_contratacion_item(
        {
            "id": 60201,
            "zona": "Madrid",
            "edificio": "Be Casa Alcobendas",
            "title": "Apartamento 1 dormitorio exterior y luminoso con ascensor",
            "slug": "alcobendas-1br-terraza",
            "address": "Avenida de Europa 12",
            "bedrooms": 1,
            "bathrooms": 1,
            "area_m2": 52.0,
            "price_long": 990.0,
            "stay_label": "Larga estancia, sin comisión",
            "first_char_label": "Amueblado y a estrenar",
        }
    )
    assert bc_alcobendas_raw is not None
    bc_listing, bc_eval, bc_transit = _persist_with_eval(db_session, bc_alcobendas_raw)
    assert matches_search_profile(bc_listing, bc_eval, bc_transit, p_surr) is True
    assert matches_search_profile(bc_listing, bc_eval, bc_transit, p_cap_studios) is False

    # --- 3. Avalon central 1BR (Arganzuela) -> matches madrid_capital_studios_1br ---
    av_raw_list = parse_avalon_promotion(
        {
            "_id": "promotion_promotionpage__603",
            "_source": {
                "pk": 603,
                "title": "Avalon Méndez Álvaro",
                "state": "Madrid",
                "city": "Madrid",
                "address": "Calle de Méndez Álvaro 50, Arganzuela",
                "is_promotion_available_filter": True,
                "promotion_features_filter": ["elevator", "terrace"],
                "discount_message": "Vivienda exterior luminosa a estrenar sin comisión de agencia.",
                "typologies": [
                    {
                        "sf_id": "A1D",
                        "rooms": "1D",
                        "availability": 2,
                        "min_price_available": 1050,
                        "size_sqm": 52.0,
                    }
                ],
            },
        }
    )
    assert len(av_raw_list) == 1
    av_listing, av_eval, av_transit = _persist_with_eval(db_session, av_raw_list[0])
    assert matches_search_profile(av_listing, av_eval, av_transit, p_cap_studios) is True

    # --- 4. Vivenio central Studio (Arganzuela / Méndez Álvaro) -> matches madrid_capital_studios_1br ---
    vv_list = parse_vivenio_search_html(
        """
        <div class='miniCard'>
          <a href='/edificio/mendez-alvaro-1'>Vivenio Méndez Álvaro</a>
          <span class='miniCard__status'>Disponible</span>
          <span class='miniCard__locality'>Madrid ciudad (Méndez Álvaro)</span>
          <span class='miniCard__price'>desde 980€</span>
          <p>Estudios exteriores a estrenar de 40 m2 con ascensor y terraza, sin comisión.</p>
        </div>
        """
    )
    assert len(vv_list) == 1
    vv_listing, vv_eval, vv_transit = _persist_with_eval(db_session, vv_list[0])
    assert matches_search_profile(vv_listing, vv_eval, vv_transit, p_cap_studios) is True

    # --- 5. Testa Getafe 2BR -> matches madrid_surroundings_1br_2br ---
    ts_raw = parse_testa_promo_item(
        {
            "id": 60501,
            "link": "https://www.testahomes.com/promociones/getafe-centro/",
            "localizaciones": [20],
            "class_list": ["localizaciones-madrid", "localizaciones-getafe"],
            "title": {"rendered": "Getafe Residencial"},
            "content": {
                "rendered": (
                    "<p>Piso exterior y luminoso a estrenar de 2 habitaciones y 1 baño de 74 m² "
                    "sin comisión de agencia.</p>"
                )
            },
            "excerpt": {"rendered": ""},
            "acf": {
                "promo_disponible": True,
                "promo_subtitle": "Getafe, Madrid",
                "promo_precio": "1.020",
                "promo_amueblada": True,
                "promo_calidades_new": {"calidades_ascensor": True, "calidades_terraza": True},
            },
        }
    )
    assert ts_raw is not None
    ts_listing, ts_eval, ts_transit = _persist_with_eval(db_session, ts_raw)
    assert matches_search_profile(ts_listing, ts_eval, ts_transit, p_surr) is True

    # --- 6. Nestar central 1BR (Chamberí) & Leganés 2BR -> match yaml profiles ---
    ns_chamberi_raw = parse_nestar_hit(
        {
            "codigoUnidadAlquiler": "UA/28010/01",
            "tipoDeUsoDescription": "Vivienda",
            "ventaAlquiler": "ALQUILER",
            "isDisponible": "X",
            "codigoEstadoOcuacion": "02",
            "codigoProvincia": "28",
            "provincia": "Madrid",
            "ciudad": "Madrid",
            "tipoZona": {"infoAdicional": "Chamberí"},
            "STREET": "Calle de Santa Engracia",
            "houseNumber1": "50",
            "habitaciones": 1,
            "banos": 1,
            "metrosUtiles": 52.0,
            "importeRecibofinal": 1120.0,
            "hasAmueblado": "Si",
            "hasTerrazas": "Si",
            "caracteristicas": ["AZ06", "AV08"],
            "informacionGeneral": {
                "argumentario": "Vivienda exterior luminosa y reformada sin comisión de agencia"
            },
        }
    )
    assert ns_chamberi_raw is not None
    ns_listing, ns_eval, ns_transit = _persist_with_eval(db_session, ns_chamberi_raw)
    assert matches_search_profile(ns_listing, ns_eval, ns_transit, p_cap_studios) is True

    # --- 7. Verify v2 SearchProfile filters (living_arrangement, max_roommates, etc.) ---
    v2_shared_strict = SearchProfile(
        id="v2_shared_strict",
        name="V2 Shared Strict",
        zones=["Tetuan"],
        property_types=["room"],
        min_price=400,
        max_price=650,
        min_sqm=10,
        min_opportunity_score=50,
        min_transit_score=50,
        living_arrangement="shared",
        max_roommates=3,
        private_bathroom_only=True,
        terrace_only=True,
        elevator_only=True,
        furnished_only=True,
        exclude_seasonal=True,
        utilities_included_only=True,
    )
    assert matches_search_profile(hh_listing, hh_eval, hh_transit, v2_shared_strict) is True
    # Fail max_roommates=2 (hh_listing has max_roommates=3)
    assert (
        matches_search_profile(
            hh_listing,
            hh_eval,
            hh_transit,
            v2_shared_strict.model_copy(update={"max_roommates": 2}),
        )
        is False
    )
    # Fail living_arrangement="entire_place" on shared room
    assert (
        matches_search_profile(
            hh_listing,
            hh_eval,
            hh_transit,
            v2_shared_strict.model_copy(update={"living_arrangement": "entire_place"}),
        )
        is False
    )

    v2_entire_strict = SearchProfile(
        id="v2_entire_strict",
        name="V2 Entire Strict",
        zones=["Chamberi"],
        property_types=["1br"],
        min_price=800,
        max_price=1200,
        min_sqm=40,
        min_opportunity_score=50,
        min_transit_score=50,
        living_arrangement="entire_place",
        private_bathroom_only=True,
        terrace_only=True,
        elevator_only=True,
        furnished_only=True,
        exclude_seasonal=True,
    )
    assert matches_search_profile(ns_listing, ns_eval, ns_transit, v2_entire_strict) is True
    # Fail utilities_included_only=True when Nestar listing does not claim utilities included
    assert (
        matches_search_profile(
            ns_listing,
            ns_eval,
            ns_transit,
            v2_entire_strict.model_copy(update={"utilities_included_only": True}),
        )
        is False
    )
    # Fail living_arrangement="shared" on entire_place
    assert (
        matches_search_profile(
            ns_listing,
            ns_eval,
            ns_transit,
            v2_entire_strict.model_copy(update={"living_arrangement": "shared"}),
        )
        is False
    )
