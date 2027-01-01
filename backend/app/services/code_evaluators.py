"""Batch 16 (#539): deterministic code evaluators for eval cases.

Chosen per case, run next to the LLM judge, and cost nothing: no
model call, no external key. A failing code check fails the case
the same way a trajectory miss does, because a hard rule the output
broke is not a matter of judge taste.

Supported checks:
- contains: output contains a substring (case insensitive by default)
- exact: output equals a value, or the case expected output
- regex: output matches a regular expression (search, not full match)
- json_schema: output parses as JSON and fits a JSON Schema subset
  (type, properties, required, items, enum, minimum, maximum,
  minLength, maxLength, pattern, additionalProperties false)
- latency: case duration at or under max_ms
- cost: case cost at or under max_cost_usd
"""

import json
import re

CODE_EVALUATOR_TYPES = (
    "contains", "exact", "regex", "json_schema", "latency", "cost",
)

_MAX_PATTERN = 500
_MAX_OUTPUT_SCAN = 20000


def normalize_code_evaluators(raw) -> list[dict]:
    """Validate and normalize evaluator specs from a case payload.

    Raises ValueError with a readable reason on a bad spec, so the
    API can refuse the case at save time instead of storing a check
    that can never run.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("code_evaluators must be a list")
    if len(raw) > 10:
        raise ValueError("A case can carry at most 10 code evaluators")
    out = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each code evaluator must be an object")
        kind = str(item.get("type") or "").strip()
        if kind not in CODE_EVALUATOR_TYPES:
            raise ValueError(
                "Code evaluator type must be one of "
                + ", ".join(CODE_EVALUATOR_TYPES)
            )
        spec: dict = {"type": kind}
        if kind in ("contains", "exact", "regex"):
            value = item.get("value")
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{kind} evaluator value must be text")
            value = (value or "").strip()
            if kind in ("contains", "regex") and not value:
                raise ValueError(f"{kind} evaluator needs a value")
            if kind == "regex":
                if len(value) > _MAX_PATTERN:
                    raise ValueError("Regex pattern is too long")
                try:
                    re.compile(value)
                except re.error as exc:
                    raise ValueError(f"Invalid regex: {exc}") from exc
            spec["value"] = value
            if item.get("case_sensitive") is not None:
                spec["case_sensitive"] = bool(item["case_sensitive"])
        elif kind == "json_schema":
            schema = item.get("schema")
            if not isinstance(schema, dict) or not schema:
                raise ValueError("json_schema evaluator needs a schema object")
            spec["schema"] = schema
        elif kind == "latency":
            try:
                max_ms = float(item.get("max_ms"))
            except (TypeError, ValueError):
                raise ValueError("latency evaluator needs max_ms") from None
            if max_ms <= 0:
                raise ValueError("latency max_ms must be above zero")
            spec["max_ms"] = max_ms
        elif kind == "cost":
            try:
                max_cost = float(item.get("max_cost_usd"))
            except (TypeError, ValueError):
                raise ValueError("cost evaluator needs max_cost_usd") from None
            if max_cost < 0:
                raise ValueError("cost max_cost_usd cannot be negative")
            spec["max_cost_usd"] = max_cost
        out.append(spec)
    return out


def _schema_errors(value, schema: dict, path: str = "$") -> list[str]:
    errors: list[str] = []
    if not isinstance(schema, dict):
        return errors
    if "enum" in schema and value not in (schema.get("enum") or []):
        errors.append(f"{path} is not one of the allowed values")
    kind = schema.get("type")
    type_ok = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "boolean": isinstance(value, bool),
        "null": value is None,
    }
    if kind in type_ok and not type_ok[kind]:
        errors.append(f"{path} must be {kind}")
        return errors
    if isinstance(value, dict):
        for key in schema.get("required") or []:
            if key not in value:
                errors.append(f"{path}.{key} is required")
        props = schema.get("properties") or {}
        for key, sub in props.items():
            if key in value and isinstance(sub, dict):
                errors.extend(_schema_errors(value[key], sub, f"{path}.{key}"))
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errors.append(f"{path}.{key} is not allowed")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, entry in enumerate(value):
            errors.extend(_schema_errors(entry, schema["items"], f"{path}[{index}]"))
    if isinstance(value, str):
        if schema.get("minLength") is not None and len(value) < int(schema["minLength"]):
            errors.append(f"{path} is shorter than minLength")
        if schema.get("maxLength") is not None and len(value) > int(schema["maxLength"]):
            errors.append(f"{path} is longer than maxLength")
        pattern = schema.get("pattern")
        if pattern:
            try:
                if not re.search(str(pattern)[:_MAX_PATTERN], value[:_MAX_OUTPUT_SCAN]):
                    errors.append(f"{path} does not match the pattern")
            except re.error:
                errors.append(f"{path} pattern is invalid")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if schema.get("minimum") is not None and value < float(schema["minimum"]):
            errors.append(f"{path} is below minimum")
        if schema.get("maximum") is not None and value > float(schema["maximum"]):
            errors.append(f"{path} is above maximum")
    return errors


def run_code_evaluators(
    test_case: dict,
    output: str,
    duration_ms: float | None = None,
    cost_usd: float | None = None,
) -> list[dict]:
    """Run every code evaluator on one case output. Pure and free."""
    specs = test_case.get("code_evaluators") or []
    text = output or ""
    results = []
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        kind = spec.get("type")
        passed = False
        detail = ""
        if kind == "contains":
            needle = str(spec.get("value") or "")
            if spec.get("case_sensitive"):
                passed = needle in text
            else:
                passed = needle.lower() in text.lower()
            detail = (
                f"Output contains {needle!r}" if passed
                else f"Output does not contain {needle!r}"
            )
        elif kind == "exact":
            expected = str(spec.get("value") or test_case.get("expected_output") or "")
            if spec.get("case_sensitive"):
                passed = text.strip() == expected.strip()
            else:
                passed = text.strip().lower() == expected.strip().lower()
            detail = "Output matches exactly" if passed else "Output differs from the exact value"
        elif kind == "regex":
            pattern = str(spec.get("value") or "")[:_MAX_PATTERN]
            try:
                flags = 0 if spec.get("case_sensitive") else re.IGNORECASE
                passed = bool(re.search(pattern, text[:_MAX_OUTPUT_SCAN], flags))
                detail = (
                    "Output matches the regex" if passed
                    else "Output does not match the regex"
                )
            except re.error as exc:
                passed = False
                detail = f"Invalid regex: {exc}"
        elif kind == "json_schema":
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                passed = False
                detail = "Output is not valid JSON"
            else:
                errors = _schema_errors(parsed, spec.get("schema") or {})
                passed = not errors
                detail = "JSON fits the schema" if passed else "; ".join(errors[:5])
        elif kind == "latency":
            limit = float(spec.get("max_ms") or 0)
            if duration_ms is None:
                passed = False
                detail = "No duration recorded for this case"
            else:
                passed = float(duration_ms) <= limit
                detail = f"Took {round(float(duration_ms))}ms, limit {round(limit)}ms"
        elif kind == "cost":
            limit = float(spec.get("max_cost_usd") or 0)
            actual = float(cost_usd or 0.0)
            passed = actual <= limit
            detail = f"Cost ${actual:.6f}, limit ${limit:.6f}"
        else:
            continue
        results.append({"type": kind, "passed": bool(passed), "detail": detail})
    return results


def code_evaluator_summary(results: list[dict]) -> dict | None:
    if not results:
        return None
    passed = sum(1 for r in results if r.get("passed"))
    return {
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "all_passed": passed == len(results),
    }
