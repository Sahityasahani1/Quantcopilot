"""Path resolution tests for the API gateway in checkout and container layouts.

The gateway runs both from a repository checkout (``<repo>/backend/app``) and
from the container image (``/app/app``, where there is no ``backend/`` level).
Cache paths must resolve to ``<ml_service>/data_cache`` in both layouts and
must never try to create directories outside the application tree.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app import paths as app_paths


def test_find_ml_service_dir_checkout_layout(tmp_path):
    (tmp_path / "backend" / "app").mkdir(parents=True)
    ml_service = tmp_path / "ml_service"
    ml_service.mkdir()
    (ml_service / "__init__.py").write_text("", encoding="utf-8")

    found = app_paths.find_ml_service_dir(start=tmp_path / "backend" / "app" / "paths.py")
    assert found == ml_service.resolve()


def test_find_ml_service_dir_container_layout(tmp_path):
    # Container image copies backend/app -> /app/app and ml_service -> /app/ml_service.
    (tmp_path / "app" / "app").mkdir(parents=True)
    ml_service = tmp_path / "ml_service"
    ml_service.mkdir()
    (ml_service / "__init__.py").write_text("", encoding="utf-8")

    found = app_paths.find_ml_service_dir(start=tmp_path / "app" / "app" / "paths.py")
    assert found == ml_service.resolve()


def test_ml_data_cache_dir_env_override(tmp_path, monkeypatch):
    override = tmp_path / "custom_cache"
    monkeypatch.setenv("ML_DATA_CACHE_DIR", str(override))

    resolved = app_paths.ml_data_cache_dir(create=True)

    assert resolved == override.resolve()
    assert resolved.is_dir()


def test_ml_data_cache_dir_falls_back_when_not_writable(tmp_path, monkeypatch):
    # A file where a parent directory is expected forces mkdir to raise OSError.
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("ML_DATA_CACHE_DIR", str(blocker / "data_cache"))

    resolved = app_paths.ml_data_cache_dir(create=True)

    assert blocker.resolve() not in resolved.parents
    assert resolved.is_dir()
    assert resolved.name == "data_cache"


def test_gateway_modules_resolve_cache_under_ml_service_data_cache():
    import app.routers.nse_market as nse_market
    import app.routers.portfolio as portfolio
    import app.services.daily_gnn_service as daily_gnn_service
    import app.services.live_market_service as live_market_service

    expected = app_paths.ml_data_cache_dir(create=True).resolve()
    resolved_paths = (
        live_market_service.CACHE_DIR,
        live_market_service.CACHE_FILE,
        nse_market.DATA_CACHE_DIR,
        portfolio.GNN_CACHE_JSON,
        daily_gnn_service.GNN_CACHE_FILE,
    )
    for value in resolved_paths:
        resolved = Path(value).resolve()
        assert expected == resolved or expected in resolved.parents, f"{value} escaped {expected}"
