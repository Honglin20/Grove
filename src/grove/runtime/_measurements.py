"""Domain-neutral measurement schema validation, aggregation, and baseline dispersion helpers."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from statistics import fmean, stdev
from typing import Any

_TYPES: dict[str, Any] = {
    "object": lambda x: isinstance(x, Mapping),
    "array": lambda x: isinstance(x, list),
    "number": lambda x: type(x) in (int, float) and math.isfinite(x),
    "integer": lambda x: type(x) in (int, float) and float(x).is_integer(),
    "boolean": lambda x: type(x) is bool,
    "null": lambda x: x is None,
    "string": lambda x: isinstance(x, str),
}
_COUNTS = {"minItems", "maxItems", "minLength", "maxLength", "minProperties", "maxProperties"}
_BOUNDS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}


def require(ok: Any, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _check_keyword(name: str, arg: Any) -> bool:
    if name == "type":
        types = arg if isinstance(arg, list) else [arg]
        return bool(types) and all(t in _TYPES for t in types)
    if name in _COUNTS:
        return type(arg) is int and arg >= 0
    if name in _BOUNDS:
        return bool(_TYPES["number"](arg)) and (name != "multipleOf" or arg > 0)
    checks: dict[str, Any] = {
        "uniqueItems": lambda x: isinstance(x, bool),
        "required": lambda x: isinstance(x, list) and all(isinstance(k, str) for k in x),
        "enum": lambda x: isinstance(x, list) and bool(x),
        "const": lambda _: True,
        "pattern": lambda x: isinstance(x, str) and bool(re.compile(x)),
        "title": lambda x: isinstance(x, str),
        "description": lambda x: isinstance(x, str),
    }
    return name in checks and bool(checks[name](arg))


def _check_schema_node(schema: Any) -> None:
    require(isinstance(schema, Mapping), "Expected a schema object")
    for name, arg in schema.items():
        if name == "properties":
            require(isinstance(arg, Mapping), "Expected properties object")
            for child in arg.values():
                _check_schema_node(child)
        elif name == "additionalProperties" and type(arg) is bool:
            continue
        elif name in ("additionalProperties", "items", "not"):
            _check_schema_node(arg)
        elif name in ("anyOf", "oneOf", "allOf"):
            require(isinstance(arg, list) and arg, f"Invalid {name}")
            for child in arg:
                _check_schema_node(child)
        else:
            require(_check_keyword(name, arg), f"Invalid or unsupported schema keyword: {name}")


def _matches(value: Any, schema: Mapping[str, Any]) -> bool:
    try:
        validate_measurement(value, schema)
    except ValueError:
        return False
    return True


def _json_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False)


def _validate_contents(value: Any, schema: Mapping[str, Any], path: str) -> None:
    if isinstance(value, Mapping):
        require(set(schema.get("required", [])) <= set(value.keys()), f"{path}: missing required field")
        props = schema.get("properties") or {}
        extra_rule = schema.get("additionalProperties", True)
        for k, v in value.items():
            rule = props.get(k, extra_rule)
            require(rule is not False, f"{path}: unexpected {k}")
            if rule is not True:
                validate_measurement(v, rule, f"{path}.{k}")
    elif isinstance(value, list):
        if schema.get("uniqueItems"):
            require(len({_json_key(x) for x in value}) == len(value), f"{path}: duplicate items")
        item_schema = schema.get("items") or {}
        for i, x in enumerate(value):
            validate_measurement(x, item_schema, f"{path}[{i}]")
    elif isinstance(value, str):
        require(re.search(schema.get("pattern", ""), value) is not None, f"{path}: pattern mismatch")
    elif type(value) in (float, int):
        require(math.isfinite(value), f"{path}: non-finite measurement")
        require(schema.get("minimum", -math.inf) <= value <= schema.get("maximum", math.inf), f"{path}: out of bounds")
        require(
            schema.get("exclusiveMinimum", -math.inf) < value < schema.get("exclusiveMaximum", math.inf),
            f"{path}: out of exclusive bounds",
        )
        if "multipleOf" in schema:
            require(Decimal(str(value)) % Decimal(str(schema["multipleOf"])) == 0, f"{path}: multipleOf")


def validate_measurement(value: Any, schema: Mapping[str, Any], path: str = "metrics") -> None:
    types = schema.get("type", list(_TYPES))
    type_list = [types] if isinstance(types, str) else list(types)
    require(any(_TYPES[t](value) for t in type_list), f"{path}: expected {types}")
    if "const" in schema:
        require(_json_key(value) == _json_key(schema["const"]), f"{path}: wrong constant")
    if "enum" in schema:
        require(_json_key(value) in {_json_key(item) for item in schema["enum"]}, f"{path}: invalid enum")
    for word, predicate in (("allOf", all), ("anyOf", any), ("oneOf", lambda xs: sum(xs) == 1)):
        if word in schema:
            require(predicate(_matches(value, s) for s in schema[word]), f"{path}: failed {word}")
    if "not" in schema:
        require(not _matches(value, schema["not"]), f"{path}: disallowed value")
    kind = "Properties" if isinstance(value, Mapping) else ("Items" if isinstance(value, list) else None)
    if isinstance(value, str):
        kind = "Length"
    if kind:
        require(
            schema.get(f"min{kind}", 0) <= len(value) <= schema.get(f"max{kind}", math.inf),
            f"{path}: invalid length",
        )
    _validate_contents(value, schema, path)


def _closed_fields(schema: Mapping[str, Any], *, required: bool = True) -> Mapping[str, Any]:
    require(schema.get("type") == "object" and schema.get("additionalProperties") is False, "Expected closed object")
    fields = schema["properties"]
    req_list = schema.get("required", [])
    names = set(req_list)
    require(len(names) == len(req_list), "Duplicate required fields")
    require(names == set(fields.keys()) if required else names <= set(fields.keys()), "Inconsistent required fields")
    return fields


def _is_numeric_field(field: Mapping[str, Any]) -> bool:
    types = field.get("type")
    if types:
        return any(t in ("integer", "number") for t in (types if isinstance(types, list) else [types]))
    return any(_is_numeric_field(sub) for op in ("oneOf", "anyOf", "allOf") for sub in field.get(op, []))


def _check_measurement_groups(metrics: Mapping[str, Any], result: Mapping[str, Any]) -> set[str]:
    numeric: set[str] = set()
    for group in ("primary", "auxiliary"):
        fields = _closed_fields(metrics[group], required=(group == "primary"))
        out = _closed_fields(result[group], required=True)
        require(set(fields.keys()) == set(out.keys()), f"Inconsistent {group}")
        require(group != "primary" or bool(fields), "Missing primary objectives")
        for key, field in fields.items():
            if _is_numeric_field(field):
                require(field.get("type") in ("number", "integer"), f"Declare an explicit numeric type for {key}")
                require(
                    key in metrics[group].get("required", []) and out[key].get("type") == "number",
                    f"Invalid numeric {key}",
                )
                numeric.add(key)
            else:
                require(group == "auxiliary" and out[key].get("type") == "array", f"Invalid observation {key}")
                if key not in metrics[group].get("required", []):
                    validate_measurement(None, out[key].get("items", {}), key)
    return numeric


def check_research_spec(spec: Mapping[str, Any]) -> None:
    """Validate a ``research_spec.json`` document. Besides its three parts it may say, under ``output``, what the
    project's jobs print as progress and as readings (work order WP15); a template that cannot be read is refused."""
    required = {"directions", "metrics_schema", "result_schema"}
    keys = set(spec.keys())
    require(required <= keys and keys <= required | {"output"}, "Invalid research_spec keys")
    if "output" in spec:
        from grove.runtime.patterns import normalise_output

        normalise_output(spec["output"], where="research_spec output")
    directions = spec["directions"]
    require(isinstance(directions, Mapping), "directions must be an object")
    for name in ("metrics_schema", "result_schema"):
        _check_schema_node(spec[name])
    metrics = _closed_fields(spec["metrics_schema"], required=True)
    result = _closed_fields(spec["result_schema"], required=True)
    valid_groups = set(metrics.keys()) == {"primary", "auxiliary"} and set(result.keys()) == {
        "primary",
        "auxiliary",
        "selected_runs",
    }
    require(valid_groups, "Invalid groups")
    runs = result["selected_runs"]
    require(
        runs.get("type") == "array"
        and runs.get("minItems", 0) >= 1
        and runs.get("uniqueItems") is True
        and (runs.get("items") or {}).get("type") == "integer"
        and (runs.get("items") or {}).get("minimum", 0) >= 1,
        "Invalid selected_runs",
    )
    numeric = _check_measurement_groups(metrics, result)
    pri_keys = set(metrics["primary"]["properties"].keys())
    aux_keys = set(metrics["auxiliary"]["properties"].keys())
    require(not (pri_keys & aux_keys), "Duplicate measurement names")
    require(
        set(directions.keys()) == numeric and all(d in ("min", "max") for d in directions.values()),
        "Invalid directions",
    )


def aggregate_runs(spec: Mapping[str, Any], runs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate retained measurement runs into a validated ``result.json`` structure."""
    require(bool(runs), "No retained successful run")
    ids = [int(run["number"]) for run in runs]
    require(ids == sorted(set(ids)), "Out-of-order or duplicate run")
    result: dict[str, Any] = {"selected_runs": ids, "primary": {}, "auxiliary": {}}
    for run in runs:
        validate_measurement(run["metrics"], spec["metrics_schema"])
    directions = spec["directions"]
    for group in ("primary", "auxiliary"):
        for key in spec["metrics_schema"]["properties"][group]["properties"]:
            values = [run["metrics"][group].get(key) for run in runs]
            result[group][key] = fmean(values) if key in directions else values
    validate_measurement(result, spec["result_schema"], "result")
    return result


def compute_noise_std(spec: Mapping[str, Any], runs: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Compute sample standard deviation across repeated baseline runs for numeric measurements."""
    if len(runs) < 2:
        return {}
    directions = spec["directions"]
    noise: dict[str, float] = {}
    for group in ("primary", "auxiliary"):
        for key in spec["metrics_schema"]["properties"][group]["properties"]:
            if key not in directions:
                continue
            vals = [float(r["metrics"][group][key]) for r in runs if key in r["metrics"][group]]
            if len(vals) >= 2:
                noise[key] = float(stdev(vals))
    return noise


def digest_json(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode("utf-8")).hexdigest()


__all__ = [
    "aggregate_runs",
    "check_research_spec",
    "compute_noise_std",
    "digest_json",
    "require",
    "validate_measurement",
]
