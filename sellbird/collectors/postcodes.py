"""UK postcodes -> latitude and longitude, from postcodes.io.

Most registers and notices give an address with a postcode but no position,
which rules out a radius search. postcodes.io serves the ONS postcode
directory under the Open Government Licence, free, with no key, and its
bulk endpoint places 100 postcodes in one request.

A postcode it doesn't know gets its last position if it was retired, else
the centre of its district ("NB1"). Answers are cached in a JSON file the
caller names; a postcode that couldn't be placed is asked again after
``MISS_RETRY_DAYS``. Nothing here raises: a failed request leaves those
records without a position until next time.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

logger = logging.getLogger(__name__)

BULK = "https://api.postcodes.io/postcodes"
TERMINATED = "https://api.postcodes.io/terminated_postcodes/{pc}"
OUTCODE = "https://api.postcodes.io/outcodes/{oc}"
BATCH = 100                        # the bulk endpoint's limit
MISS_RETRY_DAYS = 30

_POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.I)


def norm_postcode(value) -> str:
    """"nb12xy" -> "NB1 2XY"; "" when there's no full UK postcode in it."""
    match = _POSTCODE.search(str(value or ""))
    return f"{match.group(1)} {match.group(2)}".upper() if match else ""


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


async def _fallback(client, pc: str) -> tuple[float, float, str] | None:
    """A retired postcode's last position, else its district's centre."""
    for url, how in ((TERMINATED.format(pc=pc.replace(" ", "")), "terminated"),
                     (OUTCODE.format(oc=pc.split()[0]), "district")):
        try:
            resp = await client.get(url)
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            result = resp.json().get("result") or {}
        except Exception as e:
            logger.warning("postcodes: lookup failed (%s): %s", type(e).__name__, e)
            return None
        lat, lng = result.get("latitude"), result.get("longitude")
        if lat is not None and lng is not None:
            return float(lat), float(lng), how
    return None


async def geocode_postcodes(client, postcodes, cache_path: Path) -> dict[str, dict]:
    """{postcode: {"lat", "lng", "how"}} for the postcodes that can be placed.

    ``how`` is "postcode", "terminated" or "district". Keys are in
    ``norm_postcode`` form.
    """
    cache = _read(cache_path)
    now = time.time()
    wanted = sorted({pc for pc in map(norm_postcode, postcodes) if pc})

    def known(pc: str) -> bool:
        hit = cache.get(pc)
        if not hit:
            return False
        return (hit.get("lat") is not None
                or now - hit.get("at", 0) < MISS_RETRY_DAYS * 86400)

    todo = [pc for pc in wanted if not known(pc)]
    changed = False
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        try:
            resp = await client.post(BULK, json={"postcodes": batch})
            resp.raise_for_status()
            results = resp.json().get("result") or []
        except Exception as e:
            logger.warning("postcodes: bulk lookup failed (%s): %s", type(e).__name__, e)
            continue
        for item in results:
            pc = norm_postcode(item.get("query"))
            found = item.get("result") or {}
            if not pc:
                continue
            if found.get("latitude") is not None and found.get("longitude") is not None:
                cache[pc] = {"lat": float(found["latitude"]),
                             "lng": float(found["longitude"]), "how": "postcode", "at": now}
            else:
                fb = await _fallback(client, pc)
                cache[pc] = ({"lat": fb[0], "lng": fb[1], "how": fb[2], "at": now} if fb
                             else {"lat": None, "lng": None, "at": now})
            changed = True
        if changed:
            _write(cache_path, cache)          # keep progress if a later batch dies
    return {pc: cache[pc] for pc in wanted if cache.get(pc, {}).get("lat") is not None}


async def place(client, records, cache_path: Path) -> int:
    """Give each record without a position the one its postcode has.

    Works on anything with ``postcode``, ``lat`` and ``lng`` attributes (every
    ``cqc.Location``). Records that already have a position keep it. Returns
    how many records were given one.
    """
    todo = [r for r in records if r.lat is None or r.lng is None]
    if not todo:
        return 0
    try:
        positions = await geocode_postcodes(client, [r.postcode for r in todo], cache_path)
    except Exception as e:                  # never let geocoding break a register
        logger.warning("postcodes: couldn't place records: %s", e)
        return 0
    placed = 0
    for r in todo:
        pos = positions.get(norm_postcode(r.postcode))
        if pos:
            r.lat, r.lng = pos["lat"], pos["lng"]
            placed += 1
    return placed
