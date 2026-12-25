"""Module entrypoint: `python -m skydive_mcp`."""

from __future__ import annotations

from .server import run_server


def main() -> None:
    run_server()


if __name__ == "__main__":
    main()
