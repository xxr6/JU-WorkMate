"""Safe CLI entrypoint: python -m app (after installing the backend)."""

import argparse
import os
import sys
from pathlib import Path

import uvicorn

from app.core.config import PROJECT_ROOT, ConfigurationError, load_settings
from app.main import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the JWM API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--env-file", type=Path, default=PROJECT_ROOT / ".env")
    parser.add_argument(
        "--reload", action="store_true", help="Reload backend code during development"
    )
    parser.add_argument(
        "--check-config", action="store_true", help="Validate without starting services"
    )
    args = parser.parse_args()
    try:
        settings = load_settings(args.env_file)
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    if args.check_config:
        print("Configuration valid (service connections not checked).")
        return
    # Application middleware logs route templates, never raw URLs/query strings.
    if args.reload:
        if settings.is_production:
            parser.error("Auto reload is only available in development")
        os.environ["JWM_ENV_FILE"] = str(args.env_file.resolve())
        uvicorn.run(
            "app.main:create_app",
            factory=True,
            reload=True,
            reload_dirs=[str(PROJECT_ROOT / "backend/app")],
            host=args.host,
            port=args.port,
            access_log=False,
            log_level="warning",
        )
    else:
        uvicorn.run(
            create_app(settings),
            host=args.host,
            port=args.port,
            access_log=False,
            log_level="warning",
        )


if __name__ == "__main__":
    main()
