"""Pure validation and aggregation of the bounded Pi measurement vocabulary."""

import hashlib
import json
import math
import re
from decimal import Decimal
from statistics import fmean

_TYPES = {
    "object": lambda x: isinstance(x, dict),
    "array": lambda x: isinstance(x, list),
    "number": lambda x: type(x) in (int, float) and math.isfinite(x),
    "integer": lambda x: type(x) in (int, float) and float(x).is_integer(),
    "boolean": lambda x: type(x) is bool,
    "null": lambda x: x is None,
    "string": lambda x: isinstance(x, str),
}
_COUNTS = {"minItems", "maxItems", "minLength", "maxLength", "minProperties", "maxProperties"}
_BOUNDS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def _check_keyword(name, arg):
    if name == "type":
        types = arg if isinstance(arg, list) else [arg]
        return types and all(t in _TYPES for t in types)
    if name in _COUNTS:
        return type(arg) is int and arg >= 0
    if name in _BOUNDS:
        return _TYPES["number"](arg) and (name != "multipleOf" or arg > 0)
    checks = {
        "uniqueItems": lambda x: isinstance(x, bool),
        "required": lambda x: isinstance(x, list) and all(isinstance(k, str) for k in x),
        "enum": lambda x: isinstance(x, list) and bool(x),
        "const": lambda _: True,
        "pattern": lambda x: isinstance(x, str) and re.compile(x),
        "title": lambda x: isinstance(x, str),
        "description": lambda x: isinstance(x, str),
    }
    return name in checks and checks[name](arg)


def _schema(schema):
    require(isinstance(schema, dict), "Expected a schema object")
    for name, arg in schema.items():
        if name == "properties":
            require(isinstance(arg, dict), "Expected properties object")
            for child in arg.values():
                _schema(child)
        elif name == "additionalProperties" and type(arg) is bool:
            continue
        elif name in ("additionalProperties", "items", "not"):
            _schema(arg)
        elif name in ("anyOf", "oneOf", "allOf"):
            require(isinstance(arg, list) and arg, f"Invalid {name}")
            for child in arg:
                _schema(child)
        else:
            require(_check_keyword(name, arg), f"Invalid or unsupported schema keyword: {name}")


def _matches(value, schema):
    try:
        validate(value, schema)
    except ValueError:
        return False
    return True


def _key(value):
    return json.dumps(value, sort_keys=True, allow_nan=False)


def _contents(value, schema, path):
    if isinstance(value, dict):
        require(set(schema.get("required", [])) <= value.keys(), f"{path}: missing required field")
        for k, v in value.items():
            rule = schema.get("properties", {}).get(k, schema.get("additionalProperties", True))
            require(rule is not False, f"{path}: unexpected {k}")
            if rule is not True:
                validate(v, rule, f"{path}.{k}")
    elif isinstance(value, list):
        if schema.get("uniqueItems"):
            require(len({_key(x) for x in value}) == len(value), f"{path}: duplicate items")
        for i, x in enumerate(value):
            validate(x, schema.get("items", {}), f"{path}[{i}]")
    elif isinstance(value, str):
        require(re.search(schema.get("pattern", ""), value), f"{path}: pattern mismatch")
    elif type(value) in (float, int):
        require(math.isfinite(value), f"{path}: non-finite measurement")
        require(schema.get("minimum", -math.inf) <= value <= schema.get("maximum", math.inf), f"{path}: out of bounds")
        require(
            schema.get("exclusiveMinimum", -math.inf) < value < schema.get("exclusiveMaximum", math.inf),
            f"{path}: out of exclusive bounds",
        )
        if "multipleOf" in schema:
            require(Decimal(str(value)) % Decimal(str(schema["multipleOf"])) == 0, f"{path}: multipleOf")


def validate(value, schema, path="metrics"):
    types = schema.get("type", list(_TYPES))
    require(any(_TYPES[t](value) for t in ([types] if isinstance(types, str) else types)), f"{path}: expected {types}")
    if "const" in schema:
        require(_key(value) == _key(schema["const"]), f"{path}: wrong constant")
    if "enum" in schema:
        require(_key(value) in map(_key, schema["enum"]), f"{path}: invalid enum")
    for word, predicate in (("allOf", all), ("anyOf", any), ("oneOf", lambda xs: sum(xs) == 1)):
        if word in schema:
            require(predicate(_matches(value, s) for s in schema[word]), f"{path}: failed {word}")
    if "not" in schema:
        require(not _matches(value, schema["not"]), f"{path}: disallowed value")
    kind = {list: "Items", str: "Length", dict: "Properties"}.get(type(value))
    if kind:
        require(
            schema.get("min" + kind, 0) <= len(value) <= schema.get("max" + kind, math.inf), f"{path}: invalid length"
        )
    _contents(value, schema, path)


def _fields(schema, required=True):
    require(schema.get("type") == "object" and schema.get("additionalProperties") is False, "Expected closed object")
    fields = schema["properties"]
    names = set(schema.get("required", []))
    require(len(names) == len(schema.get("required", [])), "Duplicate required fields")
    require(names == fields.keys() if required else names <= fields.keys(), "Inconsistent required fields")
    return fields


def _numeric(field):
    types = field.get("type")
    if types:
        return any(t in ("integer", "number") for t in (types if isinstance(types, list) else [types]))
    return any(_numeric(sub) for op in ("oneOf", "anyOf", "allOf") for sub in field.get(op, []))


def _check_measurement_groups(metrics, result):
    numeric = set()
    for group in ("primary", "auxiliary"):
        fields = _fields(metrics[group], group == "primary")
        out = _fields(result[group])
        require(fields.keys() == out.keys(), f"Inconsistent {group}")
        require(group != "primary" or fields, "Missing primary objectives")
        for key, field in fields.items():
            if _numeric(field):
                require(field.get("type") in ("number", "integer"), f"Declare an explicit numeric type for {key}")
                require(
                    key in metrics[group].get("required", []) and out[key]["type"] == "number", f"Invalid numeric {key}"
                )
                numeric.add(key)
            else:
                require(group == "auxiliary" and out[key]["type"] == "array", f"Invalid observation {key}")
                if key not in metrics[group].get("required", []):
                    validate(None, out[key].get("items", {}), key)
    return numeric


def check_spec(spec):
    require(set(spec) == {"directions", "metrics_schema", "result_schema"}, "Invalid research_spec keys")
    directions = spec["directions"]
    for name in ("metrics_schema", "result_schema"):
        _schema(spec[name])
    metrics = _fields(spec["metrics_schema"])
    result = _fields(spec["result_schema"])
    require(
        set(metrics) == {"primary", "auxiliary"} and set(result) == set(metrics) | {"selected_runs"}, "Invalid groups"
    )
    runs = result["selected_runs"]
    require(
        runs["type"] == "array"
        and runs.get("minItems", 0) >= 1
        and runs.get("uniqueItems")
        and runs["items"]["type"] == "integer"
        and runs["items"].get("minimum", 0) >= 1,
        "Invalid selected_runs",
    )
    numeric = _check_measurement_groups(metrics, result)
    require(
        not (metrics["primary"]["properties"].keys() & metrics["auxiliary"]["properties"].keys()),
        "Duplicate measurement names",
    )
    require(
        directions.keys() == numeric and all(d in ("min", "max") for d in directions.values()), "Invalid directions"
    )


def aggregate(spec, runs):
    """Runs are already restricted to the delivered checkpoint, in allocation order."""
    require(runs, "No retained successful run on the approved implementation")
    ids = [run["number"] for run in runs]
    require(ids == sorted(set(ids)), "Out-of-order or duplicate run")
    result = {"selected_runs": ids, "primary": {}, "auxiliary": {}}
    for run in runs:
        validate(run["metrics"], spec["metrics_schema"])
    for group in ("primary", "auxiliary"):
        for key in spec["metrics_schema"]["properties"][group]["properties"]:
            values = [run["metrics"][group].get(key) for run in runs]
            result[group][key] = fmean(values) if key in spec["directions"] else values
    validate(result, spec["result_schema"], "result")
    return result


def frontier(state):
    points = {"baseline": state["baseline"]["primary"]}
    points.update({k: w["result"]["primary"] for k, w in state["workers"].items() if w["stage"] == "completed"})
    signs = {k: 1 if state["spec"]["directions"][k] == "max" else -1 for k in points["baseline"]}

    def dominates(a, b):
        return a != b and all(sign * (a[k] - b[k]) >= 0 for k, sign in signs.items())

    return [key for key, point in points.items() if not any(dominates(other, point) for other in points.values())]


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()
