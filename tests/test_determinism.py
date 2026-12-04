"""Two runs with the same seed produce identical content, and that content is pinned.

Content, not bytes: every table's rows are compared in sorted order through the canonical dump
(:mod:`shopfloor.dump`), so page layout and SQLite version do not matter.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

from shopfloor.dump import canonical_lines, dataset_digest
from shopfloor.generate import generate

# Digest of `python -m shopfloor.generate --seed 7`. If a deliberate generator change moves it,
# update it in the same commit and say why in the message.
PINNED_SEED7 = "e4df0bf5de9187508aa98bbbd078d4aa440bd821aebb73471f4e1637ced4dddb"


def test_two_runs_with_seed_7_are_identical(dataset: tuple[Path, Path], tmp_path: Path) -> None:
    out = tmp_path / "second"
    subprocess.run(
        [sys.executable, "-m", "shopfloor.generate", "--seed", "7", "--out", str(out)],
        check=True,
        capture_output=True,
    )
    first_plant, first_gt = dataset
    for a, b in ((first_plant, out / "plant.db"), (first_gt, out / "plant_ground_truth.db")):
        lines_a = list(canonical_lines(a))
        lines_b = list(canonical_lines(b))
        assert len(lines_a) == len(lines_b)
        for i, (x, y) in enumerate(zip(lines_a, lines_b, strict=True)):
            assert x == y, f"{a.name} differs at canonical line {i}"
    assert dataset_digest(first_plant, first_gt) == dataset_digest(
        out / "plant.db", out / "plant_ground_truth.db"
    )


def test_seed_7_digest_is_pinned(dataset: tuple[Path, Path]) -> None:
    assert dataset_digest(*dataset)["dataset"] == PINNED_SEED7


def test_a_different_seed_gives_different_data(dataset: tuple[Path, Path], tmp_path: Path) -> None:
    _, plant_path, gt_path = generate(8, tmp_path)
    assert dataset_digest(plant_path, gt_path)["plant"] != dataset_digest(*dataset)["plant"]
