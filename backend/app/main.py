"""Entrypoint: python -m app.main"""

from __future__ import annotations

import uvicorn

from .api import create_app
from .config import load_config


def main() -> None:
    config = load_config()
    uvicorn.run(
        create_app(),
        host=config.server.host,
        port=config.server.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
