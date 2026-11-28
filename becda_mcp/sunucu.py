"""Becda MCP server (stdio). Read-only by default (prediction, rule inspection, simulation, ZDR telemetry) plus draft-only rule staging."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from . import __version__
from .sema import Schema, SchemaError

TIMEOUT_S = 15
BATCH_MAX = 100
ITEM_ID_MAX = 200

mcp = FastMCP("becda")
_state: dict[str, Any] = {}


def _config() -> dict[str, Any]:
    """Build (once) the runtime configuration from the environment."""
    if _state:
        return _state
    key = os.environ.get("BECDA_API_KEY", "").strip()
    tenant = os.environ.get("BECDA_TENANT", "").strip()
    if not key or not tenant:
        raise ToolError("Becda is not configured: set BECDA_API_KEY and BECDA_TENANT.")
    try:
        schema = Schema.load(os.environ.get("BECDA_SCHEMA") or None, os.environ.get("BECDA_HASH_SALT") or None)
    except SchemaError as e:
        raise ToolError(str(e)) from None
    base = os.environ.get("BECDA_BASE_URL", "https://api.becda.com").strip().rstrip("/")
    _state.update(key=key, tenant=tenant, base=base, schema=schema)
    return _state


def _call(method: str, path: str, body: dict | None = None) -> dict:
    c = _config()
    url = f"{c['base']}/v2/tenants/{urllib.parse.quote(c['tenant'], safe='')}/{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {c['key']}", "Content-Type": "application/json", "User-Agent": "becda-mcp/0.1",
        "X-Becda-Client": f"mcp/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read() or b"{}").get("error", {})
        except ValueError:
            err = {}
        raise ToolError(f"Becda API error {e.code} ({err.get('code', 'unknown')}): "
                        f"{err.get('message', 'request failed')}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ToolError("Cannot reach the Becda API (network error or timeout). Try again later.") from None
    except ValueError:
        raise ToolError("The Becda API returned an invalid response.") from None


def _record(fields: Any, text: Any, item_id: Any) -> tuple[dict, dict]:
    s: Schema = _config()["schema"]
    try:
        norm = s.fields_out(fields)
        body: dict[str, Any] = {"fields": norm}
        t = s.text_out(text)
        if t:
            body["text"] = t
        if item_id is not None:
            body["item_id"] = str(item_id)[:ITEM_ID_MAX]
    except SchemaError as e:
        raise ToolError(str(e)) from None
    return body, norm


@mcp.tool()
def becda_predict(fields: dict, text: str | None = None, item_id: str | None = None) -> dict:
    """Look up the decision memory for one record. Returns the suggested code, confidence, whether it is
    auto-approved, a reason, and the normalized fields that were sent."""
    body, norm = _record(fields, text, item_id)
    res = _call("POST", "predict", body)
    res["normalized_fields"] = norm
    return res


@mcp.tool()
def becda_predict_batch(records: list[dict]) -> dict:
    """Look up the decision memory for up to 100 records. Each record has the keys fields, text (optional) and
    item_id (optional). Returns one result per record plus the normalized fields of each record."""
    if not isinstance(records, list) or not records:
        raise ToolError("'records' must be a non-empty list.")
    if len(records) > BATCH_MAX:
        raise ToolError(f"At most {BATCH_MAX} records per call.")
    bodies, norms = [], []
    for i, r in enumerate(records):
        if not isinstance(r, dict):
            raise ToolError(f"Record {i} must be an object.")
        try:
            b, n = _record(r.get("fields"), r.get("text"), r.get("item_id"))
        except ToolError as e:
            raise ToolError(f"Record {i}: {e}") from None
        bodies.append(b)
        norms.append(n)
    res = _call("POST", "predict-batch", {"records": bodies})
    res["normalized_fields"] = norms
    return res


@mcp.tool()
def becda_status() -> dict:
    """Show the memory state of the configured tenant: observation counts, cold start flag, alarm and closed codes."""
    return _call("GET", "status")


@mcp.tool()
def becda_explain(result: dict) -> str:
    """Turn one becda_predict result into a short plain-English explanation for a person. Runs locally."""
    if not isinstance(result, dict):
        raise ToolError("'result' must be a becda_predict result object.")
    code = result.get("code")
    reason = str(result.get("reason") or "no reason was given")[:300]
    if result.get("rule_applied") is True:
        stage = str(result.get("rule_stage") or "pre")
        action = str(result.get("rule_action") or "human_review")
        row = result.get("rule_row")
        row_txt = f" row #{row}" if row is not None else ""
        if action == "override":
            return f"A tenant {stage}-rule ({row_txt.strip() or 'hard rule'}) locked code {str(code)[:40]} automatically. Reason: {reason}"
        if action == "reject":
            return f"A tenant {stage}-rule ({row_txt.strip() or 'hard rule'}) rejected this record. Reason: {reason}"
        sug = f" Suggested code: {str(code)[:40]}." if code not in (None, "") else ""
        return f"A tenant {stage}-rule ({row_txt.strip() or 'hard rule'}) routed this record to human review.{sug} Reason: {reason}"
    if code in (None, ""):
        lines = ["Becda has no code to suggest for this record."]
    else:
        lines = [f"Becda suggests code {str(code)[:40]}."]
    conf = result.get("confidence")
    if isinstance(conf, (int, float)) and not isinstance(conf, bool):
        lines[0] = lines[0][:-1] + f" (confidence {conf:.2f})."
    if result.get("auto_approved") is True:
        lines.append("It is safe to process this record automatically.")
        lines.append(f"Reason: {reason}")
    else:
        lines.append("It is not approved for automatic processing.")
        lines.append(f"Reason: {reason}")
        lines.append("A person must confirm the code before the record is processed.")
    return " ".join(lines)


@mcp.tool()
def becda_rules_summary() -> dict:
    """Read the tenant's active company and policy decision rules (pre-rules and post-rules) together with plain-English summaries. Safe with read-only keys."""
    return _call("GET", "rules")


@mcp.tool()
def becda_rules_simulate(
    fields: dict,
    text: str | None = None,
    pre_rules: dict | None = None,
    post_rules: dict | None = None,
) -> dict:
    """Dry-run current or proposed pre/post decision rules against this tenant's real memory with zero quota cost and zero side effects. Safe with read-only keys."""
    body, norm = _record(fields, text, None)
    if pre_rules is not None:
        body["pre_rules"] = pre_rules
    if post_rules is not None:
        body["post_rules"] = post_rules
    res = _call("POST", "rules/test", body)
    res["normalized_fields"] = norm
    return res


@mcp.tool()
def becda_rules_telemetry(limit: int = 20) -> dict:
    """Inspect ZDR-safe live decision rule hit counts and the latest recent events (never contains invoice content, supplier names or amounts). Safe with read-only keys."""
    lim = max(1, min(int(limit), 100))
    return _call("GET", f"rules-telemetry?limit={lim}")


@mcp.tool()
def becda_rules_templates(template_id: str | None = None) -> dict:
    """List Becda's tested decision rule templates (12 categories, basic and advanced) and this tenant's own saved templates; pass template_id to get one with its full JDM table, required fields, example record and plain-language summary. Start from a template and adapt thresholds instead of writing rules from scratch. Safe with read-only keys."""
    if template_id:
        return _call("GET", "rule-templates?id=" + urllib.parse.quote(str(template_id), safe=":"))
    return _call("GET", "rule-templates")


@mcp.tool()
def becda_rules_save_draft(
    pre_rules: dict | None = None,
    post_rules: dict | None = None,
    enabled: bool = True,
) -> dict:
    """Save a validated JDM decision table as a DRAFT only (never publishes to live traffic). Requires a full write key; a person must review and publish it in the Becda Portal, where the draft is labelled as written by an agent."""
    return _call("POST", "rules/draft", {
        "pre_rules": pre_rules,
        "post_rules": post_rules,
        "enabled": bool(enabled),
    })


def main() -> None:
    key = os.environ.get("BECDA_API_KEY", "")
    if key and not key.startswith("becda_ro_"):
        print("becda-mcp: full-access key used; prefer a read-only key (becda_ro_...).", file=sys.stderr)
    if not key or not os.environ.get("BECDA_TENANT"):
        print("becda-mcp: BECDA_API_KEY and BECDA_TENANT must be set.", file=sys.stderr)
        raise SystemExit(2)
    try:
        _config()
    except ToolError as e:
        print(f"becda-mcp: {e}", file=sys.stderr)
        raise SystemExit(2)
    # Açılış kontrolü: anahtar bu kiracıya mı bağlı, salt okunur mu (sunucu söyler). Ağ yoksa yalnız uyarı.
    try:
        kim = _call("GET", "whoami")
        if not kim.get("read_only"):
            print("becda-mcp: the server reports a full-access key; prefer a read-only key (becda_ro_...).",
                  file=sys.stderr)
    except ToolError as e:
        if "error 401" in str(e) or "error 403" in str(e):
            print(f"becda-mcp: {e}", file=sys.stderr)
            raise SystemExit(2)
        print(f"becda-mcp: startup check skipped: {e}", file=sys.stderr)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
