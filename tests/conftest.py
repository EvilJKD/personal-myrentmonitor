"""Shared offline pytest fixtures for MyRentMonitor."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.db import get_session_factory, init_db
from myrentmonitor.models import RawListing


@pytest.fixture()
def db_url(tmp_path: Path) -> str:
    """Return a SQLite URL backed by a temporary file in ``tmp_path``."""
    db_file = tmp_path / "test_myrentmonitor.db"
    return f"sqlite:///{db_file.as_posix()}"


@pytest.fixture()
def db_engine(db_url: str) -> Iterator[Engine]:
    """Initialize a fresh temporary SQLite database and dispose it after the test."""
    engine = init_db(db_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session(db_engine: Engine) -> Iterator[Session]:
    """Provide a SQLAlchemy session bound to the temporary test database."""
    factory = get_session_factory(db_engine)
    session = factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def sample_settings(db_url: str) -> Settings:
    """Return isolated offline Settings with external credentials unset."""
    return Settings(
        _env_file=None,
        database_url=db_url,
        gemini_api_key=None,
        telegram_bot_token=None,
        telegram_chat_id=None,
        smtp_host=None,
        smtp_user=None,
        smtp_password=None,
        email_to=None,
        idealista_api_key=None,
        idealista_api_secret=None,
        imap_host=None,
        imap_user=None,
        imap_password=None,
        apify_token=None,
    )


@pytest.fixture()
def sample_search_profile() -> SearchProfile:
    """Return a realistic Madrid search profile for unit tests."""
    return SearchProfile(
        id="madrid_1br_test",
        name="Madrid Capital - 1BR y Estudios",
        enabled=True,
        zones=["Centro", "Chamberi", "Arganzuela"],
        property_types=["studio", "1br"],
        min_price=700.0,
        max_price=1200.0,
        min_sqm=35.0,
        min_opportunity_score=70,
        min_transit_score=60,
        exclude_seasonal=True,
        notify_on_price_drop_pct=5.0,
        channels=["telegram", "email"],
    )


@pytest.fixture()
def sample_raw_listing() -> RawListing:
    """Return a single realistic Madrid RawListing."""
    return RawListing(
        external_id="idealista-100001",
        source="idealista_api",
        url="https://www.idealista.com/inmueble/100001/",
        title="Piso recién reformado de 1 habitación en Arganzuela junto a Metro Delicias",
        description=(
            "Piso exterior y luminoso de 50 m2 a 3 minutos del Metro Delicias (L3) y "
            "Cercanías Delicias. Gastos incluidos, sin comisión de agencia, larga estancia."
        ),
        property_type="1br",
        zone="Arganzuela",
        municipality="Madrid",
        address="Paseo de las Delicias 68",
        latitude=40.4001,
        longitude=-3.6939,
        price=950.0,
        size_sqm=50.0,
        rooms=1,
        bathrooms=1,
        floor="3",
        has_elevator=True,
        is_furnished=True,
    )


@pytest.fixture()
def sample_raw_listings() -> list[RawListing]:
    """Return a diverse list of Madrid & surroundings RawListing objects."""
    return [
        RawListing(
            external_id="test-01",
            source="mock_madrid",
            url="https://www.idealista.com/inmueble/200001/",
            title="Habitación luminosa en Chamberí con gastos incluidos",
            description="Habitación exterior en piso compartido junto a Metro Bilbao. Sin comisión.",
            property_type="room",
            zone="Chamberi",
            municipality="Madrid",
            address="Calle de Luchana 10",
            latitude=40.4302,
            longitude=-3.7014,
            price=520.0,
            size_sqm=15.0,
            rooms=1,
            bathrooms=1,
            floor="2",
            has_elevator=True,
            is_furnished=True,
        ),
        RawListing(
            external_id="test-02",
            source="mock_madrid",
            url="https://www.idealista.com/inmueble/200002/",
            title="Estudio reformado en Centro - Alquiler de temporada",
            description=(
                "Estudio amueblado en Lavapiés. Alquiler de temporada máximo 11 meses. "
                "Honorarios de agencia: 1 mes + IVA. Suministros aparte."
            ),
            property_type="studio",
            zone="Centro",
            municipality="Madrid",
            address="Calle de Argumosa 18",
            latitude=40.4086,
            longitude=-3.7002,
            price=1050.0,
            size_sqm=36.0,
            rooms=0,
            bathrooms=1,
            floor="1",
            has_elevator=False,
            is_furnished=True,
        ),
        RawListing(
            external_id="test-03",
            source="mock_madrid",
            url="https://www.idealista.com/inmueble/200003/",
            title="Piso de 2 habitaciones en Getafe Central",
            description="Piso exterior junto a Cercanías Getafe Central y MetroSur. Trato directo propietario.",
            property_type="2br",
            zone="Getafe",
            municipality="Getafe",
            address="Calle Madrid 54",
            latitude=40.3089,
            longitude=-3.7327,
            price=840.0,
            size_sqm=68.0,
            rooms=2,
            bathrooms=1,
            floor="3",
            has_elevator=True,
            is_furnished=True,
        ),
    ]
