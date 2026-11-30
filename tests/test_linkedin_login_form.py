"""LinkedIn's sign-in form lost its fixed ids (#username, #password).

The fields now carry generated ids, and the page can hold a hidden second
copy of the form, so every login timed out waiting for #username. The login
finds the visible email and password fields by what they are.
"""

import asyncio

import pytest

from sellbird.integrations import linkedin as li

FORM = """<!doctype html><html><body>
<form method="post" action="https://www.linkedin.com/checkpoint/lg/login-submit" style="display:none">
  <input type="email" id="_R_hidden1"><input type="password" id="_R_hidden2">
</form>
<form method="post" action="https://www.linkedin.com/checkpoint/lg/login-submit">
  <input type="email" autocomplete="username" id="_R_e3pp" name="a">
  <input type="password" id="_R_1lpp" name="b">
  <button type="submit">Sign in</button>
</form></body></html>"""


def _browser_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            pw.chromium.launch(headless=True).close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _browser_available(), reason="needs Playwright's Chromium")
def test_login_fills_the_visible_fields_without_fixed_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(li, "COOKIES_PATH", tmp_path / "cookies.json")
    monkeypatch.setattr(li, "ACTIVITY_PATH", tmp_path / "activity.json")

    async def no_delay(self, *a, **k):
        return None
    monkeypatch.setattr(li.LinkedInAutomation, "_random_delay", no_delay)
    posted = []

    async def run():
        bot = li.LinkedInAutomation("someone@example.com", "not-a-real-password")
        await bot.start()

        async def route(route):
            url = route.request.url
            if "/login-submit" in url:
                posted.append(route.request.post_data or "")
                await route.fulfill(status=302, headers={"Location": "https://www.linkedin.com/feed/"})
            elif "/feed" in url:
                await route.fulfill(body="<html><body>feed</body></html>", content_type="text/html")
            else:
                await route.fulfill(body=FORM, content_type="text/html")
        await bot.context.route("https://www.linkedin.com/**", route)
        try:
            return await bot.login()
        finally:
            await bot.stop()

    assert asyncio.run(run()) is True
    assert posted and "someone%40example.com" in posted[0] and "not-a-real-password" in posted[0]


# ── signing in by hand (`sellbird linkedin login`) ──


class _FakePage:
    def __init__(self, urls):
        self._urls = list(urls)
        self.url = ""
        self.closed = False

    async def goto(self, url, timeout=0):
        self.url = self._urls.pop(0)

    def is_closed(self):
        if self._urls:
            self.url = self._urls.pop(0)
        return self.closed


class _FakeContext:
    def __init__(self, page, cookies):
        self.page, self._cookies = page, cookies

    async def new_page(self):
        return self.page

    async def cookies(self):
        return self._cookies


class _FakeBrowser:
    def __init__(self, ctx):
        self.ctx, self.closed = ctx, False

    async def new_context(self, **kw):
        return self.ctx

    async def close(self):
        self.closed = True


def _fake_playwright(browser, launched):
    class _Chromium:
        async def launch(self, headless=True):
            launched.append(headless)
            return browser

    class _PW:
        chromium = _Chromium()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False
    return _PW


def test_signed_in_pages_are_linkedin_only():
    assert li.is_signed_in_url("https://www.linkedin.com/feed/")
    assert li.is_signed_in_url("https://linkedin.com/in/someone")
    assert not li.is_signed_in_url("https://www.linkedin.com/login/")
    assert not li.is_signed_in_url("https://www.linkedin.com/checkpoint/challenge/x")
    assert not li.is_signed_in_url("https://linkedin.com.example/feed/")


def test_signing_in_by_hand_saves_the_session_once_on_the_feed(tmp_path, monkeypatch):
    monkeypatch.setattr(li, "COOKIES_PATH", tmp_path / "cookies.json")
    page = _FakePage(["https://www.linkedin.com/login/",
                      "https://www.linkedin.com/checkpoint/challenge/x",
                      "https://www.linkedin.com/feed/"])
    browser = _FakeBrowser(_FakeContext(page, [{"name": "li_at", "value": "v"}]))
    launched = []
    ok = asyncio.run(li.login_by_hand(timeout_s=5, poll_s=0,
                                      playwright=_fake_playwright(browser, launched)))
    assert ok and launched == [False] and browser.closed
    assert "li_at" in li.COOKIES_PATH.read_text()


def test_a_closed_window_or_no_session_cookie_saves_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(li, "COOKIES_PATH", tmp_path / "cookies.json")
    page = _FakePage(["https://www.linkedin.com/login/"])
    page.closed = True
    browser = _FakeBrowser(_FakeContext(page, []))
    assert not asyncio.run(li.login_by_hand(timeout_s=5, poll_s=0,
                                            playwright=_fake_playwright(browser, [])))
    page = _FakePage(["https://www.linkedin.com/login/", "https://www.linkedin.com/feed/"])
    browser = _FakeBrowser(_FakeContext(page, [{"name": "other", "value": "v"}]))
    assert not asyncio.run(li.login_by_hand(timeout_s=0.2, poll_s=0.05,
                                            playwright=_fake_playwright(browser, [])))
    assert not li.COOKIES_PATH.exists()
