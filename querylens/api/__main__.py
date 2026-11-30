"""Run the QueryLens API locally: ``python -m querylens.api``."""

from __future__ import annotations

import argparse
import os

import uvicorn

from querylens.logging_config import configure_logging

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the QueryLens API server.")
    parser.add_argument(
        "--host",
        default=os.getenv("QUERYLENS_API_HOST", "127.0.0.1"),
        help="Bind address (default: 127.0.0.1; localhost only).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("QUERYLENS_API_PORT", "8000")),
        help="Port (default: 8000).",
    )
    parser.add_argument("--reload", action="store_true", help="Reload on changes.")
    args = parser.parse_args()

    configure_logging()
    if args.host not in _LOCAL_HOSTS:
        print(
            "WARNING: QueryLens has no authentication. Binding to "
            f"{args.host} exposes query execution to the network. "
            "Use a reverse proxy with auth before sharing it."
        )
    uvicorn.run(
        "querylens.api.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
