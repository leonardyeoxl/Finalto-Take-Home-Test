"""Entry point: ``python -m app`` or ``finalto-dashboard``."""

from __future__ import annotations

import logging

import uvicorn

from .config import load_config


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    cfg = load_config()
    # Pass the import string so uvicorn can manage the lifespan correctly.
    uvicorn.run(
        "app.server:app",
        host=cfg.host,
        port=cfg.port,
        log_level="info",
        access_log=False,
    )


if __name__ == "__main__":
    main()
