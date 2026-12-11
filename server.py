"""Indonesia Data MCP server.

Gives AI agents two Indonesian data tools in one server:
1. Official BPS (Badan Pusat Statistik) statistics via the BPS WebAPI,
   bring-your-own-key, with citation fields on every row.
2. OpenStreetMap local-business search for Indonesian cities, with ODbL
   attribution on every row.

Run locally (stdio):   python server.py
Run hosted (HTTP):     MCP_TRANSPORT=streamable-http PORT=8000 python server.py
"""

from __future__ import annotations

import os
from typing import Optional

from mcp.server.mcpserver import MCPServer

from indonesia_data import bps, osm

server = MCPServer(
    name="indonesia-data",
    title="Indonesia Data — BPS Statistics & Local Business Search",
    version="0.1.0",
    instructions=(
        "Tools for Indonesian public data. BPS tools need the caller's own "
        "free BPS WebAPI key (register at https://sso-pst.bps.go.id/register); "
        "the key is used only for that call and never stored. Typical flow: "
        "bps_search_variables -> bps_list_periods -> bps_get_statistics. "
        "OSM tools need no key. Always keep the citation/attribution fields "
        "when presenting results."
    ),
)


@server.tool()
def indonesia_data_catalog() -> dict:
    """Free overview: what this server offers, categories, and how the
    bring-your-own-key BPS flow works. Call this first."""
    return {
        "server": "Indonesia Data — BPS Statistics & Local Business Search",
        "version": "0.1.0",
        "tools": [
            {"name": "bps_search_variables",
             "purpose": "Search BPS statistical variables by keyword for a domain (0000 = national).",
             "needsBpsKey": True},
            {"name": "bps_list_periods",
             "purpose": "List available periods (years) for a BPS variable.",
             "needsBpsKey": True},
            {"name": "bps_get_statistics",
             "purpose": "Fetch tidy, cited BPS data rows for one variable and periods.",
             "needsBpsKey": True},
            {"name": "osm_list_categories",
             "purpose": "List business categories available for OSM search.",
             "needsBpsKey": False},
            {"name": "osm_search_businesses",
             "purpose": "Search named local businesses (pharmacies, cafes, minimarkets, ...) in an Indonesian city/regency or bounding box.",
             "needsBpsKey": False},
        ],
        "bpsKeyHowTo": "Register free at https://sso-pst.bps.go.id/register, then create an app in the BPS WebAPI Developer console to get a key. Pass it as api_key on each BPS call; it is never stored or logged.",
        "domains": "Domain codes: 0000 = Indonesia (national); province/regency codes follow BPS wilayah codes (e.g. 3200 = Jawa Barat, 3273 = Kota Bandung).",
        "attribution": {
            "bps": bps.BPS_ATTRIBUTION_SENTENCE + " Every BPS row carries source title, author, URL and access date.",
            "osm": osm.ATTRIBUTION + " (" + osm.LICENSE_NOTE + "). Every OSM row carries attribution and license fields.",
        },
    }


@server.tool()
def bps_search_variables(api_key: str, domain: str = "0000",
                         keyword: str = "", lang: str = "ind",
                         page: int = 1) -> dict:
    """Search BPS statistical variables. Returns variable IDs to use with
    bps_list_periods and bps_get_statistics. api_key is your own BPS
    WebAPI key (bring-your-own-key; never stored)."""
    try:
        client = bps.BpsClient(api_key)
    except bps.BpsError as exc:
        return {"error": str(exc), "code": exc.code}
    try:
        payload = client.list(model="var", domain=domain, lang=lang,
                              keyword=keyword or None, page=page)
    except bps.BpsError as exc:
        return {"error": str(exc), "code": exc.code}
    finally:
        client.close()
    pagination, items = bps.extract_list(payload)
    return {
        "domain": domain,
        "pagination": pagination,
        "variables": [bps.normalize_variable_item(i) for i in items],
    }


@server.tool()
def bps_list_periods(api_key: str, domain: str, var_id: str,
                     lang: str = "ind") -> dict:
    """List the periods (years) available for one BPS variable. Use the
    returned periodId values in bps_get_statistics."""
    try:
        client = bps.BpsClient(api_key)
    except bps.BpsError as exc:
        return {"error": str(exc), "code": exc.code}
    try:
        payload = client.list(model="th", domain=domain, var=var_id, lang=lang)
    except bps.BpsError as exc:
        return {"error": str(exc), "code": exc.code}
    finally:
        client.close()
    _, items = bps.extract_list(payload)
    return {"domain": domain, "variableId": var_id,
            "periods": [bps.normalize_period_item(i) for i in items]}


@server.tool()
def bps_get_statistics(api_key: str, domain: str, var_id: str,
                       period_ids: list[str], lang: str = "ind",
                       max_rows: int = 200) -> dict:
    """Fetch BPS data as tidy rows with citations. period_ids come from
    bps_list_periods (e.g. ["123", "124"] for 2023-2024). Every row
    includes value, period, variable name/unit and full BPS citation."""
    try:
        client = bps.BpsClient(api_key)
    except bps.BpsError as exc:
        return {"error": str(exc), "code": exc.code}
    try:
        payload, source_url = client.dynamic_data(
            domain=domain, var=var_id, th=period_ids, lang=lang)
    except bps.BpsError as exc:
        return {"error": str(exc), "code": exc.code}
    finally:
        client.close()
    rows = bps.normalize_dynamic_data(
        payload, domain_code=domain, source_url=source_url,
        max_rows=max(1, min(int(max_rows), 1000)))
    return {
        "domain": domain,
        "variableId": var_id,
        "periodIds": period_ids,
        "rowCount": len(rows),
        "rows": rows,
        "attribution": bps.BPS_ATTRIBUTION_SENTENCE,
    }


@server.tool()
def osm_list_categories() -> dict:
    """Free list of business categories for osm_search_businesses."""
    return {"categories": sorted(osm.CATEGORIES.keys()),
            "attribution": osm.ATTRIBUTION, "license": osm.LICENSE_NOTE}


@server.tool()
def osm_search_businesses(category: str, area_name: Optional[str] = None,
                          south: Optional[float] = None,
                          west: Optional[float] = None,
                          north: Optional[float] = None,
                          east: Optional[float] = None,
                          max_results: int = 50) -> dict:
    """Search named local businesses in Indonesia from OpenStreetMap.
    Give either area_name (e.g. "Bandung", "Kota Surabaya", "Kabupaten
    Bogor") or a bounding box (south/west/north/east). Categories: see
    osm_list_categories. Rows carry coordinates, address and ODbL
    attribution; contact fields appear only when OSM contributors
    published them on the place."""
    bounding_box = None
    if None not in (south, west, north, east):
        bounding_box = {"south": south, "west": west, "north": north, "east": east}
    try:
        result = osm.search_businesses(
            category=category, area_name=area_name,
            bounding_box=bounding_box,
            max_results=max(1, min(int(max_results), 200)))
    except osm.OsmError as exc:
        return {"error": str(exc), "code": "osm_error"}
    return {
        "category": category,
        "areaUsed": result["areaUsed"],
        "rowCount": len(result["rows"]),
        "rows": result["rows"],
        "attribution": osm.ATTRIBUTION,
        "license": osm.LICENSE_NOTE,
    }


if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "streamable-http":
        server.run(transport="streamable-http",
                   host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
    else:
        server.run(transport="stdio")
