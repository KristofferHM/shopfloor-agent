"""The dev / held-out split: by fault and by time, disjoint and complete."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import random

import pytest

from shopfloor.agent.splits import (
    HELDOUT_AFTER,
    HELDOUT_FAULTS,
    Labelled,
    load_labelled,
    make_split,
    split_dataset,
    split_of,
)


@pytest.fixture(scope="module")
def labelled(dataset: tuple[Path, Path]) -> list[Labelled]:
    return load_labelled(*dataset)


def test_the_two_sets_are_disjoint_and_cover_every_notification(
    labelled: list[Labelled], dataset: tuple[Path, Path]
) -> None:
    split = split_dataset(*dataset)
    assert not set(split.dev) & set(split.heldout)
    every = Counter(split.dev + split.heldout)
    assert set(every) == {r.notification_id for r in labelled}
    assert set(every.values()) == {1}


def test_heldout_holds_every_notification_of_both_heldout_faults(
    labelled: list[Labelled], dataset: tuple[Path, Path]
) -> None:
    split = split_dataset(*dataset)
    assert {"F02", "F05"} == HELDOUT_FAULTS
    for fault in HELDOUT_FAULTS:
        ids = {r.notification_id for r in labelled if r.fault_id == fault}
        assert ids and ids <= set(split.heldout)
    dev_faults = {r.fault_id for r in labelled if r.notification_id in set(split.dev)}
    assert not dev_faults & HELDOUT_FAULTS


def test_everything_after_the_cut_off_is_heldout_whatever_its_label(
    labelled: list[Labelled], dataset: tuple[Path, Path]
) -> None:
    split = split_dataset(*dataset)
    late = [r for r in labelled if r.reported_at[:10] > HELDOUT_AFTER]
    assert {r.fault_id for r in late} >= {None, "F07"}
    assert {r.notification_id for r in late} <= set(split.heldout)
    assert all(
        r.reported_at[:10] <= HELDOUT_AFTER for r in labelled if r.notification_id in split.dev
    )


def test_heldout_faults_are_heldout_inside_and_outside_the_date_window() -> None:
    rows = [
        Labelled("A", "2026-03-01T08:00:00", "F02"),
        Labelled("B", "2026-11-01T08:00:00", "F02"),
        Labelled("C", "2026-07-01T08:00:00", "F05"),
        Labelled("D", "2026-10-20T08:00:00", "F05"),
        Labelled("E", "2026-07-01T08:00:00", "F03"),
        Labelled("F", "2026-10-01T23:59:59", None),
        Labelled("G", "2026-10-02T00:00:00", None),
        Labelled("H", "2026-10-02T00:00:00", "F03"),
    ]
    split = make_split(rows)
    assert split.heldout == ("A", "B", "C", "D", "G", "H")
    assert split.dev == ("E", "F")


def test_the_split_does_not_depend_on_order(labelled: list[Labelled]) -> None:
    shuffled = labelled[:]
    random.Random(1).shuffle(shuffled)
    assert make_split(shuffled) == make_split(labelled)
    assert split_of("2026-10-01T12:00:00", None) == "dev"
    assert split_of("2026-01-01T00:00:00", "F05") == "heldout"


def test_seed7_split_sizes(labelled: list[Labelled], dataset: tuple[Path, Path]) -> None:
    split = split_dataset(*dataset)
    assert (len(split.dev), len(split.heldout)) == (207, 144)
    by_fault = Counter(r.fault_id for r in labelled if r.notification_id in set(split.heldout))
    assert by_fault == {"F02": 43, "F05": 43, "F07": 43, None: 8, "F06": 7}
    assert split.ids("dev") == split.dev
    with pytest.raises(ValueError, match="split must be one of"):
        split.ids("train")
