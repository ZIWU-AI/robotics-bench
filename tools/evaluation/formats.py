"""Strict JSON loading and offline, versioned evaluation schemas."""
from datetime import date, datetime
from functools import lru_cache
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from referencing.exceptions import NoSuchResource


VERSION = "0.1.0"
NAMESPACE = "urn:robotics-bench:evaluation:0.1.0:"
SCHEMAS = Path(__file__).resolve().parent / "schemas" / "v0.1"
FORMATS = FormatChecker()


class InputError(ValueError):
    """An input cannot be read as an unambiguous JSON document."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError("duplicate JSON object key: " + key)
        result[key] = value
    return result


def _nonfinite(value):
    raise InputError("non-finite JSON number: " + value)


def read_json(path):
    """Return the parsed document and the exact UTF-8 bytes used for digest binding."""
    try:
        raw = Path(path).read_bytes()
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                          parse_constant=_nonfinite)
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise InputError(f"cannot read {path}: {exc}") from exc
    return data, raw


@FORMATS.checks("date-time", raises=(ValueError, TypeError))
def _timestamp(value):
    if not isinstance(value, str):
        return True  # JSON Schema's type validator handles non-strings.
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", value):
        return False
    return datetime.fromisoformat(value.replace("Z", "+00:00")).utcoffset() is not None


@FORMATS.checks("date", raises=(ValueError, TypeError))
def _date(value):
    if not isinstance(value, str):
        return True
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)) and date.fromisoformat(value) is not None


@FORMATS.checks("uri", raises=(ValueError, TypeError))
def _uri(value):
    if not isinstance(value, str):
        return True
    if re.search(r"\s|[\x00-\x1f\x7f]", value) or re.search(r"%(?![a-fA-F0-9]{2})", value):
        return False
    parts = urlsplit(value)
    if not parts.scheme or not re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", parts.scheme):
        return False
    return parts.scheme not in ("http", "https") or bool(parts.hostname)


def _offline(uri):
    raise NoSuchResource(ref=uri)


@lru_cache(maxsize=1)
def validators():
    documents = {}
    registry = Registry(retrieve=_offline)
    for name in ("common", "manifest", "attempts"):
        data, _ = read_json(SCHEMAS / (name + ".schema.json"))
        Draft202012Validator.check_schema(data)
        documents[name] = data
        registry = registry.with_resource(data["$id"], Resource.from_contents(data))
    return {name: Draft202012Validator(data, registry=registry, format_checker=FORMATS)
            for name, data in documents.items()}


def _finite_issues(value, path):
    if isinstance(value, float) and not math.isfinite(value):
        yield {"code": "nonfinite", "path": path, "message": "numbers must be finite"}
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _finite_issues(item, path + "/" + str(key))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from _finite_issues(item, path + "/" + str(i))


def schema_issues(name, value, prefix):
    """Report paths and expectations, without echoing input values into diagnostics."""
    issues = list(_finite_issues(value, prefix))
    for error in validators()[name].iter_errors(value):
        path = prefix + "".join("/" + str(p).replace("~", "~0").replace("/", "~1")
                                for p in error.absolute_path)
        if error.validator in ("required", "additionalProperties"):
            message = error.message
        else:
            message = "does not satisfy " + str(error.validator) + " constraint"
        issues.append({"code": "schema." + str(error.validator), "path": path, "message": message})
    return issues
