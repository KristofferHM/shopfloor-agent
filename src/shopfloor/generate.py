"""Seeded generator for the synthetic plant database and its ground-truth database."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m shopfloor.generate",
        description=(
            "Generate the synthetic Frostline Thermal plant database and a separate "
            "ground-truth database from a seed."
        ),
    )
    parser.add_argument("--seed", type=int, default=7, help="random seed (default: 7)")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("data"),
        help="output directory (default: ./data)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    print(f"seed={args.seed} out={args.out} (generator not implemented yet)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
