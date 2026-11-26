"""Scout's domain guess tries UK endings when the ICP is in the UK."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sellbird.agents.scout import Scout


def _scout(geography, prospect_country=""):
    config = SimpleNamespace(
        icp=SimpleNamespace(geography=geography),
        compliance=SimpleNamespace(
            precleared=SimpleNamespace(prospect_country=prospect_country)),
    )
    return Scout(SimpleNamespace(load_skills_for_agent=lambda n: ""),
                 SimpleNamespace(log_action=AsyncMock()), config, SimpleNamespace())


@pytest.mark.parametrize("geo,country,uk", [
    (["Exampletown, United Kingdom"], "", True),
    (["Exampletown, England"], "", True),
    (["Exampletown, Wales", "Denver, CO"], "", True),
    (["Denver, CO"], "GB", True),
    (["Denver, CO"], "", False),
    (["Ukiah, CA"], "", False),
    ([], "", False),
])
def test_targets_uk(geo, country, uk):
    assert _scout(geo, country)._targets_uk() is uk


@pytest.mark.asyncio
async def test_uk_icp_tries_co_uk_first_and_strips_company_suffixes():
    scout = _scout(["Exampletown, United Kingdom"])
    tried = []

    async def fetch(url, **kw):
        tried.append(url)
        ok = url == "https://examplehomehelp.org.uk"
        return SimpleNamespace(status_code=200) if ok else None
    scout._fetch = fetch
    assert await scout._guess_domain("Example Home Help CIC") == "examplehomehelp.org.uk"
    assert tried == ["https://examplehomehelp.co.uk", "https://examplehomehelp.org.uk"]


@pytest.mark.asyncio
async def test_other_icps_keep_com_first():
    scout = _scout(["Denver, CO"])
    tried = []

    async def fetch(url, **kw):
        tried.append(url)
        return None
    scout._fetch = fetch
    assert await scout._guess_domain("Example Roofing LLC") == ""
    assert tried[0] == "https://exampleroofing.com"
    assert "https://exampleroofing.co.uk" in tried
