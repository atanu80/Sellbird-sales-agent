"""Bring in a list of online stores: ``sellbird import-stores stores.csv``.

Store-list services (Store Leads, BuiltWith, and the like) export every store
on a platform with its product count, country and installed apps. Filtered to
big catalogs with a marketplace channel app, such a list points straight at
sellers who list the same items in several places, which web search barely
reaches.

Each kept row becomes a company with the source ``import:storelist``. It then
goes through the same steps as a company discovery found: the fit check reads
its site, people are looked for only if it fits, and nobody is emailed by the
import. Rows the fit rules already rule out from the name and domain, junk
domains and anyone on the do-not-contact list never become companies.

Only ``domain`` (or a website URL) is required. Product count, country, apps,
platform and a name are used when present, under the usual spellings.
"""

from __future__ import annotations

import csv
import io
import re

from sellbird.models import Company

MAX_ROWS = 200_000
SOURCE = "import:storelist"
INDUSTRY = "store list"

# Header spellings, lower-cased with spaces, dashes and underscores removed.
_COLUMNS = {
    "domain": ("domain", "storedomain", "merchantdomain", "website", "url", "storeurl",
               "websiteurl", "site", "homepage"),
    "name": ("name", "storename", "merchantname", "companyname", "company", "title",
             "businessname"),
    "products": ("products", "productcount", "numberofproducts", "productscount",
                 "estimatedproducts", "skus", "skucount", "totalproducts"),
    "country": ("country", "countrycode", "storecountry", "merchantcountry"),
    "region": ("state", "region", "province", "statecode"),
    "city": ("city", "town"),
    "apps": ("apps", "installedapps", "technologies", "technology", "plugins",
             "saleschannels", "channels", "integrations", "techstack"),
    "platform": ("platform", "ecommerceplatform", "storeplatform"),
}

# What ``--apps marketplace`` means: apps and channels that put a store's
# catalog on a marketplace. Matched as words, case-insensitively.
MARKETPLACE_APPS = (
    "ebay", "amazon", "walmart", "etsy", "tiktok", "whatnot", "mercari", "poshmark",
    "marketplace connect", "codisto", "cedcommerce", "sellbrite", "linnworks",
    "channeladvisor", "listing mirror", "litcommerce", "multiorders", "zentail",
    "omnivore", "feedonomics", "ecomdash", "inkfrog", "m2e",
)

_COUNTRY_NAMES = {
    "us": "us", "usa": "us", "unitedstates": "us", "unitedstatesofamerica": "us",
}


def _key(header: str) -> str:
    return re.sub(r"[\s_\-.]+", "", str(header or "").strip().lower())


def _clean(value, limit: int = 200) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _domain(value: str) -> str:
    """'https://www.Shop.example/collections' -> 'shop.example'; '' if none."""
    v = _clean(value, 400).lower()
    v = re.sub(r"^[a-z][a-z0-9+.-]*://", "", v)
    v = v.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].split("@")[-1]
    v = v.split(":", 1)[0].strip(".")
    if v.startswith("www."):
        v = v[4:]
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", v):
        return ""
    if re.fullmatch(r"[\d.]+", v):
        return ""
    return v


def _number(value) -> int | None:
    """'1,204' -> 1204; '2.5k' -> 2500; '' -> None."""
    v = _clean(value, 40).lower().replace(",", "").replace("+", "")
    if not v:
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", v)
    if not m:
        return None
    n = float(m.group(1)) * {"": 1, "k": 1_000, "m": 1_000_000}[m.group(2)]
    return int(n)


def _country(value: str) -> str:
    v = re.sub(r"[\s.\-_]+", "", _clean(value, 60).lower())
    return _COUNTRY_NAMES.get(v, v)


def wanted_apps(spec: str) -> tuple[str, ...]:
    """'--apps marketplace' or a comma list ('eBay, Amazon') -> lower-case terms."""
    terms: list[str] = []
    for part in str(spec or "").split(","):
        part = part.strip().lower()
        if not part:
            continue
        if part == "marketplace":
            terms.extend(MARKETPLACE_APPS)
        else:
            terms.append(part)
    return tuple(dict.fromkeys(terms))


def apps_matching(apps_text: str, terms) -> list[str]:
    """The terms found in a row's apps cell, as whole words."""
    low = (apps_text or "").lower()
    return [t for t in terms
            if re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", low)]


def read_stores(text: str, *, min_products: int = 0, apps: str = "",
                country: str = "") -> tuple[list[dict], dict, list[str]]:
    """(stores, skipped counts, problems).

    A store is a dict with domain, name, products, country, location, apps
    and matched_apps. ``min_products`` drops rows whose product count is
    known and lower, and rows with no count at all (a filter on catalog size
    must not let unknown sizes through). ``apps`` keeps rows whose apps cell
    names one of the terms (see wanted_apps). ``country`` keeps rows in that
    country (two-letter code or name); a row with no country is kept only
    when the file has no country column. A repeated domain is kept once.
    """
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    skipped = {"no_domain": 0, "few_products": 0, "no_app": 0, "other_country": 0,
               "repeated": 0, "too_many": 0}
    if not reader.fieldnames:
        return [], skipped, ["The file is empty."]
    column: dict[str, str] = {}
    for header in reader.fieldnames:
        for field, spellings in _COLUMNS.items():
            if _key(header) in spellings and field not in column:
                column[field] = header
    if "domain" not in column:
        return [], skipped, ["No domain or website column. Name one column 'domain'."]
    problems: list[str] = []
    if min_products and "products" not in column:
        problems.append("No product count column, so --min-products can't be applied. "
                        "Name it 'products' or leave the filter off.")
        return [], skipped, problems
    terms = wanted_apps(apps)
    if terms and "apps" not in column:
        problems.append("No apps column, so --apps can't be applied. "
                        "Name it 'apps' or leave the filter off.")
        return [], skipped, problems
    want_country = _country(country) if country else ""

    stores: list[dict] = []
    seen: set[str] = set()
    for row in reader:
        if len(stores) >= MAX_ROWS:
            skipped["too_many"] += 1
            continue
        get = lambda f: _clean(row.get(column[f], "")) if f in column else ""  # noqa: E731
        domain = _domain(row.get(column["domain"], ""))
        if not domain:
            skipped["no_domain"] += 1
            continue
        products = _number(get("products")) if "products" in column else None
        if min_products and (products is None or products < min_products):
            skipped["few_products"] += 1
            continue
        apps_text = _clean(row.get(column["apps"], ""), 4000) if "apps" in column else ""
        matched = apps_matching(apps_text, terms) if terms else []
        if terms and not matched:
            skipped["no_app"] += 1
            continue
        row_country = _country(get("country"))
        if want_country and "country" in column and row_country != want_country:
            skipped["other_country"] += 1
            continue
        if domain in seen:
            skipped["repeated"] += 1
            continue
        seen.add(domain)
        location = ", ".join(x for x in (get("city"), get("region"),
                                         get("country").upper() if len(get("country")) <= 3
                                         else get("country")) if x)
        stores.append({
            "domain": domain,
            "name": get("name"),
            "products": products,
            "country": row_country,
            "location": location,
            "platform": get("platform"),
            "apps": apps_text,
            "matched_apps": matched,
        })
    if skipped["too_many"]:
        problems.append(f"Only the first {MAX_ROWS:,} stores are read; split the file "
                        "and import the rest after.")
    return stores, skipped, problems


def _note(store: dict) -> str:
    parts = []
    if store.get("products") is not None:
        parts.append(f"{store['products']:,} products")
    if store.get("platform"):
        parts.append(f"on {store['platform']}")
    if store.get("matched_apps"):
        parts.append("marketplace apps: " + ", ".join(store["matched_apps"][:6]))
    return ("From a store list: " + "; ".join(parts) + ".") if parts else "From a store list."


def _name(store: dict) -> str:
    if store.get("name"):
        return store["name"]
    label = store["domain"].split(".")[0].replace("-", " ")
    return label[:1].upper() + label[1:]


async def import_stores(state, stores: list[dict], *, gate=None, do_not_contact=(),
                        dry_run: bool = False) -> dict:
    """Add each store as a company. Returns counts:
    added, already_here, ruled_out (fit rules, from name and domain alone),
    junk, excluded (do-not-contact)."""
    from sellbird.collectors.discover import is_junk
    from sellbird.fit_gate import precheck
    from sellbird.gate import do_not_contact_domain_match

    counts = {"added": 0, "already_here": 0, "ruled_out": 0, "junk": 0, "excluded": 0}
    for store in stores:
        domain, name = store["domain"], _name(store)
        if is_junk(domain, name):
            counts["junk"] += 1
            continue
        if gate is not None and precheck(gate, name, domain, f"https://{domain}"):
            counts["ruled_out"] += 1
            continue
        if do_not_contact and do_not_contact_domain_match(domain, do_not_contact):
            counts["excluded"] += 1
            continue
        if await state.get_company_by_domain(domain) is not None:
            counts["already_here"] += 1
            continue
        counts["added"] += 1
        if dry_run:
            continue
        await state.add_company(Company(
            name=name, domain=domain, website=f"https://{domain}",
            industry=INDUSTRY, location=store.get("location", ""),
            source=SOURCE, source_url=f"https://{domain}", notes=_note(store),
        ))
    return counts
