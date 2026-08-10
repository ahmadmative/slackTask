#!/usr/bin/env python3
"""Fetch all numbers from a Slack channel that were marked with an :x: reaction.

Reads a Slack bot token from the SLACK_BOT_TOKEN environment variable, walks the
entire history of the target channel (including thread replies), keeps only the
messages that carry an :x: reaction, extracts the number(s) from each message,
and writes the results to CSV (and .xlsx if openpyxl is available).

Required Slack scopes: channels:history (or groups:history for private channels).
The bot must be a member of the channel (/invite @yourbot in the channel).

Usage:
    export SLACK_BOT_TOKEN=xoxb-...
    export SLACK_CHANNEL=C0B89MUT0CB   # optional; defaults to the DNC channel
    python3 fetch_x_numbers.py
"""

import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SLACK_API = "https://slack.com/api"
DEFAULT_CHANNEL = "C0B89MUT0CB"
TARGET_REACTION = "x"  # the :x: emoji

# Match phone-number-like sequences: optional +, then digits with separators.
PHONE_RE = re.compile(r"\+?\d[\d\s().\-]{6,}\d")


def slack_get(method, token, params):
    """Call a Slack Web API method with basic rate-limit handling."""
    url = f"{SLACK_API}/{method}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    for _ in range(5):
        try:
            with urllib.request.urlopen(req) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                time.sleep(int(exc.headers.get("Retry-After", "1")))
                continue
            raise
        if data.get("ok"):
            return data
        if data.get("error") == "ratelimited":
            time.sleep(1)
            continue
        raise RuntimeError(f"Slack API error on {method}: {data.get('error')}")
    raise RuntimeError(f"Slack API repeatedly rate-limited on {method}")


def iter_history(token, channel):
    """Yield every top-level message in the channel, paginating fully."""
    cursor = None
    while True:
        params = {"channel": channel, "limit": 200}
        if cursor:
            params["cursor"] = cursor
        data = slack_get("conversations.history", token, params)
        for msg in data.get("messages", []):
            yield msg
        cursor = data.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break


def iter_replies(token, channel, thread_ts):
    """Yield every reply in a thread, paginating fully."""
    cursor = None
    while True:
        params = {"channel": channel, "ts": thread_ts, "limit": 200}
        if cursor:
            params["cursor"] = cursor
        data = slack_get("conversations.replies", token, params)
        for msg in data.get("messages", []):
            yield msg
        cursor = data.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break


def x_reaction_count(msg):
    """Return the :x: reaction count on a message, or 0 if it has none."""
    for reaction in msg.get("reactions", []):
        if reaction.get("name") == TARGET_REACTION:
            return reaction.get("count", 0)
    return 0


def extract_numbers(text):
    """Extract normalized phone-number-like strings from message text."""
    return [re.sub(r"[\s().\-]", "", m) for m in PHONE_RE.findall(text or "")]


def collect_messages(token, channel):
    """Return every message in the channel, including thread replies."""
    seen_threads = set()
    messages = []
    for msg in iter_history(token, channel):
        messages.append(msg)
        thread_ts = msg.get("thread_ts")
        if thread_ts and thread_ts == msg.get("ts") and msg.get("reply_count"):
            if thread_ts not in seen_threads:
                seen_threads.add(thread_ts)
                for reply in iter_replies(token, channel, thread_ts):
                    if reply.get("ts") != thread_ts:
                        messages.append(reply)
    return messages


def build_rows(messages):
    """Turn :x:-reacted messages into one row per extracted number."""
    fieldnames = [
        "number", "posted_by", "date_utc", "x_reaction_count", "message_text", "ts",
    ]
    rows = []
    for msg in messages:
        count = x_reaction_count(msg)
        if not count:
            continue
        ts = msg.get("ts", "")
        when = ""
        if ts:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(float(ts)))
        user = msg.get("user", "") or msg.get("username", "")
        text = (msg.get("text", "") or "").replace("\n", " ").strip()
        numbers = extract_numbers(msg.get("text", "")) or [""]
        for number in numbers:
            rows.append({
                "number": number,
                "posted_by": user,
                "date_utc": when,
                "x_reaction_count": count,
                "message_text": text,
                "ts": ts,
            })
    return fieldnames, rows


def main():
    token = os.environ.get("SLACK_BOT_TOKEN")
    if not token:
        sys.exit("ERROR: set the SLACK_BOT_TOKEN environment variable (xoxb-...).")
    channel = os.environ.get("SLACK_CHANNEL", DEFAULT_CHANNEL)

    messages = collect_messages(token, channel)
    fieldnames, rows = build_rows(messages)

    out_csv = "x_numbers.csv"
    with open(out_csv, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Scanned {len(messages)} message(s); wrote {len(rows)} row(s) to {out_csv}")

    try:
        from openpyxl import Workbook
    except ImportError:
        print("openpyxl not installed; skipped .xlsx (CSV written). "
              "Run 'pip install openpyxl' for Excel output.")
        return
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "x_numbers"
    sheet.append(fieldnames)
    for row in rows:
        sheet.append([row[key] for key in fieldnames])
    workbook.save("x_numbers.xlsx")
    print(f"Wrote {len(rows)} row(s) to x_numbers.xlsx")


if __name__ == "__main__":
    main()
