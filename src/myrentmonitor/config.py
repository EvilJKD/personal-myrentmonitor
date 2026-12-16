"""Application settings and search profile configuration."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PropertyType = Literal["room", "studio", "1br", "2br", "other"]
AlertChannel = Literal["telegram", "email"]
LivingArrangement = Literal["any", "entire_place", "shared"]


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database
    database_url: str = "sqlite:///data/myrentmonitor.db"

    # Supabase Auth
    supabase_url: str | None = None
    supabase_anon_key: str | None = None

    # Google Gemini
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_batch_size: int = 15
    gemini_max_requests_per_run: int = 5
    gemini_prefilter_min_score: int = 50

    # Telegram
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None

    # Email (SMTP)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    email_to: str | None = None

    # Idealista API
    idealista_api_key: str | None = None
    idealista_api_secret: str | None = None

    # Email Alert Ingestion (IMAP)
    imap_host: str | None = None
    imap_user: str | None = None
    imap_password: str | None = None
    imap_folder: str = "INBOX"

    # Apify
    apify_token: str | None = None
    apify_idealista_actor: str | None = None
    apify_fotocasa_actor: str | None = None

    # ScrapingBee (Idealista)
    scrapingbee_api_key: str | None = None
    scrapingbee_render_js: bool = True
    scrapingbee_premium_proxy: bool = False
    scrapingbee_country_code: str = "es"
    scrapingbee_max_pages: int = 2

    # Transit & HTTP
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    user_agent: str = "MyRentMonitor/0.1.0 (+https://github.com/myrentmonitor)"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()


class SearchProfile(BaseModel):
    """User-defined search filter and alerting thresholds."""

    id: str
    name: str
    enabled: bool = True
    zones: list[str] = Field(default_factory=list)
    property_types: list[PropertyType] = Field(default_factory=list)
    max_price: float | None = Field(default=None, ge=0)
    min_price: float | None = Field(default=None, ge=0)
    min_sqm: float | None = Field(default=None, ge=0)
    min_opportunity_score: int = Field(default=70, ge=0, le=100)
    min_transit_score: int = Field(default=50, ge=0, le=100)
    exclude_seasonal: bool = True
    living_arrangement: LivingArrangement = "any"
    max_roommates: int | None = Field(default=None, ge=0)
    private_bathroom_only: bool = False
    terrace_only: bool = False
    elevator_only: bool = False
    furnished_only: bool = False
    utilities_included_only: bool = False
    notify_on_price_drop_pct: float = Field(default=5.0, ge=0.0)
    channels: list[AlertChannel] = Field(default_factory=lambda: ["telegram", "email"])


class SearchesConfig(BaseModel):
    """Root container for `config/searches.yaml`."""

    searches: list[SearchProfile] = Field(default_factory=list)


def load_searches(path: Path | str = "config/searches.yaml") -> SearchesConfig:
    """Load and validate search profiles from a YAML file."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise FileNotFoundError(f"Searches config file not found: {cfg_path}")

    raw_text = cfg_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw_text) or {}
    return SearchesConfig.model_validate(data)


def save_searches(
    cfg: SearchesConfig, path: Path | str = "config/searches.yaml"
) -> None:
    """Serialize and write search profiles to a YAML file."""
    cfg_path = Path(path)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = cfg.model_dump(mode="json")
    cfg_path.write_text(
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
