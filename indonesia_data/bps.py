"""BPS WebAPI client + normalization for the Indonesia Data MCP server.

Compliance guardrails (same design as the Apify BPS Actor, live-verified
2026-12-10):
- Bring-your-own-key only: the caller's own BPS WebAPI key is passed per
  call, sent only to webapi.bps.go.id as the documented `key` path segment,
  never stored, and redacted from every error message.
- Official API only (https://webapi.bps.go.id/v1/api/); no scraping.
- Every returned row carries BPS citation fields plus the required
  attribution sentence "Layanan ini menggunakan API Badan Pusat Statistik
  (BPS)."
- Conservative pacing and bounded retries honoring HTTP 429/Retry-After.
"""

from __future__ import annotations

import re
import time
from datetime import date
from urllib.parse import quote

import httpx

BPS_API_BASE = "https://webapi.bps.go.id/v1/api"
BPS_SOURCE_AUTHOR = "Badan Pusat Statistik (BPS)"
BPS_ATTRIBUTION_SENTENCE = "Layanan ini menggunakan API Badan Pusat Statistik (BPS)."
USER_AGENT = "indonesia-data-mcp/0.1 (+https://webapi.bps.go.id/developer/)"


class BpsError(Exception):
    def __init__(self, message: str, code: str = "bps_api_error"):
        super().__init__(message)
        self.code = code


def redact_key(text, api_key):
    if text is None or not api_key:
        return text
    return str(text).replace(api_key, "***KEY***")


def _seg(value) -> str:
    return quote(str(value), safe="")


def _multi(values, separator):
    if values is None:
        return None
    items = values if isinstance(values, (list, tuple)) else [values]
    cleaned = [str(v).strip() for v in items if str(v).strip()]
    return separator.join(_seg(v) for v in cleaned) if cleaned else None


def build_list_url(*, model, key, lang="ind", domain=None, var=None, th=None,
                   turvar=None, vervar=None, turth=None, sub=None, page=None,
                   keyword=None) -> str:
    if not model:
        raise ValueError("model is required")
    if not key:
        raise BpsError("A BPS WebAPI key is required. Register free at "
                       "https://sso-pst.bps.go.id/register", code="bps_auth_error")
    parts = [BPS_API_BASE, "list", "model", _seg(model), "lang", _seg(lang)]
    if domain is not None:
        parts += ["domain", _seg(domain)]
    if sub is not None:
        parts += ["sub", _seg(sub)]
    # Live-verified 2026-12-10: th multi-values use literal ';', var accepts
    # one integer on the data route.
    for name, value, sep in (("var", var, ","), ("turvar", turvar, ","),
                             ("vervar", vervar, ","), ("th", th, ";"),
                             ("turth", turth, ",")):
        joined = _multi(value, sep)
        if joined:
            parts += [name, joined]
    if keyword:
        parts += ["keyword", _seg(keyword)]
    if page is not None:
        parts += ["page", _seg(page)]
    parts += ["key", _seg(key)]
    return "/".join(parts)


def public_source_url(url: str) -> str:
    return re.sub(r"/key/[^/]+$", "", str(url))


def extract_list(payload):
    data = (payload or {}).get("data")
    if isinstance(data, list) and len(data) == 2 and isinstance(data[1], list):
        return data[0] or {}, data[1]
    if isinstance(data, list):
        return {}, data
    return {}, []


def _first(*values):
    for v in values:
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return None


def normalize_variable_item(item=None):
    item = item or {}
    return {
        "variableId": _first(item.get("var_id"), item.get("id"), item.get("val")),
        "title": _first(item.get("title"), item.get("name"), item.get("label")),
        "subjectId": _first(item.get("sub_id"), item.get("subject_id")),
        "subjectName": _first(item.get("sub_name"), item.get("subject_name")),
        "unit": _first(item.get("unit")),
        "notes": _first(item.get("notes"), item.get("note")),
    }


def normalize_period_item(item=None):
    item = item or {}
    label = _first(item.get("th_name"), item.get("th"), item.get("label"),
                   item.get("name"), item.get("title"))
    year_match = re.search(r"(19|20)\d{2}", label) if label else None
    return {
        "periodId": _first(item.get("th_id"), item.get("id"), item.get("val")),
        "label": label,
        "year": int(year_match.group(0)) if year_match else None,
    }


def parse_bps_value(raw):
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return raw if raw == raw and abs(raw) != float("inf") else None
    text = str(raw).strip()
    if text in ("", "-", "..", "..."):
        return None
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", text):
        try:
            return float(text.replace(".", "").replace(",", "."))
        except ValueError:
            return None
    if re.fullmatch(r"-?\d+(,\d+)?", text):
        try:
            return float(text.replace(",", "."))
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def _dimension_entries(entries):
    out = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        val = _first(entry.get("val"), entry.get("id"), entry.get("value"))
        if val is None:
            continue
        out.append({
            "val": val,
            "label": _first(entry.get("label"), entry.get("name"), entry.get("title")),
            "unit": _first(entry.get("unit")),
            "subjectName": _first(entry.get("subj"), entry.get("sub_name"),
                                  entry.get("subject_name")),
        })
    return out


def build_citation(source_title, source_url, accessed_date=None):
    day = str(accessed_date or date.today().isoformat())[:10]
    url = source_url or "https://webapi.bps.go.id/developer/"
    return {
        "sourceTitle": source_title or "BPS Dynamic Table",
        "sourceAuthor": BPS_SOURCE_AUTHOR,
        "sourceUrl": url,
        "accessedDate": day,
        "sourceAttribution": f"Sumber: Badan Pusat Statistik (BPS), diakses {day}, {url}",
        "apiAttribution": BPS_ATTRIBUTION_SENTENCE,
    }


def normalize_dynamic_data(payload, *, domain_code=None, domain_name=None,
                           source_url=None, accessed_date=None, max_rows=None):
    payload = payload or {}
    dims = {
        "vervar": _dimension_entries(payload.get("vervar")),
        "var": _dimension_entries(payload.get("var")),
        "turvar": _dimension_entries(payload.get("turvar")),
        # Live payloads name these tahun/turtahun (verified 2026-12-10).
        "th": _dimension_entries(payload.get("tahun") or payload.get("th")),
        "turth": _dimension_entries(payload.get("turtahun") or payload.get("turth")),
    }
    for name in ("turvar", "turth", "vervar"):
        if not dims[name]:
            dims[name] = [{"val": "0", "label": None, "unit": None, "subjectName": None}]

    def label_of(dim, val):
        for entry in dims[dim]:
            if entry["val"] == str(val):
                return entry["label"]
        return None

    datacontent = payload.get("datacontent") or {}
    rows = []
    matched = set()

    def push(codes, raw, composite_key, warning=None):
        var_dim = next((d for d in dims["var"] if d["val"] == str(codes["var"])), {})
        variable_name = label_of("var", codes["var"])
        period_label = label_of("th", codes["th"])
        year_match = re.search(r"(19|20)\d{2}", str(period_label)) if period_label else None
        row = {
            "domainCode": domain_code,
            "domainName": domain_name,
            "variableId": str(codes["var"]) if codes["var"] is not None else None,
            "variableName": variable_name,
            "variableUnit": var_dim.get("unit"),
            "subjectName": var_dim.get("subjectName"),
            "verticalVariableId": str(codes["vervar"]) if codes["vervar"] is not None else None,
            "verticalVariable": label_of("vervar", codes["vervar"]),
            "derivedVariableId": str(codes["turvar"]) if codes["turvar"] is not None else None,
            "derivedVariable": label_of("turvar", codes["turvar"]),
            "periodId": str(codes["th"]) if codes["th"] is not None else None,
            "period": int(year_match.group(0)) if year_match else None,
            "periodLabel": period_label,
            "derivedPeriodId": str(codes["turth"]) if codes["turth"] is not None else None,
            "derivedPeriod": label_of("turth", codes["turth"]),
            "value": parse_bps_value(raw),
            "valueRaw": raw,
            "compositeKey": composite_key,
            **build_citation(variable_name or "BPS Dynamic Table", source_url, accessed_date),
        }
        if warning:
            row["decodeWarning"] = warning
        rows.append(row)

    for vervar in dims["vervar"]:
        for var_dim in dims["var"]:
            for turvar in dims["turvar"]:
                for th in dims["th"]:
                    for turth in dims["turth"]:
                        key = f"{vervar['val']}{var_dim['val']}{turvar['val']}{th['val']}{turth['val']}"
                        if key in datacontent:
                            matched.add(key)
                            push({"vervar": vervar["val"], "var": var_dim["val"],
                                  "turvar": turvar["val"], "th": th["val"],
                                  "turth": turth["val"]}, datacontent[key], key)
                            if max_rows and len(rows) >= max_rows:
                                return rows

    for key, raw in datacontent.items():
        if key in matched:
            continue
        push({"vervar": None, "var": None, "turvar": None, "th": None, "turth": None},
             raw, key,
             warning="Composite key could not be matched to response dimensions; value preserved with raw key.")
        if max_rows and len(rows) >= max_rows:
            break
    return rows


class BpsClient:
    """Minimal BPS client. The key is held only for this client's lifetime
    (one MCP call) and is redacted from all errors."""

    def __init__(self, api_key, *, transport=None, max_retries=2, timeout=30.0):
        if not api_key or not isinstance(api_key, str):
            raise BpsError("A BPS WebAPI key is required. Register free at "
                           "https://sso-pst.bps.go.id/register", code="bps_auth_error")
        self._api_key = api_key
        self._max_retries = max_retries
        self._client = httpx.Client(
            transport=transport, timeout=timeout,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT})

    def close(self):
        self._client.close()

    def get_json(self, url):
        safe_url = redact_key(url, self._api_key)
        attempt = 0
        while True:
            try:
                response = self._client.get(url)
            except httpx.HTTPError as exc:
                if attempt >= self._max_retries:
                    raise BpsError(f"Network error calling BPS API ({safe_url}): "
                                   f"{redact_key(exc, self._api_key)}",
                                   code="bps_network_error") from None
                attempt += 1
                time.sleep(min(2 ** (attempt - 1), 8))
                continue
            try:
                payload = response.json()
            except ValueError:
                payload = None
            if response.status_code == 429 and attempt < self._max_retries:
                attempt += 1
                retry_after = response.headers.get("retry-after")
                wait = float(retry_after) if retry_after and retry_after.isdigit() else 2 ** (attempt - 1)
                time.sleep(min(wait, 30))
                continue
            if response.status_code >= 500 and attempt < self._max_retries:
                attempt += 1
                time.sleep(min(2 ** (attempt - 1), 8))
                continue
            if (response.status_code >= 400 or payload is None
                    or (isinstance(payload, dict) and payload.get("status") in ("Error", "error"))):
                api_message = (payload or {}).get("message") or (payload or {}).get("error") \
                    or ("Response was not valid JSON" if payload is None else f"HTTP {response.status_code}")
                message = f"BPS API error ({safe_url}): {redact_key(api_message, self._api_key)}"
                if response.status_code in (401, 403) or re.search(
                        r"(key|token|unauthor|forbidden|invalid.*(access|credential))",
                        str(api_message), re.I):
                    raise BpsError(message + ". Check that your BPS WebAPI key is valid.",
                                   code="bps_auth_error")
                raise BpsError(message)
            return payload

    def list(self, **params):
        return self.get_json(build_list_url(key=self._api_key, **params))

    def dynamic_data(self, *, domain, var, th, lang="ind", turvar=None,
                     vervar=None, turth=None):
        url = build_list_url(model="data", key=self._api_key, lang=lang,
                             domain=domain, var=var, th=th, turvar=turvar,
                             vervar=vervar, turth=turth)
        return self.get_json(url), public_source_url(url)
