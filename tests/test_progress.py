"""WP5 of the 2026-12-23 node-page work order: what a job's output says about how far along it is and what it
measured (A5.1-A5.5, A5.8); WP15: what is read without a declaration is plain syntax only, and everything else
is declared (A15.2, A15.3)."""

from __future__ import annotations

import pytest

from grove.api import Task
from grove.runtime._contracts import WatchSpec
from grove.runtime.patterns import compile_output
from grove.runtime.progress import DECLARED_LINE_CHARS, SERIES_POINT_CAP, parse_progress

# What the built-in methods declare (``methods/*/method.yml``): the line that counts the stage that is running, a
# step line, a bar that redraws its line, and a line a progress bar starts
METHOD_DEFAULTS = {
    "progress": [
        "Epoch {done-1}/{total}",
        "step {done}/{total}",
        "{percent}|{*}| {done}/{total} [{*}",
        "{done}/{total} [{*}",
    ]
}


def _read(text: str, section: dict[str, object] | None = None) -> dict[str, object]:
    return parse_progress(text, compile_output(section) if section is not None else None)  # type: ignore[return-value]


def _progress(text: str, section: dict[str, object] | None = None) -> dict[str, object]:
    return dict(_read(text, section)["progress"] or {})  # type: ignore[call-overload]


def _curves(out: dict[str, object]) -> dict[str, dict[str, object]]:
    """Each curve's unit and points, without how its x is numbered and how often it was printed."""
    return {name: {"unit": entry["unit"], "points": entry["points"]} for name, entry in out["series"].items()}  # type: ignore[attr-defined]


def test_without_a_declaration_only_plain_syntax_is_read() -> None:
    """A15.2: ``name=value`` for any name, a line that is only a percentage, a line that is only ``done/total``."""
    out = _read("power=3.2\nval_acc: 0.93\nlatency_us=675\n")
    assert _curves(out) == {
        "power": {"unit": None, "points": [[1.0, 3.2]]},
        "val_acc": {"unit": None, "points": [[1.0, 0.93]]},
        "latency": {"unit": "us", "points": [[1.0, 675.0]]},
    }
    assert _progress("42%\n") == {"done": None, "total": None, "percent": 42, "label": "42%"}
    assert _progress("450/1000\n") == {"done": 450, "total": 1000, "percent": 45.0, "label": "450/1000"}


def test_without_a_declaration_nothing_of_a_field_is_read() -> None:
    """A15.2: the lines training scripts write on their own are the method's to declare; the base knows none."""
    for text in (
        " 37%|███▏    | 1850/5000 [00:12<00:20, 150it/s]",
        "Epoch 2/5",
        "step 450/1000",
        "1850/5000 [====>.......] loss=0.3",
    ):
        out = _read(text)
        assert out["progress"] is None, text
    assert _curves(_read(" 37%|███▏    | 1850/5000 [00:12<00:20, 150it/s]")) == {}
    # A line a progress bar starts has a reading after it, and that is plain syntax
    assert _curves(_read("1850/5000 [====>.......] loss=0.3")) == {"loss": {"unit": None, "points": [[1.0, 0.3]]}}


def test_the_progress_statements_the_method_declares_are_read() -> None:
    """A15.3 with what the built-in methods declare: the same readings as before the declarations (WP5)."""
    assert _progress(" 37%|███▏    | 1850/5000 [00:12<00:20, 150it/s]", METHOD_DEFAULTS) == {
        "done": 1850,
        "total": 5000,
        "percent": 37,
        "label": "1850/5000",
    }
    # The stage that is running is not the one that is done: ``{done-1}``
    assert _progress("Epoch 2/5", METHOD_DEFAULTS) == {"done": 1, "total": 5, "percent": 20.0, "label": "epoch 2/5"}
    assert _progress("epoch 1/2", METHOD_DEFAULTS) == {"done": 0, "total": 2, "percent": 0.0, "label": "epoch 1/2"}
    assert _progress("step 450/1000", METHOD_DEFAULTS) == {
        "done": 450,
        "total": 1000,
        "percent": 45.0,
        "label": "step 450/1000",
    }
    # A line a progress bar starts
    out = _read("1850/5000 [====>.......] loss=0.3", METHOD_DEFAULTS)
    assert out["progress"] == {"done": 1850, "total": 5000, "percent": 37.0, "label": "1850/5000"}
    assert _curves(out) == {"loss": {"unit": None, "points": [[1.0, 0.3]]}}


def test_a_template_is_matched_as_written_whatever_the_case_and_the_whitespace() -> None:
    """A15.3: the template's words as they are, not case-sensitive, any whitespace, found in a line."""
    section = {"progress": ["Epoch {done-1}/{total}", "step {done}/{total}"]}
    assert _progress("  EPOCH   10 / 50   done", section) == {
        "done": 9,
        "total": 50,
        "percent": 18.0,
        "label": "epoch 10/50",
    }
    assert _progress("[info] STEP  450 / 1000", section) == {
        "done": 450,
        "total": 1000,
        "percent": 45.0,
        "label": "step 450/1000",
    }
    # Another way of writing it is another template: the template's words are matched as they are
    assert _progress("[info] Step:450/1000", section) == {}
    # The template's first word is a whole word, and a number is not the tail of a longer one
    assert _progress("substep 450/1000", section) == {}
    assert _progress("step 1450/1000", section)["done"] == 1450
    assert _progress("step 450/10000 extra", section) == {
        "done": 450,
        "total": 10000,
        "percent": 4,
        "label": "step 450/10000",
    }


def test_the_last_progress_statement_wins_and_in_one_line_the_first_declared() -> None:
    text = "epoch 1/2\nstep 10/100\nEpoch 2/2\n"
    assert _progress(text, METHOD_DEFAULTS)["label"] == "epoch 2/2"
    # A bar that carries the stage it is in: the stage line was declared first, so it says how far along
    both = {"progress": ["Epoch {done-1}/{total}", "{percent}|{*}| {done}/{total} [{*}"]}
    line = "Epoch 3/9  37%|███▏    | 1850/5000 [00:12<00:20, 150it/s]"
    assert _progress(line, both) == {"done": 2, "total": 9, "percent": 22.0, "label": "epoch 3/9"}
    swapped = {"progress": ["{percent}|{*}| {done}/{total} [{*}", "Epoch {done-1}/{total}"]}
    assert _progress(line, swapped) == {"done": 1850, "total": 5000, "percent": 37, "label": "1850/5000"}


def test_a_bar_that_redraws_one_line_leaves_only_its_last_state() -> None:
    text = "".join(
        f"\r{percent}%|{'#' * (percent // 10)}| {percent * 50}/5000 [00:01<00:10, 100it/s]" for percent in range(1, 31)
    )
    assert _progress(text, METHOD_DEFAULTS) == {"done": 1500, "total": 5000, "percent": 30, "label": "1500/5000"}
    assert _read(text, METHOD_DEFAULTS)["series"] == {}


def test_what_scripts_print_as_metrics_is_read_into_curves() -> None:
    """A name is read as it is written: one or two words, possibly ending in a unit; the value may carry one."""
    text = "Epoch 02/05 loss: 0.3123 - val_acc: 0.9801\nepoch 1/2 test acc=98.7200%\nlatency_us=675.2\n"
    out = _read(text, METHOD_DEFAULTS)
    assert out["progress"] == {"done": 0, "total": 2, "percent": 0.0, "label": "epoch 1/2"}
    assert _curves(out) == {
        "loss": {"unit": None, "points": [[1.0, 0.3123]]},
        "val_acc": {"unit": None, "points": [[1.0, 0.9801]]},
        "test acc": {"unit": "pct", "points": [[1.0, 98.72]]},
        "latency": {"unit": "us", "points": [[1.0, 675.2]]},
    }


def test_a_curve_keeps_its_points_in_order_and_its_unit_when_one_is_printed() -> None:
    text = "train loss=0.9\nval loss: 0.8\ntrain_loss = 0.7\ntop1=95%\nrmse=0.30 mse=0.09\n"
    series = _curves(_read(text))
    # A name is a curve of its own, spelled as it is spelled; each curve counts its own points
    assert series["train loss"] == {"unit": None, "points": [[1.0, 0.9]]}
    assert series["train_loss"] == {"unit": None, "points": [[1.0, 0.7]]}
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
        "INFO: 7 files\n"
        "at 12:00:05\n"
    )
    assert _read(text) == {"progress": None, "series": {}}
    # Any name is read, where it is a name: a number of anything is a reading of it
    assert _curves(_read("step_time=12ms\nbatch=32\n")) == {
        "step_time": {"unit": "ms", "points": [[1.0, 12.0]]},
        "batch": {"unit": None, "points": [[1.0, 32.0]]},
    }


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
    # The curve the pattern names is its own; the plain syntax reads the line it did not read, under the name
    # that line spells (``val_acc`` is not the pattern's ``val acc``: no rule of the base says they are one)
    assert _curves(out) == {
        "val acc": {"unit": "pct", "points": [[1.0, 0.97], [2.0, 0.98]]},
        "val_acc": {"unit": None, "points": [[1.0, 0.5]]},
    }
    assert out["progress"] == {"done": 2, "total": 3, "percent": 67, "label": "2/3"}


def test_a_line_a_declaration_read_is_not_read_again_by_the_plain_syntax() -> None:
    """A15.3: one reading per line, the declared one's; the rest of the line is the plain syntax's."""
    out = _read("score: 0.93\n", {"metrics": ["score: {value}"]})
    assert _curves(out) == {"指标 1": {"unit": None, "points": [[1.0, 0.93]]}}
    out = _read("score 0.93 power=3.2\n", {"metrics": ["score {value}"]})
    assert _curves(out) == {
        "指标 1": {"unit": None, "points": [[1.0, 0.93]]},
        "power": {"unit": None, "points": [[1.0, 3.2]]},
    }
    # What a declaration states of how far along a job is is the progress, whatever the plain syntax reads
    out = _read("42%\n450/1000\n", {"progress": [{"template": "{done}/{total}", "label": "at {done} of {total}"}]})
    assert out["progress"] == {"done": 450, "total": 1000, "percent": 45.0, "label": "at 450 of 1000"}


def test_a_declared_pattern_without_a_value_group_is_left_alone_and_a_broken_one_too() -> None:
    out = parse_progress("acc=0.9\n", [r"acc (?P<number>[\d.]+)", r"acc(?P<value>[\d.]+", r"acc="])
    assert _curves(out) == {"acc": {"unit": None, "points": [[1.0, 0.9]]}}


def test_a_curve_says_how_its_x_is_numbered_and_how_often_the_metric_was_printed() -> None:
    # The whole log is read in steps elsewhere: a step needs to know where a curve's numbering stands
    text = "\n".join(f"step {number}/100000 loss={number}" for number in range(1, SERIES_POINT_CAP + 40))
    entry = _read(text)["series"]["loss"]
    assert entry["x"] == "index" and entry["count"] == SERIES_POINT_CAP + 39  # type: ignore[index]
    assert len(entry["points"]) == SERIES_POINT_CAP and entry["points"][-1] == [  # type: ignore[index]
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
    assert parse_progress("Epoch 2/5\n", None)["progress"] is None


def test_a_declaration_reads_the_first_part_of_a_long_line() -> None:
    """A progress statement or a reading is short, so a declaration looks for it in the first
    ``DECLARED_LINE_CHARS`` of a line; the plain syntax reads the whole line."""
    section = {"metrics": [{"template": "{name}={value}", "name": "read"}]}
    assert DECLARED_LINE_CHARS == 2048
    near, far = "7 " * 750 + "loss=0.3\n", "7 " * 1500 + "loss=0.4\n"
    assert _curves(_read(near, section)) == {"read": {"unit": None, "points": [[1.0, 0.3]]}}
    assert _curves(_read(far, section)) == {"loss": {"unit": None, "points": [[1.0, 0.4]]}}
    assert _curves(_read(far)) == {"loss": {"unit": None, "points": [[1.0, 0.4]]}}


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
