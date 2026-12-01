"""Unit tests for the pure-logic parts of digikey_api.py, digikey.py and digikey_mcp.py.

No network access: the client is replaced by a fake where one is needed.
"""

import json

import pytest

import digikey
import digikey_api as api
import digikey_mcp
from digikey_api import DigiKeyError

# ---------------------------------------------------------------------------
# Sample data
# ---------------------------------------------------------------------------

REEL = {
    "DigiKeyProductNumber": "X-TR-ND",
    "PackageType": {"Id": 1, "Name": "Tape & Reel (TR)"},
    "StandardPricing": [{"BreakQuantity": 3000, "UnitPrice": 0.05},
                        {"BreakQuantity": 6000, "UnitPrice": 0.04}],
    "MarketPlace": False, "MinimumOrderQuantity": 3000,
    "QuantityAvailableforPackageType": 9000, "DigiReelFee": 0.0,
}
CUT = {
    "DigiKeyProductNumber": "X-CT-ND",
    "PackageType": {"Id": 2, "Name": "Cut Tape (CT)"},
    "StandardPricing": [{"BreakQuantity": 1, "UnitPrice": 0.30},
                        {"BreakQuantity": 10, "UnitPrice": 0.20},
                        {"BreakQuantity": 100, "UnitPrice": 0.10}],
    "MarketPlace": False, "MinimumOrderQuantity": 1,
    "QuantityAvailableforPackageType": 9500, "DigiReelFee": 0.0,
}
DIGIREEL = {
    "DigiKeyProductNumber": "X-DKR-ND",
    "PackageType": {"Id": 243, "Name": "Digi-Reel"},
    "StandardPricing": CUT["StandardPricing"],
    "MarketPlace": False, "MinimumOrderQuantity": 1,
    "QuantityAvailableforPackageType": 9500, "DigiReelFee": 7.0,
}
MARKET = {
    "DigiKeyProductNumber": "X-MP-ND",
    "PackageType": {"Id": 3, "Name": "Bulk"},
    "StandardPricing": [{"BreakQuantity": 1, "UnitPrice": 0.01}],
    "MarketPlace": True, "MinimumOrderQuantity": 1,
    "QuantityAvailableforPackageType": 50,
}

PRODUCT = {
    "Description": {"ProductDescription": "MOSFET N-CH 50V", "DetailedDescription": "N-Channel 50 V 200mA"},
    "Manufacturer": {"Id": 488, "Name": "onsemi"},
    "ManufacturerProductNumber": "X",
    "ProductUrl": "https://www.digikey.com/en/products/detail/onsemi/X/1",
    "DatasheetUrl": "//mm.digikey.com/ds/x.pdf",
    "ProductVariations": [REEL, CUT, DIGIREEL, MARKET],
    "QuantityAvailable": 9500,
    "ProductStatus": {"Id": 0, "Status": "Active"},
    "NormallyStocking": True, "Discontinued": False, "EndOfLife": False, "Ncnr": False,
    "Parameters": [
        {"ParameterId": 2068, "ParameterText": "Drain to Source Voltage (Vdss)", "ValueText": "50 V"},
        {"ParameterId": 16, "ParameterText": "Package / Case", "ValueText": "SOT-23-3"},
    ],
    "Category": {"CategoryId": 19, "Name": "Discrete", "ChildCategories": [
        {"CategoryId": 278, "Name": "Single FETs", "ChildCategories": []}]},
    "ManufacturerLeadWeeks": "14",
    "Series": {"Id": 1, "Name": "-"},
    "Classifications": {"RohsStatus": "ROHS3 Compliant", "MoistureSensitivityLevel": "1"},
}

PARAMETRIC = [
    {"ParameterId": 2068, "ParameterName": "Drain to Source Voltage (Vdss)", "FilterValues": [
        {"ValueId": "20 V", "ValueName": "20 V"}, {"ValueId": "60 V", "ValueName": "60 V"},
        {"ValueId": "100 V", "ValueName": "100 V"}, {"ValueId": "1.2 kV", "ValueName": "1.2 kV"}]},
    {"ParameterId": 612, "ParameterName": "Rds On (Max) @ Id, Vgs", "FilterValues": [
        {"ValueId": "1", "ValueName": "-"},
        {"ValueId": "11", "ValueName": "25mOhm @ 10A, 10V"},
        {"ValueId": "12", "ValueName": "3.5Ohm @ 200mA, 5V"}]},
    {"ParameterId": 1993, "ParameterName": "Drive Voltage (Max Rds On, Min Rds On)", "FilterValues": [
        {"ValueId": "21", "ValueName": "4.5V, 10V"}]},
    {"ParameterId": 16, "ParameterName": "Package / Case", "FilterValues": [
        {"ValueId": "31", "ValueName": "TO-236-3, SC-59, SOT-23-3"},
        {"ValueId": "32", "ValueName": "TO-220-3"},
        {"ValueId": "33", "ValueName": "SOT-23-6"}]},
    {"ParameterId": 606, "ParameterName": "FET Type", "FilterValues": [
        {"ValueId": "41", "ValueName": "N-Channel"},
        {"ValueId": "42", "ValueName": "N-Channel, Depletion Mode"},
        {"ValueId": "43", "ValueName": "P-Channel"}]},
]

CATEGORY_TREE = [
    {"CategoryId": 19, "Name": "Discrete Semiconductor Products", "ProductCount": 100, "Children": [
        {"CategoryId": 2088, "Name": "FETs, MOSFETs", "ProductCount": 60, "Children": [
            {"CategoryId": 278, "Name": "Single FETs, MOSFETs", "ProductCount": 50, "Children": []},
            {"CategoryId": 289, "Name": "FET, MOSFET Arrays", "ProductCount": 10, "Children": []}]}]},
    {"CategoryId": 3, "Name": "Capacitors", "ProductCount": 5, "Children": []},
]


# ---------------------------------------------------------------------------
# parse_quantity
# ---------------------------------------------------------------------------

class TestParseQuantity:
    @pytest.mark.parametrize("text,value,unit", [
        ("100 V", 100, "v"),
        ("100V", 100, "v"),
        ("25mOhm @ 10A, 10V", 0.025, "ohm"),
        ("4.7 kOhms", 4700, "ohm"),
        ("150µA (Ta)", 150e-6, "a"),
        ("10uF", 10e-6, "f"),
        ("1.2 pF @ 30 V", 1.2e-12, "f"),
        ("-65°C ~ 150°C", -65, "°c"),
        ("10k", 10000, ""),
        ("5 m", 5, "m"),
        ("2.4GHz", 2.4e9, "hz"),
        ("42", 42, ""),
    ])
    def test_values(self, text, value, unit):
        got_value, got_unit = api.parse_quantity(text)
        assert got_value == pytest.approx(value)
        assert got_unit == unit

    @pytest.mark.parametrize("text", ["-", "", "N-Channel", "±20V", None])
    def test_not_a_quantity(self, text):
        assert api.parse_quantity(text) is None


# ---------------------------------------------------------------------------
# parametric filters
# ---------------------------------------------------------------------------

class TestParamExpr:
    def test_operators(self):
        assert api.parse_param_expr("Vdss>=100V") == ("Vdss", ">=", ["100V"])
        assert api.parse_param_expr("Vdss <= 60 V") == ("Vdss", "<=", ["60 V"])
        assert api.parse_param_expr("Package / Case~SOT-23") == ("Package / Case", "~", ["SOT-23"])
        assert api.parse_param_expr("FET Type=N-Channel|P-Channel") == (
            "FET Type", "=", ["N-Channel", "P-Channel"])

    def test_name_with_punctuation(self):
        name, op, values = api.parse_param_expr("Rds On (Max) @ Id, Vgs<50mOhm")
        assert (name, op, values) == ("Rds On (Max) @ Id, Vgs", "<", ["50mOhm"])

    def test_bad_expression(self):
        with pytest.raises(DigiKeyError):
            api.parse_param_expr("no operator here")


class TestFindParameter:
    def test_exact_substring_and_id(self):
        assert api.find_parameter(PARAMETRIC, "fet type")["ParameterId"] == 606
        assert api.find_parameter(PARAMETRIC, "Vdss")["ParameterId"] == 2068
        assert api.find_parameter(PARAMETRIC, "16")["ParameterId"] == 16

    def test_prefix_breaks_tie(self):
        # "Rds On" appears in two names but only one starts with it.
        assert api.find_parameter(PARAMETRIC, "Rds On")["ParameterId"] == 612

    def test_ambiguous(self):
        with pytest.raises(DigiKeyError, match="ambiguous"):
            api.find_parameter(PARAMETRIC, "max")

    def test_missing_lists_available(self):
        with pytest.raises(DigiKeyError, match="FET Type"):
            api.find_parameter(PARAMETRIC, "capacitance")


class TestBuildParamFilters:
    def ids(self, exprs):
        filters, _ = api.build_param_filters(PARAMETRIC, exprs)
        return {f["ParameterId"]: [v["Id"] for v in f["FilterValues"]] for f in filters}

    def test_numeric_comparison(self):
        assert self.ids(["Vdss>=100V"]) == {2068: ["100 V", "1.2 kV"]}
        assert self.ids(["Vdss<60V"]) == {2068: ["20 V"]}
        assert self.ids(["Vdss<=60"]) == {2068: ["20 V", "60 V"]}

    def test_si_prefixes_and_skipped_values(self):
        # "-" has no number and must never match a numeric filter.
        assert self.ids(["Rds On<=100mOhm"]) == {612: ["11"]}
        assert self.ids(["Rds On>1Ohm"]) == {612: ["12"]}

    def test_unit_mismatch_matches_nothing(self):
        with pytest.raises(DigiKeyError, match="No values"):
            self.ids(["Vdss>=100mA"])

    def test_exact_beats_substring(self):
        assert self.ids(["FET Type=N-Channel"]) == {606: ["41"]}

    def test_equals_numeric_then_substring(self):
        assert self.ids(["Vdss=100V"]) == {2068: ["100 V"]}
        assert self.ids(["Package / Case=TO-220"]) == {16: ["32"]}

    def test_contains_and_alternatives(self):
        assert self.ids(["Package / Case~SOT-23"]) == {16: ["31", "33"]}
        assert self.ids(["FET Type=N-Channel|P-Channel"]) == {606: ["41", "43"]}

    def test_two_filters_on_one_parameter_intersect(self):
        assert self.ids(["Vdss>=60V", "Vdss<=100V"]) == {2068: ["60 V", "100 V"]}

    def test_empty_intersection(self):
        with pytest.raises(DigiKeyError, match="in common"):
            self.ids(["Vdss>=100V", "Vdss<=20V"])

    def test_notes_describe_matches(self):
        _, notes = api.build_param_filters(PARAMETRIC, ["Vdss>=100V"])
        assert notes == ["Drain to Source Voltage (Vdss) >= 100V -> 100 V | 1.2 kV"]


# ---------------------------------------------------------------------------
# categories / manufacturers
# ---------------------------------------------------------------------------

class TestCategories:
    flat = list(api.flatten_categories(CATEGORY_TREE))

    def test_flatten(self):
        assert [c["id"] for c in self.flat] == [19, 2088, 278, 289, 3]
        single = self.flat[2]
        assert single["path"] == "Discrete Semiconductor Products > FETs, MOSFETs > Single FETs, MOSFETs"
        assert single["leaf"] and not self.flat[0]["leaf"]

    def test_resolve_by_id_name_and_words(self):
        assert api.resolve_category(self.flat, "278")["name"] == "Single FETs, MOSFETs"
        assert api.resolve_category(self.flat, "capacitors")["id"] == 3
        assert api.resolve_category(self.flat, "single mosfets")["id"] == 278

    def test_unknown_id_passes_through(self):
        assert api.resolve_category(self.flat, "99999")["id"] == 99999

    def test_ambiguous_lists_candidates(self):
        with pytest.raises(DigiKeyError, match="289"):
            api.resolve_category(self.flat, "mosfet")

    def test_no_match(self):
        with pytest.raises(DigiKeyError, match="No category"):
            api.resolve_category(self.flat, "flux capacitors")


class TestManufacturers:
    mfrs = [{"Id": 1, "Name": "onsemi"}, {"Id": 2, "Name": "Texas Instruments"},
            {"Id": 3, "Name": "National Semiconductor/Texas Instruments"}]

    def test_exact_wins_over_substring(self):
        assert api.resolve_manufacturers(self.mfrs, ["texas instruments"]) == [2]

    def test_substring_and_id(self):
        assert api.resolve_manufacturers(self.mfrs, ["texas", "7"]) == [2, 3, 7]

    def test_unknown(self):
        with pytest.raises(DigiKeyError):
            api.resolve_manufacturers(self.mfrs, ["acme"])


# ---------------------------------------------------------------------------
# product shaping
# ---------------------------------------------------------------------------

class TestPickVariation:
    def test_exact_part_number_wins(self):
        assert api.pick_variation(PRODUCT, 1, "x-tr-nd") is REEL

    def test_small_quantity_gets_cut_tape_not_reel_or_marketplace(self):
        assert api.pick_variation(PRODUCT, 1) is CUT

    def test_reel_quantity_gets_reel(self):
        assert api.pick_variation(PRODUCT, 3000) is REEL

    def test_below_every_moq_picks_lowest_moq(self):
        product = {"ProductVariations": [REEL, {**REEL, "MinimumOrderQuantity": 500}]}
        assert api.pick_variation(product, 1)["MinimumOrderQuantity"] == 500

    def test_marketplace_only(self):
        assert api.pick_variation({"ProductVariations": [MARKET]}, 1) is MARKET

    def test_no_variations(self):
        assert api.pick_variation({}, 1) == {}


class TestSummarize:
    def test_core_fields(self):
        s = api.summarize(PRODUCT)
        assert s["mpn"] == "X" and s["manufacturer"] == "onsemi"
        assert s["description"] == "N-Channel 50 V 200mA"
        assert s["digikey_pn"] == "X-CT-ND" and s["moq"] == 1
        assert s["unit_price"] == 0.30
        assert s["category"] == "Discrete > Single FETs" and s["category_id"] == 278
        assert s["datasheet"] == "https://mm.digikey.com/ds/x.pdf"
        assert s["parameters"]["Package / Case"] == "SOT-23-3"
        assert "flags" not in s and "variations" not in s

    def test_price_follows_quantity(self):
        assert api.summarize(PRODUCT, qty=150)["unit_price"] == 0.10
        assert api.summarize(PRODUCT, qty=6000)["unit_price"] == 0.04

    def test_full_adds_variations_and_compliance(self):
        s = api.summarize(PRODUCT, full=True)
        assert [v["digikey_pn"] for v in s["variations"]] == ["X-TR-ND", "X-CT-ND", "X-DKR-ND", "X-MP-ND"]
        assert s["variations"][2]["reel_fee"] == 7.0
        assert s["variations"][3]["marketplace"] is True
        assert s["lead_weeks"] == "14"
        assert s["classifications"]["RohsStatus"] == "ROHS3 Compliant"

    def test_lifecycle_flags(self):
        s = api.summarize({**PRODUCT, "Discontinued": True, "NormallyStocking": False})
        assert s["flags"] == ["Discontinued", "Not normally stocked"]

    def test_stock_falls_back_to_variations(self):
        product = {k: v for k, v in PRODUCT.items() if k != "QuantityAvailable"}
        assert api.summarize(product)["stock"] == 9500  # marketplace stock ignored

    def test_empty_product(self):
        s = api.summarize({})
        assert s["mpn"] == "" and s["unit_price"] is None and s["stock"] == 0


class TestSmallHelpers:
    def test_fix_url(self):
        assert api.fix_url("//a.com/x.pdf") == "https://a.com/x.pdf"
        assert api.fix_url("/en/products/1") == "https://www.digikey.com/en/products/1"
        assert api.fix_url("https://a.com/x") == "https://a.com/x"
        assert api.fix_url(None) == ""

    def test_money(self):
        assert digikey.money(0.3) == "$0.30"
        assert digikey.money(0.01881) == "$0.01881"
        assert digikey.money(12) == "$12.00"
        assert digikey.money(None) == "n/a"

    def test_breaks_text(self):
        assert digikey.breaks_text([[1, 0.3], [10, 0.2]]) == "1:$0.30 10:$0.20"
        assert digikey.breaks_text([[1, 0.3], [10, 0.2]], limit=1) == "1:$0.30 ..."
        assert digikey.breaks_text([]) == "no pricing"

    def test_parse_pages(self):
        assert digikey.parse_pages("1-3,7", 10) == [0, 1, 2, 6]
        assert digikey.parse_pages("8-20", 10) == [7, 8, 9]
        assert digikey.parse_pages("12", 10) == []
        for bad in ("0", "3-1", "abc"):
            with pytest.raises(DigiKeyError):
                digikey.parse_pages(bad, 10)

    def test_error_message(self):
        assert api._error_message('{"detail": "Bad part"}') == "Bad part"
        assert api._error_message("<html>oops</html>") == "<html>oops</html>"


# ---------------------------------------------------------------------------
# commands, against a fake client
# ---------------------------------------------------------------------------

class FakeClient:
    def __init__(self):
        self.search_calls = []

    def categories(self):
        return {"Categories": CATEGORY_TREE}

    def manufacturers(self):
        return {"Manufacturers": [{"Id": 488, "Name": "onsemi"}]}

    def category_filters(self, category_id):
        return {"ParametricFilters": PARAMETRIC}

    def search(self, keywords="", **kwargs):
        self.search_calls.append((keywords, kwargs))
        return {"Products": [PRODUCT], "ProductsCount": 25, "ExactMatches": []}

    def details(self, part_number):
        if part_number == "MISSING":
            raise DigiKeyError("Part not found: MISSING", 404)
        return {"Product": PRODUCT}


class TestSearchCommand:
    def test_requires_keywords_or_category(self):
        with pytest.raises(DigiKeyError):
            digikey.cmd_search(FakeClient())

    def test_params_require_category(self):
        with pytest.raises(DigiKeyError, match="category"):
            digikey.cmd_search(FakeClient(), "mosfet", params=["Vdss>=100V"])

    def test_filters_are_passed_to_the_api(self):
        client = FakeClient()
        digikey.cmd_search(client, "", category="278", params=["Vdss>=100V"],
                           manufacturers=["onsemi"], in_stock=True, active=True, sort="stock")
        _, kwargs = client.search_calls[0]
        assert kwargs["category_id"] == 278
        assert kwargs["param_filters"] == [
            {"ParameterId": 2068, "FilterValues": [{"Id": "100 V"}, {"Id": "1.2 kV"}]}]
        assert kwargs["manufacturer_ids"] == [488]
        assert kwargs["status_ids"] == [api.STATUS_ACTIVE]
        assert kwargs["in_stock"] is True
        assert kwargs["sort"] == "stock" and kwargs["descending"] is True  # stock defaults to desc

    def test_text_output(self):
        out = digikey.cmd_search(FakeClient(), "mosfet", show=["Vdss"])
        assert '25 results for "mosfet"' in out
        assert "[1] X | onsemi" in out
        assert "$0.30 @1 (Cut Tape (CT), MOQ 1)" in out
        assert "Drain to Source Voltage (Vdss): 50 V" in out
        assert "Single FETs [278] x1" in out
        assert "--offset 1" in out

    def test_json_output(self):
        data = json.loads(digikey.cmd_search(FakeClient(), "mosfet", as_json=True, show=["all"]))
        assert data["total"] == 25
        assert data["products"][0]["digikey_pn"] == "X-CT-ND"
        assert len(data["products"][0]["parameters"]) == 2

    def test_bad_sort_order(self):
        with pytest.raises(DigiKeyError):
            digikey.cmd_search(FakeClient(), "mosfet", sort="price:sideways")


class TestDetailsCommand:
    def test_text_lists_every_packaging_option(self):
        out = digikey.cmd_details(FakeClient(), ["X"])
        assert "X-TR-ND | Tape & Reel (TR) | MOQ 3000" in out
        assert "Digi-Reel (+$7.00 reel fee)" in out
        assert "Datasheet: https://mm.digikey.com/ds/x.pdf" in out
        assert "RoHS: ROHS3 Compliant; MSL: 1" in out

    def test_partial_failure_is_reported_not_fatal(self):
        out = digikey.cmd_details(FakeClient(), ["X", "MISSING"])
        assert "X | onsemi" in out and "ERROR MISSING: Part not found" in out

    def test_total_failure_raises(self):
        with pytest.raises(DigiKeyError):
            digikey.cmd_details(FakeClient(), ["MISSING"])


class TestBrowseCommands:
    def test_categories(self):
        assert "Capacitors" in digikey.cmd_categories(FakeClient())
        out = digikey.cmd_categories(FakeClient(), "arrays")
        assert "289" in out and "278" not in out

    def test_filters(self):
        out = digikey.cmd_filters(FakeClient(), "278")
        assert "FET Type (3 values): N-Channel | N-Channel, Depletion Mode | P-Channel" in out
        values = digikey.cmd_filters(FakeClient(), "278", values="Vdss")
        assert "4 values" in values and "1.2 kV" in values


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------

class TestMcp:
    def test_initialize_echoes_protocol(self):
        r = digikey_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                "params": {"protocolVersion": "2025-06-18"}})
        assert r["result"]["protocolVersion"] == "2025-06-18"
        assert "tools" in r["result"]["capabilities"]

    def test_notifications_get_no_reply(self):
        assert digikey_mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    def test_tools_list_is_well_formed(self):
        tools = digikey_mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        assert {t["name"] for t in tools} >= {"digikey_search", "digikey_details", "digikey_datasheet"}
        for tool in tools:
            assert tool["description"] and tool["inputSchema"]["type"] == "object"
            assert set(tool["inputSchema"]["required"]) <= set(tool["inputSchema"]["properties"])

    def test_unknown_method(self):
        r = digikey_mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"})
        assert r["error"]["code"] == -32601

    def test_tool_errors_are_returned_not_raised(self, monkeypatch):
        monkeypatch.setattr(api, "Client", FakeClient)
        r = digikey_mcp.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                "params": {"name": "digikey_details",
                                           "arguments": {"part_numbers": ["MISSING"]}}})
        assert r["result"]["isError"] is True
        assert "Part not found" in r["result"]["content"][0]["text"]

    def test_tool_call_success(self, monkeypatch):
        monkeypatch.setattr(api, "Client", FakeClient)
        r = digikey_mcp.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                "params": {"name": "digikey_search",
                                           "arguments": {"keywords": "mosfet"}}})
        assert r["result"]["isError"] is False
        assert "[1] X | onsemi" in r["result"]["content"][0]["text"]
