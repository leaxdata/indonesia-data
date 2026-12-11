"""OpenStreetMap POI search via Overpass for the Indonesia Data MCP server.

Guardrails (same design as the Apify OSM Actor, live-verified 2026-12-10):
- Default endpoint VK Maps (permissive "any project" policy, same-day-fresh
  data) with Private.coffee fallback. The FOSSGIS community instance
  (overpass-api.de) is never used: its policy discourages commercial use.
- ODbL attribution ("© OpenStreetMap contributors") on every row.
- Only public business tags published on the place itself are returned
  (whitelist); no personal data is collected or inferred.
- One sequential request per call, descriptive User-Agent, bounded retries
  on transient 429/504 / XML error documents.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import httpx

DEFAULT_ENDPOINT = "https://maps.vk.com/osm/tools/overpass/api/interpreter"
FALLBACK_ENDPOINTS = [DEFAULT_ENDPOINT, "https://overpass.private.coffee/api/interpreter"]
USER_AGENT = "IndonesiaDataMCP/0.1 (OpenStreetMap POI search; contact via MCPize listing)"
ATTRIBUTION = "© OpenStreetMap contributors"
LICENSE_NOTE = "ODbL 1.0 — https://www.openstreetmap.org/copyright"

CATEGORIES = {
    "restaurant": [["amenity", "restaurant"]],
    "cafe": [["amenity", "cafe"]],
    "pharmacy": [["amenity", "pharmacy"]],
    "minimarket": [["shop", "convenience|supermarket"]],
    "workshop": [["shop", "car_repair"]],
    "salon": [["shop", "hairdresser|beauty"]],
    "clinic": [["amenity", "clinic|doctors"]],
    "school": [["amenity", "school"]],
    "hotel": [["tourism", "hotel"]],
    "atm": [["amenity", "atm"]],
}

TAG_WHITELIST = [
    "name", "amenity", "shop", "tourism", "healthcare", "brand", "operator",
    "cuisine", "addr:housenumber", "addr:street", "addr:neighbourhood",
    "addr:subdistrict", "addr:city", "addr:postcode", "phone",
    "contact:phone", "website", "contact:website", "opening_hours",
    "wheelchair", "outdoor_seating", "internet_access",
]


class OsmError(Exception):
    pass


def _escape(value) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _tag_filter(key, value):
    if "|" in value:
        return f'["{key}"~"^({value})$"]'
    return f'["{key}"="{_escape(value)}"]'


def area_candidates(area_name):
    trimmed = re.sub(r"\s+", " ", str(area_name or "").strip())
    if not trimmed:
        return []
    match = re.match(r"^(kota|kabupaten)\s+(.+)$", trimmed, re.I)
    if match:
        titled = match.group(1)[0].upper() + match.group(1)[1:].lower()
        return list(dict.fromkeys([trimmed, f"{titled} {match.group(2)}"]))
    return list(dict.fromkeys([trimmed, f"Kota {trimmed}", f"Kabupaten {trimmed}"]))


NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"


def resolve_area_bbox(area_name, *, transport=None):
    """Resolve an Indonesian city/regency name to a bounding box via
    Nominatim. Bbox Overpass queries are far faster than administrative
    area queries, which matters behind the MCPize gateway deadline.
    Returns None on any failure (caller falls back to the area query)."""
    try:
        with httpx.Client(transport=transport, timeout=10.0) as client:
            response = client.get(
                NOMINATIM_URL,
                params={"q": f"{area_name}, Indonesia", "format": "jsonv2",
                        "limit": 1},
                headers={"User-Agent": USER_AGENT,
                         "Accept": "application/json"})
        if response.status_code != 200:
            return None
        results = response.json()
        if not isinstance(results, list) or not results:
            return None
        bb = results[0].get("boundingbox") or []
        south, north, west, east = (float(bb[0]), float(bb[1]),
                                    float(bb[2]), float(bb[3]))
        if south >= north or west >= east:
            return None
        return {"south": south, "west": west, "north": north, "east": east}
    except Exception:
        return None


def build_query(*, category, area_name=None, bounding_box=None,
                max_results=50, timeout_secs=25) -> str:
    filters = CATEGORIES.get(category)
    if not filters:
        raise OsmError(f"Unknown category '{category}'. Valid: {', '.join(CATEGORIES)}")
    if not area_name and not bounding_box:
        raise OsmError("Provide area_name or bounding_box.")
    if area_name and bounding_box:
        raise OsmError("Provide area_name or bounding_box, not both.")
    limit = max(1, min(int(max_results) or 50, 500))
    lines = [f"[out:json][timeout:{timeout_secs}];"]
    if bounding_box:
        try:
            south, west = float(bounding_box["south"]), float(bounding_box["west"])
            north, east = float(bounding_box["north"]), float(bounding_box["east"])
        except (KeyError, TypeError, ValueError) as exc:
            raise OsmError(f"bounding_box needs numeric south/west/north/east: {exc}") from None
        if south >= north or west >= east:
            raise OsmError("bounding_box must satisfy south < north and west < east.")
        area_filter = f"({south},{west},{north},{east})"
    else:
        lines.append(f'area["name"="{_escape(area_name)}"]["boundary"="administrative"]->.searchArea;')
        area_filter = "(area.searchArea)"
    lines.append("(")
    for key, value in filters:
        lines.append(f"  nwr{_tag_filter(key, value)}{area_filter};")
    lines.append(");")
    lines.append(f"out center {limit};")
    return "\n".join(lines)


def _pick_coordinates(element):
    if isinstance(element.get("lat"), (int, float)) and isinstance(element.get("lon"), (int, float)):
        return element["lat"], element["lon"], "node"
    center = element.get("center") or {}
    if isinstance(center.get("lat"), (int, float)) and isinstance(center.get("lon"), (int, float)):
        return center["lat"], center["lon"], "center"
    bounds = element.get("bounds") or {}
    vals = [bounds.get(k) for k in ("minlat", "minlon", "maxlat", "maxlon")]
    if all(isinstance(v, (int, float)) for v in vals):
        return (vals[0] + vals[2]) / 2, (vals[1] + vals[3]) / 2, "bounds-center"
    return None, None, None


def normalize_element(element, *, category, area_label=None, extracted_at=None):
    if not isinstance(element, dict) or not isinstance(element.get("id"), int) or not element.get("type"):
        return None
    tags = element.get("tags") or {}
    lat, lon, source = _pick_coordinates(element)
    if lat is None or lon is None:
        return None
    parts = {
        "houseNumber": tags.get("addr:housenumber") or None,
        "street": tags.get("addr:street") or None,
        "neighbourhood": tags.get("addr:neighbourhood") or tags.get("addr:subdistrict") or None,
        "city": tags.get("addr:city") or None,
        "postcode": tags.get("addr:postcode") or None,
    }
    street_line = " ".join(p for p in (parts["houseNumber"], parts["street"]) if p)
    address = ", ".join(p for p in (street_line, parts["neighbourhood"],
                                    parts["city"], parts["postcode"]) if p) or None
    clean_tags = {k: tags[k] for k in TAG_WHITELIST if tags.get(k)}
    row = {
        "osmId": element["id"],
        "osmType": element["type"],
        "osmRef": f"{element['type']}/{element['id']}",
        "osmUrl": f"https://www.openstreetmap.org/{element['type']}/{element['id']}",
        "name": tags.get("name") or None,
        "category": category,
        "area": area_label,
        "latitude": lat,
        "longitude": lon,
        "coordinateSource": source,
        "address": address,
        "addressParts": parts,
        "tags": clean_tags,
        "attribution": ATTRIBUTION,
        "license": LICENSE_NOTE,
        "extractedAt": extracted_at or datetime.now(timezone.utc).isoformat(),
    }
    phone = tags.get("phone") or tags.get("contact:phone")
    if phone:
        row["phone"] = phone
    website = tags.get("website") or tags.get("contact:website")
    if website:
        row["website"] = website
    if tags.get("opening_hours"):
        row["openingHours"] = tags["opening_hours"]
    return row


def normalize_elements(elements, *, category, area_label=None, include_unnamed=False):
    rows, seen = [], set()
    extracted_at = datetime.now(timezone.utc).isoformat()
    for element in elements or []:
        row = normalize_element(element, category=category,
                                area_label=area_label, extracted_at=extracted_at)
        if not row or (not include_unnamed and not row["name"]):
            continue
        if row["osmRef"] in seen:
            continue
        seen.add(row["osmRef"])
        rows.append(row)
    return rows


def _fetch_once(client, endpoint, query):
    response = client.post(endpoint, data={"data": query},
                           headers={"User-Agent": USER_AGENT,
                                    "Accept": "application/json"})
    if response.status_code == 200:
        try:
            payload = response.json()
        except ValueError:
            remark_match = re.search(r"<remark>(.*?)</remark>", response.text, re.S)
            detail = remark_match.group(1).strip()[:300] if remark_match else response.text[:200]
            raise OsmError(f"Overpass returned an XML error document: {detail}")
        if not isinstance(payload, dict) or not isinstance(payload.get("elements"), list):
            raise OsmError("Overpass response did not contain an elements array.")
        return payload
    raise OsmError(f"Overpass HTTP {response.status_code}: {response.text[:300]}")


def fetch_overpass(query, *, endpoints=None, transport=None, retry_delays=(1, 3)):
    endpoints = endpoints or FALLBACK_ENDPOINTS
    last_error = None
    with httpx.Client(transport=transport, timeout=35.0) as client:
        for endpoint in endpoints:
            for attempt in range(len(retry_delays) + 1):
                if attempt:
                    time.sleep(retry_delays[attempt - 1])
                try:
                    return _fetch_once(client, endpoint, query), endpoint
                except httpx.HTTPError as exc:
                    last_error = OsmError(f"Network error: {exc}")
                    continue
                except OsmError as exc:
                    last_error = exc
                    if "HTTP 429" not in str(exc) and "HTTP 504" not in str(exc) \
                            and "XML error document" not in str(exc):
                        break
    raise last_error or OsmError("Overpass request failed on all endpoints.")


def search_businesses(*, category, area_name=None, bounding_box=None,
                      max_results=50, include_unnamed=False, transport=None):
    """Search one category. With area_name, tries Kota/Kabupaten variants
    until one returns elements (OSM boundaries are usually 'Kota X')."""
    if bounding_box:
        query = build_query(category=category, bounding_box=bounding_box,
                            max_results=max_results)
        payload, endpoint = fetch_overpass(query, transport=transport)
        rows = normalize_elements(payload["elements"], category=category,
                                  area_label="bounding box",
                                  include_unnamed=include_unnamed)
        return {"rows": rows, "areaUsed": "bounding box", "endpointUsed": endpoint,
                "rawElementCount": len(payload["elements"])}
    last_empty = None
    for candidate in area_candidates(area_name):
        bbox = resolve_area_bbox(candidate, transport=transport)
        if bbox:
            query = build_query(category=category, bounding_box=bbox,
                                max_results=max_results)
        else:
            query = build_query(category=category, area_name=candidate,
                                max_results=max_results)
        payload, endpoint = fetch_overpass(query, transport=transport)
        rows = normalize_elements(payload["elements"], category=category,
                                  area_label=candidate,
                                  include_unnamed=include_unnamed)
        result = {"rows": rows, "areaUsed": candidate, "endpointUsed": endpoint,
                  "rawElementCount": len(payload["elements"])}
        if rows:
            return result
        last_empty = result
    return last_empty or {"rows": [], "areaUsed": None, "endpointUsed": None,
                          "rawElementCount": 0}
