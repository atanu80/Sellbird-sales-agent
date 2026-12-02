"""A bounce notice the user has already deleted still counts.

People read "Delivery Status Notification (Failure)" on their phone and
delete it within minutes. By Sellbird's next cycle it is in the trash, which
the inbox read skips (``in:inbox``, and the history read is filtered to the
inbox), so the address stayed deliverable, the follow-ups kept going out and
the bounce never reached the kill-switch count. Gmail now lists the week's
bounce notices with includeSpamTrash on every read, in the full read and
between history reads, and the history read keeps a bounce whatever labels it
carries now. Ordinary trashed or spam mail, and the mailbox's own sent mail,
stay ignored.
"""

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sellbird.integrations import gmail as gmail_mod
from sellbird.integrations.gmail import GmailError, GmailProvider

BOUNCE_SENDER = "mailer-daemon@googlemail.com"
BOUNCE_SUBJECT = "Delivery Status Notification (Failure)"
PROSPECT = "lee@example.net"
OWN_ADDRESS = "sales@example.org"


def message(mid, sender=PROSPECT, subject="Re: hi", body="Hello",
            labels=("INBOX",), in_reply_to=""):
    headers = [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]
    if in_reply_to:
        headers.append({"name": "In-Reply-To", "value": in_reply_to})
    return {"id": mid, "labelIds": list(labels), "payload": {
        "mimeType": "text/plain", "headers": headers,
        "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
    }}


def bounce(mid, labels=("TRASH",), in_reply_to="<m1@x>"):
    return message(mid, BOUNCE_SENDER, BOUNCE_SUBJECT, "couldn't be delivered",
                   labels=labels, in_reply_to=in_reply_to)


class FakeGmail:
    """Answers _request by path and query. ``inbox`` is what WEEK_QUERY
    lists. ``bounces`` is what BOUNCE_QUERY matches; like Gmail, the fake
    leaves trashed and spam messages out of it unless the listing asks
    for includeSpamTrash."""

    def __init__(self):
        self.inbox = []
        self.bounces = []
        self.history = {}
        self.messages = {}
        self.calls = []
        self.bounce_listing_down = False

    async def __call__(self, method, path, **kw):
        params = dict(kw.get("params") or {})
        self.calls.append((path, params))
        if path == "/profile":
            return {"historyId": "100"}
        if path == "/messages":
            if params.get("q") == gmail_mod.BOUNCE_QUERY:
                if self.bounce_listing_down:
                    return None
                hidden = {"TRASH", "SPAM"}
                ids = [i for i in self.bounces
                       if params.get("includeSpamTrash") == "true"
                       or not hidden & set(self.messages[i]["labelIds"])]
            elif params.get("q") == gmail_mod.WEEK_QUERY:
                ids = self.inbox
            else:
                raise AssertionError(f"unexpected listing query {params.get('q')!r}")
            return {"messages": [{"id": i} for i in ids]} if ids else {}
        if path == "/history":
            pages = self.history[params["startHistoryId"]]
            return pages[int(params.get("pageToken") or 0)]
        return self.messages.get(path.rsplit("/", 1)[1])

    def listings(self):
        return [(p["q"], p.get("includeSpamTrash")) for path, p in self.calls if path == "/messages"]

    def fetched(self, mid):
        return sum(1 for path, _ in self.calls if path == f"/messages/{mid}")


def provider(fake):
    p = GmailProvider(SimpleNamespace(), SimpleNamespace())
    p._token = AsyncMock(return_value="t")
    p._request = fake
    return p


# ── the full read ──


@pytest.mark.asyncio
async def test_the_full_read_finds_a_bounce_the_user_already_trashed():
    fake = FakeGmail()
    fake.inbox = ["reply"]
    fake.bounces = ["dsn"]
    fake.messages = {"reply": message("reply"), "dsn": bounce("dsn", labels=("TRASH",))}
    got = await provider(fake).get_replies()
    assert [(m.provider_id, m.is_bounce) for m in got] == [("reply", False), ("dsn", True)]
    assert got[1].in_reply_to == "<m1@x>"
    # The inbox listing as before, then the bounce notices wherever they are now.
    assert fake.listings() == [(gmail_mod.WEEK_QUERY, None), (gmail_mod.BOUNCE_QUERY, "true")]


@pytest.mark.asyncio
async def test_a_bounce_in_spam_counts_too():
    fake = FakeGmail()
    fake.bounces = ["dsn"]
    fake.messages = {"dsn": bounce("dsn", labels=("SPAM",))}
    assert [m.provider_id for m in await provider(fake).get_replies()] == ["dsn"]


@pytest.mark.asyncio
async def test_a_bounce_still_in_the_inbox_is_read_once():
    fake = FakeGmail()
    fake.inbox = ["dsn"]
    fake.bounces = ["dsn"]
    fake.messages = {"dsn": bounce("dsn", labels=("INBOX",))}
    assert [m.provider_id for m in await provider(fake).get_replies()] == ["dsn"]
    assert fake.fetched("dsn") == 1


@pytest.mark.asyncio
async def test_a_trashed_or_spam_ordinary_message_stays_ignored():
    """Even one the sender search over-matches: only what looks like a
    bounce comes back from the trash and spam."""
    fake = FakeGmail()
    fake.bounces = ["trashed", "junk"]
    fake.messages = {
        "trashed": message("trashed", body="stop", labels=("TRASH",)),
        "junk": message("junk", "postmaster-news@example.test", "Our newsletter",
                        labels=("SPAM",)),
    }
    # "postmaster" in the address is a bounce by looks_like_bounce, as before;
    # the person's trashed "stop" is not, and must not be handled as a reply.
    assert [m.provider_id for m in await provider(fake).get_replies()] == ["junk"]


@pytest.mark.asyncio
async def test_own_mail_that_looks_like_a_bounce_is_never_a_bounce():
    """The user forwarded a bounce notice: its subject matches, its label is SENT."""
    fake = FakeGmail()
    fake.bounces = ["fwd"]
    fake.messages = {"fwd": message("fwd", OWN_ADDRESS, "Fwd: " + BOUNCE_SUBJECT,
                                    labels=("SENT",))}
    assert await provider(fake).get_replies() == []


@pytest.mark.asyncio
async def test_a_bounce_deleted_for_good_mid_read_is_skipped():
    fake = FakeGmail()
    fake.bounces = ["gone", "dsn"]
    fake.messages = {"dsn": bounce("dsn")}
    original = fake.__call__

    async def with_404(method, path, **kw):
        if path == "/messages/gone":
            return kw.get("not_found")
        return await original(method, path, **kw)
    p = provider(fake)
    p._request = with_404
    assert [m.provider_id for m in await p.get_replies()] == ["dsn"]


@pytest.mark.asyncio
async def test_a_bounce_listing_that_cant_be_finished_fails_the_read():
    """Complete or fail, like the inbox read: the heartbeat then holds sends."""
    fake = FakeGmail()
    fake.inbox = ["reply"]
    fake.messages = {"reply": message("reply")}
    fake.bounce_listing_down = True
    with pytest.raises(GmailError, match="bounces page 1"):
        await provider(fake).get_replies()


@pytest.mark.asyncio
async def test_bounce_pages_are_bounded_and_never_partial(monkeypatch):
    monkeypatch.setattr(gmail_mod, "MAX_INBOX_PAGES", 2)
    fake = FakeGmail()
    original = fake.__call__
    pages = []

    async def endless(method, path, **kw):
        params = kw.get("params") or {}
        if path == "/messages" and params.get("q") == gmail_mod.BOUNCE_QUERY:
            pages.append(path)
            return {"nextPageToken": f"p{len(pages)}"}
        return await original(method, path, **kw)
    p = provider(fake)
    p._request = endless
    with pytest.raises(GmailError, match="bounces has more than 2 pages; refusing a partial read"):
        await p.get_replies()


# ── between full reads ──


@pytest.mark.asyncio
async def test_between_full_reads_the_trash_is_checked_every_cycle():
    fake = FakeGmail()
    p = provider(fake)
    await p.get_replies()                                     # the full read
    p.confirm_read()
    fake.history = {"100": [{"historyId": "100"}]}            # nothing new, twice
    await p.get_replies()                                     # history + the week once more
    p.confirm_read()
    fake.calls.clear()
    fake.bounces = ["dsn"]                                    # read on the phone, deleted
    fake.messages = {"dsn": bounce("dsn", labels=("TRASH",))}
    assert [m.provider_id for m in await p.get_replies()] == ["dsn"]
    # History alone for the inbox, plus the one bounce listing: the week is
    # not re-listed.
    assert [path for path, _ in fake.calls] == ["/history", "/messages", "/messages/dsn"]
    assert fake.listings() == [(gmail_mod.BOUNCE_QUERY, "true")]
    p.confirm_read()
    fake.calls.clear()
    # Next cycle it is listed again, but not fetched again; the handler
    # skips it as processed.
    assert [m.provider_id for m in await p.get_replies()] == ["dsn"]
    assert fake.fetched("dsn") == 0


@pytest.mark.asyncio
async def test_a_bounce_read_in_the_full_read_is_not_fetched_again_after_it():
    """The full read prunes its caches to what it listed: the bounce
    notices it listed are kept, so the per-cycle check costs one request."""
    fake = FakeGmail()
    fake.bounces = ["dsn"]
    fake.messages = {"dsn": bounce("dsn")}
    p = provider(fake)
    await p.get_replies()
    p.confirm_read()
    assert "dsn" in p._read_cache
    fake.history = {"100": [{"historyId": "100"}]}
    await p.get_replies()
    p.confirm_read()
    await p.get_replies()
    assert fake.fetched("dsn") == 1


@pytest.mark.asyncio
async def test_history_keeps_a_bounce_trashed_before_the_read_and_drops_a_trashed_reply():
    """The history list may still carry the notice (it arrived in the
    inbox); it is judged a bounce on its labels now, not skipped as trash."""
    fake = FakeGmail()
    p = provider(fake)
    await p.get_replies()
    p.confirm_read()
    fake.messages = {
        "dsn": bounce("dsn", labels=("TRASH",)),
        "r": message("r", body="stop", labels=("TRASH",)),
        "mine": message("mine", OWN_ADDRESS, "Fwd: " + BOUNCE_SUBJECT, labels=("SENT",)),
    }
    fake.history = {"100": [{"history": [
        {"messagesAdded": [{"message": {"id": i}} for i in ("dsn", "r", "mine")]},
    ], "historyId": "101"}]}
    assert [m.provider_id for m in await p.get_replies()] == ["dsn"]


# ── the handler ──


@pytest.mark.asyncio
async def test_a_trashed_bounce_marks_the_address_invalid_and_cancels_the_follow_up(tmp_path):
    from sellbird.agents.handler import BOUNCE_COUNT_KEY
    from sellbird.state import StateManager
    from tests.test_outbox_native import _now_iso, make_handler, seed_prospect

    state = StateManager(str(tmp_path / "t.db"))
    await state.init_db()
    pid = await seed_prospect(state, email=PROSPECT, status="contacted")
    sent = await state.add_outbox_item(
        prospect_id=pid, to_email=PROSPECT, subject="s", body="b",
        send_at=_now_iso(), status="approved", campaign_id="c1", step=1,
    )
    await state.update_outbox_item(sent, status="sent", message_id="<m1@x>", sent_at=_now_iso())
    follow_up = await state.add_outbox_item(
        prospect_id=pid, to_email=PROSPECT, subject="s2", body="b2",
        send_at=_now_iso(), status="approved", campaign_id="c1", step=2,
    )

    fake = FakeGmail()
    fake.bounces = ["dsn", "trashed"]
    fake.messages = {
        "dsn": bounce("dsn", labels=("TRASH",), in_reply_to="<m1@x>"),
        # The person's own trashed reply, had the sender search over-matched it
        "trashed": message("trashed", body="stop", labels=("TRASH",)),
    }
    p = provider(fake)
    p.is_configured = lambda: True
    handler = make_handler(state, p)
    assert await handler._run_native() is True

    prospect = await state.get_prospect(pid)
    assert prospect.email_status == "invalid"
    cancelled = await state.get_outbox(status="cancelled")
    assert [i["id"] for i in cancelled] == [follow_up]
    assert await state.get_setting(BOUNCE_COUNT_KEY) == "1"
    assert await state.is_reply_processed("dsn")
    assert not await state.is_reply_processed("trashed")     # never handled as a reply

    # Listed again next cycle (nothing new in the history); counted once.
    fake.history = {"100": [{"historyId": "100"}]}
    assert await handler._run_native() is True
    assert await state.get_setting(BOUNCE_COUNT_KEY) == "1"
