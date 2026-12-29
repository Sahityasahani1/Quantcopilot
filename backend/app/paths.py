"""Filesystem path helpers shared by the API gateway.

The gateway runs from two layouts:

* repository checkout: ``<repo>/backend/app/paths.py`` with ``<repo>/ml_service``
* container image:     ``/app/app/paths.py`` with ``/app/ml_service``
  (the Dockerfile copies ``backend/app`` to ``/app/app``, so there is no
  ``backend/`` directory level inside the image).

Resolving ``ml_service`` by walking up from this file instead of counting a
fixed number of ``..`` segments keeps cache paths correct in both layouts.
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


def find_ml_service_dir(start: Optional[Path] = None) -> Path:
    """Return the ``ml_service`` directory for this process layout.

    ``ML_SERVICE_DIR`` overrides auto-detection.
    """
    env_dir = os.getenv("ML_SERVICE_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    here = (start or Path(__file__)).resolve()
    for parent in here.parents:
        candidate = parent / "ml_service"
        if candidate.is_dir() and (candidate / "__init__.py").is_file():
            return candidate
    # Last resort: sibling of the app package's parent (repo root / /app).
    return here.parents[1] / "ml_service" if len(here.parents) > 1 else here.parent / "ml_service"


def ml_data_cache_dir(create: bool = False, start: Optional[Path] = None) -> Path:
    """Return the shared ``ml_service/data_cache`` directory.

    ``ML_DATA_CACHE_DIR`` overrides the default. When ``create`` is true the
    directory is created if missing; if the resolved location is not writable
    (for example a read-only container root filesystem) an ephemeral directory
    under the system temp path is used instead so the gateway can still start
    and report cached data as unavailable rather than crashing on import.
    """
    env_dir = os.getenv("ML_DATA_CACHE_DIR")
    if env_dir:
        cache_dir = Path(env_dir).expanduser().resolve()
    else:
        cache_dir = find_ml_service_dir(start) / "data_cache"

    if create:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            fallback = Path(tempfile.gettempdir()) / "quantcopilot" / "data_cache"
            fallback.mkdir(parents=True, exist_ok=True)
            logger.warning(
                "Cache directory %s is not writable (%s); using ephemeral %s",
                cache_dir,
                exc,
                fallback,
            )
            return fallback
    return cache_dir
