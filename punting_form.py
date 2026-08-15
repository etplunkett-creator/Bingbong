#!/usr/bin/env python3
"""Punting Form API client — pulls Australian horse racing form data.

Wraps the Punting Form v2 API (https://docs.puntingform.com.au) to fetch
form guide data for a meeting or race and dump it as JSON or a flattened,
spreadsheet-ready CSV.

Requires a Punting Form API key (Starter plan or above — email
support@puntingform.com.au to get one). Set PUNTINGFORM_API_KEY or pass
--api-key.

Usage:
    punting_form.py --meeting-id 12345 [-o form.csv]
    punting_form.py --race-id 67890 --json
    punting_form.py --date 2026-08-15 --track Randwick

Only the /form/form endpoint is wired up (per-horse form, last 10 runs per
horse). The exact response schema is unverified — this was written without
live access to Punting Form's docs — so the CSV export flattens whatever
JSON structure comes back instead of assuming field names. That keeps it
correct even if the schema differs from what's assumed here; the CSV
columns will just be named after whatever keys the API actually returns.

Stdlib only.
"""

import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.puntingform.com.au/v2"


class PuntingFormError(RuntimeError):
    pass


def fetch_form(api_key, meeting_id=None, race_id=None, date=None, track=None):
    if not any([meeting_id, race_id, date]):
        raise ValueError("need at least one of meeting_id, race_id, date")

    params = {"apiKey": api_key}
    if meeting_id:
        params["meetingId"] = meeting_id
    if race_id:
        params["raceId"] = race_id
    if date:
        params["date"] = date
    if track:
        params["track"] = track

    url = f"{API_BASE}/form/form?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        raise PuntingFormError(f"HTTP {e.code} from Punting Form API: {detail}") from e
    except urllib.error.URLError as e:
        raise PuntingFormError(f"could not reach Punting Form API: {e.reason}") from e

    try:
        return json.loads(body)
    except json.JSONDecodeError as e:
        raise PuntingFormError(f"non-JSON response from Punting Form API: {body[:200]!r}") from e


def flatten(obj, prefix="", out=None):
    """Recursively flatten nested dict/list JSON into a single dict of scalar fields."""
    if out is None:
        out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            flatten(v, f"{prefix}{k}.", out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            flatten(v, f"{prefix}{i}.", out)
    else:
        out[prefix.rstrip(".")] = obj
    return out


def to_rows(data):
    """Flatten the API response into one row per horse/form record.

    The schema isn't hardcoded here, so this finds the largest list of dicts
    anywhere in the response — typically the per-horse runner/form entries —
    and flattens each one into a row. Falls back to a single row for the
    whole response if no such list is found.
    """
    candidates = []

    def walk(obj):
        if isinstance(obj, dict):
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            if obj and all(isinstance(x, dict) for x in obj):
                candidates.append(obj)
            for x in obj:
                walk(x)

    walk(data)
    if not candidates:
        return [flatten(data)]
    records = max(candidates, key=len)
    return [flatten(r) for r in records]


def write_csv(rows, fileobj):
    if not rows:
        return
    fieldnames = []
    seen = set()
    for row in rows:
        for k in row:
            if k not in seen:
                seen.add(k)
                fieldnames.append(k)
    writer = csv.DictWriter(fileobj, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--meeting-id", help="Punting Form meeting ID")
    ap.add_argument("--race-id", help="Punting Form race ID")
    ap.add_argument("--date", help="meeting date, YYYY-MM-DD")
    ap.add_argument("--track", help="track name filter")
    ap.add_argument(
        "--api-key",
        default=os.environ.get("PUNTINGFORM_API_KEY"),
        help="API key (default: $PUNTINGFORM_API_KEY)",
    )
    ap.add_argument("-o", "--output", help="write to FILE (default: stdout)")
    ap.add_argument("--json", action="store_true", help="dump raw JSON instead of CSV")
    args = ap.parse_args(argv)

    if not args.api_key:
        ap.error("no API key: set PUNTINGFORM_API_KEY or pass --api-key")
    if not any([args.meeting_id, args.race_id, args.date]):
        ap.error("need at least one of --meeting-id, --race-id, --date")

    try:
        data = fetch_form(args.api_key, args.meeting_id, args.race_id, args.date, args.track)
    except PuntingFormError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if args.json:
        out = json.dumps(data, indent=2)
        if args.output:
            with open(args.output, "w") as f:
                f.write(out)
        else:
            print(out)
        return 0

    rows = to_rows(data)
    if args.output:
        with open(args.output, "w", newline="") as f:
            write_csv(rows, f)
    else:
        write_csv(rows, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
