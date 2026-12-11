"""Offline unit tests for the Indonesia Data MCP server.

Uses the BPS Actor's live fixtures (captured 2026-12-10) and mocked HTTP
transports; no network and no real API key involved.
Run: .venv/bin/python -m unittest discover -s tests -v
"""

import json
import sys
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from indonesia_data import bps, osm  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FAKE_KEY = "FAKEKEY123456"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text())


class TestBpsUrls(unittest.TestCase):
    def test_th_uses_semicolon(self):
        url = bps.build_list_url(model="data", key=FAKE_KEY, domain="0000",
                                 var="70", th=["123", "124"])
        self.assertIn("/th/123;124/", url)
        self.assertTrue(url.endswith(f"/key/{FAKE_KEY}"))

    def test_missing_key_raises_auth_error(self):
        with self.assertRaises(bps.BpsError) as ctx:
            bps.build_list_url(model="var", key="")
        self.assertEqual(ctx.exception.code, "bps_auth_error")

    def test_public_source_url_strips_key(self):
        url = bps.build_list_url(model="data", key=FAKE_KEY, domain="0000", var="70", th="123")
        self.assertNotIn(FAKE_KEY, bps.public_source_url(url))


class TestBpsNormalize(unittest.TestCase):
    def test_parse_values(self):
        self.assertEqual(bps.parse_bps_value("1.234.567,89"), 1234567.89)
        self.assertEqual(bps.parse_bps_value("42,5"), 42.5)
        self.assertIsNone(bps.parse_bps_value("-"))
        self.assertIsNone(bps.parse_bps_value(".."))
        self.assertEqual(bps.parse_bps_value(7), 7)

    def test_live_fixture_decodes_with_citations(self):
        payload = load_fixture("live-data.json")
        rows = bps.normalize_dynamic_data(
            payload, domain_code="0000",
            source_url="https://webapi.bps.go.id/v1/api/list/model/data")
        self.assertGreater(len(rows), 0)
        for row in rows:
            self.assertEqual(row["sourceAuthor"], "Badan Pusat Statistik (BPS)")
            self.assertEqual(row["apiAttribution"],
                             "Layanan ini menggunakan API Badan Pusat Statistik (BPS).")
            self.assertIn("diakses", row["sourceAttribution"])
        decoded = [r for r in rows if "decodeWarning" not in r]
        self.assertGreater(len(decoded), 0)
        self.assertTrue(all(r["variableId"] for r in decoded))

    def test_variable_and_period_items(self):
        _, var_items = bps.extract_list(load_fixture("live-var.json"))
        self.assertGreater(len(var_items), 0)
        first = bps.normalize_variable_item(var_items[0])
        self.assertTrue(first["variableId"])
        _, th_items = bps.extract_list(load_fixture("live-th.json"))
        period = bps.normalize_period_item(th_items[0])
        self.assertTrue(period["periodId"])


class TestBpsClient(unittest.TestCase):
    def test_key_redacted_from_errors(self):
        def handler(request):
            return httpx.Response(200, json=load_fixture("error-invalid-key.json"))

        client = bps.BpsClient(FAKE_KEY, transport=httpx.MockTransport(handler))
        with self.assertRaises(bps.BpsError) as ctx:
            client.list(model="var", domain="0000")
        self.assertNotIn(FAKE_KEY, str(ctx.exception))
        client.close()

    def test_dynamic_data_round_trip(self):
        def handler(request):
            return httpx.Response(200, json=load_fixture("live-data.json"))

        client = bps.BpsClient(FAKE_KEY, transport=httpx.MockTransport(handler))
        payload, source_url = client.dynamic_data(domain="0000", var="70", th=["123", "124"])
        client.close()
        self.assertNotIn(FAKE_KEY, source_url)
        rows = bps.normalize_dynamic_data(payload, domain_code="0000", source_url=source_url)
        self.assertGreater(len(rows), 0)


class TestOsmQuery(unittest.TestCase):
    def test_bbox_query(self):
        q = osm.build_query(category="pharmacy",
                            bounding_box={"south": -6.95, "west": 107.55,
                                          "north": -6.85, "east": 107.65},
                            max_results=20)
        self.assertIn('nwr["amenity"="pharmacy"](-6.95,107.55,-6.85,107.65);', q)
        self.assertIn("out center 20;", q)

    def test_area_candidates(self):
        self.assertEqual(osm.area_candidates("Bandung"),
                         ["Bandung", "Kota Bandung", "Kabupaten Bandung"])
        self.assertEqual(osm.area_candidates("kabupaten Bogor"),
                         ["kabupaten Bogor", "Kabupaten Bogor"])

    def test_unknown_category(self):
        with self.assertRaises(osm.OsmError):
            osm.build_query(category="spaceship", area_name="Bandung")

    def test_regex_category(self):
        q = osm.build_query(category="minimarket", area_name="Kota Bandung")
        self.assertIn('["shop"~"^(convenience|supermarket)$"]', q)


class TestOsmNormalize(unittest.TestCase):
    ELEMENTS = [
        {"type": "node", "id": 1, "lat": -6.9, "lon": 107.6,
         "tags": {"name": "Apotek Sehat", "amenity": "pharmacy",
                  "addr:street": "Jl. Asia Afrika", "addr:city": "Bandung",
                  "phone": "+62-22-123", "secret_tag": "drop-me"}},
        {"type": "way", "id": 2, "center": {"lat": -6.91, "lon": 107.61},
         "tags": {"amenity": "pharmacy"}},
        {"type": "node", "id": 3, "tags": {"name": "No Coords", "amenity": "pharmacy"}},
    ]

    def test_named_only_and_attribution(self):
        rows = osm.normalize_elements(self.ELEMENTS, category="pharmacy", area_label="Kota Bandung")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["name"], "Apotek Sehat")
        self.assertEqual(row["attribution"], "© OpenStreetMap contributors")
        self.assertEqual(row["phone"], "+62-22-123")
        self.assertNotIn("secret_tag", row["tags"])
        self.assertIn("Jl. Asia Afrika", row["address"])

    def test_search_with_mock_transport(self):
        payload = {"elements": self.ELEMENTS}

        def handler(request):
            return httpx.Response(200, json=payload)

        result = osm.search_businesses(
            category="pharmacy", area_name="Bandung",
            transport=httpx.MockTransport(handler))
        self.assertEqual(result["areaUsed"], "Bandung")
        self.assertEqual(len(result["rows"]), 1)


class TestServerTools(unittest.TestCase):
    def test_catalog_and_categories(self):
        import server

        catalog = server.indonesia_data_catalog()
        self.assertIn("bpsKeyHowTo", catalog)
        cats = server.osm_list_categories()
        self.assertIn("pharmacy", cats["categories"])

    def test_bps_tool_error_is_structured(self):
        import server

        out = server.bps_search_variables(api_key="")
        self.assertIn("error", out)


if __name__ == "__main__":
    unittest.main()
