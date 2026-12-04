from __future__ import annotations

from pathlib import Path

import pytest

from shopfloor.db import connect
from shopfloor.generate import generate, main


def test_cli_writes_both_databases(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--seed", "7", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "plant.db").is_file()
    assert (tmp_path / "plant_ground_truth.db").is_file()
    out = capsys.readouterr().out
    assert "dataset digest:" in out


def test_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    (tmp_path / "plant.db").write_bytes(b"not a database")
    with pytest.raises(FileExistsError):
        generate(7, tmp_path)
    assert (tmp_path / "plant.db").read_bytes() == b"not a database"
    generate(7, tmp_path, force=True)
    assert connect(tmp_path / "plant.db").execute("SELECT count(*) FROM site").fetchone()[0] == 2


def test_volumes(dataset: tuple[Path, Path]) -> None:
    conn = connect(dataset[0])
    q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
    finished = q(
        "SELECT count(*) FROM material_lot JOIN material USING (material_id) "
        "WHERE material_type = 'finished'"
    )
    assert 1800 <= finished <= 2200
    assert q("SELECT count(DISTINCT supplier_id) FROM material_lot") >= 4
    span = q("SELECT julianday(max(created_at)) - julianday(min(created_at)) FROM material_lot")
    assert span >= 360
    assert {r[0] for r in conn.execute("SELECT site_code FROM site")} == {"GOT", "SHA"}
    families = {r[0] for r in conn.execute("SELECT DISTINCT family FROM material")}
    assert families == {None, "gap_pad", "gap_filler"}


def test_steps_have_setpoints_and_actuals(dataset: tuple[Path, Path]) -> None:
    conn = connect(dataset[0])
    no_params = conn.execute(
        "SELECT count(*) FROM process_step s WHERE NOT EXISTS "
        "(SELECT 1 FROM process_parameter p WHERE p.step_id = s.step_id)"
    ).fetchone()[0]
    assert no_params == 0


def test_raw_lots_have_certificates(dataset: tuple[Path, Path]) -> None:
    conn = connect(dataset[0])
    missing = conn.execute(
        "SELECT count(*) FROM material_lot l WHERE supplier_id IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM certificate_value c WHERE c.lot_id = l.lot_id)"
    ).fetchone()[0]
    assert missing == 0
