#!/usr/bin/env python3
"""MCP server exposing the DigiKey tools to AI agents over stdio.

Standard library only. Register with Claude Code, for example:

    claude mcp add --scope user digikey -- py -3.14 C:/path/to/source/digikey_mcp.py

Each tool returns the same compact text the CLI (digikey.py) prints.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import digikey  # noqa: E402
import digikey_api as api  # noqa: E402
from digikey_api import DigiKeyError  # noqa: E402

SERVER_INFO = {"name": "digikey", "version": "1.0.0"}
DEFAULT_PROTOCOL = "2024-11-05"

INSTRUCTIONS = (
    "Tools for selecting electronic parts from DigiKey's catalog. Typical flow: "
    "digikey_search with keywords to see what exists and which category the parts "
    "are in; digikey_filters on that category ID to learn the parametric filter "
    "names and values; digikey_search again with category and params to narrow by "
    "specification; digikey_details for full specs, stock and price breaks of a "
    "candidate; digikey_datasheet to check anything the parameters do not cover. "
    "Responses are cached for an hour and the account has a daily request quota, "
    "so prefer one well-filtered search over many broad ones."
)


def _schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required)}


_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_INT = {"type": "integer"}

TOOLS = [
    {
        "name": "digikey_search",
        "description": (
            "Search DigiKey by keywords and/or parametric filters. Returns matching "
            "parts with description, price breaks, stock, status and DigiKey part "
            "number, plus the category IDs found. Give keywords, a category, or both. "
            "Parametric filters need a category (ID or name) and use the filter names "
            "from digikey_filters."),
        "inputSchema": _schema({
            "keywords": {**_STR, "description": "Free-text keywords or a part number."},
            "category": {**_STR, "description": "Category ID or name, e.g. '278' or 'Single FETs, MOSFETs'."},
            "params": {
                "type": "array", "items": _STR,
                "description": (
                    "Parametric filters, each 'NAME=VALUE' (exact; 'A|B' for alternatives), "
                    "'NAME~TEXT' (value contains text) or 'NAME>=VALUE' (numeric; also <=, >, <; "
                    "SI prefixes understood, compares the first number in each value). NAME may "
                    "be a unique fragment of the filter name. Example: "
                    "['Vdss>=100V', 'FET Type=N-Channel', 'Package / Case~SOT-23'].")},
            "manufacturers": {"type": "array", "items": _STR, "description": "Manufacturer names."},
            "in_stock": {**_BOOL, "description": "Only parts in stock."},
            "active": {**_BOOL, "description": "Only parts with Active lifecycle status."},
            "min_stock": {**_INT, "description": "Minimum quantity available."},
            "rohs": {**_BOOL, "description": "Only RoHS-compliant parts."},
            "include_marketplace": {**_BOOL, "description": "Include third-party marketplace listings (default false)."},
            "sort": {**_STR, "description": "FIELD or FIELD:desc, where FIELD is one of: "
                                            + ", ".join(api.SORT_FIELDS) + "."},
            "limit": {**_INT, "description": "Results per page, 1-50 (default 10)."},
            "offset": {**_INT, "description": "Results to skip, for paging."},
            "qty": {**_INT, "description": "Order quantity used to choose packaging and quote the unit price (default 1)."},
            "show": {"type": "array", "items": _STR,
                     "description": "Parameter name fragments to print for each result, e.g. ['Vdss', 'Rds On']; ['all'] for every parameter."},
        }),
    },
    {
        "name": "digikey_details",
        "description": (
            "Full details for one or more parts by DigiKey or manufacturer part number: "
            "descriptions, lifecycle status, stock, lead time, category, every packaging "
            "option with all price breaks, all parametric specs, compliance data, and "
            "the datasheet URL."),
        "inputSchema": _schema({
            "part_numbers": {"type": "array", "items": _STR, "description": "Part numbers to look up."},
            "qty": {**_INT, "description": "Order quantity for the quoted price (default 1)."},
        }, ["part_numbers"]),
    },
    {
        "name": "digikey_categories",
        "description": ("Find DigiKey category IDs. With a query, lists categories whose "
                        "path contains all the words; without one, lists top-level categories."),
        "inputSchema": _schema({"query": {**_STR, "description": "Words to look for, e.g. 'mosfet'."}}),
    },
    {
        "name": "digikey_filters",
        "description": (
            "List the parametric filters available in a category (names, number of values, "
            "example values), or every value of one filter. Use before a parametric search."),
        "inputSchema": _schema({
            "category": {**_STR, "description": "Category ID or name."},
            "values": {**_STR, "description": "Filter name; lists all of its values with product counts."},
        }, ["category"]),
    },
    {
        "name": "digikey_substitutes",
        "description": "Substitute parts DigiKey suggests for a part number, with price and stock.",
        "inputSchema": _schema({"part_number": _STR}, ["part_number"]),
    },
    {
        "name": "digikey_media",
        "description": ("Documents and media DigiKey links for a part: datasheets, application "
                        "notes, CAD models, photos."),
        "inputSchema": _schema({"part_number": _STR}, ["part_number"]),
    },
    {
        "name": "digikey_datasheet",
        "description": (
            "Download a part's datasheet PDF to a local cache and return its path and page "
            "count. With 'find', lists lines matching a regex with page numbers; with "
            "'pages', returns the extracted text of those pages. Text extraction loses "
            "table layout and graphs, so read the saved PDF file directly when those "
            "matter. Some manufacturer links are stale or block downloads; the error "
            "then includes the URL."),
        "inputSchema": _schema({
            "target": {**_STR, "description": "Part number, or a direct PDF URL."},
            "find": {**_STR, "description": "Case-insensitive regex to locate, e.g. 'absolute maximum'."},
            "pages": {**_STR, "description": "Pages to extract as text, e.g. '1-3,7'."},
        }, ["target"]),
    },
    {
        "name": "digikey_quota",
        "description": "Remaining daily DigiKey API requests, as of the last live call.",
        "inputSchema": _schema({}),
    },
]


def call_tool(name, a):
    client = api.Client()
    if name == "digikey_search":
        return digikey.cmd_search(
            client, a.get("keywords", ""), category=a.get("category"),
            params=a.get("params") or (), manufacturers=a.get("manufacturers") or (),
            in_stock=bool(a.get("in_stock")), active=bool(a.get("active")),
            min_stock=a.get("min_stock"), rohs=bool(a.get("rohs")),
            include_marketplace=bool(a.get("include_marketplace")), sort=a.get("sort"),
            limit=a.get("limit", 10), offset=a.get("offset", 0), qty=a.get("qty", 1),
            show=a.get("show") or ())
    if name == "digikey_details":
        numbers = a.get("part_numbers") or []
        if isinstance(numbers, str):
            numbers = [numbers]
        if not numbers:
            raise DigiKeyError("part_numbers is required.")
        return digikey.cmd_details(client, numbers, qty=a.get("qty", 1))
    if name == "digikey_categories":
        return digikey.cmd_categories(client, a.get("query") or None)
    if name == "digikey_filters":
        return digikey.cmd_filters(client, a["category"], values=a.get("values"))
    if name == "digikey_substitutes":
        return digikey.cmd_substitutes(client, a["part_number"])
    if name == "digikey_media":
        return digikey.cmd_media(client, a["part_number"])
    if name == "digikey_datasheet":
        return digikey.cmd_datasheet(client, a["target"], pages=a.get("pages"), find=a.get("find"))
    if name == "digikey_quota":
        return digikey.cmd_quota(client)
    raise DigiKeyError(f"Unknown tool: {name}")


def handle(message):
    """Return the JSON-RPC response for a message, or None for notifications."""
    method = message.get("method")
    msg_id = message.get("id")
    if msg_id is None:
        return None  # notification

    def ok(result):
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    if method == "initialize":
        requested = (message.get("params") or {}).get("protocolVersion")
        return ok({
            "protocolVersion": requested or DEFAULT_PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") or {}
        try:
            text = call_tool(params.get("name"), params.get("arguments") or {})
            return ok({"content": [{"type": "text", "text": text}], "isError": False})
        except DigiKeyError as e:
            return ok({"content": [{"type": "text", "text": f"error: {e}"}], "isError": True})
        except KeyError as e:
            return ok({"content": [{"type": "text", "text": f"error: missing argument {e}"}],
                       "isError": True})
        except Exception as e:  # keep the server alive on unexpected failures
            return ok({"content": [{"type": "text", "text": f"error: {type(e).__name__}: {e}"}],
                       "isError": True})
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main():
    stdin = open(sys.stdin.fileno(), "r", encoding="utf-8", newline="\n", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)
    # Anything printed by library code must not corrupt the protocol stream.
    sys.stdout = sys.stderr
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            response = {"jsonrpc": "2.0", "id": None,
                        "error": {"code": -32700, "message": "Parse error"}}
        else:
            response = handle(message)
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()


if __name__ == "__main__":
    main()
