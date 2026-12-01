#!/usr/bin/env python3
"""Search DigiKey's catalog from the command line.

Designed for AI agents doing electronic part selection: compact text output by
default, --json for structured output, cached responses to protect API quota.

Typical flow:
    digikey.py search "n-channel mosfet" --in-stock --active
    digikey.py categories mosfet
    digikey.py filters 278
    digikey.py search -c 278 -p "Vdss>=100V" -p "Package / Case~SOT-23" --sort price --show "Vdss,Rds On"
    digikey.py details BSS138LT1G
    digikey.py datasheet BSS138LT1G --find "absolute maximum"
    digikey.py datasheet BSS138LT1G --pages 1-2
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter

import digikey_api as api
from digikey_api import DigiKeyError

DATASHEET_DIR = os.path.join(api.CACHE_DIR, "datasheets")
MAX_PDF_BYTES = 60 * 1024 * 1024
DEFAULT_TEXT_PAGES = 3
MAX_FIND_MATCHES = 40


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def money(value):
    """Format a unit price: at least 2 decimals, up to 5 for sub-cent parts."""
    if value is None:
        return "n/a"
    text = f"{value:.5f}".rstrip("0")
    whole, _, frac = text.partition(".")
    return f"${whole}.{frac.ljust(2, '0')}"


def breaks_text(breaks, limit=None):
    shown = breaks if limit is None else breaks[:limit]
    text = " ".join(f"{q}:{money(p)}" for q, p in shown)
    if limit is not None and len(breaks) > limit:
        text += " ..."
    return text or "no pricing"


def to_json(data):
    # Compact on purpose: this output is read by programs and agents.
    return json.dumps(data, ensure_ascii=False)


def _select_params(parameters, wanted):
    """Pick parameters whose name contains any of the requested fragments."""
    if not wanted:
        return {}
    if wanted == ["all"]:
        return parameters
    picked = {}
    for fragment in wanted:
        key = fragment.casefold()
        for name, value in parameters.items():
            if key in name.casefold():
                picked[name] = value
    return picked


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------

def cmd_search(client, keywords="", category=None, params=(), manufacturers=(),
               in_stock=False, active=False, min_stock=None, rohs=False,
               has_datasheet=False, include_marketplace=False, sort=None,
               limit=10, offset=0, qty=1, show=(), as_json=False, raw=False):
    """Keyword and/or parametric search."""
    if not keywords and category is None:
        raise DigiKeyError("Give search keywords, a --category, or both.")
    if params and category is None:
        raise DigiKeyError("Parametric filters (-p) need --category. Run a keyword "
                           "search first; the output lists the categories found.")

    applied = []
    category_id = None
    if category is not None:
        flat = list(api.flatten_categories(client.categories().get("Categories")))
        cat = api.resolve_category(flat, category)
        category_id = cat["id"]
        applied.append(f"category {cat['name']} [{cat['id']}]")

    param_filters = None
    if params:
        options = client.category_filters(category_id)
        parametric = options.get("ParametricFilters") or []
        if not parametric:
            raise DigiKeyError("That category has no parametric filters; pick a "
                               "more specific (leaf) category.")
        param_filters, notes = api.build_param_filters(parametric, params)
        applied.extend(notes)

    manufacturer_ids = None
    if manufacturers:
        all_mfrs = client.manufacturers().get("Manufacturers") or []
        manufacturer_ids = api.resolve_manufacturers(all_mfrs, manufacturers)
        applied.append("manufacturer " + ", ".join(manufacturers))

    search_options = []
    if rohs:
        search_options.append("RohsCompliant")
        applied.append("RoHS compliant")
    if has_datasheet:
        search_options.append("HasDatasheet")
        applied.append("has datasheet")
    if in_stock:
        applied.append("in stock")
    if active:
        applied.append("active")
    if min_stock:
        applied.append(f"stock >= {min_stock}")
    if not include_marketplace:
        applied.append("no marketplace")

    sort_field, descending = None, False
    if sort:
        sort_field, _, order = sort.partition(":")
        order = order.lower()
        if order not in ("", "asc", "desc"):
            raise DigiKeyError("Sort order must be asc or desc, e.g. --sort price:desc")
        descending = order == "desc" or (order == "" and sort_field == "stock")
        applied.append(f"sort {sort_field} {'desc' if descending else 'asc'}")

    data = client.search(
        keywords, limit=limit, offset=offset, category_id=category_id,
        manufacturer_ids=manufacturer_ids,
        status_ids=[api.STATUS_ACTIVE] if active else None,
        in_stock=in_stock, min_stock=min_stock, search_options=search_options,
        include_marketplace=include_marketplace, param_filters=param_filters,
        sort=sort_field, descending=descending)
    if raw:
        return to_json(data)

    products = data.get("Products") or []
    total = data.get("ProductsCount", len(products))
    # Exact part-number matches are returned separately; list them first.
    exact = data.get("ExactMatches") or []
    seen = set()
    rows = []
    for product, is_exact in [(p, True) for p in exact] + [(p, False) for p in products]:
        key = (product.get("ManufacturerProductNumber"),
               (product.get("Manufacturer") or {}).get("Id"))
        if key in seen:
            continue
        seen.add(key)
        row = api.summarize(product, qty=qty)
        if is_exact and offset == 0:
            row["exact_match"] = True
        elif is_exact:
            continue
        rows.append(row)

    wanted = [s.strip() for s in show if s.strip()]
    if as_json:
        for row in rows:
            row["parameters"] = _select_params(row["parameters"], wanted)
            row["price_breaks"] = row["price_breaks"][:6]
        return to_json({"total": total, "offset": offset, "filters": applied, "products": rows})

    title = f'{total:,} results'
    if keywords:
        title += f' for "{keywords}"'
    lines = [title, "Filters: " + "; ".join(applied)]
    if not rows:
        lines.append("No products matched. Loosen the filters or keywords.")
        return "\n".join(lines)
    lines.append("")
    for i, row in enumerate(rows, start=offset + 1):
        tag = " (exact match)" if row.get("exact_match") else ""
        lines.append(f"[{i}] {row['mpn']} | {row['manufacturer']}{tag}")
        lines.append(f"    {row['description']}")
        status = row["status"] + ("; " + "; ".join(row["flags"]) if row.get("flags") else "")
        market = " marketplace" if row.get("marketplace") else ""
        lines.append(f"    {money(row['unit_price'])} @{qty} ({row['packaging']}{market}, MOQ {row['moq']}) | "
                     f"{breaks_text(row['price_breaks'], 5)} | stock {row['stock']:,} | {status}")
        lines.append(f"    DK# {row['digikey_pn']}")
        picked = _select_params(row["parameters"], wanted)
        if picked:
            lines.append("    " + "; ".join(f"{k}: {v}" for k, v in picked.items()))

    cats = Counter((row["category_id"], row["category"].split(" > ")[-1])
                   for row in rows if row["category_id"])
    lines.append("")
    lines.append("Categories in these results: " + "; ".join(
        f"{name} [{cid}] x{n}" for (cid, name), n in cats.most_common()))
    shown_to = offset + len(products)
    if shown_to < total:
        lines.append(f"More: add --offset {shown_to} for the next page.")
    if category is None and total > len(rows):
        lines.append("Narrow with --category ID plus -p filters (see: filters ID).")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# details
# ---------------------------------------------------------------------------

def _details_text(d):
    lines = [f"{d['mpn']} | {d['manufacturer']}", d["description"]]
    if d.get("short_description") and d["short_description"] != d["description"]:
        lines.append(d["short_description"])
    status = d["status"] + ("; " + "; ".join(d["flags"]) if d.get("flags") else "")
    head = f"Status: {status} | Stock: {d['stock']:,}"
    if d.get("lead_weeks"):
        head += f" | Mfr lead time: {d['lead_weeks']} wk"
    if d.get("series") and d["series"] != "-":
        head += f" | Series: {d['series']}"
    lines.append(head)
    lines.append(f"Category: {d['category']} [{d['category_id']}]")
    lines.append(f"Datasheet: {d['datasheet'] or 'none listed'}")
    lines.append(f"Product page: {d['url']}")
    lines.append("Packaging options:")
    for v in d.get("variations", []):
        extra = ""
        if v.get("reel_fee"):
            extra += f" (+{money(v['reel_fee'])} reel fee)"
        if v.get("marketplace"):
            extra += " (marketplace)"
        lines.append(f"  {v['digikey_pn']} | {v['packaging']}{extra} | MOQ {v['moq']} | "
                     f"stock {v['stock']:,} | {breaks_text(v['price_breaks'])}")
    if d.get("parameters"):
        lines.append("Parameters:")
        lines.extend(f"  {k}: {v}" for k, v in d["parameters"].items())
    c = d.get("classifications") or {}
    labels = [("RohsStatus", "RoHS"), ("ReachStatus", "REACH"),
              ("MoistureSensitivityLevel", "MSL"),
              ("ExportControlClassNumber", "ECCN"), ("HtsusCode", "HTS")]
    compliance = "; ".join(f"{label}: {c[key]}" for key, label in labels if c.get(key))
    if compliance:
        lines.append("Compliance: " + compliance)
    return "\n".join(lines)


def cmd_details(client, part_numbers, qty=1, as_json=False, raw=False):
    """Full details for one or more part numbers."""
    results, failed = [], []
    for pn in part_numbers:
        try:
            data = client.details(pn)
        except DigiKeyError as e:
            failed.append((pn, str(e)))
            continue
        if raw:
            results.append(data)
        else:
            results.append(api.summarize(data.get("Product") or {}, qty=qty, dk_pn=pn, full=True))
    if not results and failed:
        raise DigiKeyError("; ".join(msg for _, msg in failed))
    if raw or as_json:
        out = {"products": results}
        if failed:
            out["errors"] = [{"part_number": pn, "error": msg} for pn, msg in failed]
        return to_json(out)
    blocks = [_details_text(d) for d in results]
    blocks.extend(f"ERROR {pn}: {msg}" for pn, msg in failed)
    return "\n\n".join(blocks)


# ---------------------------------------------------------------------------
# categories / filters
# ---------------------------------------------------------------------------

def cmd_categories(client, query=None, as_json=False):
    """Browse the category tree. Without a query, lists top-level categories."""
    tree = client.categories().get("Categories") or []
    flat = list(api.flatten_categories(tree))
    if query:
        matches = api.find_categories(flat, query)
    else:
        matches = [c for c in flat if " > " not in c["path"]]
    if as_json:
        return to_json(matches)
    if not matches:
        return f"No categories match '{query}'."
    lines = [f"{c['id']:>6}  {c['path']}  ({c['count']:,} products)"
             + ("" if c["leaf"] else "  [has subcategories]") for c in matches[:80]]
    if len(matches) > 80:
        lines.append(f"... {len(matches) - 80} more; refine the query.")
    if not query:
        lines.append("Search within the tree with: categories QUERY")
    return "\n".join(lines)


def cmd_filters(client, category, values=None, as_json=False):
    """List the parametric filters of a category, or all values of one filter."""
    flat = list(api.flatten_categories(client.categories().get("Categories")))
    cat = api.resolve_category(flat, category)
    options = client.category_filters(cat["id"])
    parametric = options.get("ParametricFilters") or []
    if not parametric:
        raise DigiKeyError(f"Category {cat['name']} [{cat['id']}] has no parametric "
                           "filters; pick a more specific (leaf) category.")
    if values:
        p = api.find_parameter(parametric, values)
        vals = p.get("FilterValues") or []
        if as_json:
            return to_json({"parameter": p.get("ParameterName"), "id": p.get("ParameterId"),
                            "values": [[v.get("ValueName"), v.get("ProductCount")] for v in vals]})
        lines = [f"{p.get('ParameterName')} [{p.get('ParameterId')}]: {len(vals)} values (product count)"]
        cap = 400
        lines.append(" | ".join(f"{v.get('ValueName')} ({v.get('ProductCount')})" for v in vals[:cap]))
        if len(vals) > cap:
            lines.append(f"... {len(vals) - cap} more. Numeric filters such as "
                         "-p \"NAME>=VALUE\" select across all of them.")
        return "\n".join(lines)
    if as_json:
        return to_json({"category": cat, "parameters": [
            {"id": p.get("ParameterId"), "name": p.get("ParameterName"),
             "value_count": len(p.get("FilterValues") or []),
             "examples": [v.get("ValueName") for v in (p.get("FilterValues") or [])[:6]]}
            for p in parametric]})
    lines = [f"Parametric filters for {cat['path']} [{cat['id']}]:"]
    for p in parametric:
        vals = p.get("FilterValues") or []
        sample = [v.get("ValueName") for v in vals if v.get("ValueName") != "-"][:6]
        more = " | ..." if len(vals) > len(sample) else ""
        lines.append(f"  {p.get('ParameterName')} ({len(vals)} values): {' | '.join(sample)}{more}")
    lines.append('Use with search: -p "NAME=VALUE" (exact, or A|B for alternatives), '
                 '-p "NAME~TEXT" (contains), -p "NAME>=VALUE" (numeric, on the first '
                 'number in each value; also <=, >, <). All values of one filter: '
                 "filters CATEGORY --values NAME")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# substitutes / media
# ---------------------------------------------------------------------------

def cmd_substitutes(client, part_number, as_json=False):
    """Substitutes DigiKey suggests for a part, one row per manufacturer part."""
    data = client.substitutions(part_number)
    merged = {}
    for s in data.get("ProductSubstitutes") or []:
        key = (s.get("ManufacturerProductNumber"), (s.get("Manufacturer") or {}).get("Name"))
        row = merged.setdefault(key, {
            "mpn": key[0], "manufacturer": key[1], "type": s.get("SubstituteType", ""),
            "description": s.get("Description", ""), "unit_price": s.get("UnitPrice"),
            "stock": 0, "url": api.fix_url(s.get("ProductUrl")),
        })
        row["stock"] = max(row["stock"], s.get("QuantityAvailable") or 0)
    rows = sorted(merged.values(), key=lambda r: -r["stock"])
    if as_json:
        return to_json(rows)
    if not rows:
        return f"DigiKey lists no substitutes for {part_number}."
    lines = [f"{len(rows)} substitutes for {part_number} (DigiKey's suggestions; "
             "verify specs before relying on one):"]
    for r in rows:
        lines.append(f"  {r['mpn']} | {r['manufacturer']} | {r['type']} | {r['description']} | "
                     f"${r['unit_price']} | stock {r['stock']:,}")
    return "\n".join(lines)


def cmd_media(client, part_number, as_json=False):
    """Documents and media DigiKey links for a part (datasheets, app notes, models)."""
    links = client.media(part_number).get("MediaLinks") or []
    rows = [{"type": m.get("MediaType", ""), "title": m.get("Title", ""),
             "url": api.fix_url(m.get("Url"))} for m in links]
    if as_json:
        return to_json(rows)
    if not rows:
        return f"No media listed for {part_number}."
    return "\n".join(f"{r['type']}: {r['title']} | {r['url']}" for r in rows)


# ---------------------------------------------------------------------------
# datasheet
# ---------------------------------------------------------------------------

def parse_pages(spec, page_count):
    """Turn '1-3,7' into sorted zero-based page indexes within the document."""
    pages = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", part)
        if not m:
            raise DigiKeyError(f"Bad page range '{part}'. Use e.g. 1-3,7")
        first = int(m.group(1))
        last = int(m.group(2) or first)
        if first < 1 or last < first:
            raise DigiKeyError(f"Bad page range '{part}'.")
        pages.update(range(first - 1, min(last, page_count)))
    return sorted(pages)


def _datasheet_path(url, label):
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("_")[:60] or "datasheet"
    digest = hashlib.sha256(url.encode()).hexdigest()[:10]
    return os.path.join(DATASHEET_DIR, f"{safe}_{digest}.pdf")


def download_pdf(url, label):
    """Download a PDF into the datasheet cache and return its path."""
    path = _datasheet_path(url, label)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    # Encode spaces and other unsafe characters without double-encoding.
    safe_url = urllib.parse.quote(url, safe=":/?&=%#+,;@~!$'()*[]")
    req = urllib.request.Request(safe_url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
        "Accept": "application/pdf,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            content = resp.read(MAX_PDF_BYTES + 1)
            final_url = resp.geturl()
    except urllib.error.HTTPError as e:
        raise DigiKeyError(f"Datasheet download failed ({e.code} {e.reason}). The "
                           f"manufacturer's site may block automated downloads. URL: {url}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise DigiKeyError(f"Datasheet download failed ({e}). URL: {url}")
    if len(content) > MAX_PDF_BYTES:
        raise DigiKeyError(f"Datasheet is larger than {MAX_PDF_BYTES // 2**20} MB. URL: {url}")
    if b"%PDF" not in content[:1024]:
        landed = f" It redirected to {final_url}." if final_url != safe_url else ""
        raise DigiKeyError("The datasheet link did not return a PDF; DigiKey's link may "
                           f"be stale, or the site served a web page or bot check.{landed} "
                           f"Link: {url}")
    os.makedirs(DATASHEET_DIR, exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)
    return path


def _open_pdf(path):
    try:
        import fitz  # PyMuPDF
    except ImportError:
        try:
            import pymupdf as fitz
        except ImportError:
            return None
    return fitz.open(path)


def cmd_datasheet(client, target, pages=None, find=None, text=False, as_json=False):
    """Download a part's datasheet; optionally extract text or search it.

    `target` is a part number or a direct PDF URL.
    """
    if re.match(r"^https?://", target, re.I) or target.startswith("//"):
        url = api.fix_url(target)
        label = os.path.basename(urllib.parse.urlparse(url).path) or "datasheet"
    else:
        product = client.details(target).get("Product") or {}
        url = api.fix_url(product.get("DatasheetUrl"))
        label = product.get("ManufacturerProductNumber") or target
        if not url:
            raise DigiKeyError(f"DigiKey lists no datasheet for {target}. Try: media {target}")
        try:
            download_pdf(url, label)
        except DigiKeyError as first_error:
            # The primary link failed; try any other datasheet DigiKey lists.
            others = [api.fix_url(m.get("Url")) for m in client.media(target).get("MediaLinks") or []
                      if "datasheet" in (m.get("MediaType") or "").lower()]
            for other in others:
                if not other or other == url:
                    continue
                try:
                    download_pdf(other, label)
                    url = other
                    break
                except DigiKeyError:
                    continue
            else:
                raise DigiKeyError(f"{first_error} No alternative datasheet link worked; "
                                   "search the manufacturer's site for the part number.")
    path = download_pdf(url, label)
    size_kb = os.path.getsize(path) // 1024
    info = {"path": path, "url": url, "size_kb": size_kb}

    doc = _open_pdf(path)
    if doc is None:
        info["note"] = ("PyMuPDF is not installed, so text extraction is unavailable "
                        "(py -m pip install pymupdf). The PDF can still be read directly.")
        if as_json:
            return to_json(info)
        return f"Saved: {path} ({size_kb} KB)\nSource: {url}\n{info['note']}"

    with doc:
        page_count = doc.page_count
        info["pages"] = page_count
        header = f"Saved: {path} ({size_kb} KB, {page_count} pages)\nSource: {url}"

        if find:
            try:
                pattern = re.compile(find, re.I)
            except re.error as e:
                raise DigiKeyError(f"Bad --find pattern: {e}")
            indexes = parse_pages(pages, page_count) if pages else range(page_count)
            matches = []
            for i in indexes:
                for line in doc[i].get_text().splitlines():
                    if pattern.search(line):
                        matches.append({"page": i + 1, "line": " ".join(line.split())[:200]})
            if as_json:
                info["matches"] = matches[:MAX_FIND_MATCHES]
                info["match_count"] = len(matches)
                return to_json(info)
            lines = [header, f'{len(matches)} lines match "{find}":']
            lines.extend(f"  p{m['page']}: {m['line']}" for m in matches[:MAX_FIND_MATCHES])
            if len(matches) > MAX_FIND_MATCHES:
                lines.append(f"  ... {len(matches) - MAX_FIND_MATCHES} more")
            if matches:
                lines.append("Read a page with: datasheet TARGET --pages N")
            return "\n".join(lines)

        if pages or text:
            if pages:
                indexes = parse_pages(pages, page_count)
            else:
                indexes = list(range(min(DEFAULT_TEXT_PAGES, page_count)))
            chunks = [{"page": i + 1, "text": doc[i].get_text().strip()} for i in indexes]
            empty = all(not c["text"] for c in chunks)
            if as_json:
                info["text"] = chunks
                return to_json(info)
            lines = [header]
            for c in chunks:
                lines.append(f"\n----- page {c['page']} of {page_count} -----")
                lines.append(c["text"])
            if empty:
                lines.append("\n(No extractable text on these pages; the PDF may be scanned "
                             "images. Read the PDF file directly instead.)")
            elif not pages and page_count > len(indexes):
                lines.append(f"\n(Showing pages 1-{len(indexes)} of {page_count}; "
                             "use --pages or --find for the rest.)")
            return "\n".join(lines)

    if as_json:
        return to_json(info)
    return (header + "\nNext: --find REGEX to locate a topic, --pages 1-3 to read text, "
            "or open the PDF file directly (tables and graphs survive better that way).")


# ---------------------------------------------------------------------------
# quota
# ---------------------------------------------------------------------------

def cmd_quota(client, live=False):
    """Daily API quota. Uses the figure from the last live call unless live=True."""
    if live:
        fresh = api.Client(use_cache=False, cache_dir=client.cache_dir)
        try:
            fresh.request("GET", fresh._product_url("quota-check", "productdetails"))
        except DigiKeyError as e:
            if e.status not in (400, 404):
                raise
    q = client.last_quota()
    if not q:
        return "No quota information yet; it is recorded after the first live API call (or use --live)."
    age = max(0, int(time.time() - q.get("at", 0)))
    when = "just now" if age < 5 else f"{age // 60} min ago" if age >= 60 else f"{age} s ago"
    return f"API quota: {q.get('remaining')}/{q.get('limit')} requests remaining today (as of {when})"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="Compact structured JSON output.")
    common.add_argument("--no-cache", action="store_true",
                        help="Bypass the 1-hour response cache (fresh prices and stock).")

    parser = argparse.ArgumentParser(
        description="Search DigiKey's catalog: keyword and parametric search, part "
                    "details, substitutes, and datasheets.",
        epilog="Typical flow:" + __doc__.split("Typical flow:")[1],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("search", parents=[common], help="Keyword and/or parametric search.")
    p.add_argument("keywords", nargs="*", help="Search keywords (optional with --category).")
    p.add_argument("-c", "--category", help="Category ID or name (see: categories).")
    p.add_argument("-p", "--param", action="append", default=[], metavar="EXPR",
                   help='Parametric filter, repeatable. "NAME=VALUE", "NAME~TEXT", or '
                        '"NAME>=VALUE" (<=, >, <). Needs --category. See: filters.')
    p.add_argument("-m", "--manufacturer", action="append", default=[], metavar="NAME",
                   help="Limit to a manufacturer (repeatable).")
    p.add_argument("--in-stock", action="store_true", help="Only parts in stock.")
    p.add_argument("--active", action="store_true", help="Only parts with Active status.")
    p.add_argument("--min-stock", type=int, metavar="N", help="Minimum quantity available.")
    p.add_argument("--rohs", action="store_true", help="Only RoHS-compliant parts.")
    p.add_argument("--has-datasheet", action="store_true", help="Only parts with a datasheet.")
    p.add_argument("--marketplace", action="store_true",
                   help="Include third-party marketplace listings (excluded by default).")
    p.add_argument("--sort", metavar="FIELD[:asc|desc]",
                   help="Sort by " + ", ".join(api.SORT_FIELDS) + ".")
    p.add_argument("--limit", type=int, default=10, help="Results per page (default 10, max 50).")
    p.add_argument("--offset", type=int, default=0, help="Skip this many results.")
    p.add_argument("--qty", type=int, default=1,
                   help="Order quantity used to pick packaging and quote the price (default 1).")
    p.add_argument("--show", default="", metavar="NAMES",
                   help='Comma-separated parameter name fragments to print per result, '
                        'e.g. "Vdss,Rds On"; "all" for every parameter.')
    p.add_argument("--raw", action="store_true", help="Unprocessed API response.")

    p = sub.add_parser("details", parents=[common], help="Full details for part numbers.")
    p.add_argument("part_numbers", nargs="+", help="DigiKey or manufacturer part numbers.")
    p.add_argument("--qty", type=int, default=1, help="Order quantity for the quoted price.")
    p.add_argument("--raw", action="store_true", help="Unprocessed API response.")

    p = sub.add_parser("categories", parents=[common], help="Browse or search the category tree.")
    p.add_argument("query", nargs="*", help="Words to look for in category names.")

    p = sub.add_parser("filters", parents=[common], help="Parametric filters available in a category.")
    p.add_argument("category", help="Category ID or name.")
    p.add_argument("--values", metavar="NAME", help="List every value of one filter.")

    p = sub.add_parser("substitutes", parents=[common], help="DigiKey's suggested substitutes.")
    p.add_argument("part_number")

    p = sub.add_parser("media", parents=[common], help="Documents and media links for a part.")
    p.add_argument("part_number")

    p = sub.add_parser("datasheet", parents=[common],
                       help="Download a datasheet; extract or search its text.")
    p.add_argument("target", help="Part number or direct PDF URL.")
    p.add_argument("--pages", metavar="RANGE", help="Print text of these pages, e.g. 1-3,7.")
    p.add_argument("--find", metavar="REGEX", help="List lines matching a pattern, with page numbers.")
    p.add_argument("--text", action="store_true",
                   help=f"Print text of the first {DEFAULT_TEXT_PAGES} pages.")

    p = sub.add_parser("quota", parents=[common], help="Remaining daily API requests.")
    p.add_argument("--live", action="store_true", help="Spend one request to get a fresh figure.")
    return parser


def run(args):
    client = api.Client(use_cache=not args.no_cache)
    if args.command == "search":
        return cmd_search(
            client, " ".join(args.keywords), category=args.category, params=args.param,
            manufacturers=args.manufacturer, in_stock=args.in_stock, active=args.active,
            min_stock=args.min_stock, rohs=args.rohs, has_datasheet=args.has_datasheet,
            include_marketplace=args.marketplace, sort=args.sort, limit=args.limit,
            offset=args.offset, qty=args.qty, show=args.show.split(","),
            as_json=args.json, raw=args.raw)
    if args.command == "details":
        return cmd_details(client, args.part_numbers, qty=args.qty, as_json=args.json, raw=args.raw)
    if args.command == "categories":
        return cmd_categories(client, " ".join(args.query) or None, as_json=args.json)
    if args.command == "filters":
        return cmd_filters(client, args.category, values=args.values, as_json=args.json)
    if args.command == "substitutes":
        return cmd_substitutes(client, args.part_number, as_json=args.json)
    if args.command == "media":
        return cmd_media(client, args.part_number, as_json=args.json)
    if args.command == "datasheet":
        return cmd_datasheet(client, args.target, pages=args.pages, find=args.find,
                             text=args.text, as_json=args.json)
    return cmd_quota(client, live=args.live)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        print(run(args))
    except DigiKeyError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
