"""Streamlit dashboard package for MyRentMonitor Madrid."""

from __future__ import annotations

from pathlib import Path

APP_PATH: Path = Path(__file__).resolve().with_name("app.py")

__all__ = ["APP_PATH"]
