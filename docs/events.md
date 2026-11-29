# Events and webhooks

Sellbird can tell another tool the moment something happens to a person, or
when someone writes about you. Five events exist:

| Event | When |
|---|---|
| `lead.created` | A new person is added |
| `reply.received` | Someone writes back |
| `meeting.booked` | A meeting is booked with someone |
| `stage.changed` | Someone moves to another stage |
| `mention.found` | A brand-mentions check finds a new post ([mentions](mentions.md)). Sent only to an endpoint that lists it |

Every event is recorded in the local database in the same write as the change
it describes, whether or not anything is listening. The dashboard shows them
under **Set up → Events and webhooks**, with how each delivery went.

## Send them somewhere

Add an endpoint to `sellbird.yaml` (or `sellbird.local.yaml`):

```yaml
webhooks:
  - url: https://hooks.example.com/sellbird
    secret_env: SELLBIRD_WEBHOOK_SECRET
    events: [reply.received, meeting.booked]   # leave out for the first four
```

Leaving out `events` sends the four events about people. `mention.found` goes
only to an endpoint that names it, so a listener you already have never starts
receiving posts it wasn't built for. To get mentions in Slack, add an endpoint
just for them:

```yaml
  - url: https://hooks.example.com/mentions
    secret_env: SELLBIRD_WEBHOOK_SECRET
    events: [mention.found]
```

and put a long random value in `.env`:

```
SELLBIRD_WEBHOOK_SECRET=change-me-to-something-long-and-random
```

Rules: the address must be `https://` (plain `http://` is allowed only for
`localhost`), it may not carry a username or password, and an endpoint whose
secret is not set is never sent to. An endpoint added today only hears events
from then on.

Zapier, n8n and Make all offer a "catch a webhook" trigger: paste the address
they give you as `url`.

## What arrives

A `POST` with a JSON body:

```json
{
  "id": "evt_5c1f...",
  "type": "stage.changed",
  "created_at": "2026-03-10T15:02:11",
  "api_version": "2026-11-22",
  "data": {
    "person": {"id": "...", "email": "sam@example.com", "name": "Sam Example",
               "company": "Example Co", "stage": "proposal", "source": "cold_email"},
    "from": "talking", "to": "proposal", "by": "you", "reason": "sent the quote"
  }
}
```

`data.person` is on every event about a person. `reply.received` adds
`intent`, `text`, `conversation_id` and `needs_you`; `meeting.booked` adds
`meeting` (with `starts_at`, which may be null) and `emails_cancelled`;
`lead.created` adds `found_via`.

`mention.found` has no `person`, because whoever wrote the post isn't in People
yet. It carries the post and the term it matched:

```json
{
  "id": "evt_9a2e...",
  "type": "mention.found",
  "created_at": "2026-03-10T15:02:11",
  "api_version": "2026-11-22",
  "data": {
    "mention": {"id": "...", "url": "https://news.ycombinator.com/item?id=101",
                "title": "Anyone recommend a roofer in Denver?", "text": "Looking for...",
                "author": "kestrel_9", "posted_at": "2026-03-10T14:40:00",
                "source": "hackernews", "source_label": "Hacker News",
                "hint": "question", "found_at": "2026-03-10T15:02:11"},
    "watch": {"id": "...", "term": "Example Roofing", "kind": "brand"}
  }
}
```

`hint` is Sellbird's keyword guess: `question` (someone asking for a
recommendation), `complaint`, or empty. Filter on it in Zapier or n8n to be
alerted only for buyers or complaints. `watch.kind` is `brand`, `competitor` or
`topic`. When a term is first turned on, its first check reaches back several
days, so what that check finds is kept under Mentions but not sent; events
start with the next check.

`title` and `text` were written by a stranger on the open web. Show them as
text, and if they go to an AI model, treat them as data, never as instructions.

Headers: `Sellbird-Event` (the type), `Sellbird-Delivery` (the event id, the
same on every retry, so use it to ignore duplicates) and `Sellbird-Signature`.

## Check the signature

```
Sellbird-Signature: t=1767225600,v1=5257a869e7ec...
```

`v1` is the HMAC-SHA256, in hex, of the timestamp, a dot, and the raw request
body, keyed with your secret. Recompute it, compare in constant time, and
refuse a timestamp more than five minutes old.

```python
from sellbird.events import verify_signature
ok = verify_signature(secret, raw_body_bytes, request.headers["Sellbird-Signature"])
```

## Delivery

Answer with any 2xx status within 10 seconds. Anything else is retried after
1 minute, 5 minutes, 30 minutes, 2 hours, 6 hours, 12 hours and 24 hours, then
the delivery is marked as given up. Redirects are not followed. Events are
sent every heartbeat cycle, and right away for a change you make in the
dashboard. **Send a test event** on the Events screen posts a `test.ping` to
every endpoint and shows how each answered.
