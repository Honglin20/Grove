"""WP5 of the 2026-12-23 node-page work order: what a job's output says about how far along it is and what it
measured, without a script being changed for it (A5.1-A5.5, A5.8)."""

from __future__ import annotations

import pytest

from grove.api import Task
from grove.runtime._contracts import WatchSpec
from grove.runtime.progress import SERIES_POINT_CAP, parse_progress


def _progress(text: str) -> dict[str, object]:
    return dict(parse_progress(text)["progress"] or {})  # type: ignore[call-overload]


def _curves(out: dict[str, object]) -> dict[str, dict[str, object]]:
    """Each curve's unit and points, without how its x is numbered and how often it was printed."""
    return {name: {"unit": entry["unit"], "points": entry["points"]} for name, entry in out["series"].items()}  # type: ignore[attr-defined]


def test_the_progress_statements_scripts_write_on_their_own_are_read() -> None:
    assert _progress(" 37%|███▏    | 1850/5000 [00:12<00:20, 150it/s]") == {
        "done": 1850,
        "total": 5000,
        "percent": 37,
        "label": "1850/5000",
    }
    # The epoch that is running is not the one that is done
    assert _progress("Epoch 2/5") == {"done": 1, "total": 5, "percent": 20.0, "label": "epoch 2/5"}
    assert _progress("epoch 1/2") == {"done": 0, "total": 2, "percent": 0.0, "label": "epoch 1/2"}
    assert _progress("step 450/1000") == {"done": 450, "total": 1000, "percent": 45.0, "label": "step 450/1000"}
    assert _progress("42%") == {"done": None, "total": None, "percent": 42, "label": "42%"}
    # A line a progress bar starts
    assert _progress("1850/5000 [====>.......] loss=0.3") == {
        "done": 1850,
        "total": 5000,
        "percent": 37.0,
        "label": "step 1850/5000",
    }


def test_the_last_progress_statement_wins() -> None:
    text = "epoch 1/2\nstep 10/100\nEpoch 2/2\n"
    assert _progress(text)["label"] == "epoch 2/2"


def test_a_bar_that_redraws_one_line_leaves_only_its_last_state() -> None:
    text = "".join(
        f"\r{percent}%|{'#' * (percent // 10)}| {percent * 50}/5000 [00:01<00:10, 100it/s]" for percent in range(1, 31)
    )
    assert _progress(text) == {"done": 1500, "total": 5000, "percent": 30, "label": "1500/5000"}
    assert parse_progress(text)["series"] == {}


def test_what_scripts_print_as_metrics_is_read_into_curves() -> None:
    text = "Epoch 02/05 loss: 0.3123 - val_acc: 0.9801\nepoch 1/2 test acc=98.7200%\nlatency_us=675.2\n"
    out = parse_progress(text)
    assert _progress(text)["label"] == "epoch 1/2"
    assert _curves(out) == {
        "loss": {"unit": None, "points": [[1.0, 0.3123]]},
        "val acc": {"unit": None, "points": [[1.0, 0.9801]]},
        "test acc": {"unit": "pct", "points": [[1.0, 98.72]]},
        "latency": {"unit": "us", "points": [[1.0, 675.2]]},
    }


def test_a_curve_keeps_its_points_in_order_and_its_unit_when_one_is_printed() -> None:
    text = "train loss=0.9\nval loss: 0.8\ntrain_loss = 0.7\ntop1=95%\nrmse=0.30 mse=0.09\n"
    series = _curves(parse_progress(text))
    # The split a metric is printed with is part of which curve it is, and each curve counts its own points
    assert series["train loss"] == {"unit": None, "points": [[1.0, 0.9], [2.0, 0.7]]}
    assert series["val loss"] == {"unit": None, "points": [[1.0, 0.8]]}
    assert series["top1"] == {"unit": "pct", "points": [[1.0, 95.0]]}
    assert series["rmse"] == {"unit": None, "points": [[1.0, 0.30]]} and series["mse"] == {
        "unit": None,
        "points": [[1.0, 0.09]],
    }


def test_what_is_not_a_curve_is_not_read_as_one() -> None:
    text = (
        "params=541,610\n"
        "loss=541,610\n"
        "2024-01-15 12:00:00 start\n"
        "C:/work/run/loss=0.5\n"
        "loaded checkpoint acc=0.9.pt\n"
        "step_time=12ms\n"
        "batch=32\n"
    )
    assert parse_progress(text) == {"progress": None, "series": {}}


def test_a_declared_pattern_is_read_first_and_what_it_read_is_left_to_it() -> None:
    text = "iter 10 | train_loss 0.5 | tok/s 1200\niter 20 | train_loss 0.4 | tok/s 1350\nloss=9.9\n"
    patterns = [r"iter (?P<step>\d+) \| train_loss (?P<value>[\d.]+)", r"tok/s (?P<value>\d+)"]
    out = parse_progress(text, patterns)
    assert _curves(out) == {
        "指标 1": {"unit": None, "points": [[10.0, 0.5], [20.0, 0.4]]},
        "指标 2": {"unit": None, "points": [[1.0, 1200.0], [2.0, 1350.0]]},
        "loss": {"unit": None, "points": [[1.0, 9.9]]},
    }
    # A declared pattern that names a step numbers its curve by it; the others count the prints
    assert {name: entry["x"] for name, entry in out["series"].items()} == {
        "指标 1": "step",
        "指标 2": "index",
        "loss": "index",
    }


def test_a_declared_pattern_names_its_series_and_its_progress() -> None:
    text = "Epoch 1/3 val_acc = 0.97 %\nEpoch 2/3 val_acc = 0.98 %\nval_acc: 0.5\n"
    pattern = r"Epoch (?P<done>\d+)/(?P<total>\d+) (?P<split>val)_(?P<name>acc) = (?P<value>[\d.]+) ?(?P<unit>%)?"
    out = parse_progress(text, [pattern])
    assert _curves(out) == {"val acc": {"unit": "pct", "points": [[1.0, 0.97], [2.0, 0.98]]}}
    assert out["progress"] == {"done": 2, "total": 3, "percent": 67, "label": "2/3"}


def test_a_declared_pattern_without_a_value_group_is_left_alone_and_a_broken_one_too() -> None:
    out = parse_progress("acc=0.9\n", [r"acc (?P<number>[\d.]+)", r"acc(?P<value>[\d.]+", r"acc="])
    assert _curves(out) == {"acc": {"unit": None, "points": [[1.0, 0.9]]}}


def test_a_curve_says_how_its_x_is_numbered_and_how_often_the_metric_was_printed() -> None:
    # The whole log is read in steps elsewhere: a step needs to know where a curve's numbering stands
    text = "\n".join(f"step {number}/100000 loss={number}" for number in range(1, SERIES_POINT_CAP + 40))
    entry = parse_progress(text)["series"]["loss"]
    assert entry["x"] == "index" and entry["count"] == SERIES_POINT_CAP + 39
    assert len(entry["points"]) == SERIES_POINT_CAP and entry["points"][-1] == [
        float(SERIES_POINT_CAP + 39),
        float(SERIES_POINT_CAP + 39),
    ]
    assert parse_progress("iter 7: loss 0.5\n", [r"iter (?P<step>\d+): loss (?P<value>[\d.]+)"])["series"][
        "指标 1"
    ] == {
        "unit": None,
        "points": [[7.0, 0.5]],
        "x": "step",
        "count": 1,
    }


def test_output_that_states_nothing_is_not_an_error() -> None:
    assert parse_progress("Starting...\nLoaded data\n") == {"progress": None, "series": {}}
    assert parse_progress("") == {"progress": None, "series": {}}


def test_a_watch_declares_the_patterns_of_its_metrics_and_each_names_its_value() -> None:
    spec = WatchSpec(metrics_regex=[r"val_acc (?P<value>[\d.]+)", r"tok/s (?P<value>\d+) (?P<unit>\w+)"])
    assert spec.metrics_regex == (r"val_acc (?P<value>[\d.]+)", r"tok/s (?P<value>\d+) (?P<unit>\w+)")
    with pytest.raises(ValueError, match="value"):
        WatchSpec(metrics_regex=[r"val_acc (?P<number>[\d.]+)"])
    with pytest.raises(ValueError, match="Invalid WatchSpec metrics_regex"):
        WatchSpec(metrics_regex=[r"val_acc (?P<value>[\d.]+"])
    with pytest.raises(ValueError, match="non-empty strings"):
        WatchSpec(metrics_regex=[""])
    assert WatchSpec.from_mapping({"metrics_regex": [r"x (?P<value>\d)"]}).metrics_regex == (r"x (?P<value>\d)",)
    # The same from a method's task: one pattern as a string is taken, one that names no value is refused
    task = Task(kind="script", name="s", argv=["true"], watch={"metrics_regex": r"x (?P<value>\d)"})
    assert task.watch is not None and task.watch["metrics_regex"] == r"x (?P<value>\d)"
    with pytest.raises(ValueError, match=r"\(\?P<value>\.\.\.\)"):
        Task(kind="script", name="s", argv=["true"], watch={"metrics_regex": [r"x (?P<number>\d)"]})
