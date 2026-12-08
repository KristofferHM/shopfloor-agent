"""The dev / held-out split ``docs/EVALUATION.md`` asks for: by injected fault *and* by time.

A notification is held out if its labelled fault is one of :data:`HELDOUT_FAULTS`, or if it was
reported after :data:`HELDOUT_AFTER` (by calendar date, whatever its label). Everything else is dev.
The rule reads only the notification's date and its label, so it is deterministic and does not
depend on row order.

The split needs the ground-truth file to know each label; the agent never sees it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
import sqlite3

from shopfloor.query import open_readonly

HELDOUT_FAULTS: frozenset[str] = frozenset({"F02", "F05"})
HELDOUT_AFTER = "2026-10-01"
SPLITS = ("dev", "heldout")


def split_of(reported_at: str, fault_id: str | None) -> str:
    """``heldout`` or ``dev`` for one notification."""
    if fault_id in HELDOUT_FAULTS or reported_at[:10] > HELDOUT_AFTER:
        return "heldout"
    return "dev"


@dataclass(frozen=True)
class Labelled:
    notification_id: str
    reported_at: str
    fault_id: str | None


@dataclass(frozen=True)
class Split:
    dev: tuple[str, ...]
    heldout: tuple[str, ...]

    def ids(self, name: str) -> tuple[str, ...]:
        if name not in SPLITS:
            raise ValueError(f"split must be one of {SPLITS}, not {name!r}")
        return self.dev if name == "dev" else self.heldout


def make_split(rows: Iterable[Labelled]) -> Split:
    dev: list[str] = []
    heldout: list[str] = []
    for r in rows:
        (heldout if split_of(r.reported_at, r.fault_id) == "heldout" else dev).append(
            r.notification_id
        )
    return Split(tuple(sorted(dev)), tuple(sorted(heldout)))


def load_labelled(plant_path: str | Path, ground_truth_path: str | Path) -> list[Labelled]:
    """Every notification with its date and labelled fault (``None`` for no findable cause)."""
    plant = open_readonly(plant_path)
    gt = sqlite3.connect(f"{Path(ground_truth_path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        labels = dict(gt.execute("SELECT notification_id, fault_id FROM notification_label"))
        rows = plant.execute(
            "SELECT notification_id, reported_at FROM notification ORDER BY notification_id"
        ).fetchall()
    finally:
        gt.close()
        plant.close()
    missing = [r["notification_id"] for r in rows if r["notification_id"] not in labels]
    if missing or len(labels) != len(rows):
        raise ValueError(
            f"plant and ground truth disagree: {len(rows)} notifications, {len(labels)} labels"
        )
    return [
        Labelled(r["notification_id"], r["reported_at"], labels[r["notification_id"]]) for r in rows
    ]


def split_dataset(plant_path: str | Path, ground_truth_path: str | Path) -> Split:
    return make_split(load_labelled(plant_path, ground_truth_path))


def lowest_per_stratum(rows: Iterable[Labelled], split: str, per_stratum: int) -> list[str]:
    """A fixed sample of one split: the ``per_stratum`` lowest notification IDs of each labelled
    fault, and of the no-cause notifications, in that split. Nothing is hand-picked, so the same
    dataset always gives the same sample. Returned sorted by notification ID."""
    if split not in SPLITS:
        raise ValueError(f"split must be one of {SPLITS}, not {split!r}")
    strata: dict[str | None, list[str]] = {}
    for r in rows:
        if split_of(r.reported_at, r.fault_id) == split:
            strata.setdefault(r.fault_id, []).append(r.notification_id)
    return sorted(nid for ids in strata.values() for nid in sorted(ids)[:per_stratum])


def read_sample(path: str | Path) -> list[str]:
    """Notification IDs from a sample file: one per line; blank lines and ``#`` comments skipped."""
    ids = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            ids.append(line)
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path}: a notification ID appears twice")
    return ids
