"""Data ingestion connectors for MyRentMonitor (16 public portals + Mock)."""

from myrentmonitor.connectors.aluni import (
    ALUNI_SEARCH_API_URL,
    AluniConnector,
    build_aluni_search_payload,
    parse_aluni_item,
    parse_aluni_response,
)
from myrentmonitor.connectors.avalon import (
    AVALON_PROMOTIONS_API_URL,
    AvalonConnector,
    enrich_avalon_listing_from_detail_html,
    parse_avalon_promotion,
    parse_avalon_response,
)
from myrentmonitor.connectors.badi import (
    BadiConnector,
    extract_badi_guest_token,
    parse_badi_room_detail,
    parse_badi_search_card,
    parse_badi_search_response,
)
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_rental_attributes,
    get_enabled_connectors,
    normalize_image_urls,
    normalize_property_type,
)
from myrentmonitor.connectors.becasa import (
    BECASA_CONTRATACION_URL_TEMPLATE,
    BECASA_SUBVIVIENDA_API_URL,
    BeCasaConnector,
    is_becasa_madrid_zone,
    parse_becasa_contratacion_item,
)
from myrentmonitor.connectors.comunidad_madrid import (
    COMUNIDAD_MADRID_SEARCH_URL,
    ComunidadMadridConnector,
    enrich_comunidad_madrid_listing_from_node_json,
    parse_comunidad_madrid_ajax_response,
)
from myrentmonitor.connectors.dflat import (
    DFLAT_CATALOG_API_URL,
    DflatConnector,
    parse_dflat_catalog_response,
    parse_dflat_item,
)
from myrentmonitor.connectors.erasmusplay import (
    ERASMUSPLAY_COUNT_API_URL,
    ERASMUSPLAY_LIST_API_URL,
    ErasmusPlayConnector,
    parse_erasmusplay_item,
    parse_erasmusplay_response,
)
from myrentmonitor.connectors.helphousing import (
    HELPHOUSING_SEARCH_API_URL,
    HelpHousingConnector,
    build_helphousing_search_payload,
    parse_helphousing_item,
    parse_helphousing_response,
)
from myrentmonitor.connectors.homiii import (
    HomiiiConnector,
    parse_homiii_json,
)
from myrentmonitor.connectors.inlife import (
    INLIFE_SEARCH_API_URL,
    InlifeConnector,
    parse_inlife_hit,
    parse_inlife_response,
)
from myrentmonitor.connectors.live4life import (
    LIVE4LIFE_CARDS_API_URL,
    Live4LifeConnector,
    parse_live4life_item,
    parse_live4life_response,
)
from myrentmonitor.connectors.madrideasy import (
    MadridEasyConnector,
    parse_madrideasy_detail_html,
    parse_madrideasy_search_response,
)
from myrentmonitor.connectors.mock_connector import MockMadridConnector
from myrentmonitor.connectors.muppy import (
    MUPPY_API_URL,
    MuppyConnector,
    parse_muppy_response,
)
from myrentmonitor.connectors.nestar import (
    NESTAR_FLATS_API_URL,
    NestarHomesConnector,
    build_nestar_listing_url,
    build_nestar_search_payload,
    parse_nestar_hit,
    parse_nestar_response,
)
from myrentmonitor.connectors.testa import (
    TESTA_PROMOS_API_URL,
    TestaHomesConnector,
    parse_testa_promo_item,
    parse_testa_response,
)
from myrentmonitor.connectors.vivenio import (
    VIVENIO_SEARCH_API_URL,
    VivenioConnector,
    build_vivenio_search_form,
    enrich_vivenio_listing_from_detail_html,
    parse_vivenio_search_html,
)

__all__ = [
    "ALUNI_SEARCH_API_URL",
    "AVALON_PROMOTIONS_API_URL",
    "AluniConnector",
    "AvalonConnector",
    "BECASA_CONTRATACION_URL_TEMPLATE",
    "BECASA_SUBVIVIENDA_API_URL",
    "BadiConnector",
    "BaseConnector",
    "BeCasaConnector",
    "COMUNIDAD_MADRID_SEARCH_URL",
    "ComunidadMadridConnector",
    "DFLAT_CATALOG_API_URL",
    "DflatConnector",
    "ERASMUSPLAY_COUNT_API_URL",
    "ERASMUSPLAY_LIST_API_URL",
    "ErasmusPlayConnector",
    "HELPHOUSING_SEARCH_API_URL",
    "HelpHousingConnector",
    "HomiiiConnector",
    "INLIFE_SEARCH_API_URL",
    "InlifeConnector",
    "LIVE4LIFE_CARDS_API_URL",
    "Live4LifeConnector",
    "MUPPY_API_URL",
    "MadridEasyConnector",
    "MockMadridConnector",
    "MuppyConnector",
    "NESTAR_FLATS_API_URL",
    "NestarHomesConnector",
    "TESTA_PROMOS_API_URL",
    "TestaHomesConnector",
    "VIVENIO_SEARCH_API_URL",
    "VivenioConnector",
    "build_aluni_search_payload",
    "build_helphousing_search_payload",
    "build_nestar_listing_url",
    "build_nestar_search_payload",
    "build_vivenio_search_form",
    "enrich_avalon_listing_from_detail_html",
    "enrich_comunidad_madrid_listing_from_node_json",
    "enrich_vivenio_listing_from_detail_html",
    "extract_badi_guest_token",
    "extract_rental_attributes",
    "get_enabled_connectors",
    "is_becasa_madrid_zone",
    "normalize_image_urls",
    "normalize_property_type",
    "parse_aluni_item",
    "parse_aluni_response",
    "parse_avalon_promotion",
    "parse_avalon_response",
    "parse_badi_room_detail",
    "parse_badi_search_card",
    "parse_badi_search_response",
    "parse_becasa_contratacion_item",
    "parse_comunidad_madrid_ajax_response",
    "parse_dflat_catalog_response",
    "parse_dflat_item",
    "parse_erasmusplay_item",
    "parse_erasmusplay_response",
    "parse_helphousing_item",
    "parse_helphousing_response",
    "parse_homiii_json",
    "parse_inlife_hit",
    "parse_inlife_response",
    "parse_live4life_item",
    "parse_live4life_response",
    "parse_madrideasy_detail_html",
    "parse_madrideasy_search_response",
    "parse_muppy_response",
    "parse_nestar_hit",
    "parse_nestar_response",
    "parse_testa_promo_item",
    "parse_testa_response",
    "parse_vivenio_search_html",
]
