# 🗺️ TODO & Roadmap — MyRentMonitor Madrid

Este documento recoge los portales pospuestos intencionadamente tras el MVP v1, las futuras mejoras funcionales y una guía breve para implementar nuevos conectores.

---

## 🏘️ Portales pospuestos fuera del MVP v1

En la versión actual nos centramos exclusivamente en **Homiii** (`HomiiiConnector` vía REST JSON) y **Badi** (`BadiConnector` + alertas IMAP), habiendo eliminado el scraping de Idealista. Los siguientes portales quedan documentados por si en el futuro se quieren añadir como nuevos `BaseConnector`:

- [x] **Homiii** *(coliving y habitaciones)* — Implementado mediante `HomiiiConnector` contra su API REST pública (`/wp-json/homiii/v1/habitaciones_ver`).
- [x] **Badi** *(habitaciones)* — Plataforma especializada en alquiler de habitaciones y piso compartido en Madrid; implementada con `BadiConnector` y soporte de alertas por email IMAP.
- [ ] **Habitaclia** — Cobertura complementaria en Madrid capital y corona metropolitana; requiere conector de parseo HTML o lectura de alertas por email.
- [ ] **Yaencontre** — Agregador español con oferta adicional de estudios y 1–2 dormitorios; útil para detectar anuncios que aparecen antes o con diferente precio.
- [ ] **Spotahome** *(habitaciones y estudios)* — Especializado en estancias medias/estudios verificados; importante marcar correctamente `is_seasonal` y gastos incluidos.
- [ ] **Milanuncios** — Anuncios de particulares en Madrid y alrededores (muy útil para encontrar trato directo sin agencia, aunque requiere filtrado más estricto contra anuncios duplicados o incompletos).

---

## 🚀 Roadmap futuro

### Transporte y geolocalización avanzada
- [ ] **Tiempo de desplazamiento puerta a puerta a una dirección personalizada** (trabajo o universidad) usando **OpenTripPlanner (OTP)** o **Valhalla** con datos GTFS del CRTM Madrid, añadiendo minutos reales en transporte público al score de oportunidad y a las alertas.
- [ ] **Isócronas en el mapa** (15 / 30 / 45 min en Metro/Cercanías desde tu punto de interés).

### Inteligencia Artificial y calidad de datos
- [ ] **Análisis de fotografías con Gemini Vision** para detectar estado real del inmueble (reformado vs. antiguo, luz natural, interior/exterior, presencia de aire acondicionado, amueblado real).
- [ ] **Deduplicación cross-portal avanzada** (agrupar el mismo piso publicado simultáneamente en Idealista, Fotocasa y Pisos.com mediante similitud de coordenadas, precio, m² y texto).
- [ ] **Detección automática de anuncios retirados** marcando `is_active = False` cuando un anuncio desaparece tras varios ciclos consecutivos.

### Alertas e interacción
- [ ] **Comandos interactivos en el bot de Telegram** (`/top`, `/zonas`, `/pausar`, `/favorito <id>`, `/descartar <id>`) para gestionar oportunidades desde el móvil sin abrir el dashboard.
- [ ] **Resumen semanal automático** por Telegram/Email con evolución de €/m² por barrio y mayores bajadas de la semana.

### DevOps y pruebas
- [ ] **Suite de tests automatizados (`pytest`)** en GitHub Actions para parsers, transit scorer, evaluador heurístico y dispatcher de alertas.
- [ ] **Migraciones con Alembic** para evolucionar el esquema SQL en PostgreSQL sin intervención manual.

---

## 🧩 Cómo implementar un nuevo `BaseConnector`

Añadir un nuevo portal solo requiere crear una clase que herede de `BaseConnector` y registrarla en el registro de conectores.

### 1. Crea tu módulo en `src/myrentmonitor/connectors/<portal>.py`

```python
"""Conector para NuevoPortal."""

from __future__ import annotations

import logging

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_price,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_property_type,
)
from myrentmonitor.models import RawListing

logger = logging.getLogger(__name__)


class NuevoPortalConnector(BaseConnector):
    name = "nuevoportal"

    def is_configured(self, settings: Settings) -> bool:
        # Devuelve True si el conector no requiere credenciales o si están definidas en Settings.
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        listings: list[RawListing] = []
        # 1. Descarga datos (API, HTML o correo) manejando errores/403/429 sin lanzar excepciones fatales.
        # 2. Normaliza cada anuncio a RawListing:
        #
        # zone, municipality = infer_zone_and_municipality(raw_location)
        # listings.append(
        #     RawListing(
        #         external_id=str(item_id),
        #         source=self.name,
        #         url=item_url,
        #         title=title,
        #         description=description,
        #         property_type=normalize_property_type(title, rooms=rooms),
        #         zone=zone,
        #         municipality=municipality,
        #         price=extract_price(price_text) or 0.0,
        #         size_sqm=extract_sqm(size_text),
        #         rooms=rooms,
        #     )
        # )
        return listings
```

### 2. Regístralo en `get_enabled_connectors()`

En `src/myrentmonitor/connectors/base.py`, importa tu conector dentro de `get_enabled_connectors()` y añádelo a la lista `candidates`:

```python
from myrentmonitor.connectors.nuevoportal import NuevoPortalConnector

candidates: list[BaseConnector] = [
    IdealistaApiConnector(),
    EmailAlertsConnector(),
    ApifyConnector(),
    PisosComConnector(),
    FotocasaPublicConnector(),
    NuevoPortalConnector(),
]
```

### 3. Expórtalo en `src/myrentmonitor/connectors/__init__.py`

Añade tu conector y sus funciones puras de parseo a `src/myrentmonitor/connectors/__init__.py` para facilitar las pruebas unitarias.
