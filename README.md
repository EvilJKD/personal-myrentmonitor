# MyRentMonitor Madrid

MyRentMonitor es una aplicación gratuita pensada para monitorear el mercado de alquiler en Madrid capital y alrededores, cubriendo habitaciones, estudios y pisos de 1 o 2 dormitorios. El proyecto recolecta publicaciones directamente desde las APIs JSON de doce portales públicos, detecta anuncios duplicados entre plataformas comparando sus precios, calcula la conectividad real en transporte público, evalúa cada oportunidad con Google Gemini y envía alertas por Telegram. Todo se consulta desde una UI minimalista construida con Streamlit y Plotly.

## Qué hace el proyecto

- *Ingesta directa desde doce portales* > Se conecta sin scraping frágil a Homiii, Badi (API JSON con token de invitado), MadridEasy, Erasmus Play, Aluni, Comunidad de Madrid (Vivienda Virtual vía Drupal AJAX JSON + REST JSON), helpHousing, Be Casa Apartments, Avalon, Vivenio, Testa Homes y Nestar Homes (estos dos últimos como radares activos para cuando abren stock en alquiler). Adicional a esto, incluye un conector mock para pruebas locales sin conexión.
- *Deduplicación y contraste de precios* > Cuando una misma habitación o piso aparece en varias plataformas, el motor de `dedup.py` cruza dirección normalizada, proximidad geográfica, superficie, atributos y texto para agruparlo en un solo anuncio. Cada publicación conserva el enlace y precio individual de cada portal en `listing_source_offers`, dejando visible la opción más barata y el ahorro mensual estimado.
- *Conectividad en transporte público* > Geocodifica con OpenStreetMap Nominatim y consulta Overpass API para medir la distancia al Metro (con líneas), Cercanías Renfe y paradas de bus en un radio de 300 m. Utiliza caché geográfica de 30 días en base de datos para no saturar el servicio y un failsafe por análisis de texto.
- *Evaluación de oportunidades con IA* > Utiliza `gemini-2.5-flash` en capa gratuita con salida JSON estructurada para puntuar cada vivienda de 0 a 100, detectar alquileres temporales, gastos incluidos o comisiones de agencia y comparar el precio frente a la media de la zona. Si no se configura `GEMINI_API_KEY`, entra automáticamente un evaluador heurístico local.
- *UI minimalista y filtros de alquiler* > La interfaz prescinde de la barra lateral fija y agrupa todos los filtros en un desplegable superior (zona, tipo, convivencia, máximo de compañeros, fecha de entrada `available_from`, baño privado, terraza, ascensor, amueblado, gastos incluidos y anuncios presentes en varios portales). Cada tarjeta incluye galería de fotos con visor, píldoras con favicon y precio por portal, además de una vista dedicada de Perfil y Alertas accesible desde la barra superior.
- *Cuentas multi-usuario y notificaciones por Telegram* > Trabaja con Supabase Auth en producción y soporta un bypass local restringido exclusivamente a `localhost` para desarrollo. Cada usuario administra su `Telegram Chat ID` y sus alertas personalizadas desde la aplicación, con `config/searches.yaml` como respaldo global y control en `sent_alerts` para no repetir avisos.

## First Steps (modo local)

El proyecto requiere Python 3.11 o superior. Para levantar una prueba local rápida con datos de demostración, sigue estos pasos.

```bash
git clone https://github.com/EvilJKD/personal-myrentmonitor.git
cd personal-myrentmonitor
python -m venv .venv

# Windows (PowerShell)
.venv\Scripts\Activate.ps1
# Linux o macOS
# source .venv/bin/activate

pip install --upgrade pip
pip install -e .

myrentmonitor seed-demo
myrentmonitor dashboard --local-bypass
```

Con esto la interfaz queda disponible en `http://localhost:8501`. Es importante mencionar que el flag `--local-bypass` (o `ALLOW_LOCAL_AUTH_BYPASS=true` en `.env`) solo funciona en `localhost` y queda deshabilitado automáticamente cuando la aplicación se despliega en la nube.

## Comandos del CLI

- *`myrentmonitor init-db`* > Crea las tablas y aplica las migraciones pendientes en la base de datos configurada en `DATABASE_URL`.
- *`myrentmonitor seed-demo`* > Carga anuncios sintéticos de Madrid con 14 días de historial de precios y estadísticas de zona.
- *`myrentmonitor run`* > Ejecuta el pipeline completo de recolección, deduplicación, transporte, estadísticas diarias, evaluación con IA y envío de alertas. Admite `--demo`, `--dry-run` y `--no-network-transit`.
- *`myrentmonitor dedup`* > Analiza los anuncios ya guardados en base de datos, completa ofertas faltantes y fusiona duplicados entre plataformas conservando marcadores y precios por portal.
- *`myrentmonitor dashboard`* > Lanza la aplicación de Streamlit en el puerto 8501 (acepta `--port` y `--local-bypass`).
- *`myrentmonitor stats`* > Muestra el resumen de registros por tabla y el ranking de zonas por precio medio por metro cuadrado.
- *`myrentmonitor doctor`* > Verifica en vivo la conexión a base de datos, Supabase Auth, Gemini, Telegram, Overpass y los doce conectores públicos.

## Despliegue gratuito en la nube

La aplicación está preparada para correr sin costo combinando Supabase (PostgreSQL y autenticación), GitHub Actions (recolección automática cada 3 horas) y Streamlit Community Cloud (UI web).

Primero, crea un proyecto gratuito en Supabase y ejecuta el contenido completo de `supabase/schema.sql` en el SQL Editor. Esto genera las tablas del sistema (incluyendo `listing_source_offers` y `user_saved_listings`), sus índices y las políticas de Row Level Security para aislar los datos de cada usuario.

Segundo, copia las credenciales de tu proyecto. En Project Settings, sección Database, toma la cadena de conexión URI en modo Session Pooler (`*.pooler.supabase.com`) para `DATABASE_URL`, ya que el host directo suele depender de IPv6 y puede fallar en entornos como GitHub Actions o Windows. En la sección API copia Project URL para `SUPABASE_URL` y la llave pública para `SUPABASE_ANON_KEY`.

Tercero, crea tu bot de Telegram hablando con `@BotFather` (`/newbot`) para obtener `TELEGRAM_BOT_TOKEN`. Inicia una conversación con el bot enviando `/start` y consulta tu identificador numérico usando `@userinfobot`.

Cuarto, configura los secretos en tu repositorio de GitHub (Settings, Secrets and variables, Actions). El workflow `.github/workflows/monitor.yml` utiliza `DATABASE_URL` y `TELEGRAM_BOT_TOKEN` como base, más `GEMINI_API_KEY` de forma opcional si quieres evaluación con Gemini y `TELEGRAM_CHAT_ID` solo si deseas recibir alertas de los perfiles globales de `config/searches.yaml`. El proceso corre automáticamente cada 3 horas y también se puede lanzar a mano desde la pestaña Actions con `workflow_dispatch`.

Quinto, publica la interfaz en Streamlit Community Cloud conectando el repositorio en la rama `main` con el archivo principal `src/myrentmonitor/dashboard/app.py`. En la sección de Secrets agrega las variables en formato TOML sin activar el bypass local.

```toml
DATABASE_URL = "postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres?sslmode=require"
SUPABASE_URL = "https://<ref>.supabase.co"
SUPABASE_ANON_KEY = "<tu-anon-key>"
```

Una vez desplegada la app, inicia sesión con tu cuenta de Supabase, entra en tu menú de usuario arriba a la derecha, abre Perfil y Alertas, guarda tu `Telegram Chat ID` y configura tus búsquedas. Adicional a esto, si prefieres correr todo con contenedores, el repositorio incluye `Dockerfile` y `docker-compose.yml` (`docker compose up -d --build` para el dashboard o `--profile monitor` para sumar el ciclo programado).

## Configuración de variables y perfiles

Para pruebas locales copia `.env.example` a `.env` y ajusta las variables que necesites. Si dejas `DATABASE_URL` por defecto, el backend trabaja con SQLite en `data/myrentmonitor.db`. Si dejas `GEMINI_API_KEY` vacía, el sistema evalúa oportunidades con reglas locales sin que la ejecución crashee.

Las alertas personales se guardan en base de datos desde la UI, pero `config/searches.yaml` sigue disponible como respaldo global con los mismos criterios de filtrado (zonas, tipos `room`, `studio`, `1br`, `2br` u `other`, rango de precio, metros mínimos, modalidad `any`, `entire_place` o `shared`, máximo de compañeros, baño privado, terraza, ascensor, amueblado, gastos incluidos y porcentaje mínimo de bajada de precio).

## Arquitectura del proyecto

```text
MyRentMonitor/
├── config/
│   └── searches.yaml                 # Perfiles globales de busqueda en YAML
├── supabase/
│   └── schema.sql                    # Tablas PostgreSQL y politicas RLS
├── .github/workflows/
│   └── monitor.yml                   # Ejecucion programada cada 3h en GitHub Actions
├── src/myrentmonitor/
│   ├── config.py                     # Settings (.env) y esquemas de SearchProfile
│   ├── models.py                     # Modelos SQLAlchemy (Listing, ListingSourceOffer, etc.)
│   ├── dedup.py                      # Motor de deduplicacion y fusion entre plataformas
│   ├── db.py                         # Conexion SQLite/PostgreSQL, migraciones y upsert
│   ├── auth/                         # Supabase Auth y modo local con bypass restringido
│   ├── pipeline.py                   # Orquestador de ingesta, transporte, IA y alertas
│   ├── cli.py                        # Interfaz de consola con Typer y Rich
│   ├── doctor.py                     # Diagnostico en vivo de servicios y conectores
│   ├── connectors/                   # Homiii, Badi, MadridEasy, Erasmus Play, Aluni, Comunidad de Madrid, helpHousing, Be Casa, Avalon, Vivenio, Testa Homes, Nestar Homes y Mock
│   ├── transit/                      # Geocodificacion Nominatim, Overpass y puntaje
│   ├── analysis/                     # Tendencias diarias por zona y evaluador Gemini/heuristico
│   ├── notifications/                # Despacho deduplicado de alertas por Telegram
│   └── dashboard/                    # UI minimalista en Streamlit + Plotly
├── tests/                            # Suite offline con pytest (85 tests)
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
└── README.md
```

## Pruebas

Para correr la suite completa de tests offline ejecuta `.venv\Scripts\pytest` en Windows o `pytest` con el entorno virtual activo.
