"""Offline unit tests for the Comunidad de Madrid Vivienda Virtual connector."""

from __future__ import annotations

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import get_enabled_connectors
from myrentmonitor.connectors.comunidad_madrid import (
    COMUNIDAD_MADRID_SEARCH_URL,
    ComunidadMadridConnector,
    enrich_comunidad_madrid_listing_from_node_json,
    parse_comunidad_madrid_search_html,
)


def _sample_search_html(
    cards_html: str,
    *,
    total_count: int = 340,
    has_next: bool = True,
) -> str:
    next_html = (
        '<li class="pager__item pager__item--next"><a href="?page=1" rel="next">Siguiente ›</a></li>'
        if has_next
        else ""
    )
    return f"""
    <html>
      <body>
        <div class="view-rent-home">
          <div class="view-header">
            <h2>Resultados de la búsqueda</h2>
            <div class="summary-result d-sm-none d-md-block">
              <p>Mostrando 1 - 30 de {total_count}</p>
            </div>
          </div>
          <div class="view-content">
            {cards_html}
          </div>
          <nav class="pager-nav text-center">
            <ul class="pagination js-pager__items">
              <li class="pager__item is-active active"><a href="?page=0" aria-current="page">1</a></li>
              {next_html}
            </ul>
          </nav>
        </div>
      </body>
    </html>
    """


def _room_card_html(
    *,
    nid: int = 40908,
    place_type: str = "Habitación individual (en piso compartido)",
    address: str = "C. del Lago Iseo, Vicálvaro, 28032 Madrid, España",
    price: str = "489 €",
    zone: str = "Madrid (Vicálvaro)",
    sqm: str = "11 ㎡",
    elevator_html: str = '<span class="no-elevator"> sin ascensor</span>',
    description: str = "Habitación amueblada con cama individual y escritorio.",
    img_src: str = "/info/docs/styles/buscador_viviendas/public/2026-11/HABITACION%201.jpg",
) -> str:
    return f"""
    <div class="col-sm-12 col-md-12 col-lg-12 views-row">
      <div class="views-field views-field-nothing">
        <span class="field-content">
          <a href="/info/node/{nid}">
            <div class="col-md-4 col-sm-12">
              <img loading="lazy" src="{img_src}" width="360" height="246" alt="Habitación" class="img-responsive">
            </div>
            <div class="col-md-8 col-sm-12">
              <p class="place-to-stay">
                <span class="place-to-stay-type">{place_type}</span>
                <span class="middle-point"> · </span>
              </p>
              <h3 class="place-to-stay-address">{address}</h3>
              <p class="price"><span class="money">{price}</span><span class="month"> /mes</span></p>
              <b>{zone} </b>
              <p class="description"><span class="square-meters">{sqm}</span>{elevator_html}</p>
              <div class="description">{description}</div>
            </div>
          </a>
        </span>
      </div>
    </div>
    """


def test_parse_search_html_rooms_and_pisos() -> None:
    room_card = _room_card_html()
    piso_card = _room_card_html(
        nid=47004,
        place_type="Pisos",
        address="C. de la Artillería, 6, 28903 Getafe, Madrid, España",
        price="1590 €",
        zone="Getafe",
        sqm="70 ㎡",
        elevator_html='<span class="has-elevator"> con ascensor</span>',
        description="",
        img_src="/info/docs/styles/buscador_viviendas/public/2026-12/1000148260.jpg",
    )
    html = _sample_search_html(room_card + piso_card, total_count=340, has_next=True)

    listings, has_next, total_count = parse_comunidad_madrid_search_html(html)

    assert has_next is True
    assert total_count == 340
    assert len(listings) == 2

    room, piso = listings
    assert room.external_id == "40908"
    assert room.source == "comunidad_madrid"
    assert room.property_type == "room"
    assert room.is_shared is True
    assert room.price == 489.0
    assert room.size_sqm == 11.0
    assert room.has_elevator is False
    assert room.is_furnished is True
    assert room.zone == "Vicalvaro"
    assert room.municipality == "Madrid"
    assert room.image_urls == [
        "https://www.comunidad.madrid/info/docs/styles/buscador_viviendas/public/2026-11/HABITACION%201.jpg"
    ]

    assert piso.external_id == "47004"
    assert piso.property_type == "other"
    assert piso.is_shared is False
    assert piso.price == 1590.0
    assert piso.size_sqm == 70.0
    assert piso.has_elevator is True
    assert piso.zone == "Getafe"
    assert piso.municipality == "Getafe"


def test_parse_search_html_disambiguates_duplicate_nid() -> None:
    card_1 = _room_card_html(nid=50001, price="450 €", sqm="10 ㎡")
    card_2 = _room_card_html(nid=50001, price="520 €", sqm="14 ㎡")
    html = _sample_search_html(card_1 + card_2, total_count=2, has_next=False)

    counts: dict[str, int] = {}
    listings, has_next, total_count = parse_comunidad_madrid_search_html(
        html, nid_counts=counts
    )

    assert has_next is False
    assert total_count == 2
    assert [item.external_id for item in listings] == ["50001", "50001_2"]
    assert [item.price for item in listings] == [450.0, 520.0]


def test_enrich_listing_from_node_json_room_and_piso() -> None:
    html = _sample_search_html(
        _room_card_html(nid=40908, price="489 €", sqm="11 ㎡")
        + _room_card_html(
            nid=47004,
            place_type="Pisos",
            address="C. de la Artillería, 6, 28903 Getafe, Madrid, España",
            price="1050 €",
            zone="Getafe",
            sqm="55 ㎡",
        ),
        total_count=2,
        has_next=False,
    )
    room_raw, piso_raw = parse_comunidad_madrid_search_html(html)[0]

    room_json = {
        "nid": [{"value": 40908}],
        "path": [{"alias": "/universidades/alojamiento-estudiantes-universitarios/vivienda/40908"}],
        "field_location": [{"lat": 40.40194, "lon": -3.603195}],
        "field_rooms_numbre": [{"value": 3}],
        "field_house_square_meter": [{"value": 70}],
        "field_elevator": [{"value": False}],
        "field_air_conditioner": [{"value": True}],
        "field_bills": [{"value": "agua"}, {"value": "wifi"}],
        "field_subway": [{"value": "San Cipriano"}],
        "field_train": [{"value": "Puerta de Arganda"}],
        "field_bus": [],
        "field_notes": [{"value": "Piso luminoso con baño privado y terraza."}],
        "field_images": [{"target_id": 123, "url": "/info/file/123"}],
    }
    piso_json = {
        "nid": [{"value": 47004}],
        "path": [{"alias": "/info/universidades/alojamiento-estudiantes-universitarios/vivienda/47004"}],
        "field_location": [{"lat": 40.319133, "lon": -3.725429}],
        "field_rooms_numbre": [{"value": 2}],
        "field_house_square_meter": [{"value": 70}],
        "field_elevator": [{"value": True}],
        "field_bills": [{"value": "comunidad"}],
        "field_subway": [{"value": "Juan de la Cierva"}],
        "field_train": [{"value": "Cercanías Las Margaritas-Universidad"}],
        "field_bus": [{"value": "441"}],
        "field_notes": [{"value": "Piso recién amueblado con balcón."}],
        "field_images": [{"target_id": 34789, "url": "/info/file/34789"}],
    }

    room = enrich_comunidad_madrid_listing_from_node_json(room_raw, room_json)
    assert (
        room.url
        == "https://www.comunidad.madrid/info/universidades/alojamiento-estudiantes-universitarios/vivienda/40908"
    )
    assert room.latitude == 40.40194
    assert room.longitude == -3.603195
    assert room.property_type == "room"
    assert room.rooms == 1
    assert room.size_sqm == 11.0  # room sqm preserved instead of house 70 sqm
    assert room.max_roommates == 3
    assert room.has_private_bathroom is True
    assert room.has_terrace is True
    assert "Gastos incluidos: agua, wifi." in room.description
    assert "Metro cercano: San Cipriano" in room.description
    assert "Cercanías: Puerta de Arganda" in room.description
    assert "aire acondicionado" in room.description
    assert all("/info/file/" not in u for u in room.image_urls)
    assert len(room.image_urls) == 1

    piso = enrich_comunidad_madrid_listing_from_node_json(piso_raw, piso_json)
    assert (
        piso.url
        == "https://www.comunidad.madrid/info/universidades/alojamiento-estudiantes-universitarios/vivienda/47004"
    )
    assert piso.property_type == "2br"
    assert piso.rooms == 2
    assert piso.size_sqm == 55.0
    assert piso.has_elevator is True
    assert piso.has_terrace is True
    assert piso.is_furnished is True


def test_connector_fetch_filters_caches_node_json_and_handles_errors() -> None:
    connector = ComunidadMadridConnector(max_pages=3, max_detail_fetches=10)
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True
    assert any(
        isinstance(c, ComunidadMadridConnector)
        for c in get_enabled_connectors(settings)
    )

    page_0_html = _sample_search_html(
        _room_card_html(
            nid=40908,
            address="Calle de Alcalá 10, Centro, Madrid",
            price="550 €",
            zone="Madrid (Centro)",
            sqm="12 ㎡",
            elevator_html="<span> con ascensor</span>",
        )
        + _room_card_html(
            nid=40908,
            address="Calle de Alcalá 10, Centro, Madrid",
            price="590 €",
            zone="Madrid (Centro)",
            sqm="14 ㎡",
            elevator_html="<span> con ascensor</span>",
        )
        + _room_card_html(
            nid=47004,
            place_type="Pisos",
            address="C. de la Artillería, 6, 28903 Getafe",
            price="950 €",
            zone="Getafe",
            sqm="55 ㎡",
            elevator_html="<span> con ascensor</span>",
        )
        + _room_card_html(
            nid=99999,
            address="Calle de Toledo 5, Centro, Madrid",
            price="980 €",
            zone="Madrid (Centro)",
            sqm="12 ㎡",
        ),
        total_count=4,
        has_next=False,
    )

    profile_rooms = SearchProfile(
        id="centro_rooms",
        name="Habitaciones Centro",
        enabled=True,
        zones=["Centro"],
        property_types=["room"],
        min_price=400,
        max_price=650,
        min_sqm=10,
        living_arrangement="shared",
        max_roommates=3,
        private_bathroom_only=True,
        terrace_only=True,
        elevator_only=True,
        furnished_only=True,
    )
    profile_getafe = SearchProfile(
        id="getafe_2br",
        name="Getafe 2br",
        enabled=True,
        zones=["Getafe"],
        property_types=["1br", "2br"],
        min_price=700,
        max_price=1150,
        min_sqm=45,
        living_arrangement="entire_place",
    )

    with respx.mock(assert_all_called=True) as mock:
        search_route = mock.get(COMUNIDAD_MADRID_SEARCH_URL).mock(
            return_value=httpx.Response(200, text=page_0_html)
        )
        node_40908_route = mock.get("https://www.comunidad.madrid/info/node/40908").mock(
            return_value=httpx.Response(
                200,
                json={
                    "field_location": [{"lat": 40.42, "lon": -3.70}],
                    "field_rooms_numbre": [{"value": 3}],
                    "field_elevator": [{"value": True}],
                    "field_notes": [{"value": "Habitación amueblada con baño privado y terraza."}],
                },
            )
        )
        node_47004_route = mock.get("https://www.comunidad.madrid/info/node/47004").mock(
            return_value=httpx.Response(
                200,
                json={
                    "field_location": [{"lat": 40.31, "lon": -3.72}],
                    "field_rooms_numbre": [{"value": 2}],
                    "field_elevator": [{"value": True}],
                    "field_notes": [{"value": "Piso de 2 dormitorios en Getafe."}],
                },
            )
        )

        results = connector.fetch([profile_rooms, profile_getafe], settings)

    assert search_route.call_count == 1
    # Two room cards share nid 40908, so node JSON should only be requested once.
    assert node_40908_route.call_count == 1
    assert node_47004_route.call_count == 1
    # nid 99999 (980 EUR room) is pre-filtered out and never fetched as JSON.
    assert len(results) == 3
    assert {r.external_id for r in results} == {"40908", "40908_2", "47004"}


def test_connector_handles_search_http_error_and_disabled_profiles() -> None:
    connector = ComunidadMadridConnector()
    settings = Settings(_env_file=None)

    disabled = SearchProfile(id="off", name="Off", enabled=False)
    assert connector.fetch([disabled], settings) == []

    with respx.mock(assert_all_called=True) as mock:
        mock.get(COMUNIDAD_MADRID_SEARCH_URL).mock(
            return_value=httpx.Response(503, text="Service Unavailable")
        )
        assert connector.fetch([], settings) == []
