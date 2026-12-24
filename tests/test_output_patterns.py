"""WP15 of the 2026-12-23 node-page work order: what a job's output looks like is declared, and the base knows no
field's words (A15.1, A15.3, A15.4, A15.7, A15.8).

The parser itself is in ``test_progress.py``; what the task page reads and the three layers in
``test_job_charts.py``; what lands in the run directory in ``test_core_engine.py``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from grove.runtime._experiment_runner import run_prepare
from grove.runtime._loader_config import load_project_config
from grove.runtime._loader_manifest import parse_method_manifest
from grove.runtime._measurements import check_research_spec
from grove.runtime.patterns import (
    PATTERNS_FILE,
    PLACEHOLDERS,
    compile_item,
    compile_output,
    merge_output,
    normalise_output,
    patterns_record,
    read_patterns,
    write_patterns,
)
from grove.runtime.progress import parse_progress

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "grove"
BUILT_IN = ("evoresearch", "evotrias", "genesis_nas", "greedy", "mcts", "nas_agent")

# What the built-in methods declare of what their jobs print
BUILT_IN_PROGRESS = [
    "Epoch {done-1}/{total}",
    "step {done}/{total}",
    "{percent}|{*}| {done}/{total} [{*}",
    "{done}/{total} [{*}",
]


# ---- A15.1: no field's word in the base


def _code_files() -> list[Path]:
    """The base's own code: Python and the page's scripts, without the third-party builds it ships."""
    return [
        path
        for path in sorted(SRC.rglob("*"))
        if path.suffix in (".py", ".js") and path.is_file() and "vendor" not in path.parts
    ]


def test_the_base_knows_no_field_s_words() -> None:
    """A15.1: nothing is read because a script of some field prints it; ``tests/test_architecture_boundaries.py``
    proves the same of its vocabulary, with no table of allowed words."""
    words = (r"\bepoch", r"tqdm", r"\bBUILTIN_METRICS\b", r"\bSPLITS\b", r"val_acc", r'"loss"', r"'loss'")
    offenders = [
        f"{path.relative_to(REPO).as_posix()}:{number}: {word}"
        for path in _code_files()
        for word in words
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(word, line, re.IGNORECASE)
    ]
    assert offenders == []


def test_the_contract_of_a_field_is_the_method_s_to_write() -> None:
    """Where the words are: in the six built-in methods' manifests, and nowhere else that is not a document."""
    for name in BUILT_IN:
        text = (REPO / "methods" / name / "method.yml").read_text(encoding="utf-8")
        assert "Epoch {done-1}/{total}" in text, name


# ---- The declarations


def test_a_template_is_compiled_to_read_what_it_says() -> None:
    """A15.3: its words as they are, not case-sensitive, any whitespace, found in a line; a number is whole."""
    (item,) = compile_output({"progress": ["Round {done-1}/{total}"]}).progress
    assert item.lead == "round" and item.offset == -1 and item.reads == frozenset({"done", "total"})
    patterns = compile_output({"progress": ["Round {done-1}/{total}"]})
    for text, expected in (
        ("ROUND 3/9", {"done": 2, "total": 9, "percent": 22.0, "label": "round 3/9"}),
        ("[info] round   10 / 50   done", {"done": 9, "total": 50, "percent": 18.0, "label": "round 10/50"}),
        ("round 1,000/2,000", {"done": 999, "total": 2000, "percent": 50.0, "label": "round 1,000/2,000"}),
    ):
        assert parse_progress(text, patterns)["progress"] == expected, text
    # The template's first word is a whole word
    assert parse_progress("around 3/9", patterns)["progress"] is None
    # A percentage is a number of at most three digits with its sign, and not the tail of a longer number
    (item,) = compile_output({"progress": ["at {percent}"]}).progress
    assert item.regex.search("at 42%") and item.regex.search("at 0.42%") and item.regex.search("at 100 %")
    assert not item.regex.search("at 1042%")


def test_an_item_may_fix_its_name_label_unit_and_metric() -> None:
    section = {
        "progress": [{"template": "{done}/{total}", "label": "stage {done} of {total}"}],
        "metrics": [{"template": "score {value}", "name": "score", "unit": "pct", "metric": "accuracy"}],
    }
    patterns = compile_output(section)
    out = parse_progress("3/7\nscore 91\nscore 92\n", patterns)
    assert out["progress"] == {"done": 3, "total": 7, "percent": 43.0, "label": "stage 3 of 7"}
    (curve,) = patterns.metrics
    assert (curve.name, curve.unit, curve.metric) == ("score", "pct", "accuracy")
    assert out["series"] == {
        "score": {"unit": "pct", "points": [[1.0, 91.0], [2.0, 92.0]], "x": "index", "count": 2, "metric": "accuracy"}
    }
    # What a pattern reads is put in its label as it was printed
    labelled = compile_output({"progress": [{"template": "{label}: {percent}", "label": "[{label}] {percent}"}]})
    assert parse_progress("fine-tune: 42%\n", labelled)["progress"]["label"] == "[fine-tune] 42%"


def test_the_template_s_leading_words_and_the_job_s_own_words_make_the_label() -> None:
    section = {
        "progress": [
            "Epoch {done-1}/{total}",
            "step {done}/{total}",
            "{percent}|{*}| {done}/{total} [{*}",
            "{label} {percent}",
        ]
    }
    patterns = compile_output(section)
    for text, label in (
        ("Epoch 2/5", "epoch 2/5"),
        ("Step 450/1000", "step 450/1000"),
        (" 37%|###    | 1850/5000 [00:12<00:20, 150it/s]", "1850/5000"),
        # What the job calls its stage is kept as it printed it
        ("Warmup 42%", "Warmup 42%"),
    ):
        assert parse_progress(text, patterns)["progress"]["label"] == label, text


def test_a_unit_after_a_value_is_read_three_ways() -> None:
    section = {"metrics": ["{name}: {value} {unit}", "{name}={value}%", {"template": "latency {value}", "unit": "ms"}]}
    out = parse_progress("throughput: 128 img/s\nscore=91.5%\nlatency 12\n", compile_output(section))
    assert {name: (entry["unit"], entry["points"]) for name, entry in out["series"].items()} == {
        "throughput": ("img/s", [[1.0, 128.0]]),
        "score": ("pct", [[1.0, 91.5]]),
        "指标 3": ("ms", [[1.0, 12.0]]),
    }


def test_a_regular_expression_is_a_declaration_too() -> None:
    """A15.4: ``{regex: …}`` with the named groups the watch's ``metrics_regex`` uses; that one still works."""
    section = {
        "metrics": [
            {"regex": r"iter (?P<step>\d+) \| (?P<split>\w+) (?P<name>\w+) (?P<value>[\d.]+)", "metric": "accuracy"},
            {"regex": r"tok/s (?P<value>\d+) (?P<unit>\w+)", "name": "tok/s"},
        ]
    }
    patterns = compile_output(section)
    assert [item.source for item in patterns.metrics] == [
        section["metrics"][0]["regex"],
        section["metrics"][1]["regex"],
    ]
    out = parse_progress("iter 7 | val score 0.93\ntok/s 1200 kib\n", patterns)
    assert {name: entry["points"] for name, entry in out["series"].items()} == {
        "val score": [[7.0, 0.93]],
        "tok/s": [[1.0, 1200.0]],
    }
    assert out["series"]["val score"]["x"] == "step" and out["series"]["val score"]["metric"] == "accuracy"
    assert out["series"]["tok/s"]["unit"] == "kib"
    # An item written as the one string of its mapping, quoted as the other templates are
    same = compile_output({"metrics": ["{regex: 'tok/s (?P<value>\\d+)', name: 'tok/s'}"]})
    assert parse_progress("tok/s 1200\n", same)["series"]["tok/s"]["points"] == [[1.0, 1200.0]]


@pytest.mark.parametrize(
    "section, where",
    [
        ({"tempos": []}, "output: unknown keys ['tempos']"),
        ("step {done}", "output must be a mapping"),
        ({"progress": 5}, "output.progress must be a list"),
        ({"metrics": 5}, "output.metrics must be a list"),
        ({"progress": ["no placeholder"]}, "output.progress[1]: 'no placeholder' has no placeholder"),
        ({"progress": ["{bogus}"]}, "output.progress[1]: '{bogus}' has no placeholder"),
        ({"progress": ["{value}"]}, "reads none of ['done', 'total', 'percent', 'label']"),
        ({"metrics": ["{done}/{total}"]}, "output.metrics[1]: '{done}/{total}' reads none of ['value']"),
        ({"metrics": [{"template": "{value}", "regex": "x"}]}, "says one of 'template' and 'regex'"),
        ({"metrics": [{"name": "score"}]}, "says one of 'template' and 'regex'"),
        ({"metrics": [{"template": "{value}", "bogus": 1}]}, "unknown keys ['bogus']"),
        ({"metrics": [{"template": "{value}", "metric": " "}]}, "'metric' must be a non-empty string"),
        ({"metrics": [{"regex": "(?P<value>["}]}, "bad regular expression"),
        ({"metrics": ["{regex: 'x'}"]}, "reads none of ['value']"),
        ({"metrics": ["{regex: 'x'"]}, "is neither a template nor an item"),
        ({"metrics": ["{name}={value}, {name}={value}"]}, "writes {name}, {value} more than once"),
    ],
)
def test_what_is_refused_and_where_it_says_so(section: Any, where: str) -> None:
    with pytest.raises(ValueError, match=re.escape(where)):
        normalise_output(section)
    assert normalise_output(None) == {"progress": [], "metrics": []}


# A line that keeps looking like the start of a progress bar and never is one
_MANY_A_BAR_STARTS = "x" * 40 + " a " + "y" * 40 + " b; loss=0.5; 37%| " + "z" * 40


def test_a_template_costs_no_more_than_its_line() -> None:
    """What a declaration makes the base do is bounded by the line it reads. No two quantifiers in a row match
    the same characters (the whitespace beside a wildcard is the wildcard's), a template that starts with
    ``{*}`` is compiled without it (a match is the leftmost there is either way), two ``{*}`` in a row are one,
    and however long a line is, a declaration reads its first ``DECLARED_LINE_CHARS`` only. Before this the line
    below took seconds, the square of its length and more."""
    bars = compile_output({"progress": ["{percent}|{*}| {done}/{total} [{*}"]})
    wildcard, space = r"(?:\.\*\?|\[\^\\r\\n\]\*\?)", r"(?:\\s\*|\\s\+)"
    assert not re.search(f"{space}{wildcard}|{wildcard}{space}", bars.progress[0].regex.pattern)
    assert parse_progress(" 37%|### | 1850/5000 [00:12<00:20, 150it/s]", bars)["progress"]["done"] == 1850
    led = compile_output({"metrics": ["{*}loss={value}"]})
    plain = compile_output({"metrics": ["loss={value}"]})
    assert led.metrics[0].regex.pattern == plain.metrics[0].regex.pattern
    assert parse_progress("val_loss=0.3\n", led) == parse_progress("val_loss=0.3\n", plain)
    (twice,) = compile_output({"progress": ["{*} {*}{done}/{total}"]}).progress
    assert twice.regex.pattern.count(".*?") == 1 and twice.lead == ""
    started = time.perf_counter()
    out = parse_progress(_MANY_A_BAR_STARTS * 2048, compile_output({"progress": BUILT_IN_PROGRESS}))
    assert time.perf_counter() - started < 1.0
    assert out["progress"] is None and out["series"]["loss"]["count"] == 2048


def test_a_line_without_a_template_s_own_words_is_not_searched() -> None:
    """A template's words as it was written are in every line it reads, whichever case either is in: a line that
    lacks one is not searched for it. A regular expression has no words of its own and is always searched for."""
    (stage,) = compile_output({"progress": ["Epoch {done-1}/{total}"]}).progress
    assert stage.must == ("epoch", "/")
    tuning = compile_output({"metrics": ["Fine tune {value}"]})
    assert tuning.metrics[0].must == ("fine", "tune")
    assert parse_progress("FINE\tTUNE 0.3\n", tuning)["series"]["指标 1"]["points"] == [[1.0, 0.3]]
    assert parse_progress("retune 0.3\n", tuning)["series"] == {}
    (regex,) = compile_output({"metrics": [{"regex": "x (?P<value>\\d)"}]}).metrics
    assert regex.must == ()


def test_one_item_written_alone_stands_for_a_list_of_one() -> None:
    assert normalise_output({"progress": "Round {done}/{total}"}) == {
        "progress": ["Round {done}/{total}"],
        "metrics": [],
    }
    assert normalise_output({"metrics": {"regex": "x (?P<value>\\d)"}}) == {
        "progress": [],
        "metrics": [{"regex": "x (?P<value>\\d)"}],
    }


def test_the_same_declaration_is_compiled_once_and_layers_replace_whole_lists() -> None:
    section = {"progress": ["Round {done}/{total}"], "metrics": ["m {value}"]}
    assert compile_output(section) is compile_output(json.loads(json.dumps(section)))
    assert compile_output(None) is compile_output({}) is compile_output(None)
    (item,) = compile_output({"progress": ["Round {done}/{total}"]}).progress
    assert compile_item("Round {done}/{total}", kind="progress", where="w").regex.pattern == item.regex.pattern
    low = {"progress": ["low {done}"], "metrics": ["m1 {value}"]}
    high = {"progress": ["high {done}"]}
    assert merge_output(low, high, None) == {"progress": ["high {done}"], "metrics": ["m1 {value}"]}
    assert merge_output(None, {}, {"metrics": ["m2 {value}"]}) == {"progress": [], "metrics": ["m2 {value}"]}


def test_patterns_json_keeps_what_was_declared_and_who_declared_it(tmp_path: Path) -> None:
    declared = {"progress": ["Stage {done}/{total}"], "metrics": [{"regex": "x (?P<value>\\d)", "metric": "x"}]}
    record = patterns_record(declared, task_id="t-0004", at=12.5)
    assert record == {**declared, "task_id": "t-0004", "at": 12.5}
    assert read_patterns(tmp_path) is None
    write_patterns(tmp_path, record)
    assert json.loads((tmp_path / PATTERNS_FILE).read_text(encoding="utf-8")) == record
    assert read_patterns(tmp_path) == declared
    # A file that cannot be read declares nothing, and so does an empty declaration
    (tmp_path / PATTERNS_FILE).write_text("{not json", encoding="utf-8")
    assert read_patterns(tmp_path) is None
    (tmp_path / PATTERNS_FILE).write_text(json.dumps(patterns_record({})), encoding="utf-8")
    assert read_patterns(tmp_path) == {"progress": [], "metrics": []}
    with pytest.raises(ValueError, match="no placeholder"):
        patterns_record({"progress": ["no placeholder"]})


# ---- Where a declaration is written


def test_grove_yml_declares_what_the_jobs_print_and_a_bad_template_says_where_it_is(tmp_path: Path) -> None:
    declared = {"progress": ["Round {done-1}/{total}"], "metrics": ["m1 {value}"]}
    (tmp_path / "grove.yml").write_text(
        yaml.safe_dump({"method": "nas_agent", "output": declared, "inputs": {"goal": "x"}}), encoding="utf-8"
    )
    config = load_project_config(tmp_path)
    assert config.output == declared and config.to_dict()["output"] == declared
    (tmp_path / "grove.yml").write_text(
        "method: nas_agent\noutput:\n  progress:\n    - 'no placeholder'\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match=re.escape("grove.yml output.progress[1]: 'no placeholder'")):
        load_project_config(tmp_path)
    (tmp_path / "grove.yml").write_text("method: nas_agent\noutputs: {}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"Unknown top-level keys in grove\.yml: \['outputs'\]"):
        load_project_config(tmp_path)
    (tmp_path / "grove.yml").write_text("method: nas_agent\n", encoding="utf-8")
    assert load_project_config(tmp_path).output == {} and "output" not in load_project_config(tmp_path).to_dict()


def test_method_yml_declares_what_its_jobs_print_and_a_bad_template_says_where_it_is(tmp_path: Path) -> None:
    folder = tmp_path / "nas_agent"
    folder.mkdir()
    manifest = {
        "name": "nas_agent",
        "spec": "3.2",
        "description": "A method of a test",
        "entry": "flow.py:Method",
        "output": {"progress": ["Stage {done}/{total}"]},
    }
    (folder / "method.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    assert parse_method_manifest(folder)["output"] == {"progress": ["Stage {done}/{total}"], "metrics": []}
    manifest["output"] = {"metrics": [{"regex": "(?P<value>["}]}
    (folder / "method.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape("method.yml output.metrics[1]: bad regular expression")):
        parse_method_manifest(folder)


_SPEC: dict[str, Any] = {
    "directions": {"loss": "min", "latency_us": "min"},
    "metrics_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["primary", "auxiliary"],
        "properties": {
            "primary": {
                "type": "object",
                "additionalProperties": False,
                "required": ["loss"],
                "properties": {"loss": {"type": "number"}},
            },
            "auxiliary": {
                "type": "object",
                "additionalProperties": False,
                "required": ["latency_us"],
                "properties": {"latency_us": {"type": "number"}},
            },
        },
    },
    "result_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["selected_runs", "primary", "auxiliary"],
        "properties": {
            "selected_runs": {
                "type": "array",
                "minItems": 1,
                "uniqueItems": True,
                "items": {"type": "integer", "minimum": 1},
            },
            "primary": {
                "type": "object",
                "additionalProperties": False,
                "required": ["loss"],
                "properties": {"loss": {"type": "number"}},
            },
            "auxiliary": {
                "type": "object",
                "additionalProperties": False,
                "required": ["latency_us"],
                "properties": {"latency_us": {"type": "number"}},
            },
        },
    },
}


def _prepared_project(root: Path, output: Any) -> Path:
    """A project as ``/grove-prepare`` leaves it, whose spec declares ``output`` when it is not ``None``."""
    proj = root / "proj"
    proj.mkdir(parents=True)
    for args in (["init"], ["config", "user.email", "p@g.local"], ["config", "user.name", "P"]):
        subprocess.run(["git", *args], cwd=proj, check=True, capture_output=True)
    (proj / "research.md").write_text("---\ntitle: T\n---\nCut latency.\n", encoding="utf-8")
    spec = {**_SPEC, **({"output": output} if output is not None else {})}
    (proj / "research_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    for number, loss in ((1, 0.50), (2, 0.54)):
        run = proj / "baseline" / f"run-{number}"
        run.mkdir(parents=True)
        (run / "metrics.json").write_text(
            json.dumps({"primary": {"loss": loss}, "auxiliary": {"latency_us": 40.0}}), encoding="utf-8"
        )
    (proj / "baseline" / "result.json").write_text(
        json.dumps({"selected_runs": [1, 2], "primary": {"loss": 0.52}, "auxiliary": {"latency_us": 40.0}}),
        encoding="utf-8",
    )
    (proj / "evaluator.py").write_text("print('ok')\n", encoding="utf-8")
    for args in (["add", "-A"], ["commit", "-q", "-m", "prepared"]):
        subprocess.run(["git", *args], cwd=proj, check=True, capture_output=True)
    return proj


def test_the_research_spec_may_declare_output_and_a_bad_template_says_where_it_is() -> None:
    check_research_spec(_SPEC)
    declared = {"progress": ["Stage {done}/{total}"]}
    check_research_spec({**_SPEC, "output": declared})
    with pytest.raises(ValueError, match=re.escape("research_spec output.progress[1]: 'no placeholder'")):
        check_research_spec({**_SPEC, "output": {"progress": ["no placeholder"]}})
    with pytest.raises(ValueError, match="Invalid research_spec keys"):
        check_research_spec({**_SPEC, "outputs": {}})


def _prepare(root: Path, output: Any) -> dict[str, Any]:
    """What the trusted prepare stage outputs for a project whose spec declares ``output`` (nothing when ``None``)."""
    proj = _prepared_project(root, output)
    task = root / "task"
    task.mkdir()
    before = Path.cwd()
    try:
        os.chdir(proj)
        return run_prepare(
            {
                "research": "research.md",
                "spec": "research_spec.json",
                "baseline_dir": "baseline",
                "evaluator": ["$GROVE_PYTHON", "evaluator.py", "--output-dir", "{output_dir}"],
                "fixed_paths": ["evaluator.py"],
            },
            task,
        )
    finally:
        os.chdir(before)


def test_the_prepare_stage_gives_the_run_what_its_spec_declared(tmp_path: Path) -> None:
    declared = {"progress": ["Stage {done}/{total}"], "metrics": ["{name}: {value}"]}
    assert _prepare(tmp_path / "a", declared)["output"] == declared
    # A spec that says nothing of the kind gives an empty section, and the prepare still runs
    assert _prepare(tmp_path / "b", None)["output"] == {}


# ---- A15.7, A15.8: the built-in methods and the written examples


@pytest.mark.parametrize("name", BUILT_IN)
def test_every_built_in_method_declares_the_progress_its_jobs_print(name: str) -> None:
    """A15.7: the six ``method.yml`` carry the declaration, so their runs read progress without the project
    saying so (``tests/methods`` runs them; ``test_job_charts.py`` reads a task page by a method's declaration)."""
    declared = parse_method_manifest(REPO / "methods" / name)["output"]
    assert declared == {"progress": BUILT_IN_PROGRESS, "metrics": []}
    assert compile_output(declared) is compile_output({"progress": BUILT_IN_PROGRESS})


def _contract() -> str:
    text = (REPO / "docs" / "web" / "panel-contract.md").read_text(encoding="utf-8")
    (section,) = [part for part in re.split(r"(?m)^## ", text) if part.startswith("九、")]
    return section


def test_the_examples_of_the_contract_read_what_the_contract_says_they_read() -> None:
    """A15.8: the declaration printed in the contract compiles, and reads the lines the contract quotes."""
    section = _contract()
    (block,) = re.findall(r"```yaml\n(.*?)```", section, re.DOTALL)
    declared = yaml.safe_load(block)["output"]
    patterns = compile_output(declared)
    assert declared["progress"] == BUILT_IN_PROGRESS
    read = parse_progress(
        "Epoch 2/5\n"
        "step 450/1000\n"
        " 37%|###    | 1850/5000 [00:12<00:20, 150it/s]\n"
        "450/1000 [====>.......]\n"
        "[train] loss 0.5112 (acc 91.23%)\n"
        "iter 12 of 30 score 0.937\n",
        patterns,
    )
    assert {name: entry["points"] for name, entry in read["series"].items()} == {
        "loss": [[1.0, 0.5112]],
        "acc": [[1.0, 91.23]],
        "score": [[12.0, 0.937]],
    }
    assert read["series"]["score"]["metric"] == "score" and read["series"]["score"]["x"] == "step"
    assert read["progress"] == {"done": 450, "total": 1000, "percent": 45.0, "label": "450/1000"}
    # The placeholders the contract lists are the placeholders there are, and the other way round
    table = section.split("**模板**", 1)[1].split("模板里的文字", 1)[0]
    listed = set(re.findall(r"`(\{[a-z*]+\})`", table)) - {"{done-1}"}
    assert listed == {f"{{{name}}}" for name in PLACEHOLDERS}


def test_the_templates_the_prepare_skill_shows_are_ones_the_base_reads() -> None:
    skill = (SRC / "host" / "templates" / "PREPARE_SKILL.md").read_text(encoding="utf-8")
    progress = json.loads(re.search(r'"progress": (\[.*?\])\s+and', skill).group(1))
    metrics = json.loads(re.search(r'"metrics": (\[.*?\])`', skill).group(1))
    patterns = compile_output({"progress": progress, "metrics": metrics})
    assert parse_progress("Epoch 3/7\n", patterns)["progress"] == {
        "done": 2,
        "total": 7,
        "percent": 29.0,
        "label": "epoch 3/7",
    }
    assert list(parse_progress("[train] loss 0.5\n", patterns)["series"]) == ["loss"]
    assert '"output"' in skill and "research_spec.json" in skill
