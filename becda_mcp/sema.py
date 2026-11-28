"""Input normalization for the Becda MCP server (schema file, aliases, cleaners, salted hashing)."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from pathlib import Path
from typing import Any

MAX_FIELDS = 50
MAX_VALUE_CHARS = 200
DEFAULT_TEXT_MAX = 500
CLEANERS = ("strip", "upper", "lower", "digits", "number")


class SchemaError(ValueError):
    """Raised for invalid input or schema; the message is safe to show to the agent."""


def _number(v: str) -> str:
    """'20%' -> '20'; '0.20' stays '0.20'. No guessing: anything else is returned unchanged."""
    s = v.strip().replace(" ", "")
    if s.endswith("%"):
        s = s[:-1].strip()
    return s if re.fullmatch(r"[+-]?\d+([.,]\d+)?", s) else v


_CLEAN = {
    "strip": lambda v: v.strip(),
    "upper": lambda v: v.upper(),
    "lower": lambda v: v.lower(),
    "digits": lambda v: re.sub(r"\D", "", v),
    "number": _number,
}


def hash_value(value: str, salt: str) -> str:
    """'h:' + first 16 hex chars of HMAC-SHA256(salt, value)."""
    digest = hmac.new(salt.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()
    return "h:" + digest[:16]


class Schema:
    def __init__(self, spec: dict | None = None, salt: str | None = None):
        self.salt = salt or None
        self.fields: dict[str, dict] = {}
        self.alias: dict[str, str] = {}
        self.text_max = DEFAULT_TEXT_MAX
        self.unknown = "error"
        self.has_schema = spec is not None
        if spec is None:
            return
        if not isinstance(spec, dict) or not isinstance(spec.get("fields"), dict):
            raise SchemaError("Schema file must be a JSON object with a 'fields' object.")
        for name, d in spec["fields"].items():
            d = d or {}
            clean = d.get("clean", ["strip"])
            bad = [c for c in clean if c not in CLEANERS]
            if bad:
                raise SchemaError(f"Schema field '{name}' has unknown cleaners: {bad}. Allowed: {list(CLEANERS)}.")
            self.fields[name] = {"clean": list(clean), "hash": bool(d.get("hash", False))}
            for a in [name, *d.get("aliases", [])]:
                self.alias[str(a).strip().lower()] = name
        self.text_max = int(spec.get("text_max_chars", DEFAULT_TEXT_MAX))
        self.unknown = spec.get("unknown_fields", "error")
        if self.unknown not in ("error", "pass"):
            raise SchemaError("Schema 'unknown_fields' must be 'error' or 'pass'.")

    @classmethod
    def load(cls, path: str | None, salt: str | None) -> "Schema":
        if not path:
            return cls(None, salt)
        try:
            spec = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise SchemaError(f"Cannot read schema file: {type(e).__name__}") from None
        return cls(spec, salt)

    def _scalar(self, name: str, v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (str, int, float)):
            return str(v)
        raise SchemaError(f"Field '{name}' must be a string or number, not {type(v).__name__}.")

    def fields_out(self, fields: Any) -> dict[str, str]:
        if not isinstance(fields, dict):
            raise SchemaError("'fields' must be an object of field name to value.")
        if len(fields) > MAX_FIELDS:
            raise SchemaError(f"At most {MAX_FIELDS} fields per record.")
        out: dict[str, str] = {}
        if not self.has_schema:
            for k, v in fields.items():
                out[str(k).strip()] = self._scalar(k, v).strip()[:MAX_VALUE_CHARS]
            return out
        unknown = []
        for k, v in fields.items():
            canon = self.alias.get(str(k).strip().lower())
            if canon is None:
                if self.unknown == "error":
                    unknown.append(str(k)[:60])
                else:
                    out[str(k).strip()] = self._scalar(k, v).strip()[:MAX_VALUE_CHARS]
                continue
            val = self._scalar(k, v)
            for c in self.fields[canon]["clean"]:
                val = _CLEAN[c](val)
            if self.fields[canon]["hash"]:
                if not self.salt:
                    raise SchemaError(
                        f"Field '{canon}' must be hashed but BECDA_HASH_SALT is not set. "
                        "Set the same salt your ERP uses.")
                val = hash_value(val, self.salt) if val else val
            out[canon] = val[:MAX_VALUE_CHARS]
        if unknown:
            raise SchemaError(
                f"Unknown field(s): {sorted(unknown)}. Allowed field names: {sorted(self.alias)}. "
                "Fix the names and call again; nothing was sent.")
        return out

    def text_out(self, text: Any) -> str | None:
        if text is None:
            return None
        if not isinstance(text, str):
            raise SchemaError("'text' must be a string.")
        return text[: self.text_max]
