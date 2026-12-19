#!/usr/bin/env python3
"""Accept the fooddb recipe layer after `make install`, without clicking through review.

Recipes are computed with `review_all=True`, so a fresh fooddb keeps `recipe:*`
hidden until every pending value is accepted. This script pages
`GET /v1/review?source=recipe`, accepts every pending observation through
`POST /v1/review/<observation_id>` and prints how many were accepted. Run
`make cli args='run snapshot'` afterwards so the accepted values are served.

The review key is read from FOODDB_REVIEW_KEY (or FOODDB__REVIEW__KEY) and is
never printed. Create it once in the fooddb checkout:

    make cli args='keys create --name kbzhu-install --scope review --rate-limit 6000'

and revoke it after the snapshot:

    make cli args='keys revoke kbzhu-install'

Only the recipe slice is accepted by default. `--source all` drains the whole
review queue (brand/label checks included) — use it only for a throwaway stand.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def request(base: str, key: str, method: str, path: str, params=None, body=None):
    url = base.rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"detail": raw}


def main() -> int:
    ap = argparse.ArgumentParser(description="Accept pending fooddb recipe observations")
    ap.add_argument("--url", default=os.environ.get("FOODDB_URL", "http://127.0.0.1:8010"))
    ap.add_argument("--source", default="recipe", help="review source filter; 'all' drains everything")
    ap.add_argument("--by", default="kbzhu-install")
    ap.add_argument("--limit", type=int, default=1000)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    key = os.environ.get("FOODDB_REVIEW_KEY") or os.environ.get("FOODDB__REVIEW__KEY")
    if not key:
        print("accept_recipes: set FOODDB_REVIEW_KEY to a key with the review scope", file=sys.stderr)
        return 2
    source_filter = None if args.source == "all" else args.source

    # Collect first, accept later: accepting removes rows from the paginated queue.
    observation_ids: list[int] = []
    seen: set[int] = set()
    offset = 0
    while True:
        params = {"limit": args.limit, "offset": offset, "detail": "false"}
        if source_filter:
            params["source"] = source_filter
        try:
            status, data = request(args.url, key, "GET", "/v1/review", params)
        except urllib.error.URLError as exc:
            print(f"accept_recipes: cannot reach {args.url}: {exc.reason}", file=sys.stderr)
            return 1
        if status != 200:
            print(f"accept_recipes: HTTP {status}: {data}", file=sys.stderr)
            return 1
        items = data.get("items") or []
        if not items:
            break
        for item in items:
            for pending in item.get("pending") or []:
                oid = pending.get("observation_id")
                if isinstance(oid, int) and oid not in seen:
                    seen.add(oid)
                    observation_ids.append(oid)
        offset += len(items)
        print(f"accept_recipes: queued {len(items)} records, {len(observation_ids)} values", file=sys.stderr)

    if not observation_ids:
        print("0 observations pending; nothing to accept")
        return 0

    body = {"decision": "accept", "by": args.by}

    def decide(oid: int):
        try:
            status, answer = request(args.url, key, "POST", f"/v1/review/{oid}", body=body)
        except urllib.error.URLError as exc:
            return oid, 0, str(exc)
        return oid, status, answer

    accepted = skipped = failed = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for oid, status, answer in pool.map(decide, observation_ids):
            if status == 200:
                accepted += 1
            elif status in (404, 409, 422):
                skipped += 1
            else:
                failed += 1
                if failed <= 5:
                    print(f"accept_recipes: observation {oid}: HTTP {status}: {answer}", file=sys.stderr)
    print(f"accepted {accepted}, skipped {skipped}, failed {failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
