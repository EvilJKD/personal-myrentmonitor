"""Typer command-line interface for MyRentMonitor."""

from __future__ import annotations

import logging
import os
import subprocess
import sys

import typer
from rich.console import Console
from rich.table import Table
from sqlalchemy import func, select

from myrentmonitor.config import get_settings
from myrentmonitor.dashboard import APP_PATH
from myrentmonitor.db import init_db, session_scope
from myrentmonitor.dedup import merge_duplicate_listings
from myrentmonitor.doctor import run_doctor_checks
from myrentmonitor.models import (
    AIEvaluation,
    Listing,
    PriceHistory,
    SentAlert,
    TransitInfo,
    ZoneDailyStat,
)
from myrentmonitor.pipeline import run_monitor_pipeline, seed_demo_data

app = typer.Typer(
    name="myrentmonitor",
    help="Monitor del mercado de alquiler en Madrid y alrededores.",
    no_args_is_help=True,
)
console = Console()


def _configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def _render_summary_table(title: str, summary: dict[str, int]) -> None:
    labels = {
        "fetched": "Anuncios obtenidos",
        "new": "Nuevos anuncios",
        "price_drops": "Bajadas de precio detectadas",
        "evaluated": "Evaluaciones IA / heurísticas",
        "alerts_sent": "Alertas enviadas",
        "historical_stats_added": "Registros históricos de zona añadidos",
        "historical_price_drops_added": "Anuncios con historial de bajada demo",
    }
    table = Table(title=title, show_header=True, header_style="bold cyan")
    table.add_column("Métrica", style="bold")
    table.add_column("Valor", justify="right", style="green")
    for key, value in summary.items():
        table.add_row(labels.get(key, key), str(value))
    console.print(table)


@app.command("init-db")
def init_db_command() -> None:
    """Inicializa las tablas de la base de datos configurada."""
    settings = get_settings()
    engine = init_db(settings.database_url)
    backend = engine.url.get_backend_name()
    engine.dispose()
    console.print(
        f"[bold green]Base de datos inicializada correctamente[/bold green] "
        f"(motor: [cyan]{backend}[/cyan])."
    )


@app.command("run")
def run_command(
    demo: bool = typer.Option(
        False,
        "--demo",
        help="Usa datos simulados de Madrid (MockMadridConnector) en lugar de conectores reales.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Ejecuta el pipeline completo sin enviar alertas reales por Telegram ni Email.",
    ),
    no_network_transit: bool = typer.Option(
        False,
        "--no-network-transit",
        help="Desactiva consultas de red a Nominatim/Overpass y usa caché/texto local.",
    ),
    config: str = typer.Option(
        "config/searches.yaml",
        "--config",
        "-c",
        help="Ruta al archivo YAML de perfiles de búsqueda.",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Muestra logs detallados (nivel DEBUG).",
    ),
) -> None:
    """Ejecuta un ciclo completo de monitorización, evaluación y alertas."""
    _configure_logging(verbose=verbose)
    settings = get_settings()
    summary = run_monitor_pipeline(
        settings=settings,
        use_mock=demo,
        dry_run=dry_run,
        use_network_transit=not no_network_transit,
        config_path=config,
    )
    title = "Resumen de ejecución"
    if demo:
        title += " (MODO DEMO)"
    if dry_run:
        title += " [DRY-RUN]"
    _render_summary_table(title, summary)


@app.command("seed-demo")
def seed_demo_command(
    config: str = typer.Option(
        "config/searches.yaml",
        "--config",
        "-c",
        help="Ruta al archivo YAML de perfiles de búsqueda.",
    ),
) -> None:
    """Carga anuncios realistas de Madrid + 14 días de tendencias y bajadas demo."""
    _configure_logging(verbose=False)
    settings = get_settings()
    summary = seed_demo_data(settings=settings, config_path=config)
    _render_summary_table("Datos de demostración cargados", summary)
    console.print(
        "\n[bold cyan]Siguiente paso:[/bold cyan] ejecuta "
        "[bold]myrentmonitor dashboard[/bold] para abrir el panel interactivo."
    )


@app.command("dashboard")
def dashboard_command(
    port: int = typer.Option(
        8501,
        "--port",
        "-p",
        help="Puerto HTTP para el servidor de Streamlit.",
    ),
    headless: bool = typer.Option(
        False,
        "--headless",
        help="Inicia Streamlit sin abrir el navegador automáticamente.",
    ),
    local_bypass: bool = typer.Option(
        False,
        "--local-bypass",
        help="Permite entrar sin cuenta SOLO en 127.0.0.1/localhost (nunca usar en deploy).",
    ),
) -> None:
    """Lanza el dashboard interactivo de Streamlit."""
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(APP_PATH),
        "--server.port",
        str(port),
    ]
    if headless:
        cmd.extend(["--server.headless", "true"])

    env = os.environ.copy()
    if local_bypass:
        cmd.extend(["--server.address", "127.0.0.1"])
        env["ALLOW_LOCAL_AUTH_BYPASS"] = "true"

    console.print(
        f"[bold green]Iniciando MyRentMonitor Dashboard[/bold green] en "
        f"[cyan]http://localhost:{port}[/cyan] ..."
    )
    raise SystemExit(subprocess.call(cmd, env=env))


@app.command("stats")
def stats_command(
    top: int = typer.Option(
        10,
        "--top",
        "-n",
        help="Número máximo de zonas a mostrar ordenadas por €/m².",
    ),
) -> None:
    """Muestra estadísticas actuales de la base de datos y top zonas por €/m²."""
    settings = get_settings()
    engine = init_db(settings.database_url)
    backend = engine.url.get_backend_name()
    engine.dispose()

    with session_scope(settings.database_url) as session:
        total_listings = session.scalar(select(func.count(Listing.id))) or 0
        active_listings = (
            session.scalar(
                select(func.count(Listing.id)).where(Listing.is_active.is_(True))
            )
            or 0
        )
        transit_count = session.scalar(select(func.count(TransitInfo.id))) or 0
        eval_count = session.scalar(select(func.count(AIEvaluation.id))) or 0
        history_count = session.scalar(select(func.count(PriceHistory.id))) or 0
        alerts_count = session.scalar(select(func.count(SentAlert.id))) or 0
        zone_stats_count = session.scalar(select(func.count(ZoneDailyStat.id))) or 0

        counts_table = Table(
            title=f"Estado de la Base de Datos ({backend})",
            show_header=True,
            header_style="bold cyan",
        )
        counts_table.add_column("Tabla / Métrica", style="bold")
        counts_table.add_column("Registros", justify="right", style="green")
        counts_table.add_row("Anuncios totales", str(total_listings))
        counts_table.add_row("Anuncios activos", str(active_listings))
        counts_table.add_row("Análisis de transporte (TransitInfo)", str(transit_count))
        counts_table.add_row("Evaluaciones IA (AIEvaluation)", str(eval_count))
        counts_table.add_row("Historial de precios (PriceHistory)", str(history_count))
        counts_table.add_row("Estadísticas diarias de zona", str(zone_stats_count))
        counts_table.add_row("Alertas enviadas (SentAlert)", str(alerts_count))
        console.print(counts_table)

        zone_rows = session.execute(
            select(
                Listing.zone,
                func.count(Listing.id).label("cnt"),
                func.avg(Listing.price).label("avg_price"),
                func.avg(Listing.price_per_sqm).label("avg_ppsqm"),
            )
            .where(Listing.is_active.is_(True), Listing.price_per_sqm.is_not(None))
            .group_by(Listing.zone)
            .order_by(func.avg(Listing.price_per_sqm).desc())
            .limit(top)
        ).all()

        if zone_rows:
            zones_table = Table(
                title=f"Top {len(zone_rows)} Zonas por €/m² (anuncios activos)",
                show_header=True,
                header_style="bold magenta",
            )
            zones_table.add_column("Zona", style="bold")
            zones_table.add_column("Anuncios", justify="right")
            zones_table.add_column("Precio medio", justify="right", style="yellow")
            zones_table.add_column("Media €/m²", justify="right", style="cyan")
            for zone, cnt, avg_price, avg_ppsqm in zone_rows:
                zones_table.add_row(
                    str(zone),
                    str(cnt),
                    f"{avg_price:,.0f} €",
                    f"{avg_ppsqm:,.2f} €/m²",
                )
            console.print(zones_table)
        else:
            console.print(
                "[yellow]No hay anuncios activos con superficie registrada. "
                "Ejecuta 'myrentmonitor seed-demo' o 'myrentmonitor run'.[/yellow]"
            )


@app.command("dedup")
def dedup_command() -> None:
    """Detecta y fusiona anuncios duplicados entre plataformas conservando sus precios."""
    settings = get_settings()
    init_db(settings.database_url).dispose()

    with session_scope(settings.database_url) as session:
        summary = merge_duplicate_listings(session)

    table = Table(
        title="Deduplicación entre plataformas",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Métrica", style="bold")
    table.add_column("Total", justify="right", style="green")
    table.add_row("Ofertas iniciales creadas (backfill)", str(summary["backfilled"]))
    table.add_row("Duplicados fusionados", str(summary["merged"]))
    table.add_row(
        "Anuncios activos en varios portales",
        str(summary["multi_platform_listings"]),
    )
    console.print(table)


@app.command("doctor")
def doctor_command(
    skip_scrapers: bool = typer.Option(
        False,
        "--skip-scrapers",
        help="Omite la comprobación HTTP directa a Homiii y Badi.",
    ),
) -> None:
    """Comprueba en vivo credenciales, base de datos, APIs y conectores configurados."""
    settings = get_settings()
    results = run_doctor_checks(
        settings,
        include_public_scrapers=not skip_scrapers,
    )

    status_badges = {
        "ok": "[bold green]OK[/bold green]",
        "warn": "[bold yellow]WARN[/bold yellow]",
        "fail": "[bold red]FAIL[/bold red]",
        "skipped": "[dim]SKIP[/dim]",
    }

    table = Table(
        title="Diagnóstico de MyRentMonitor",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Servicio", style="bold")
    table.add_column("Estado", justify="center")
    table.add_column("Detalle")

    counts = {"ok": 0, "warn": 0, "fail": 0, "skipped": 0}
    for res in results:
        counts[res.status] += 1
        table.add_row(res.service, status_badges[res.status], res.detail)

    console.print(table)
    console.print(
        f"[green]OK: {counts['ok']}[/green] · "
        f"[yellow]WARN: {counts['warn']}[/yellow] · "
        f"[red]FAIL: {counts['fail']}[/red] · "
        f"[dim]SKIP: {counts['skipped']}[/dim]"
    )

    if counts["fail"] > 0:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
