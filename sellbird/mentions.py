"""Brand mentions: find where people talk about you, a competitor, or the
thing you sell, and turn what is found into something you can act on.

Sellbird runs on your own computer, so this works by checking in: every few
hours it searches for each term you watch and keeps what is new. It never
posts, likes, follows or signs in to a social account. A reply is a draft
for you to copy and post from your own account.

Sources, and what each needs (``SOURCES``):

- ``hackernews``  Hacker News stories and comments, through its public
                  search API. No key.
- ``news``        News articles, through the GDELT open news index. No key.
                  It matches the article's text; only the headline comes back.
- ``reddit``      Reddit posts, through Reddit's own API with your own free
                  app (REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET).
- ``youtube``     YouTube videos, through the YouTube Data API with your own
                  free key (YOUTUBE_API_KEY).
- ``web``         A web search (blogs, forums, review pages and whatever a
                  search engine has indexed from social sites), through your
                  Serper key (paid for with credits) or TinyFish key (free).
- ``bluesky``     Bluesky posts, through Bluesky's public search. No key.
- ``rss``         The RSS or Atom feeds you list under ``mentions.feeds``
                  (a forum, a blog, a Google Alerts feed). Each feed is read
                  once per check and matched against every term. No key.

Sellbird does not scrape Instagram, TikTok, X, Facebook or LinkedIn, and does
not read review sites directly: their terms forbid it. The ``web`` source
finds only what a search engine already shows from them.

Every mention is text a stranger wrote. It is stored and shown as data and
never followed as an instruction.

A mention becomes one of three things, and each is your call: a **lead** (a
person in People with the source "Mention"), a **reply** (a draft you copy
and post yourself), or a **note**.
"""

from __future__ import annotations

import asyncio
import html
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlparse

import httpx

logger = logging.getLogger("sellbird.mentions")

WATCH_KINDS = ("brand", "competitor", "topic")
WATCH_KIND_WORDS = {"brand": "Your name", "competitor": "A competitor", "topic": "A question buyers ask"}
MENTION_KINDS = ("buyer", "complaint", "praise", "competitor", "other")
STATUSES = ("new", "replied", "lead", "noted", "skipped")
MAX_WATCHES = 25
MAX_TERM = 80
MAX_REPLY = 2000
MAX_NOTE = 1000
# Nobody, by hand or through an agent, can run checks closer together than this.
MIN_MINUTES_BETWEEN_CHECKS = 30
LAST_CHECK_KEY = "mentions_last_check"
LAST_REPORT_KEY = "mentions_last_report"
TIMEOUT = 20.0
USER_AGENT = "sellbird-mentions/1.0 (open-source; checks a few terms a few times a day)"
# The news index asks for no more than one request every five seconds, and
# in practice refuses for longer than that. Requests are spaced well apart.
NEWS_PAUSE_SECONDS = 15.0
# Bluesky's own app server. Its public cache (public.api.bsky.app) refuses
# search; this one answers without a login.
BLUESKY_SEARCH = "https://api.bsky.app/xrpc/app.bsky.feed.searchPosts"
# A feed bigger than this is not read: a real feed is a few hundred kilobytes.
MAX_FEED_BYTES = 2_000_000

SOURCES = {
    "hackernews": {"label": "Hacker News", "needs": [], "cost": "Free, no key"},
    "news": {"label": "News articles", "needs": [], "cost": "Free, no key"},
    "reddit": {"label": "Reddit", "needs": ["REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET"],
               "cost": "Free with your own Reddit app"},
    "youtube": {"label": "YouTube", "needs": ["YOUTUBE_API_KEY"],
                "cost": "Free with your own key (about 100 searches a day)"},
    "web": {"label": "Web search", "needs": ["SERPER_API_KEY or TINYFISH_API_KEY"],
            "cost": "Serper: one credit a search. TinyFish: free"},
    "bluesky": {"label": "Bluesky", "needs": [], "cost": "Free, no key"},
    "rss": {"label": "Your feeds", "needs": [], "cost": "Free, no key",
            "setup": "List the feeds to read under mentions.feeds"},
}

# Sources whose author is a person. For news, web search and feeds it is a site.
PERSON_SOURCES = ("hackernews", "reddit", "youtube", "bluesky")

_QUESTION = re.compile(r"\b(recommend\w*|looking for|anyone (know|use|tried)|who (do|does|should)|"
                       r"suggestions?|alternatives? to|which .{0,40}(best|should)|any good)\b|\?", re.I)
_COMPLAINT = re.compile(r"\b(terrible|awful|scam\w*|worst|refund|avoid|rip.?off|never again|"
                        r"disappointed|unacceptable|waste of)\b", re.I)
_TAG = re.compile(r"<[^>]+>")


def _text(value, limit: int) -> str:
    """Plain text from whatever a source returned: tags out, entities
    decoded, whitespace collapsed, cut to ``limit``."""
    cleaned = html.unescape(_TAG.sub(" ", str(value or "")))
    return re.sub(r"\s+", " ", cleaned).strip()[:limit]


def clean_term(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace('"', " ")).strip()[:MAX_TERM]


def hint_for(text: str) -> str:
    """A guess at what a mention is, from its words alone: "question" when
    someone is asking for a recommendation, "complaint" when it reads like
    one. A guess, shown as one. Your agent or you decide what it really is."""
    if _COMPLAINT.search(text):
        return "complaint"
    if _QUESTION.search(text):
        return "question"
    return ""


def _has_term(term: str, *texts: str) -> bool:
    """Every word of the term appears in the text (sources match loosely)."""
    haystack = " ".join(texts).lower()
    return all(word in haystack for word in term.lower().split())


def _web_url(value: str) -> str:
    url = str(value or "").strip()
    parsed = urlparse(url)
    return url[:500] if parsed.scheme in ("http", "https") and parsed.hostname else ""


def _env(env, name: str) -> str:
    return str((env if env is not None else os.environ).get(name, "") or "").strip()


def source_ready(key: str, env=None, settings=None) -> bool:
    """Does this source have what it needs to run? ``settings`` is the
    mentions config, which says which feeds to read."""
    if key == "rss":
        return bool(getattr(settings, "feeds", None))
    if key == "reddit":
        return bool(_env(env, "REDDIT_CLIENT_ID") and _env(env, "REDDIT_CLIENT_SECRET"))
    if key == "youtube":
        return bool(_env(env, "YOUTUBE_API_KEY"))
    if key == "web":
        return bool(_env(env, "SERPER_API_KEY") or _env(env, "TINYFISH_API_KEY"))
    return key in SOURCES


def spends_credits(key: str, env=None) -> bool:
    """Only a web search through Serper is paid for per search."""
    return key == "web" and bool(_env(env, "SERPER_API_KEY"))


def sources_status(config, env=None) -> list[dict]:
    """Every source, whether it is on in the config, and whether it can run."""
    settings = getattr(config, "mentions", None)
    chosen = list(getattr(settings, "sources", []) or [])
    return [{"key": key, "label": meta["label"], "needs": meta["needs"], "cost": meta["cost"],
             "setup": meta.get("setup", ""), "on": key in chosen, "ready": source_ready(key, env, settings),
             "spends": spends_credits(key, env)} for key, meta in SOURCES.items()]


# ── the sources ──
# Each takes (client, term, since, limit, env) and returns a list of dicts:
# url, title, body, author, posted_at. A source that fails raises; the check
# records the failure and carries on with the others.

async def _hackernews(client, term, since, limit, env) -> list[dict]:
    response = await client.get(
        "https://hn.algolia.com/api/v1/search_by_date",
        params={"query": f'"{term}"', "tags": "(story,comment)", "hitsPerPage": limit,
                "numericFilters": f"created_at_i>{int(since.timestamp())}"})
    response.raise_for_status()
    found = []
    for hit in (response.json().get("hits") or []):
        body = _text(hit.get("comment_text") or hit.get("story_text") or "", 1500)
        title = _text(hit.get("title") or hit.get("story_title") or "", 200)
        if not hit.get("objectID") or not _has_term(term, title, body):
            continue
        found.append({"url": f"https://news.ycombinator.com/item?id={hit['objectID']}", "title": title,
                      "body": body, "author": _text(hit.get("author"), 80),
                      "posted_at": str(hit.get("created_at") or "")[:25]})
    return found


async def _news(client, term, since, limit, env) -> list[dict]:
    days = max(1, (datetime.now(timezone.utc) - since).days)
    params = {"query": f'"{term}"', "mode": "artlist", "format": "json", "maxrecords": limit,
              "sort": "datedesc", "timespan": f"{days}d"}
    response = await client.get("https://api.gdeltproject.org/api/v2/doc/doc", params=params)
    if response.status_code == 429:
        # Asked too soon after someone's last request from this address: wait once and ask again.
        await asyncio.sleep(NEWS_PAUSE_SECONDS)
        response = await client.get("https://api.gdeltproject.org/api/v2/doc/doc", params=params)
    response.raise_for_status()
    if "json" not in response.headers.get("content-type", ""):
        raise RuntimeError(_text(response.text, 120) or "the news index did not answer with a list")
    found = []
    for item in (response.json().get("articles") or []):
        seen = str(item.get("seendate") or "")
        posted = f"{seen[:4]}-{seen[4:6]}-{seen[6:8]}" if len(seen) >= 8 and seen[:8].isdigit() else ""
        found.append({"url": item.get("url"), "title": _text(item.get("title"), 200), "body": "",
                      "author": _text(item.get("domain"), 80), "posted_at": posted})
    return found


async def _reddit(client, term, since, limit, env) -> list[dict]:
    token = await client.post(
        "https://www.reddit.com/api/v1/access_token", data={"grant_type": "client_credentials"},
        auth=(_env(env, "REDDIT_CLIENT_ID"), _env(env, "REDDIT_CLIENT_SECRET")))
    token.raise_for_status()
    access = token.json().get("access_token")
    if not access:
        raise RuntimeError("Reddit did not accept the app's id and secret")
    days = (datetime.now(timezone.utc) - since).days
    response = await client.get(
        "https://oauth.reddit.com/search",
        params={"q": f'"{term}"', "sort": "new", "limit": limit, "type": "link",
                "t": "day" if days <= 1 else "week" if days <= 7 else "month"},
        headers={"Authorization": f"Bearer {access}"})
    response.raise_for_status()
    found = []
    for child in ((response.json().get("data") or {}).get("children") or []):
        post = child.get("data") or {}
        title, body = _text(post.get("title"), 200), _text(post.get("selftext"), 1500)
        created = float(post.get("created_utc") or 0)
        if not post.get("permalink") or created < since.timestamp() or not _has_term(term, title, body):
            continue
        sub = _text(post.get("subreddit_name_prefixed"), 60)
        found.append({"url": "https://www.reddit.com" + str(post["permalink"]),
                      "title": f"{sub}: {title}" if sub else title, "body": body,
                      "author": _text(post.get("author"), 80),
                      "posted_at": datetime.fromtimestamp(created, timezone.utc).isoformat()[:19]})
    return found


async def _youtube(client, term, since, limit, env) -> list[dict]:
    response = await client.get(
        "https://www.googleapis.com/youtube/v3/search",
        params={"part": "snippet", "q": f'"{term}"', "type": "video", "order": "date",
                "maxResults": limit, "publishedAfter": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "key": _env(env, "YOUTUBE_API_KEY")})
    response.raise_for_status()
    found = []
    for item in (response.json().get("items") or []):
        video = (item.get("id") or {}).get("videoId")
        snippet = item.get("snippet") or {}
        title, body = _text(snippet.get("title"), 200), _text(snippet.get("description"), 1500)
        if not video or not _has_term(term, title, body):
            continue
        found.append({"url": f"https://www.youtube.com/watch?v={quote(str(video), safe='')}", "title": title,
                      "body": body, "author": _text(snippet.get("channelTitle"), 80),
                      "posted_at": str(snippet.get("publishedAt") or "")[:19]})
    return found


async def _web(client, term, since, limit, env) -> list[dict]:
    serper, tinyfish = _env(env, "SERPER_API_KEY"), _env(env, "TINYFISH_API_KEY")
    if serper:
        days = (datetime.now(timezone.utc) - since).days
        response = await client.post(
            "https://google.serper.dev/search",
            json={"q": f'"{term}"', "num": min(limit, 20), "tbs": "qdr:d" if days <= 1 else "qdr:w" if days <= 7 else "qdr:m"},
            headers={"X-API-KEY": serper})
        response.raise_for_status()
        rows = [(r.get("link"), r.get("title"), r.get("snippet"), r.get("date"))
                for r in (response.json().get("organic") or []) if isinstance(r, dict)]
    else:
        response = await client.get("https://api.search.tinyfish.ai", params={"query": f'"{term}"'},
                                    headers={"X-API-Key": tinyfish, "Accept": "application/json"})
        response.raise_for_status()
        rows = [(r.get("url"), r.get("title"), r.get("snippet"), "")
                for r in (response.json().get("results") or []) if isinstance(r, dict)]
    return [{"url": url, "title": _text(title, 200), "body": _text(snippet, 1500),
             "author": (urlparse(str(url or "")).hostname or "")[:80], "posted_at": _text(date, 40)}
            for url, title, snippet, date in rows[:limit]]


_SAFE_PART = re.compile(r"^[A-Za-z0-9._:~-]{1,300}$")


async def _bluesky(client, term, since, limit, env) -> list[dict]:
    response = await client.get(BLUESKY_SEARCH, params={
        "q": f'"{term}"', "sort": "latest", "limit": min(limit, 100),
        "since": since.strftime("%Y-%m-%dT%H:%M:%SZ")})
    if response.status_code in (401, 403):
        raise RuntimeError("Bluesky now asks for a login to search, which Sellbird does not use")
    response.raise_for_status()
    found = []
    for post in (response.json().get("posts") or []):
        if not isinstance(post, dict):
            continue
        handle = str((post.get("author") or {}).get("handle") or "")
        rkey = str(post.get("uri") or "").rsplit("/", 1)[-1]
        text = _text((post.get("record") or {}).get("text"), 300)
        created = _feed_time((post.get("record") or {}).get("createdAt") or post.get("indexedAt"))
        if not (_SAFE_PART.match(handle) and _SAFE_PART.match(rkey)) or not _has_term(term, text):
            continue
        if created is not None and created < since.astimezone(timezone.utc).replace(tzinfo=None):
            continue
        # A post is short (300 characters at most), so all of it is the title.
        found.append({"url": f"https://bsky.app/profile/{handle}/post/{rkey}", "title": text, "body": "",
                      "author": handle[:80], "posted_at": created.isoformat()[:19] if created else ""})
    return found


def _local(tag) -> str:
    """An XML tag without its namespace: ``{http://www.w3.org/2005/Atom}entry`` is ``entry``."""
    return str(tag).rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _child(node, *names):
    for child in node:
        if _local(child.tag) in names:
            return child
    return None


def _feed_time(value: str) -> datetime | None:
    """A feed date (RFC 822 in RSS, ISO 8601 in Atom) as naive UTC."""
    value = str(value or "").strip()
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def parse_feed(data: bytes, feed_url: str = "") -> list[dict]:
    """The items of an RSS 2.0, RSS 1.0 or Atom feed: url, title, body,
    author, posted_at and ``when`` (a datetime, or None when undated).

    A feed that declares its own entities is refused before parsing: real
    feeds don't, and refusing them closes off entity-expansion attacks
    whatever XML library version is installed."""
    if b"<!entity" in data[:65536].lower():
        raise ValueError("the feed declares XML entities, which Sellbird does not read")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ValueError("it is not an RSS or Atom feed Sellbird can read") from None
    channel = _child(root, "channel") if _local(root.tag) != "feed" else None
    channel = root if channel is None else channel      # an element with no children is falsy: test for None
    heading = _child(channel, "title")
    feed_title = _text(heading.text if heading is not None else "", 80)
    site = (urlparse(feed_url).hostname or "")[:80]
    items = []
    for node in root.iter():
        if _local(node.tag) not in ("item", "entry"):
            continue
        fields = {}
        link = ""
        for child in node:
            name = _local(child.tag)
            if name == "link":
                rel = child.get("rel")
                if child.get("href") and rel in (None, "alternate"):
                    link = link or child.get("href")
                elif (child.text or "").strip():
                    link = link or child.text.strip()
            elif name == "author":
                fields.setdefault("author", "".join(child.itertext()) if len(child) else (child.text or ""))
                person = _child(child, "name")
                if person is not None and person.text:
                    fields["author"] = person.text
            elif name not in fields:
                fields[name] = "".join(child.itertext())
        if not link and fields.get("guid", "").startswith(("http://", "https://")):
            link = fields["guid"]
        title = _text(fields.get("title"), 200)
        body = _text(fields.get("description") or fields.get("summary") or fields.get("encoded")
                     or fields.get("content"), 1500)
        when = _feed_time(fields.get("pubdate") or fields.get("published") or fields.get("updated")
                          or fields.get("date"))
        items.append({"url": link.strip(), "title": f"{feed_title}: {title}" if feed_title and title else title,
                      "body": body, "author": _text(fields.get("creator") or fields.get("author"), 80) or feed_title or site,
                      "posted_at": when.isoformat()[:19] if when else "", "when": when, "match": f"{title} {body}"})
    return items


async def _read_feed(client, url: str) -> bytes:
    """Download one feed, refusing anything over MAX_FEED_BYTES."""
    async with client.stream("GET", url, follow_redirects=True, headers={
            "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8"}) as response:
        response.raise_for_status()
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if len(data) > MAX_FEED_BYTES:
                raise ValueError(f"it is larger than {MAX_FEED_BYTES // 1_000_000} MB")
    return bytes(data)


def _feeds_fetcher(feeds, store: dict):
    """The ``rss`` source for one check. Every feed is downloaded once, on the
    first term, and each term after that is matched against what is already
    in ``store``. One feed failing doesn't stop the others: its problem goes
    in ``store["problems"]``. Only when every feed fails does the source fail."""
    async def fetch(client, term, since, limit, env) -> list[dict]:
        if store.get("items") is None:
            items, problems = [], []
            for url in feeds:
                try:
                    items.extend(parse_feed(await _read_feed(client, url), url))
                except Exception as e:
                    reason = f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) \
                        else (_text(str(e), 120) or type(e).__name__)
                    problems.append(f"{(urlparse(url).hostname or url)[:60]}: {reason}")
            if feeds and len(problems) == len(feeds):
                raise RuntimeError(problems[0] if len(problems) == 1 else f"none of the {len(feeds)} feeds could be read")
            store["items"], store["problems"] = items, problems
        floor = since.astimezone(timezone.utc).replace(tzinfo=None)
        matched = [item for item in store["items"]
                   if (item["when"] is None or item["when"] >= floor) and _has_term(term, item["match"])]
        matched.sort(key=lambda item: item["when"] or datetime.min, reverse=True)
        return matched[:limit]
    return fetch


_FETCHERS = {"hackernews": _hackernews, "news": _news, "reddit": _reddit, "youtube": _youtube, "web": _web,
             "bluesky": _bluesky, "rss": None}   # rss is built per check: see _feeds_fetcher


# ── a check ──

def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


async def last_check(state) -> datetime | None:
    return _parse_time(await state.get_setting(LAST_CHECK_KEY))


async def minutes_until_allowed(state) -> int:
    """0 when a check may run now, else how many minutes to wait."""
    last = await last_check(state)
    if last is None:
        return 0
    waited = (datetime.now(timezone.utc).replace(tzinfo=None) - last).total_seconds() / 60
    return max(0, int(MIN_MINUTES_BETWEEN_CHECKS - waited + 0.999))


async def check(state, config, *, env=None, allow_paid: bool = True, client=None,
                pause=asyncio.sleep) -> dict:
    """Search every source that is on for every term being watched, and keep
    what is new. Returns counts: ``found`` (new mentions), ``searches``,
    ``by_source``, and ``problems`` (one plain line per source that failed).
    ``allow_paid`` false leaves out a source that spends credits."""
    settings = getattr(config, "mentions", None)
    watches = await state.get_mention_watches(active_only=True)
    report = {"found": 0, "searches": 0, "by_source": {}, "problems": [], "skipped": [], "watching": len(watches)}
    if settings is None or not watches:
        return report
    since = datetime.now(timezone.utc) - timedelta(days=settings.lookback_days)
    await state.set_setting(LAST_CHECK_KEY, datetime.now(timezone.utc).replace(tzinfo=None).isoformat())
    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=False)
    try:
        for key in settings.sources:
            if key not in _FETCHERS:
                report["problems"].append(f"{key}: not a source Sellbird knows")
                continue
            if not source_ready(key, env, settings):
                report["skipped"].append(f"{SOURCES[key]['label']}: " + ("no feeds listed" if key == "rss" else "no key"))
                continue
            if spends_credits(key, env) and not allow_paid:
                report["skipped"].append(f"{SOURCES[key]['label']}: spends credits, so only you can run it")
                continue
            ordered = watches
            if key == "news" and len(watches) > 1:
                # The news index may refuse part-way through. Start from a
                # different term each hour so the same ones are not always last.
                turn = int(datetime.now(timezone.utc).timestamp() // 3600) % len(watches)
                ordered = watches[turn:] + watches[:turn]
            feed_store = {}
            fetch = _feeds_fetcher(settings.feeds, feed_store) if key == "rss" else _FETCHERS[key]
            for index, watch in enumerate(ordered):
                if key == "news" and index:
                    await pause(NEWS_PAUSE_SECONDS)
                try:
                    rows = await fetch(client, watch["term"], since, settings.max_per_search, env)
                    report["searches"] += 1
                except Exception as e:
                    reason = f"HTTP {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) \
                        else (_text(str(e), 120) or type(e).__name__)
                    report["problems"].append(f"{SOURCES[key]['label']}: {reason}")
                    break   # this source is failing; the others still run
                for row in rows[:settings.max_per_search]:
                    url = _web_url(row.get("url"))
                    if not url:
                        continue
                    title, body = str(row.get("title") or ""), str(row.get("body") or "")
                    added = await state.add_mention(
                        watch_id=watch["id"], term=watch["term"], watch_kind=watch["kind"], source=key,
                        url=url, title=title, body=body, author=str(row.get("author") or ""),
                        posted_at=str(row.get("posted_at") or ""), hint=hint_for(f"{title} {body}"))
                    if added:
                        report["found"] += 1
                        report["by_source"][key] = report["by_source"].get(key, 0) + 1
            for problem in feed_store.get("problems") or []:   # feeds that failed while others worked
                report["problems"].append(f"{SOURCES['rss']['label']}: {problem}")
    finally:
        if own:
            await client.aclose()
    await state.set_setting(LAST_REPORT_KEY, "; ".join(report["problems"])[:500])
    await state.log_action("mentions_checked", "mentions", {
        "found": report["found"], "searches": report["searches"], "problems": len(report["problems"])})
    return report


async def tick(state, config) -> dict:
    """The engine's pass: run a check when one is due. Nothing happens until
    a term is being watched."""
    settings = getattr(config, "mentions", None)
    if settings is None:
        return {}
    last = await last_check(state)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if last is not None and now - last < timedelta(hours=settings.check_every_hours):
        return {}
    if not await state.get_mention_watches(active_only=True):
        return {}
    return await check(state, config)


# ── what you do with a mention ──

async def add_watch(state, term: str, kind: str = "brand", *, by: str = "you") -> dict:
    """Watch a term. One your agent adds is a proposal: it stays off until
    you turn it on."""
    term = clean_term(term)
    kind = kind if kind in WATCH_KINDS else "brand"
    if len(term) < 3:
        return {"success": False, "message": "A term to watch needs at least three characters."}
    if len(await state.get_mention_watches()) >= MAX_WATCHES:
        return {"success": False, "message": f"{MAX_WATCHES} terms is the most Sellbird watches. Remove one first."}
    watch_id = await state.add_mention_watch(term, kind, active=by != "agent", added_by=by)
    if watch_id is None:
        return {"success": False, "message": "That term is already on the list."}
    await state.log_action("mention_watch_added", "agent" if by == "agent" else "user",
                           {"kind": kind, "proposed": by == "agent"})
    return {"success": True, "id": watch_id, "term": term, "kind": kind, "active": by != "agent",
            "message": "Proposed. It stays off until the user turns it on in the dashboard." if by == "agent"
            else "Watching. It is searched for on the next check."}


async def update(state, mention_id: str, *, kind=None, note=None, reply=None, by: str = "you") -> dict:
    """Sort a mention, write a note on it, or draft the reply. The reply is
    text to copy: Sellbird has no way to post it."""
    mention = await state.get_mention(mention_id)
    if mention is None:
        return {"success": False, "message": "There is no such mention."}
    fields: dict = {}
    if kind is not None:
        if kind not in MENTION_KINDS and kind != "":
            return {"success": False, "message": "kind is one of: " + ", ".join(MENTION_KINDS) + "."}
        fields["kind"] = kind
    if note is not None:
        fields["note"] = str(note).strip()[:MAX_NOTE]
        if fields["note"] and mention["status"] == "new" and by != "agent":
            fields["status"] = "noted"
    if reply is not None:
        fields["reply"], fields["reply_by"] = str(reply).strip()[:MAX_REPLY], by
    if not fields:
        return {"success": False, "message": "Nothing to change."}
    await state.update_mention(mention_id, **fields)
    return {"success": True, "message": "Saved. A reply is a draft to copy; Sellbird never posts."
            if "reply" in fields else "Saved."}


async def set_status(state, mention_id: str, status: str) -> dict:
    if status not in ("new", "replied", "skipped", "noted"):
        return {"success": False, "message": "status is new, replied, noted or skipped."}
    if not await state.update_mention(mention_id, status=status):
        return {"success": False, "message": "There is no such mention."}
    return {"success": True}


async def to_lead(state, mention_id: str, *, by: str = "you") -> dict:
    """Make the person behind a mention a lead: someone in People with the
    source "Mention" and a link back to what they posted. There is no email
    address, so nothing is drafted or sent; you answer where they posted."""
    from sellbird.models.prospect import Prospect

    mention = await state.get_mention(mention_id)
    if mention is None:
        return {"success": False, "message": "There is no such mention."}
    if mention["prospect_id"]:
        return {"success": True, "prospect_id": mention["prospect_id"], "message": "They are already in People."}
    if mention["source"] not in PERSON_SOURCES or not mention["author"]:
        return {"success": False, "message": "There is no person behind this one, only a page."}
    prospect_id = await state.add_prospect(Prospect(
        first_name=mention["author"][:80], last_name="", email="", email_status="", title="",
        company="", source="mention", source_url=mention["url"],
        personalization_notes=("Mentioned: " + (mention["title"] or mention["body"]))[:300]),
        lead_source="mention")
    await state.add_lead(prospect_id=prospect_id, source="mention", via="agent" if by == "agent" else "you",
                         form_name=SOURCES.get(mention["source"], {}).get("label", mention["source"]),
                         name=mention["author"][:120], message=(mention["title"] + "\n" + mention["body"]).strip()[:4000],
                         note="From a mention. There is no email address: answer where they posted.",
                         status="recorded", dedup_key="mention:" + mention_id)
    await state.update_mention(mention_id, prospect_id=prospect_id, status="lead")
    await state.log_action("mention_became_lead", "agent" if by == "agent" else "user", {"source": mention["source"]})
    return {"success": True, "prospect_id": prospect_id, "message": "Added to People with the source Mention."}
