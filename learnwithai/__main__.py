"""The same entry point serves the source checkout and an installed wheel."""

import argparse
import os
import shutil
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from .config import config_path, settings


def package_version():
    try:
        return version("learnwithai")
    except PackageNotFoundError:
        return "source checkout"


def main():
    parser = argparse.ArgumentParser(description="Run LearnWithAI on this computer.")
    parser.add_argument("--version", action="version", version=package_version())
    parser.add_argument("--config", type=Path, help="Use this TOML file.")
    parser.add_argument("--port", type=int, default=8765, help="Loopback HTTP port.")
    parser.add_argument(
        "--init-config", action="store_true", help="Write an editable example config."
    )
    parser.add_argument(
        "--print-data-dir",
        action="store_true",
        help="Print the resolved local data folder.",
    )
    args = parser.parse_args()

    if args.config:
        os.environ["LEARNWITHAI_CONFIG"] = str(args.config.resolve())
    try:
        if args.init_config:
            path = config_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with (
                path.open("xb") as output,
                Path(__file__).with_name("config.example.toml").open("rb") as src,
            ):
                shutil.copyfileobj(src, output)
            print(path)
            return
        config = settings()
    except (OSError, ValueError) as error:
        parser.error(str(error))

    if args.print_data_dir:
        print(config.paths.data_dir)
        return
    if not 1024 <= args.port <= 65535:
        parser.error("--port must be between 1024 and 65535")
    # Import after reading configuration so database and content paths match.
    import uvicorn

    try:
        uvicorn.run(
            "learnwithai.app:app",
            host="127.0.0.1",
            port=args.port,
            access_log=False,
            proxy_headers=False,
            # Ctrl+C must not wait for an answer that is still streaming to the page.
            timeout_graceful_shutdown=3,
        )
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
