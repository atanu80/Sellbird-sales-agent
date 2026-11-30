"""Store lists: ``sellbird import-stores`` turns a store-list export into
companies for the fit check, filtered by catalog size, apps and country."""

import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace

from sellbird import store_lists
from sellbird.state import StateManager

CSV = """Domain,Merchant Name,Product Count,Country Code,Installed Apps,Platform
https://www.bigcatalog.example/collections/all,Big Catalog Co,"1,204",US,"Marketplace Connect; Klaviyo",shopify
smallshop.example,Small Shop,40,US,Marketplace Connect,shopify
nochannel.example,No Channel,900,US,Klaviyo,shopify
canada.example,Canada Store,800,CA,eBay Integration,shopify
bigcatalog.example,Big Catalog Again,1204,US,eBay,shopify
nocount.example,No Count,,US,eBay,shopify
,Missing Domain,300,US,eBay,shopify
resale.example,Resale Depot,2.5k,United States,"Sellbrite, Walmart Marketplace",shopify
"""


def test_filters_by_products_apps_and_country():
    stores, skipped, problems = store_lists.read_stores(
        CSV, min_products=250, apps="marketplace", country="US")
    assert problems == []
    assert [s["domain"] for s in stores] == ["bigcatalog.example", "resale.example"]
    assert stores[0]["products"] == 1204
    assert stores[0]["matched_apps"] == ["marketplace connect"]
    assert stores[1]["products"] == 2500
    assert set(stores[1]["matched_apps"]) == {"walmart", "sellbrite"}
    assert skipped["few_products"] == 2          # 40 products, and no count
    assert skipped["no_app"] == 1
    assert skipped["other_country"] == 1
    assert skipped["repeated"] == 1
    assert skipped["no_domain"] == 1


def test_no_filters_keeps_every_usable_row():
    stores, skipped, _ = store_lists.read_stores(CSV)
    assert len(stores) == 6
    assert skipped["no_domain"] == 1 and skipped["repeated"] == 1


def test_a_filter_without_its_column_is_refused():
    text = "domain\nshop.example\n"
    assert store_lists.read_stores(text, min_products=250)[0] == []
    assert "product count" in store_lists.read_stores(text, min_products=250)[2][0]
    assert "apps column" in store_lists.read_stores(text, apps="ebay")[2][0]
    assert "domain" in store_lists.read_stores("name\nShop\n")[2][0]


def test_app_terms_match_whole_words():
    assert store_lists.apps_matching("eBay Sync, Amazon MCF", ["ebay", "amazon"]) == ["ebay", "amazon"]
    assert store_lists.apps_matching("Rebayment Tools", ["ebay"]) == []


def _gate():
    return SimpleNamespace(blocked_domains=["blocked.example"], blocked_tlds=[],
                           allowed_tlds=[], blocked_url_parts=[],
                           blocked_name_words=["thrift"])


def test_import_adds_companies_once_and_respects_rules():
    stores, _, _ = store_lists.read_stores(
        "domain,name,products\n"
        "bigcatalog.example,Big Catalog Co,900\n"
        "blocked.example,Blocked,900\n"
        "thrifty.example,Thrift Corner,900\n"
        "nocontact.example,No Contact,900\n"
        "facebook.com,Page,900\n")

    async def run():
        with tempfile.TemporaryDirectory() as tmp:
            state = StateManager(str(Path(tmp) / "t.db"))
            await state.init_db()
            dry = await store_lists.import_stores(state, stores, gate=_gate(),
                                                  do_not_contact=["nocontact.example"],
                                                  dry_run=True)
            assert await state.get_company_by_domain("bigcatalog.example") is None
            first = await store_lists.import_stores(state, stores, gate=_gate(),
                                                    do_not_contact=["nocontact.example"])
            again = await store_lists.import_stores(state, stores, gate=_gate(),
                                                    do_not_contact=["nocontact.example"])
            company = await state.get_company_by_domain("bigcatalog.example")
            return dry, first, again, company

    dry, first, again, company = asyncio.run(run())
    assert dry == first == {"added": 1, "already_here": 0, "ruled_out": 2,
                            "junk": 1, "excluded": 1}
    assert again["added"] == 0 and again["already_here"] == 1
    assert company.source == store_lists.SOURCE
    assert company.industry == store_lists.INDUSTRY
    assert "900 products" in company.notes


def test_imported_store_enters_the_fit_queue():
    from sellbird import fit_stage

    stores, _, _ = store_lists.read_stores("domain\nbigcatalog.example\n")

    async def run():
        with tempfile.TemporaryDirectory() as tmp:
            state = StateManager(str(Path(tmp) / "t.db"))
            await state.init_db()
            await store_lists.import_stores(state, stores)
            return [c["domain"] for c in await fit_stage.queue(state)]

    assert asyncio.run(run()) == ["bigcatalog.example"]
