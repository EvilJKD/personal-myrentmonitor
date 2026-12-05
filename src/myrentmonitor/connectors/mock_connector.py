"""Realistic mock connector for Madrid and surrounding municipalities."""

from __future__ import annotations

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import BaseConnector
from myrentmonitor.models import RawListing

_UNSPLASH_PARAMS = "auto=format&fit=crop&w=900&q=80"

# Curated Unsplash interior photography for demo carousels
_IMG_LIVING_1 = f"https://images.unsplash.com/photo-1502672260266-1c1ef2d93688?{_UNSPLASH_PARAMS}"
_IMG_LIVING_2 = f"https://images.unsplash.com/photo-1522708323590-d24dbb6b0267?{_UNSPLASH_PARAMS}"
_IMG_LIVING_3 = f"https://images.unsplash.com/photo-1560448204-e02f11c3d0e2?{_UNSPLASH_PARAMS}"
_IMG_LIVING_4 = f"https://images.unsplash.com/photo-1493809842364-78817add7ffb?{_UNSPLASH_PARAMS}"
_IMG_LIVING_5 = f"https://images.unsplash.com/photo-1554995207-c18c203602cb?{_UNSPLASH_PARAMS}"
_IMG_LIVING_6 = f"https://images.unsplash.com/photo-1586023492125-27b2c045efd7?{_UNSPLASH_PARAMS}"
_IMG_BEDROOM_1 = f"https://images.unsplash.com/photo-1540518614846-7eded433c457?{_UNSPLASH_PARAMS}"
_IMG_BEDROOM_2 = f"https://images.unsplash.com/photo-1505693416388-ac5ce068fe85?{_UNSPLASH_PARAMS}"
_IMG_BEDROOM_3 = f"https://images.unsplash.com/photo-1560185007-cde436f6a4d0?{_UNSPLASH_PARAMS}"
_IMG_BEDROOM_4 = f"https://images.unsplash.com/photo-1616594039964-ae9021a400a0?{_UNSPLASH_PARAMS}"
_IMG_BEDROOM_5 = f"https://images.unsplash.com/photo-1595526114035-0d45ed16cfbf?{_UNSPLASH_PARAMS}"
_IMG_KITCHEN_1 = f"https://images.unsplash.com/photo-1556911220-bff31c812dba?{_UNSPLASH_PARAMS}"
_IMG_KITCHEN_2 = f"https://images.unsplash.com/photo-1556909114-f6e7ad7d3136?{_UNSPLASH_PARAMS}"
_IMG_KITCHEN_3 = f"https://images.unsplash.com/photo-1565183928294-7063f23ce0f8?{_UNSPLASH_PARAMS}"
_IMG_BATH_1 = f"https://images.unsplash.com/photo-1552321554-5fefe8c9ef14?{_UNSPLASH_PARAMS}"
_IMG_BATH_2 = f"https://images.unsplash.com/photo-1584622650111-993a426fbf0a?{_UNSPLASH_PARAMS}"
_IMG_TERRACE_1 = f"https://images.unsplash.com/photo-1600585154340-be6161a56a0c?{_UNSPLASH_PARAMS}"
_IMG_TERRACE_2 = f"https://images.unsplash.com/photo-1600566753376-12c8ab7fb75b?{_UNSPLASH_PARAMS}"
_IMG_TERRACE_3 = f"https://images.unsplash.com/photo-1512917774080-9991f1c4c750?{_UNSPLASH_PARAMS}"
_IMG_STUDIO_1 = f"https://images.unsplash.com/photo-1536376072261-38c75010e6c9?{_UNSPLASH_PARAMS}"
_IMG_STUDIO_2 = f"https://images.unsplash.com/photo-1484154218962-a197022b5858?{_UNSPLASH_PARAMS}"


def _build_mock_listings() -> list[RawListing]:
    """Return 18 realistic Madrid & surroundings rental listings for testing."""
    return [
        # --- Centro (2) ---
        RawListing(
            external_id="mock-centro-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-habitacion/madrid/centro/",
            title="Habitación luminosa en piso compartido junto a Metro Tribunal",
            description=(
                "Habitación individual exterior en piso tranquilo de 3 habitaciones en Malasaña. "
                "Gastos incluidos (luz, agua, calefacción y fibra 600Mb). Contrato de larga estancia, "
                "sin comisión de agencia, trato directo con propietario."
            ),
            property_type="room",
            zone="Centro",
            municipality="Madrid",
            address="Calle de San Vicente Ferrer 34",
            latitude=40.4258,
            longitude=-3.7043,
            price=520.0,
            size_sqm=14.0,
            rooms=1,
            bathrooms=1,
            floor="3",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_BEDROOM_1, _IMG_LIVING_1, _IMG_KITCHEN_1, _IMG_BATH_1],
            is_shared=True,
            max_roommates=3,
            has_private_bathroom=False,
            has_terrace=False,
        ),
        RawListing(
            external_id="mock-centro-02",
            source="mock_madrid",
            url="https://www.fotocasa.es/es/alquiler/viviendas/madrid-capital/centro/l",
            title="Estudio reformado en Lavapiés - Alquiler de temporada",
            description=(
                "Acogedor estudio amueblado a 2 minutos de Metro Lavapiés. "
                "Alquiler de temporada mínimo 3 meses, máximo 11 meses. "
                "Honorarios de agencia: 1 mensualidad + IVA a cargo del inquilino. "
                "Suministros aparte."
            ),
            property_type="studio",
            zone="Centro",
            municipality="Madrid",
            address="Calle de Argumosa 18",
            latitude=40.4086,
            longitude=-3.7002,
            price=1050.0,
            size_sqm=34.0,
            rooms=0,
            bathrooms=1,
            floor="2",
            has_elevator=False,
            is_furnished=True,
            image_urls=[_IMG_STUDIO_1, _IMG_KITCHEN_2, _IMG_BATH_2],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        # --- Chamberi (2) ---
        RawListing(
            external_id="mock-chamberi-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-habitacion/madrid/chamberi/",
            title="Habitación amplia con balcón en Chamberí - Gastos incluidos",
            description=(
                "Oportunidad en calle Ponzano, a 150m de Metro Ríos Rosas y Alonso Cano. "
                "Habitación de 16 m2 con cama doble y escritorio. Todos los gastos incluidos "
                "en el precio. Sin honorarios de agencia. Larga estancia."
            ),
            property_type="room",
            zone="Chamberi",
            municipality="Madrid",
            address="Calle de Ponzano 42",
            latitude=40.4408,
            longitude=-3.6991,
            price=490.0,
            size_sqm=16.0,
            rooms=1,
            bathrooms=2,
            floor="4",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_BEDROOM_2, _IMG_TERRACE_1, _IMG_LIVING_2, _IMG_KITCHEN_3],
            is_shared=True,
            max_roommates=2,
            has_private_bathroom=False,
            has_terrace=True,
        ),
        RawListing(
            external_id="mock-chamberi-02",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-viviendas/madrid/chamberi/",
            title="Piso de 1 habitación en Trafalgar junto a Metro Bilbao",
            description=(
                "Luminoso apartamento de 1 dormitorio independiente, salón-comedor y cocina equipada. "
                "Calefacción central incluida en la renta. Finca clásica con ascensor y portero. "
                "Contrato habitual de vivienda, sin gastos de agencia."
            ),
            property_type="1br",
            zone="Chamberi",
            municipality="Madrid",
            address="Calle de Luchana 21",
            latitude=40.4302,
            longitude=-3.7014,
            price=1120.0,
            size_sqm=48.0,
            rooms=1,
            bathrooms=1,
            floor="5",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_LIVING_3, _IMG_BEDROOM_3, _IMG_KITCHEN_1, _IMG_BATH_1],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        # --- Arganzuela (2) ---
        RawListing(
            external_id="mock-arganzuela-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-viviendas/madrid/arganzuela/",
            title="Piso recién reformado de 1 habitación en Delicias - Chollo",
            description=(
                "Excelente piso de 52 m2 junto a Metro y Cercanías Delicias. Recién reformado, "
                "aire acondicionado, cocina equipada, comunidad incluida y sin comisión de agencia. "
                "Propietario particular busca inquilino estable para larga temporada."
            ),
            property_type="1br",
            zone="Arganzuela",
            municipality="Madrid",
            address="Paseo de las Delicias 68",
            latitude=40.4001,
            longitude=-3.6939,
            price=890.0,
            size_sqm=52.0,
            rooms=1,
            bathrooms=1,
            floor="3",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_LIVING_4, _IMG_BEDROOM_4, _IMG_KITCHEN_2, _IMG_BATH_2],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        RawListing(
            external_id="mock-arganzuela-02",
            source="mock_madrid",
            url="https://www.fotocasa.es/es/alquiler/habitaciones/madrid-capital/arganzuela/l",
            title="Habitación exterior en Legazpi cerca de Matadero",
            description=(
                "Habitación luminosa con armario empotrado en urbanización con piscina. "
                "A 4 minutos de Metro Legazpi (L3 y L6). Gastos aproximados 45 EUR/mes aparte."
            ),
            property_type="room",
            zone="Arganzuela",
            municipality="Madrid",
            address="Paseo de la Chopera 15",
            latitude=40.3932,
            longitude=-3.6968,
            price=560.0,
            size_sqm=13.0,
            rooms=1,
            bathrooms=2,
            floor="6",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_BEDROOM_5, _IMG_LIVING_5, _IMG_KITCHEN_3],
            is_shared=True,
            max_roommates=3,
            has_private_bathroom=False,
            has_terrace=False,
        ),
        # --- Tetuan (2) ---
        RawListing(
            external_id="mock-tetuan-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-viviendas/madrid/tetuan/",
            title="Estudio moderno junto a Metro Estrecho y Cuatro Caminos",
            description=(
                "Estudio muy bien aprovechado de 36 m2, recién pintado y con electrodomésticos nuevos. "
                "A 3 minutos de Metro Estrecho (L1) y varias líneas de autobús EMT. "
                "Larga estancia, 1 mes de fianza, sin comisión de agencia."
            ),
            property_type="studio",
            zone="Tetuan",
            municipality="Madrid",
            address="Calle de Bravo Murillo 195",
            latitude=40.4534,
            longitude=-3.7025,
            price=820.0,
            size_sqm=36.0,
            rooms=0,
            bathrooms=1,
            floor="2",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_STUDIO_2, _IMG_LIVING_6, _IMG_BATH_1],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        RawListing(
            external_id="mock-tetuan-02",
            source="mock_madrid",
            url="https://www.pisos.com/alquiler/habitaciones-madrid_capital_tetuan/",
            title="Habitación en piso reformado en Cuatro Caminos",
            description=(
                "Habitación con cama de 135cm en piso compartido de 4 habitaciones. "
                "Internet y limpieza semanal de zonas comunes incluidos. Muy cerca de Metro Cuatro Caminos."
            ),
            property_type="room",
            zone="Tetuan",
            municipality="Madrid",
            address="Calle de Raimundo Fernández Villaverde 12",
            latitude=40.4469,
            longitude=-3.7029,
            price=540.0,
            size_sqm=12.0,
            rooms=1,
            bathrooms=2,
            floor="1",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_BEDROOM_3, _IMG_KITCHEN_1, _IMG_LIVING_2],
            is_shared=True,
            max_roommates=4,
            has_private_bathroom=False,
            has_terrace=False,
        ),
        # --- Retiro (2) ---
        RawListing(
            external_id="mock-retiro-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-viviendas/madrid/retiro/",
            title="Apartamento de 1 habitación en Ibiza a 5 min del Parque del Retiro",
            description=(
                "Precioso piso de 1 dormitorio en calle tranquila de Ibiza. "
                "A 200m de Metro Ibiza (L9) y Sainz de Baranda. Calefacción individual de gas natural. "
                "Directo de propiedad, sin honorarios."
            ),
            property_type="1br",
            zone="Retiro",
            municipality="Madrid",
            address="Calle de Narváez 45",
            latitude=40.4184,
            longitude=-3.6756,
            price=1150.0,
            size_sqm=46.0,
            rooms=1,
            bathrooms=1,
            floor="4",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_LIVING_1, _IMG_BEDROOM_2, _IMG_KITCHEN_3, _IMG_BATH_2],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        RawListing(
            external_id="mock-retiro-02",
            source="mock_madrid",
            url="https://www.fotocasa.es/es/alquiler/habitaciones/madrid-capital/retiro/l",
            title="Habitación en Pacífico con baño privado",
            description=(
                "Habitación grande con baño en suite junto a Metro Pacífico (L1 y L6) y Cercanías Méndez Álvaro. "
                "Gastos de agua y wifi incluidos."
            ),
            property_type="room",
            zone="Retiro",
            municipality="Madrid",
            address="Avenida de la Ciudad de Barcelona 88",
            latitude=40.4026,
            longitude=-3.6751,
            price=610.0,
            size_sqm=15.0,
            rooms=1,
            bathrooms=1,
            floor="3",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_BEDROOM_4, _IMG_BATH_1, _IMG_KITCHEN_2, _IMG_LIVING_5],
            is_shared=True,
            max_roommates=2,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        # --- Salamanca (1) ---
        RawListing(
            external_id="mock-salamanca-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-viviendas/madrid/barrio-de-salamanca/",
            title="Estudio de lujo en Goya - Estancia temporal ejecutivos",
            description=(
                "Estudio reformado de diseño en el corazón de Salamanca. "
                "Solo estancia temporal de 1 a 10 meses para estudiantes o desplazados. "
                "Comisión de agencia de 1 mes + IVA. Suministros incluidos hasta 100 EUR."
            ),
            property_type="studio",
            zone="Salamanca",
            municipality="Madrid",
            address="Calle de Goya 62",
            latitude=40.4247,
            longitude=-3.6789,
            price=1390.0,
            size_sqm=35.0,
            rooms=0,
            bathrooms=1,
            floor="6",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_LIVING_6, _IMG_STUDIO_1, _IMG_BATH_2, _IMG_KITCHEN_1],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        # --- Getafe (2) ---
        RawListing(
            external_id="mock-getafe-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-viviendas/getafe-madrid/",
            title="Piso de 2 habitaciones junto a Getafe Central (Cercanías C4 y MetroSur)",
            description=(
                "Gran oportunidad en Getafe Centro: piso de 68 m2 con 2 dormitorios, terraza acristalada "
                "y ascensor. A 3 minutos andando de estación Getafe Central (20 min a Sol en Cercanías). "
                "Alquiler de larga duración, sin comisión de agencia."
            ),
            property_type="2br",
            zone="Getafe",
            municipality="Getafe",
            address="Calle Madrid 54",
            latitude=40.3089,
            longitude=-3.7327,
            price=820.0,
            size_sqm=68.0,
            rooms=2,
            bathrooms=1,
            floor="3",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_LIVING_2, _IMG_TERRACE_2, _IMG_BEDROOM_1, _IMG_KITCHEN_2],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=True,
        ),
        RawListing(
            external_id="mock-getafe-02",
            source="mock_madrid",
            url="https://www.pisos.com/alquiler/pisos-getafe/",
            title="Apartamento de 1 habitación en Juan de la Cierva",
            description=(
                "Apartamento luminoso de 50 m2 cerca de Metro Juan de la Cierva y Universidad Carlos III. "
                "Plaza de garaje incluida en el precio. Comunidad incluida."
            ),
            property_type="1br",
            zone="Getafe",
            municipality="Getafe",
            address="Avenida de España 26",
            latitude=40.3121,
            longitude=-3.7235,
            price=780.0,
            size_sqm=50.0,
            rooms=1,
            bathrooms=1,
            floor="2",
            has_elevator=True,
            is_furnished=False,
            image_urls=[_IMG_LIVING_5, _IMG_BEDROOM_3, _IMG_KITCHEN_3],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        # --- Leganes (2) ---
        RawListing(
            external_id="mock-leganes-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-viviendas/leganes-madrid/",
            title="Piso de 2 habitaciones en Leganés Centro con ascensor",
            description=(
                "Piso exterior de 72 m2 muy bien comunicado con Cercanías Leganés (C5) y MetroSur Casa del Reloj. "
                "Cocina amueblada con electrodomésticos, calefacción individual. Trato directo propietario."
            ),
            property_type="2br",
            zone="Leganes",
            municipality="Leganes",
            address="Avenida de Fuenlabrada 40",
            latitude=40.3282,
            longitude=-3.7635,
            price=870.0,
            size_sqm=72.0,
            rooms=2,
            bathrooms=1,
            floor="4",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_LIVING_3, _IMG_BEDROOM_5, _IMG_KITCHEN_1, _IMG_BATH_1],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        RawListing(
            external_id="mock-leganes-02",
            source="mock_madrid",
            url="https://www.fotocasa.es/es/alquiler/viviendas/leganes/todas-las-zonas/l",
            title="Estudio reformado en Zarzaquemada cerca de Cercanías",
            description=(
                "Estudio luminoso recién reformado de 38 m2 a 5 minutos de estación de Cercanías Zarzaquemada "
                "y Metro Julián Besteiro. Bajo exterior con patio comunitario."
            ),
            property_type="studio",
            zone="Leganes",
            municipality="Leganes",
            address="Calle de la Rioja 14",
            latitude=40.3366,
            longitude=-3.7524,
            price=710.0,
            size_sqm=38.0,
            rooms=0,
            bathrooms=1,
            floor="Bajo",
            has_elevator=False,
            is_furnished=True,
            image_urls=[_IMG_STUDIO_2, _IMG_TERRACE_3, _IMG_BATH_2],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=True,
        ),
        # --- Pozuelo de Alarcon (2) ---
        RawListing(
            external_id="mock-pozuelo-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-viviendas/pozuelo-de-alarcon-madrid/",
            title="Piso de 1 habitación en Pozuelo Estación junto a Cercanías",
            description=(
                "Bonito apartamento de 55 m2 con terraza y trastero a 4 minutos andando de Cercanías Pozuelo "
                "(15 min a Príncipe Pío y Atocha). Urbanización cerrada, sin honorarios de agencia."
            ),
            property_type="1br",
            zone="Pozuelo de Alarcon",
            municipality="Pozuelo de Alarcon",
            address="Avenida de Juan XXIII 8",
            latitude=40.4472,
            longitude=-3.8067,
            price=980.0,
            size_sqm=55.0,
            rooms=1,
            bathrooms=1,
            floor="2",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_LIVING_4, _IMG_TERRACE_1, _IMG_BEDROOM_2, _IMG_KITCHEN_2],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=True,
        ),
        RawListing(
            external_id="mock-pozuelo-02",
            source="mock_madrid",
            url="https://www.fotocasa.es/es/alquiler/viviendas/pozuelo-de-alarcon/todas-las-zonas/l",
            title="Piso de 2 dormitorios en Pozuelo Pueblo - Alquiler temporal",
            description=(
                "Amplio piso de 2 habitaciones y 2 baños con piscina comunitaria. "
                "Alquiler de temporada 6 a 11 meses. Gestión inmobiliaria 1 mes + IVA."
            ),
            property_type="2br",
            zone="Pozuelo de Alarcon",
            municipality="Pozuelo de Alarcon",
            address="Calle de la Iglesia 22",
            latitude=40.4352,
            longitude=-3.8134,
            price=1140.0,
            size_sqm=76.0,
            rooms=2,
            bathrooms=2,
            floor="1",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_LIVING_6, _IMG_BEDROOM_4, _IMG_KITCHEN_3, _IMG_BATH_2],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
        # --- Alcobendas (1) ---
        RawListing(
            external_id="mock-alcobendas-01",
            source="mock_madrid",
            url="https://www.idealista.com/alquiler-viviendas/alcobendas-madrid/",
            title="Piso de 2 habitaciones en Alcobendas junto a Metro Marqués de la Valdavia",
            description=(
                "Luminoso piso de 66 m2 con 2 dormitorios, ascensor y aire acondicionado. "
                "A 3 minutos de Metro Marqués de la Valdavia (L10) y 7 minutos de Cercanías Alcobendas-S.S. Reyes. "
                "Contrato habitual sin gastos de agencia."
            ),
            property_type="2br",
            zone="Alcobendas",
            municipality="Alcobendas",
            address="Calle del Marqués de la Valdavia 75",
            latitude=40.5413,
            longitude=-3.6382,
            price=995.0,
            size_sqm=66.0,
            rooms=2,
            bathrooms=1,
            floor="3",
            has_elevator=True,
            is_furnished=True,
            image_urls=[_IMG_LIVING_1, _IMG_BEDROOM_1, _IMG_KITCHEN_2, _IMG_BATH_1],
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=False,
        ),
    ]


class MockMadridConnector(BaseConnector):
    """Generates 18 realistic Madrid & surroundings listings for local testing."""

    name = "mock_madrid"

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        return _build_mock_listings()
