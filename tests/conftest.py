from __future__ import annotations

from pathlib import Path

import pytest

from shopfloor.generate import generate


@pytest.fixture(scope="session")
def dataset(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """One seed-7 dataset shared by every test that only reads it."""
    _, plant_path, gt_path = generate(7, tmp_path_factory.mktemp("seed7"))
    return plant_path, gt_path
