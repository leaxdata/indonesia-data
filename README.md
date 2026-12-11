# Indonesia Data — BPS Statistics & OSM Business Search (MCP)

**Hosted MCP server — no install needed.** Connect your AI client to the
hosted endpoint and pay per call in USDC on Base via x402:

- Endpoint: `https://indonesia-data.mcpize.run/mcp` (Streamable HTTP)
- Listing & pricing: https://mcpize.com/mcp/indonesia-data
- Official MCP Registry: `io.github.leaxdata/indonesia-data`

Claude Code:

```bash
claude mcp add --transport http indonesia-data https://indonesia-data.mcpize.run/mcp
```

Cursor / VS Code / Claude Desktop (JSON):

```json
{
  "mcpServers": {
    "indonesia-data": {
      "type": "http",
      "url": "https://indonesia-data.mcpize.run/mcp"
    }
  }
}
```

## What it does

1. **Official BPS statistics** — search variables, list periods, and fetch
   tidy data rows from the BPS (Badan Pusat Statistik) WebAPI, with full
   citation fields on every row (source title, author, URL, access date).
   Poverty, unemployment, inflation, GRDP, HDI and thousands more,
   national down to regency level.
2. **Local business search** — find named pharmacies, cafes, minimarkets,
   clinics, hotels and more in Indonesian cities from OpenStreetMap, with
   coordinates, addresses and ODbL attribution.

## Tools & pricing (hosted, x402 pay-per-call)

| Tool | What it does | Price |
|---|---|---|
| `indonesia_data_catalog` | Overview + how the BPS key flow works | Free |
| `bps_search_variables` | Search BPS variables by keyword/domain | $0.01/call |
| `bps_list_periods` | Available periods for a variable | $0.01/call |
| `bps_get_statistics` | Tidy, cited data rows for one variable | $0.05/call |
| `osm_list_categories` | Business categories available | Free |
| `osm_search_businesses` | Named businesses by city or bounding box | $0.02/call |

Payment settles in USDC on Base (x402). No subscription.

## BPS key (bring your own)

BPS tools use **your own** free BPS WebAPI key: register at
https://sso-pst.bps.go.id/register, create an app in the WebAPI Developer
console, and pass the key as `api_key` on each call. The key is used only
for that call, is sent only to webapi.bps.go.id, and is never stored or
logged. Every BPS row carries the attribution sentence required by BPS:
*Layanan ini menggunakan API Badan Pusat Statistik (BPS).*

## OpenStreetMap data

Business rows come from OpenStreetMap via permissive Overpass endpoints.
Every row carries `© OpenStreetMap contributors` attribution and the ODbL
1.0 license note. Only public business tags published on the place itself
are returned.

## Example flow

1. `bps_search_variables(api_key, domain="0000", keyword="penduduk")`
2. `bps_list_periods(api_key, domain="0000", var_id="70")`
3. `bps_get_statistics(api_key, domain="0000", var_id="70", period_ids=["123","124"])`
4. `osm_search_businesses(category="pharmacy", area_name="Bandung", max_results=20)`

## Run locally (self-host)

```bash
pip install -r requirements.txt
python server.py            # stdio
MCP_TRANSPORT=streamable-http PORT=8000 python server.py
```

Tests: `python -m unittest discover -s tests -v` (offline, mocked HTTP).
