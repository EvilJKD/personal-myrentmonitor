# 🏠 MyRentMonitor Madrid

Monitor inteligente y **100 % gratuito** del mercado de alquiler en **Madrid capital y alrededores** (habitaciones, estudios y pisos de 1–2 dormitorios).

MyRentMonitor recopila anuncios de múltiples fuentes, calcula su **conectividad real en transporte público** (Metro, Cercanías Renfe y autobuses EMT/interurbanos), registra el **historial de bajadas de precio**, evalúa cada vivienda como oportunidad con **Google Gemini** y envía **alertas instantáneas por Telegram y Email**, todo acompañado de un **dashboard interactivo en Streamlit + Plotly**.

---

## ✨ Qué hace MyRentMonitor

- **Ingesta multi-fuente tolerante a bloqueos**:
  - Alertas por **Email IMAP** de búsquedas guardadas en **Idealista**, **Fotocasa** y **Badi** (la fuente más estable y gratuita).
  - **API oficial de Idealista** (OAuth2, con control automático del límite mensual gratuito).
  - **Apify** (opcional, actores de Idealista y Fotocasa).
  - Conectores directos ligeros para **Pisos.com**, **Fotocasa** y **Badi** (con detección anti-bot sin romper la ejecución).
  - **Modo Demo (`MockMadridConnector`)** con 18 anuncios realistas en Madrid y alrededores + 14 días de histórico sintético.
- **Análisis de conectividad en transporte público (0–100)**:
  - Geocodifica direcciones con **OpenStreetMap Nominatim** (con fallback por centroides de barrios/municipios de Madrid).
  - Consulta **Overpass API** para localizar la estación de **Metro** más cercana (distancia y líneas), estación de **Cercanías Renfe**, paradas de **bus en 300 m** y bus más cercano.
  - Cachea celdas geográficas (`TransitCache`, TTL 30 días) para no saturar Overpass y dispone de fallback por extracción de texto en español.
- **Evaluación de oportunidades con Google Gemini (0–100)**:
  - Usa `gemini-2.5-flash` (capa gratuita) con salida JSON estructurada entrenada para el mercado madrileño.
  - Detecta automáticamente **alquileres de temporada**, **gastos incluidos**, **comisiones/honorarios de agencia**, pros, contras y comparación porcentual frente a la media de la zona (`price_vs_zone_pct`).
  - Incluye un evaluador heurístico determinista automático si no configuras `GEMINI_API_KEY`.
- **Seguimiento de precios y tendencias por zona**:
  - Registra cada cambio de precio en `price_history` y calcula estadísticas diarias (`zone_daily_stats`) de media/mediana de precio y €/m² por barrio/municipio y tipología.
- **Filtros estándar avanzados de alquiler**:
  - Filtra tanto en el dashboard como en tus alertas por **modalidad de convivencia** (`Todos`, `Piso completo` o `Piso compartido`), **máximo de compañeros de piso**, **baño privado / en suite**, **terraza / balcón**, **ascensor**, **amueblado** y **gastos incluidos**.
  - Los conectores extraen automáticamente estos atributos (desde campos estructurados de API/JSON y análisis de texto en español) junto con la galería de fotos del anuncio.
- **Carrusel de fotos y visor lightbox interactivo**:
  - Cada tarjeta de vivienda muestra una tira horizontal de miniaturas (hasta 4 vistas previas con indicador `+N`) y un botón **`🖼️ Ver galería (N fotos)`** que abre un visor lightbox nativo con navegación *Anterior / Siguiente*, salto rápido y enlace a la imagen original (hasta 8 fotos externas deduplicadas por anuncio).
- **Cuentas multi-usuario y alertas personalizadas por Telegram y Email**:
  - Soporte nativo para **Supabase Auth** (registro e inicio de sesión por email/contraseña) con modo **Cuenta Local** determinista (incluyendo botón rápido *Entrar como Demo*) cuando se ejecuta en local.
  - Cada usuario gestiona su propio perfil de notificación (`Telegram Chat ID` y `Email de alertas`) y sus alertas guardadas en base de datos (`user_profiles` y `user_search_alerts`) desde la pestaña **⚙️ Mis Alertas**, manteniendo `config/searches.yaml` como fallback global.
  - Nunca repite alertas ya enviadas (`sent_alerts` deduplica de forma independiente por usuario, anuncio, alerta y canal).
- **Dashboard interactivo (`Streamlit` + `Plotly`)**:
  - Identidad visual propia con logo SVG, cuenta de usuario y filtros estándar en la barra lateral.
  - Pestañas: **🔥 Oportunidades** (con carrusel de fotos y visor lightbox), **📈 Tendencias por Zona**, **🚇 Mapa y Conectividad**, **📉 Historial de Bajadas** y **⚙️ Mis Alertas** (gestor multi-usuario en BD + vista de `config/searches.yaml`).

---

## 🚀 Inicio rápido en 2 minutos (Modo Demo)

Requiere **Python 3.11+**.

```bash
# 1. Clona el repositorio y crea un entorno virtual
git clone <URL_DE_TU_REPO> MyRentMonitor
cd MyRentMonitor
python -m venv .venv

# Windows (PowerShell)
.venv\Scripts\Activate.ps1
# Linux / macOS
# source .venv/bin/activate

# 2. Instala el proyecto
pip install --upgrade pip
pip install -e .

# 3. Carga los datos de demostración (18 anuncios de Madrid + 14 días de tendencias y bajadas)
myrentmonitor seed-demo

# 4. Lanza el dashboard interactivo
myrentmonitor dashboard
```

Abre `http://localhost:8501` en tu navegador y explora las oportunidades, el mapa de Metro/Cercanías, las tendencias por zona y el historial de bajadas.

### Comandos CLI disponibles

| Comando | Descripción |
|---|---|
| `myrentmonitor init-db` | Crea las tablas en la base de datos configurada (`DATABASE_URL`). |
| `myrentmonitor seed-demo` | Pobla la BD con anuncios realistas de Madrid y 14 días de histórico sintético. |
| `myrentmonitor run` | Ejecuta un ciclo completo de ingesta, transporte, tendencias, IA y alertas. |
| `myrentmonitor run --demo --dry-run --no-network-transit` | Prueba el pipeline completo en modo local sin credenciales ni envíos reales. |
| `myrentmonitor dashboard` | Abre el dashboard de Streamlit en `http://localhost:8501`. |
| `myrentmonitor stats` | Muestra conteos de la BD y top zonas ordenadas por €/m². |

---

## ☁️ Despliegue gratis multi-usuario con Supabase + Streamlit Cloud + GitHub Actions

Con MyRentMonitor v2 puedes desplegar una instancia **multi-usuario 100 % gratuita** donde cada persona inicia sesión con su cuenta, guarda sus propios filtros (piso completo o compartido, máximo de compañeros, baño privado, terraza, ascensor, amueblado, gastos incluidos) y recibe alertas en su propio Telegram o Email:

### Paso 1: Crear proyecto gratuito en Supabase y aplicar `supabase/schema.sql`
1. Crea una cuenta y un proyecto gratuito en [Supabase](https://supabase.com).
2. En el menú lateral de tu proyecto, abre **SQL Editor → New query**.
3. Copia y pega el contenido completo de [`supabase/schema.sql`](supabase/schema.sql) y pulsa **Run**.
   - Esto crea las **9 tablas** del sistema (`listings`, `price_history`, `transit_info`, `ai_evaluations`, `zone_daily_stats`, `transit_cache`, `user_profiles`, `user_search_alerts` y `sent_alerts`), sus índices y activa **Row Level Security (RLS)**: los datos de mercado son de lectura compartida para usuarios autenticados, mientras que cada perfil, alerta y registro de envío queda aislado por `auth.uid()::text`.
4. *(Opcional)* En **Authentication → Providers → Email**, revisa si deseas requerir confirmación por email al registrarse o permitir acceso inmediato.

### Paso 2: Copiar `DATABASE_URL`, `SUPABASE_URL` y `SUPABASE_ANON_KEY`
1. **Base de datos (`DATABASE_URL`)**: ve a **Project Settings → Database → Connection string → URI** y selecciona el modo **Transaction / Session Pooler** (recomendado para Streamlit Cloud y GitHub Actions). Copia la URI PostgreSQL con tu contraseña (MyRentMonitor adapta automáticamente `postgresql://` al driver `psycopg` v3).
2. **Autenticación (`SUPABASE_URL` y `SUPABASE_ANON_KEY`)**: ve a **Project Settings → API** y copia:
   - **Project URL** → `SUPABASE_URL`
   - **anon / public key** → `SUPABASE_ANON_KEY`

### Paso 3: Desplegar el dashboard gratis en Streamlit Community Cloud
1. Sube tu repositorio a GitHub y conéctalo en [share.streamlit.io](https://share.streamlit.io).
2. Selecciona como archivo principal: `src/myrentmonitor/dashboard/app.py`.
3. En **Advanced settings → Secrets**, pega tus credenciales en formato TOML:
   ```toml
   DATABASE_URL = "postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres?sslmode=require"
   SUPABASE_URL = "https://<ref>.supabase.co"
   SUPABASE_ANON_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
   ```
4. Pulsa **Deploy**. Al abrir la app, la barra lateral mostrará el inicio de sesión y registro con **Supabase Auth**, cada usuario sincronizará automáticamente su `user_profile` y podrá gestionar sus alertas personales en **⚙️ Mis Alertas**.

### Paso 4: Activar GitHub Actions para alertas automáticas cada 3 horas
1. El repositorio ya incluye [`.github/workflows/monitor.yml`](.github/workflows/monitor.yml), programado cada 3 horas (`0 */3 * * *`) y ejecutable manualmente con `workflow_dispatch`.
2. En tu repositorio de GitHub, ve a **Settings → Secrets and variables → Actions → New repository secret** y añade:
   - **Obligatorio**: `DATABASE_URL` (la misma cadena de conexión de Supabase).
   - **Canales de envío**: `TELEGRAM_BOT_TOKEN` (el bot enviará mensajes al `telegram_chat_id` configurado por cada usuario en su perfil) y/o `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` (para enviar al email de cada usuario).
   - **IA e ingesta**: `GEMINI_API_KEY`, `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD` (y opcionalmente `IDEALISTA_API_KEY`, `IDEALISTA_API_SECRET`, `APIFY_TOKEN`, etc.).
   - *(Opcional)* `TELEGRAM_CHAT_ID` y `EMAIL_TO` solo si también quieres recibir alertas de los perfiles globales de `config/searches.yaml`.
3. En la pestaña **Actions**, ejecuta manualmente **MyRentMonitor Scheduled Run** para comprobar la primera ejecución. En cada ciclo, el pipeline recopila anuncios, evalúa transporte e IA, carga todas las alertas activas de `user_search_alerts` y envía alertas personalizadas e independientes a cada usuario registrado.

---

## ☁️ Configuración de fuentes y servicios gratuitos (referencia detallada)

Puedes ejecutar MyRentMonitor en la nube **sin pagar nada** combinando capas gratuitas:
- **Base de datos**: PostgreSQL en **Neon** o **Supabase** (en lugar del SQLite local).
- **IA**: **Google Gemini API** (`gemini-2.5-flash`).
- **Alertas**: **Bot de Telegram** y/o **Gmail SMTP**.
- **Ingesta**: Alertas por **Email IMAP** de Idealista/Fotocasa/Badi + opcionalmente **Idealista API**, **ScrapingBee (Idealista)** o **Apify**.
- **Automatización**: **GitHub Actions** cada 3 horas (`.github/workflows/monitor.yml`).
- **Dashboard público/privado**: **Streamlit Community Cloud** o **Docker**.

Copia `.env.example` a `.env` para pruebas locales:

```bash
cp .env.example .env
```

### 1. Base de datos PostgreSQL (Neon o Supabase)

1. Crea un proyecto gratuito en [Neon](https://neon.tech) o [Supabase](https://supabase.com).
2. Copia la cadena de conexión PostgreSQL (`postgresql://usuario:password@host/db?sslmode=require`).
3. Configúrala en `DATABASE_URL` (MyRentMonitor adapta automáticamente `postgres://` y `postgresql://` al driver `psycopg` v3).

### 2. Google Gemini API Key

1. Entra en [Google AI Studio](https://aistudio.google.com/apikey) y genera una API key gratuita.
2. Configura:
   ```env
   GEMINI_API_KEY=tu_clave_aqui
   GEMINI_MODEL=gemini-2.5-flash
   ```
   *(Si la dejas vacía, MyRentMonitor usará su evaluador heurístico local sin fallar).*

### 3. Bot de Telegram

1. Habla con [@BotFather](https://t.me/BotFather) en Telegram, envía `/newbot` y copia el token en `TELEGRAM_BOT_TOKEN`.
2. Envía cualquier mensaje a tu nuevo bot y obtén tu `chat_id` visitando:
   `https://api.telegram.org/bot<TU_TOKEN>/getUpdates` (o usando [@userinfobot](https://t.me/userinfobot)).
3. Configura:
   ```env
   TELEGRAM_BOT_TOKEN=123456:ABC...
   TELEGRAM_CHAT_ID=987654321
   ```

### 4. Alertas por Email IMAP (Idealista, Fotocasa y Badi — Recomendado)

Esta es la forma más fiable y sin bloqueos anti-bot de ingerir anuncios nuevos de Idealista, Fotocasa y Badi:

1. Crea búsquedas guardadas en **Idealista**, **Fotocasa** y **Badi** con alertas instantáneas a una cuenta de correo (por ejemplo, un Gmail dedicado).
2. En tu cuenta de Google, activa la **Verificación en 2 pasos** y crea una **Contraseña de aplicación** (*App Password*).
3. Activa IMAP en la configuración de Gmail y configura:
   ```env
   IMAP_HOST=imap.gmail.com
   IMAP_USER=tu_correo@gmail.com
   IMAP_PASSWORD=xxxx xxxx xxxx xxxx
   IMAP_FOLDER=INBOX
   ```
4. *(Opcional)* Para recibir también alertas salientes por email, rellena `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_USER`, `SMTP_PASSWORD` y `EMAIL_TO`.

### 5. Idealista API oficial (Opcional)

1. Solicita acceso a la API oficial de Idealista (`https://developers.idealista.com/access-request`, capa gratuita de 100 peticiones/mes).
2. Configura `IDEALISTA_API_KEY` y `IDEALISTA_API_SECRET`. El conector controla automáticamente el consumo mensual para no exceder la cuota.

### 6. Apify y ScrapingBee para Idealista (Opcional)

Si deseas complementar con actores de Apify, añade:
```env
APIFY_TOKEN=apify_api_...
APIFY_IDEALISTA_ACTOR=usuario~idealista-actor
APIFY_FOTOCASA_ACTOR=usuario~fotocasa-actor
```

También puedes usar **ScrapingBee** (`scrapingbee_idealista`) para extraer anuncios de Idealista con renderizado JS y proxy español:
```env
SCRAPINGBEE_API_KEY=tu_api_key_scrapingbee
SCRAPINGBEE_RENDER_JS=true
SCRAPINGBEE_PREMIUM_PROXY=false
SCRAPINGBEE_COUNTRY_CODE=es
SCRAPINGBEE_MAX_PAGES=2
```

### 7. Automatización con GitHub Actions

El repositorio incluye `.github/workflows/monitor.yml`, que ejecuta `myrentmonitor run` automáticamente **cada 3 horas** (`0 */3 * * *`) y permite ejecuciones manuales (`workflow_dispatch`, incluso en modo `dry_run`).

1. Sube tu repositorio a GitHub.
2. Ve a **Settings → Secrets and variables → Actions → New repository secret**.
3. Añade los secretos necesarios:
   - Obligatorio para persistencia en la nube: `DATABASE_URL`
   - Recomendados: `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD`
   - Opcionales: `IDEALISTA_API_KEY`, `IDEALISTA_API_SECRET`, `SCRAPINGBEE_API_KEY`, `SCRAPINGBEE_PREMIUM_PROXY`, `SCRAPINGBEE_MAX_PAGES`, `APIFY_TOKEN`, `APIFY_IDEALISTA_ACTOR`, `APIFY_FOTOCASA_ACTOR`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `EMAIL_TO`
4. En la pestaña **Actions**, lanza manualmente **MyRentMonitor Scheduled Run** para verificar la primera ejecución.

### 8. Despliegue del Dashboard

#### Opción A: Streamlit Community Cloud (Gratis)
1. Conecta tu repositorio en [share.streamlit.io](https://share.streamlit.io).
2. Selecciona como archivo principal: `src/myrentmonitor/dashboard/app.py`.
3. En **Advanced settings → Secrets**, añade tu `DATABASE_URL` en formato TOML:
   ```toml
   DATABASE_URL = "postgresql://usuario:password@host/db?sslmode=require"
   ```

#### Opción B: Docker y Docker Compose
```bash
# Solo el dashboard (puerto 8501)
docker compose up -d --build

# Dashboard + monitor programado cada 3 horas
docker compose --profile monitor up -d --build
```

---

## ⚙️ Filtros estándar, alertas por usuario y `config/searches.yaml`

En la pestaña **⚙️ Mis Alertas** del dashboard, cada usuario autenticado puede:
- Configurar su **perfil de notificaciones** (`Telegram Chat ID` y `Email de alertas`).
- Crear, activar/desactivar y eliminar **alertas personalizadas** almacenadas en `user_search_alerts`.
- Filtrar por todos los **filtros estándar v2**:
  - `living_arrangement`: `"any"` (todos), `"entire_place"` (piso completo / sin compartir) o `"shared"` (piso compartido / habitación).
  - `max_roommates`: número máximo de compañeros de piso (p. ej. `2` o `3`).
  - `private_bathroom_only`: solo anuncios con baño privado / en suite.
  - `terrace_only`: solo anuncios con terraza, balcón o patio.
  - `elevator_only`: solo viviendas con ascensor.
  - `furnished_only`: solo viviendas amuebladas.
  - `utilities_included_only`: solo viviendas con gastos incluidos.

Además, `config/searches.yaml` sigue funcionando como **fallback global** (y consulta en modo solo lectura dentro del dashboard) y soporta exactamente los mismos filtros v2:

```yaml
searches:
  - id: madrid_capital_studios_1br
    name: "Madrid Capital - Estudios y 1 habitación"
    enabled: true
    zones:
      - Centro
      - Chamberi
      - Arganzuela
      - Tetuan
      - Retiro
    property_types:
      - studio
      - 1br
    min_price: 750
    max_price: 1200
    min_sqm: 30
    min_opportunity_score: 72
    min_transit_score: 60
    exclude_seasonal: true
    living_arrangement: entire_place   # any | entire_place | shared
    max_roommates: null                # p. ej. 2 o 3 para pisos compartidos
    private_bathroom_only: false
    terrace_only: false
    elevator_only: false
    furnished_only: false
    utilities_included_only: false
    notify_on_price_drop_pct: 5.0
    channels:
      - telegram
      - email
```

Valores válidos de `property_types`: `room`, `studio`, `1br`, `2br`, `other`.  
Valores válidos de `living_arrangement`: `any`, `entire_place`, `shared`.  
Valores válidos de `channels`: `telegram`, `email`.

---

## 🏗️ Arquitectura del proyecto

```text
MyRentMonitor/
├── config/
│   └── searches.yaml                 # Perfiles globales de búsqueda (fallback YAML)
├── supabase/
│   └── schema.sql                    # DDL PostgreSQL (9 tablas) + políticas RLS multi-usuario
├── .github/workflows/
│   └── monitor.yml                   # Ejecución automática cada 3h en GitHub Actions
├── src/myrentmonitor/
│   ├── config.py                     # Settings (.env, Supabase) y perfiles SearchProfile v2
│   ├── models.py                     # Modelos SQLAlchemy (multi-usuario + v2) y DTOs Pydantic
│   ├── db.py                         # Motor SQLite/PostgreSQL, migración idempotente y CRUD
│   ├── auth/                         # Cliente Supabase Auth + modo local determinista (UUID5)
│   ├── pipeline.py                   # Orquestador multi-usuario end-to-end y seeder demo
│   ├── cli.py                        # CLI con Typer + Rich
│   ├── connectors/                   # Idealista API, Email IMAP, Apify, Pisos.com, Fotocasa, Badi, Mock
│   ├── transit/                      # Geocoder Nominatim, Overpass API y Transit Scorer
│   ├── analysis/                     # Tendencias diarias por zona + Evaluador Gemini/Heurístico
│   ├── notifications/                # Telegram, Email SMTP y dispatcher multi-usuario deduplicado
│   └── dashboard/                    # Dashboard Streamlit + Plotly, logo SVG y galería lightbox
├── tests/                            # Suite de tests offline (pytest)
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── README.md
└── TODO.md                           # Portales pospuestos y hoja de ruta
```

---

## 📌 Próximos pasos y portales adicionales

Consulta [TODO.md](TODO.md) para ver los portales pospuestos intencionadamente fuera del MVP v1 (**Habitaclia**, **Yaencontre**, **Spotahome**, **Milanuncios** — **Badi** ya está integrado), las mejoras planificadas y una guía rápida para añadir un nuevo conector.
