#!/usr/bin/env python3
"""DigiKey Product Information v4 API client and data-shaping helpers.

Standard library only. Used by digikey.py (CLI) and digikey_mcp.py (MCP server).

Responses are cached on disk (default 1 hour) and the OAuth token is reused
until it expires, so repeated questions about the same part cost no API quota.
"""

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

API_ROOT = "https://api.digikey.com"
TOKEN_URL = API_ROOT + "/v1/oauth2/token"
SEARCH_ROOT = API_ROOT + "/products/v4/search"
SITE_ROOT = "https://www.digikey.com"

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "secret", "config.json")
CACHE_DIR = os.environ.get("DIGIKEY_CACHE_DIR") or os.path.join(PROJECT_ROOT, ".cache")

DEFAULT_TTL = int(os.environ.get("DIGIKEY_CACHE_TTL", "3600"))
LONG_TTL = 7 * 24 * 3600      # categories, manufacturers
FILTER_TTL = 24 * 3600        # per-category filter options
MAX_LIMIT = 50                # API maximum page size

STATUS_ACTIVE = 0

SORT_FIELDS = {
    "price": "Price",
    "stock": "QuantityAvailable",
    "moq": "MinimumQuantity",
    "mpn": "ManufacturerProductNumber",
    "manufacturer": "Manufacturer",
    "dkpn": "DigiKeyProductNumber",
}


class DigiKeyError(Exception):
    """Any failure talking to DigiKey or interpreting a request."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

def load_config():
    """Return config dict from env vars and/or secret/config.json."""
    config = {}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            config = json.load(f)
    if os.environ.get("DIGIKEY_CLIENT_ID") and os.environ.get("DIGIKEY_CLIENT_SECRET"):
        config["client_id"] = os.environ["DIGIKEY_CLIENT_ID"]
        config["client_secret"] = os.environ["DIGIKEY_CLIENT_SECRET"]
    if not config.get("client_id") or not config.get("client_secret"):
        raise DigiKeyError(
            "DigiKey API credentials not found. Set DIGIKEY_CLIENT_ID and "
            f"DIGIKEY_CLIENT_SECRET, or create {CONFIG_PATH} with client_id "
            "and client_secret fields.")
    return config


def _error_message(body):
    """Pull a readable message out of a DigiKey error body."""
    try:
        data = json.loads(body)
    except ValueError:
        return body.strip()[:300]
    if isinstance(data, dict):
        for key in ("detail", "ErrorMessage", "error_description", "title", "message"):
            if data.get(key):
                return str(data[key])
    return body.strip()[:300]


class Client:
    """Thin cached wrapper around the DigiKey v4 product search API."""

    def __init__(self, use_cache=True, ttl=DEFAULT_TTL, cache_dir=CACHE_DIR):
        self.use_cache = use_cache
        self.ttl = ttl
        self.cache_dir = cache_dir
        self._config = None
        self._token_value = None

    # -- configuration / auth ------------------------------------------------

    @property
    def config(self):
        if self._config is None:
            self._config = load_config()
        return self._config

    def _locale(self):
        c = self.config
        return (c.get("site", "US"), c.get("language", "en"), c.get("currency", "USD"))

    def _token_path(self):
        return os.path.join(self.cache_dir, "token.json")

    def _token(self, force=False):
        client_id = self.config["client_id"]
        if self._token_value and not force:
            return self._token_value
        if not force:
            try:
                with open(self._token_path(), encoding="utf-8") as f:
                    cached = json.load(f)
                if cached.get("client_id") == client_id and cached.get("expires_at", 0) - 30 > time.time():
                    self._token_value = cached["access_token"]
                    return self._token_value
            except (OSError, ValueError, KeyError):
                pass
        data = urllib.parse.urlencode({
            "client_id": client_id,
            "client_secret": self.config["client_secret"],
            "grant_type": "client_credentials",
        }).encode()
        req = urllib.request.Request(TOKEN_URL, data=data, headers={
            "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                tok = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise DigiKeyError(f"OAuth token request failed: {e.code} "
                               f"{_error_message(e.read().decode(errors='replace'))}", e.code)
        except urllib.error.URLError as e:
            raise DigiKeyError(f"Could not reach DigiKey: {e.reason}")
        self._token_value = tok["access_token"]
        self._write_json(self._token_path(), {
            "client_id": client_id,
            "access_token": tok["access_token"],
            "expires_at": time.time() + int(tok.get("expires_in", 600)),
        })
        return self._token_value

    # -- disk helpers --------------------------------------------------------

    def _write_json(self, path, data):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            pass  # caching is best-effort

    def _cache_path(self, method, url, body):
        key = json.dumps([self._locale(), method, url, body], sort_keys=True)
        digest = hashlib.sha256(key.encode()).hexdigest()[:32]
        return os.path.join(self.cache_dir, "api", digest + ".json")

    def last_quota(self):
        """Return {'limit', 'remaining', 'at'} from the last live call, or None."""
        try:
            with open(os.path.join(self.cache_dir, "quota.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _record_quota(self, headers):
        remaining = headers.get("x-ratelimit-remaining")
        if remaining is not None:
            self._write_json(os.path.join(self.cache_dir, "quota.json"), {
                "limit": headers.get("x-ratelimit-limit"),
                "remaining": remaining,
                "at": time.time(),
            })

    # -- HTTP ----------------------------------------------------------------

    def request(self, method, url, body=None, ttl=None):
        """Perform an API call and return parsed JSON, using the disk cache."""
        ttl = self.ttl if ttl is None else ttl
        path = self._cache_path(method, url, body)
        if self.use_cache:
            try:
                if time.time() - os.path.getmtime(path) < ttl:
                    with open(path, encoding="utf-8") as f:
                        return json.load(f)
            except (OSError, ValueError):
                pass

        site, language, currency = self._locale()
        payload = json.dumps(body).encode() if body is not None else None
        attempts = 0
        force_token = False
        while True:
            attempts += 1
            headers = {
                "X-DIGIKEY-Client-Id": self.config["client_id"],
                "Authorization": f"Bearer {self._token(force=force_token)}",
                "X-DIGIKEY-Locale-Language": language,
                "X-DIGIKEY-Locale-Currency": currency,
                "X-DIGIKEY-Locale-Site": site,
                "Accept": "application/json",
            }
            if payload is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=payload, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read())
                    self._record_quota(resp.headers)
                break
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")
                self._record_quota(e.headers)
                if e.code == 401 and attempts == 1:
                    force_token = True
                    continue
                if e.code == 429:
                    retry_after = e.headers.get("Retry-After", "")
                    wait = int(retry_after) if retry_after.isdigit() else None
                    if wait is not None and wait <= 15 and attempts <= 2:
                        time.sleep(wait + 1)
                        continue
                    hint = f" Retry after {wait} s." if wait is not None else ""
                    raise DigiKeyError(f"DigiKey rate limit reached (429).{hint} "
                                       f"{_error_message(text)}", 429)
                raise DigiKeyError(f"DigiKey API error {e.code}: {_error_message(text)}", e.code)
            except urllib.error.URLError as e:
                raise DigiKeyError(f"Could not reach DigiKey: {e.reason}")

        self._write_json(path, data)
        return data

    # -- endpoints -----------------------------------------------------------

    def _product_url(self, part_number, endpoint):
        return f"{SEARCH_ROOT}/{urllib.parse.quote(part_number.strip(), safe='')}/{endpoint}"

    def details(self, part_number):
        """Full product details for a DigiKey or manufacturer part number."""
        try:
            return self.request("GET", self._product_url(part_number, "productdetails"))
        except DigiKeyError as e:
            if e.status == 404:
                raise DigiKeyError(f"Part not found: {part_number}", 404)
            raise

    def substitutions(self, part_number):
        return self.request("GET", self._product_url(part_number, "substitutions"))

    def media(self, part_number):
        return self.request("GET", self._product_url(part_number, "media"))

    def categories(self):
        return self.request("GET", SEARCH_ROOT + "/categories", ttl=LONG_TTL)

    def manufacturers(self):
        return self.request("GET", SEARCH_ROOT + "/manufacturers", ttl=LONG_TTL)

    def search(self, keywords="", limit=10, offset=0, category_id=None,
               manufacturer_ids=None, status_ids=None, in_stock=False,
               min_stock=None, search_options=(), include_marketplace=False,
               param_filters=None, sort=None, descending=False, ttl=None):
        """Keyword / parametric search. Returns the raw API response."""
        filters = {}
        if category_id is not None:
            filters["CategoryFilter"] = [{"Id": str(category_id)}]
        if manufacturer_ids:
            filters["ManufacturerFilter"] = [{"Id": str(i)} for i in manufacturer_ids]
        if status_ids:
            filters["StatusFilter"] = [{"Id": str(i)} for i in status_ids]
        options = list(search_options)
        if in_stock and "InStock" not in options:
            options.append("InStock")
        if options:
            filters["SearchOptions"] = options
        if min_stock:
            filters["MinimumQuantityAvailable"] = int(min_stock)
        if not include_marketplace:
            filters["MarketPlaceFilter"] = "ExcludeMarketPlace"
        if param_filters:
            if category_id is None:
                raise DigiKeyError("Parametric filters require a category.")
            filters["ParameterFilterRequest"] = {
                "CategoryFilter": {"Id": str(category_id)},
                "ParameterFilters": param_filters,
            }
        body = {
            "Keywords": keywords or "",
            "Limit": max(1, min(int(limit), MAX_LIMIT)),
            "Offset": max(0, int(offset)),
        }
        if filters:
            body["FilterOptionsRequest"] = filters
        if sort:
            if sort not in SORT_FIELDS:
                raise DigiKeyError(f"Unknown sort field '{sort}'. Choose from: "
                                   + ", ".join(SORT_FIELDS))
            body["SortOptions"] = {
                "Field": SORT_FIELDS[sort],
                "SortOrder": "Descending" if descending else "Ascending",
            }
        return self.request("POST", SEARCH_ROOT + "/keyword", body, ttl=ttl)

    def category_filters(self, category_id):
        """Filter options (parameters and their allowed values) for a category."""
        data = self.search("", limit=1, category_id=category_id,
                           include_marketplace=True, ttl=FILTER_TTL)
        return data.get("FilterOptions") or {}


# ---------------------------------------------------------------------------
# Categories and manufacturers
# ---------------------------------------------------------------------------

def flatten_categories(categories, prefix=()):
    """Yield {'id','name','path','count','leaf'} for every node of the tree."""
    for cat in categories or []:
        path = prefix + (cat.get("Name", ""),)
        children = cat.get("Children") or cat.get("ChildCategories") or []
        yield {
            "id": cat.get("CategoryId"),
            "name": cat.get("Name", ""),
            "path": " > ".join(path),
            "count": cat.get("ProductCount", 0),
            "leaf": not children,
        }
        yield from flatten_categories(children, path)


def find_categories(flat, query):
    """Return categories whose path contains every word of the query."""
    words = query.casefold().split()
    return [c for c in flat if all(w in c["path"].casefold() for w in words)]


def resolve_category(flat, spec):
    """Turn a category ID or name into a category dict."""
    spec = str(spec).strip()
    if spec.isdigit():
        for c in flat:
            if c["id"] == int(spec):
                return c
        return {"id": int(spec), "name": spec, "path": spec, "count": 0, "leaf": True}
    exact = [c for c in flat if c["name"].casefold() == spec.casefold()]
    if len(exact) == 1:
        return exact[0]
    matches = exact or find_categories(flat, spec)
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise DigiKeyError(f"No category matches '{spec}'. Use the categories "
                           "command to browse.")
    listing = "\n".join(f"  {c['id']:>6}  {c['path']}" for c in matches[:20])
    more = f"\n  ... {len(matches) - 20} more" if len(matches) > 20 else ""
    raise DigiKeyError(f"Category '{spec}' is ambiguous; use an ID:\n{listing}{more}")


def resolve_manufacturers(all_manufacturers, names):
    """Map manufacturer names to IDs. Exact match wins, else substring."""
    ids = []
    for name in names:
        name = name.strip()
        if name.isdigit():
            ids.append(int(name))
            continue
        key = name.casefold()
        exact = [m for m in all_manufacturers if m.get("Name", "").casefold() == key]
        matches = exact or [m for m in all_manufacturers if key in m.get("Name", "").casefold()]
        if not matches:
            raise DigiKeyError(f"No manufacturer matches '{name}'.")
        if len(matches) > 10:
            sample = ", ".join(m["Name"] for m in matches[:10])
            raise DigiKeyError(f"Manufacturer '{name}' matches {len(matches)} names "
                               f"({sample}, ...); be more specific.")
        ids.extend(m["Id"] for m in matches)
    return ids


# ---------------------------------------------------------------------------
# Parametric filters
# ---------------------------------------------------------------------------

_SI = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3,
       "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}
_BARE_PREFIXES = "kKMG"   # "10k" means 10e3; a bare "m" means metres
_QUANTITY_RE = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+))\s*([A-Za-zµμ°Ω%]*)")
_EXPR_RE = re.compile(r"^(.+?)\s*(>=|<=|=|>|<|~)\s*(.+)$")


def parse_quantity(text):
    """Parse the leading quantity of a value like '4.7 kOhms' or '100mW (Ta)'.

    Returns (value_in_base_units, normalised_unit) or None if there is no
    leading number.
    """
    m = _QUANTITY_RE.match(text or "")
    if not m:
        return None
    value = float(m.group(1))
    unit = m.group(2)
    if len(unit) > 1 and unit[0] in _SI:
        value *= _SI[unit[0]]
        unit = unit[1:]
    elif len(unit) == 1 and unit in _BARE_PREFIXES:
        value *= _SI[unit]
        unit = ""
    unit = unit.casefold().replace("ω", "ohm")
    if unit.endswith("s") and len(unit) > 1:
        unit = unit[:-1]
    return value, unit


def parse_param_expr(expr):
    """Split 'Name>=Value' into (name, operator, [values]); '|' separates alternatives."""
    m = _EXPR_RE.match(expr.strip())
    if not m:
        raise DigiKeyError(f"Cannot parse parameter filter '{expr}'. Use NAME=VALUE, "
                           "NAME~TEXT, or NAME>=VALUE (also <=, >, <).")
    name, op, value = m.group(1).strip(), m.group(2), m.group(3).strip()
    return name, op, [v.strip() for v in value.split("|") if v.strip()]


def find_parameter(parametric_filters, name):
    """Find one parameter definition by ID, exact name, or unique substring."""
    name = name.strip()
    if name.isdigit():
        hits = [p for p in parametric_filters if p.get("ParameterId") == int(name)]
    else:
        key = name.casefold()
        hits = [p for p in parametric_filters if p.get("ParameterName", "").casefold() == key]
        if not hits:
            hits = [p for p in parametric_filters if key in p.get("ParameterName", "").casefold()]
            starts = [p for p in hits if p.get("ParameterName", "").casefold().startswith(key)]
            if len(starts) == 1:
                hits = starts
    if len(hits) == 1:
        return hits[0]
    if not hits:
        available = "; ".join(p.get("ParameterName", "") for p in parametric_filters)
        raise DigiKeyError(f"No parameter matches '{name}'. Available: {available}")
    names = "; ".join(p.get("ParameterName", "") for p in hits)
    raise DigiKeyError(f"Parameter '{name}' is ambiguous: {names}")


def _numeric_match(candidate, op, target):
    """Compare the leading quantity of a filter value against a target quantity."""
    cq = parse_quantity(candidate)
    if cq is None:
        return False
    (cv, cu), (tv, tu) = cq, target
    if cu and tu and cu != tu:
        return False
    tol = 1e-9 * max(abs(cv), abs(tv), 1e-30)
    if op == "=":
        return abs(cv - tv) <= tol
    if op == ">=":
        return cv >= tv - tol
    if op == "<=":
        return cv <= tv + tol
    if op == ">":
        return cv > tv + tol
    return cv < tv - tol


def match_values(parameter, op, wanted):
    """Return the filter values of a parameter selected by an operator."""
    values = parameter.get("FilterValues") or []
    selected = {}
    for want in wanted:
        key = want.casefold()
        if op == "~":
            hits = [v for v in values if key in v.get("ValueName", "").casefold()]
        elif op == "=":
            hits = [v for v in values if v.get("ValueName", "").casefold() == key]
            if not hits:
                target = parse_quantity(want)
                if target is not None:
                    hits = [v for v in values if _numeric_match(v.get("ValueName", ""), "=", target)]
            if not hits:
                hits = [v for v in values if key in v.get("ValueName", "").casefold()]
        else:
            target = parse_quantity(want)
            if target is None:
                raise DigiKeyError(f"'{want}' is not a number; {op} needs a numeric value.")
            hits = [v for v in values if _numeric_match(v.get("ValueName", ""), op, target)]
        for v in hits:
            selected[v.get("ValueId")] = v
    return list(selected.values())


def build_param_filters(parametric_filters, exprs):
    """Translate filter expressions into the API's ParameterFilters list.

    Returns (api_filters, notes) where notes describe what each expression
    matched, so the caller can show exactly what was applied.
    """
    by_param = {}
    notes = []
    for expr in exprs:
        name, op, wanted = parse_param_expr(expr)
        parameter = find_parameter(parametric_filters, name)
        hits = match_values(parameter, op, wanted)
        pname = parameter.get("ParameterName", name)
        if not hits:
            sample = " | ".join(v.get("ValueName", "") for v in (parameter.get("FilterValues") or [])[:12])
            raise DigiKeyError(f"No values of '{pname}' satisfy {op} {' | '.join(wanted)}. "
                               f"Example values: {sample}")
        pid = parameter.get("ParameterId")
        if pid in by_param:
            # Two expressions on one parameter (e.g. a range): intersect.
            keep = {v.get("ValueId") for v in hits}
            by_param[pid] = [v for v in by_param[pid] if v.get("ValueId") in keep]
            if not by_param[pid]:
                raise DigiKeyError(f"Filters on '{pname}' have no values in common.")
        else:
            by_param[pid] = hits
        shown = " | ".join(v.get("ValueName", "") for v in hits[:4])
        if len(hits) > 4:
            shown += f" | ... ({len(hits)} values)"
        notes.append(f"{pname} {op} {' | '.join(wanted)} -> {shown}")
    api_filters = [
        {"ParameterId": pid, "FilterValues": [{"Id": str(v.get("ValueId"))} for v in vals]}
        for pid, vals in by_param.items()
    ]
    return api_filters, notes


# ---------------------------------------------------------------------------
# Product shaping
# ---------------------------------------------------------------------------

def fix_url(url):
    """Normalise protocol-relative and site-relative URLs from the API."""
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return SITE_ROOT + url
    return url


def price_at(pricing, qty):
    """Unit price at a quantity: the highest break at or below it, else the first break."""
    if not pricing:
        return None
    applicable = None
    for pb in pricing:
        if pb.get("BreakQuantity", 0) <= qty:
            applicable = pb
    if applicable is None:
        applicable = pricing[0]
    return applicable.get("UnitPrice")


def pick_variation(product, qty=1, dk_pn=None):
    """Choose the packaging option to quote.

    An exact DigiKey part number wins. Otherwise prefer DigiKey-stocked (not
    marketplace) options that can be ordered at `qty`, cheapest per unit
    including any Digi-Reel fee; if none can be ordered at `qty`, the one with
    the lowest minimum order quantity.
    """
    variations = product.get("ProductVariations") or []
    if dk_pn:
        for var in variations:
            if (var.get("DigiKeyProductNumber") or "").upper() == dk_pn.upper():
                return var
    priced = [v for v in variations if v.get("StandardPricing")]
    candidates = [v for v in priced if not v.get("MarketPlace")] or priced or variations
    if not candidates:
        return {}

    def moq(v):
        return v.get("MinimumOrderQuantity") or 1

    orderable = [v for v in candidates if moq(v) <= qty and v.get("StandardPricing")]
    if orderable:
        def cost(v):
            return (price_at(v["StandardPricing"], qty) or 0) + (v.get("DigiReelFee") or 0) / max(qty, 1)
        return min(orderable, key=cost)
    return min(candidates, key=moq)


def category_path(category):
    """Return [(id, name), ...] from the top category down to the leaf."""
    path = []
    while category:
        path.append((category.get("CategoryId"), category.get("Name", "")))
        children = category.get("ChildCategories") or []
        category = children[0] if children else None
    return path


def stock_of(product):
    qty = product.get("QuantityAvailable")
    if qty is None:
        qtys = [v.get("QuantityAvailableforPackageType") or 0
                for v in product.get("ProductVariations") or [] if not v.get("MarketPlace")]
        qty = max(qtys) if qtys else 0
    return qty


def _breaks(pricing):
    return [[pb.get("BreakQuantity"), pb.get("UnitPrice")] for pb in pricing or []]


def _variation_summary(var):
    out = {
        "digikey_pn": var.get("DigiKeyProductNumber", ""),
        "packaging": (var.get("PackageType") or {}).get("Name", ""),
        "moq": var.get("MinimumOrderQuantity") or 1,
        "stock": var.get("QuantityAvailableforPackageType") or 0,
        "price_breaks": _breaks(var.get("StandardPricing")),
    }
    if var.get("DigiReelFee"):
        out["reel_fee"] = var["DigiReelFee"]
    if var.get("MarketPlace"):
        out["marketplace"] = True
    return out


def summarize(product, qty=1, dk_pn=None, full=False):
    """Reduce a raw API product to the fields useful for part selection."""
    desc = product.get("Description") or {}
    var = pick_variation(product, qty, dk_pn)
    pricing = var.get("StandardPricing") or []
    path = category_path(product.get("Category"))
    flags = []
    if product.get("Discontinued"):
        flags.append("Discontinued")
    if product.get("EndOfLife"):
        flags.append("End of life")
    if product.get("Ncnr"):
        flags.append("Non-cancellable/non-returnable")
    if product.get("NormallyStocking") is False:
        flags.append("Not normally stocked")
    out = {
        "mpn": product.get("ManufacturerProductNumber", ""),
        "manufacturer": (product.get("Manufacturer") or {}).get("Name", ""),
        "description": desc.get("DetailedDescription") or desc.get("ProductDescription") or "",
        "status": (product.get("ProductStatus") or {}).get("Status", ""),
        "stock": stock_of(product),
        "digikey_pn": var.get("DigiKeyProductNumber", ""),
        "packaging": (var.get("PackageType") or {}).get("Name", ""),
        "moq": var.get("MinimumOrderQuantity") or 1,
        "unit_price": price_at(pricing, qty),
        "price_qty": qty,
        "price_breaks": _breaks(pricing),
        "category": " > ".join(name for _, name in path),
        "category_id": path[-1][0] if path else None,
        "datasheet": fix_url(product.get("DatasheetUrl")),
        "url": fix_url(product.get("ProductUrl")),
    }
    if flags:
        out["flags"] = flags
    if var.get("MarketPlace"):
        out["marketplace"] = True
    out["parameters"] = {p.get("ParameterText", ""): p.get("ValueText", "")
                         for p in product.get("Parameters") or []}
    if full:
        out["short_description"] = desc.get("ProductDescription", "")
        out["series"] = (product.get("Series") or {}).get("Name", "")
        out["lead_weeks"] = product.get("ManufacturerLeadWeeks", "")
        out["classifications"] = product.get("Classifications") or {}
        out["variations"] = [_variation_summary(v) for v in product.get("ProductVariations") or []]
    return out
