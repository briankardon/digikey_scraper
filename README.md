# DigiKey Scraper

Tools for searching DigiKey's catalog through the official [DigiKey v4 API](https://developer.digikey.com/), built so that AI agents (and people) can do electronic part selection: keyword and parametric search, full part details, substitutes, and datasheets.

| File | Purpose |
|------|---------|
| `source/digikey.py` | Main CLI: `search`, `details`, `categories`, `filters`, `substitutes`, `media`, `datasheet`, `quota` |
| `source/digikey_mcp.py` | MCP server exposing the same commands as tools for AI agents |
| `source/digikey_api.py` | API client (auth, caching, filter resolution) shared by both |
| `source/digikey_lookup.py` | Original part-number lookup tool with `--fmt` format strings for scripts |

## Prerequisites

- Python 3.8+ (standard library only)
- A DigiKey API account with a **client ID** and **client secret** (register at [developer.digikey.com](https://developer.digikey.com/)), with the Product Information v4 API enabled
- Optional: [PyMuPDF](https://pypi.org/project/PyMuPDF/) (`pip install pymupdf`) for datasheet text extraction and search. Without it, datasheets are still downloaded.

## Configuration

Create `secret/config.json` in the project root:

```json
{
    "client_id": "YOUR_CLIENT_ID",
    "client_secret": "YOUR_CLIENT_SECRET"
}
```

Optional keys `site`, `language` and `currency` set the locale (default `US`, `en`, `USD`).

Alternatively set `DIGIKEY_CLIENT_ID` and `DIGIKEY_CLIENT_SECRET`; environment variables take precedence over the file.

> The `secret/` directory is excluded from version control. Never commit your credentials.

## Part selection workflow

```bash
cd source

# 1. See what exists and which category it lives in
python digikey.py search "n-channel mosfet" --in-stock --active

# 2. Learn the parametric filters of that category
python digikey.py filters 278

# 3. Narrow by specification
python digikey.py search --category 278 \
    -p "Vdss>=100V" -p "FET Type=N-Channel" -p "Package / Case~SOT-23" \
    --in-stock --active --sort price --show "Vdss,Rds On"

# 4. Inspect a candidate
python digikey.py details BSS123

# 5. Check the datasheet
python digikey.py datasheet "BP 104 FAS-Z" --find "dark current"
python digikey.py datasheet "BP 104 FAS-Z" --pages 5
```

Every command accepts `--json` for structured output and `--no-cache` to bypass the response cache.

## Commands

### `search [KEYWORDS] [options]`

Keyword and/or parametric search. Give keywords, a `--category`, or both.

| Option | Description |
|--------|-------------|
| `-c`, `--category` | Category ID or name (see `categories`) |
| `-p`, `--param EXPR` | Parametric filter, repeatable; needs `--category` |
| `-m`, `--manufacturer NAME` | Limit to a manufacturer, repeatable |
| `--in-stock` | Only parts in stock |
| `--active` | Only parts with Active lifecycle status |
| `--min-stock N` | Minimum quantity available |
| `--rohs`, `--has-datasheet` | Only RoHS-compliant parts / parts with a datasheet |
| `--marketplace` | Include third-party marketplace listings (excluded by default) |
| `--sort FIELD[:asc\|desc]` | `price`, `stock`, `moq`, `mpn`, `manufacturer`, `dkpn` |
| `--limit N`, `--offset N` | Paging (default 10 per page, max 50) |
| `--qty N` | Order quantity used to pick the packaging and quote the unit price |
| `--show NAMES` | Parameter name fragments to print per result, e.g. `"Vdss,Rds On"`, or `all` |
| `--raw` | Unprocessed API response |

Each result shows the manufacturer part number, description, the unit price at `--qty` with the packaging that price applies to, price breaks, stock, lifecycle status, and the DigiKey part number. The footer lists the category IDs found, which is how you discover the category to filter on.

#### Parametric filter expressions

| Form | Meaning |
|------|---------|
| `NAME=VALUE` | Exact value; falls back to numeric equality (`100V` matches `100 V`), then to "contains" |
| `NAME=A\|B` | Any of several values |
| `NAME~TEXT` | Value contains the text |
| `NAME>=VALUE` | Numeric comparison; also `<=`, `>`, `<` |

`NAME` is a filter name from `filters`, a unique fragment of one (`Vdss`), or its numeric ID.

Numeric comparisons understand SI prefixes (`50mOhm`, `4.7k`, `10uF`) and compare the **first number** in each catalog value. That is what you want for values like `25mOhm @ 10A, 10V`, but for ranges like `-40°C ~ 85°C` it compares only the lower bound, so use `~` or `=` for those. Two filters on the same parameter are combined as a range (`-p "Vdss>=60V" -p "Vdss<=100V"`). The output always lists which catalog values each filter selected.

### `details PART [PART ...]`

Everything about one or more parts (DigiKey or manufacturer part numbers): descriptions, lifecycle status, stock, manufacturer lead time, category, every packaging option with all price breaks, all parametric specs, compliance data (RoHS, REACH, MSL, ECCN, HTS), and the datasheet URL. A part that is not found is reported without stopping the others.

### `categories [QUERY]`

Lists top-level categories, or with a query, every category whose path contains all the words (`categories mosfet`).

### `filters CATEGORY [--values NAME]`

Lists the parametric filters of a category with example values. `--values NAME` lists every value of one filter with product counts.

### `substitutes PART` and `media PART`

`substitutes` lists the substitutes DigiKey suggests, with price and stock. `media` lists the documents DigiKey links for the part (datasheets, application notes, CAD models, photos).

### `datasheet TARGET [--find REGEX] [--pages RANGE] [--text]`

Downloads the datasheet for a part number (or a direct PDF URL) into `.cache/datasheets/` and prints its path and page count.

- `--find REGEX` lists matching lines with page numbers
- `--pages 1-3,7` prints the extracted text of those pages
- `--text` prints the first 3 pages

Text extraction loses table layout and graphs; open the saved PDF directly when those matter. DigiKey's datasheet links are sometimes stale, and some manufacturer sites refuse automated downloads. In that case the command tries any other datasheet DigiKey lists and otherwise reports the URL.

### `quota [--live]`

Shows the remaining daily API requests as of the last live call. `--live` spends one request to refresh the figure.

## Caching and API quota

DigiKey allows a limited number of requests per day (1000 on a standard account).

- API responses are cached in `.cache/` for 1 hour (`DIGIKEY_CACHE_TTL` seconds to change; `--no-cache` to bypass). Prices and stock can therefore be up to an hour old.
- The category tree and manufacturer list are cached for 7 days, and per-category filter lists for 24 hours.
- The OAuth token is reused until it expires.
- A search returns full product data, so no extra requests are needed per result.

`DIGIKEY_CACHE_DIR` moves the cache. It is safe to delete `.cache/` at any time.

## Using it from an AI agent

### MCP server

`source/digikey_mcp.py` is a dependency-free MCP server (stdio). Register it with Claude Code:

```bash
claude mcp add --scope user digikey -- python C:/path/to/digikey_scraper/source/digikey_mcp.py
```

It provides `digikey_search`, `digikey_details`, `digikey_categories`, `digikey_filters`, `digikey_substitutes`, `digikey_media`, `digikey_datasheet` and `digikey_quota`, with the same behaviour and output as the CLI commands.

### CLI

An agent with shell access can also call `digikey.py` directly; `python digikey.py --help` shows the workflow above.

## Tests

```bash
cd source
python -m pytest
```

The tests cover the pure logic (filter parsing, packaging selection, output formatting, the MCP protocol handler) and make no network calls.

## Legacy lookup tool: `digikey_lookup.py`

The original part-number lookup script is kept for its `--fmt` format strings, which are convenient in shell scripts and spreadsheets.

```bash
python source/digikey_lookup.py "BP 104 FAS-Z"
python source/digikey_lookup.py "475-BP104FAS-ZCT-ND,475-BP104FAS-ZTR-ND"   # several parts
python source/digikey_lookup.py parts.txt                                   # one per line
python source/digikey_lookup.py "475-BP104FAS*"                             # wildcard
python source/digikey_lookup.py "BP 104 FAS-Z" --fmt "MPN, $P100"
```

When the part number given is a manufacturer part number, it reports the packaging option with the lowest minimum order quantity. This script does not use the response cache, and a wildcard lookup spends one request per match.

| Option | Description |
|--------|-------------|
| `--json` | Output raw JSON response |
| `--fmt FORMAT` | One-line output using format codes |
| `--max N` | Cap results at N (default: 10). 0 or inf = no limit |
| `-i`, `--interactive` | Prompt before looking up more than 10 results |
| `-q`, `--quiet` | Suppress warnings |
| `--quota` | Show API quota (requests remaining / limit) |

| Format code | Description |
|-------------|-------------|
| `DD` | Detailed description |
| `PD` | Short product description |
| `DK` | DigiKey part number |
| `MFR` | Manufacturer name |
| `MPN` | Manufacturer part number |
| `URL` | Product URL on digikey.com |
| `PKG` | Package type / variation (e.g. "Cut Tape (CT)") |
| `P` | Unit price at minimum order quantity |
| `P<n>` | Unit price at quantity `<n>` (e.g. `P100`); uses the highest price break at or below `<n>` |
