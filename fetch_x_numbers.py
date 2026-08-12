#!/usr/bin/env python3
"""Fetch DNC (Do Not Call) numbers from a Slack channel.

This script scans a Slack channel's message history and collects every message
that has an ``:x:`` reaction. From each of those messages it extracts
phone-number-like sequences and writes them to ``x_numbers.csv``. The idea:
teammates react with :x: to a message containing a number to flag it as "Do Not
Call", and this script gathers all of them.

By default only top-level channel messages are scanned; thread replies are
skipped for speed. Set the ``INCLUDE_THREADS`` env var to ``1`` (or ``true`` /
``yes`` / ``on``) to also scan thread replies via conversations.replies.

--------------------------------------------------------------------------------
Slack app setup (one-time)
--------------------------------------------------------------------------------
1. Go to https://api.slack.com/apps and click "Create New App" -> "From scratch".
   Give it a name and pick your workspace.
2. In the app settings, open "OAuth & Permissions".
3. Under "Scopes" -> "Bot Token Scopes", add the scope:
       channels:history
   (This is the only scope required. Reactions are returned inline with the
   message history, so no extra reactions scope is needed. If your channel is
   private, you would instead use groups:history.)
4. Click "Install to Workspace" (re-install if you added the scope later) and
   approve. Copy the "Bot User OAuth Token" (it starts with ``xoxb-``).
5. Invite the bot into the target channel from Slack:
       /invite @YourBotName
   (Otherwise the API returns ``not_in_channel``.)
6. Export the token and (optionally) the channel id, then run the script:
       export SLACK_BOT_TOKEN="xoxb-..."
       export SLACK_CHANNEL_ID="C0B89MUT0CB"   # optional; this is the default
       python3 fetch_x_numbers.py

Only the Python standard library is used, so there is nothing to pip install.
"""

import collections
import csv
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# --- Configuration ----------------------------------------------------------

DEFAULT_CHANNEL_ID = "C0B89MUT0CB"
SLACK_API_BASE = "https://slack.com/api"
PAGE_LIMIT = 200
OUTPUT_CSV = "x_numbers.csv"
X_REACTION_NAME = "x"
CHECK_REACTION_NAME = "white_check_mark"


def env_flag_enabled(name):
    """Return True if the named env var holds an "on" value.

    Treats "1", "true", "yes", "on" (case-insensitive) as enabled; anything
    else, including unset, is disabled.
    """
    value = os.environ.get(name, "").strip().lower()
    return value in ("1", "true", "yes", "on")


def log(msg):
    """Print a live progress/status line to stderr (flushed immediately).

    Progress goes to stderr so it never mixes into the stdout results (the
    numbered list of numbers) that a caller might pipe or capture.
    """
    print(msg, file=sys.stderr, flush=True)


class DateRangeError(Exception):
    """Raised when a date-range env var (SINCE/UNTIL/RECENT_DAYS) is invalid."""


def _local_midnight_epoch(day):
    """Return the Unix epoch (float, UTC seconds) for local 00:00:00 on ``day``.

    ``day`` is a ``datetime.date``. ``time.mktime`` interprets the struct_time
    in the machine's local timezone; tm_isdst=-1 lets it resolve DST itself.
    """
    struct = time.struct_time(
        (day.year, day.month, day.day, 0, 0, 0, 0, 0, -1)
    )
    return time.mktime(struct)


def _local_end_of_day_epoch(day):
    """Return the Unix epoch for the last instant (23:59:59.999) of local ``day``.

    Computed as local midnight of the following day minus 1ms, which stays
    correct across DST transitions where a day is 23 or 25 hours long.
    """
    next_day = day + datetime.timedelta(days=1)
    return _local_midnight_epoch(next_day) - 0.001


def _parse_local_date(value, var_name):
    """Parse a ``YYYY-MM-DD`` string into a date, raising DateRangeError."""
    try:
        return datetime.datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise DateRangeError(
            "Invalid {0} value {1!r}. Expected a date in YYYY-MM-DD "
            "format (e.g. 2026-08-11).".format(var_name, value)
        )


def resolve_date_range():
    """Resolve the optional date filter from env vars.

    Returns a tuple ``(oldest, latest, since_label, until_label, active)``:

    * ``oldest`` / ``latest`` are Unix epoch floats (inclusive bounds) or None.
    * ``since_label`` / ``until_label`` are ``YYYY-MM-DD`` strings (or None when
      no filter is active) used for logging and the output filename.
    * ``active`` is True when any date filter applies.

    Precedence: if SINCE or UNTIL is set, use those (SINCE alone = from that
    date through now; UNTIL alone = from the beginning through that date).
    Otherwise if RECENT_DAYS is set, use it (last N calendar days including
    today, local time). Otherwise no filter (full history).
    """
    since_raw = os.environ.get("SINCE", "").strip()
    until_raw = os.environ.get("UNTIL", "").strip()
    recent_raw = os.environ.get("RECENT_DAYS", "").strip()

    if since_raw or until_raw:
        oldest = None
        latest = None
        since_label = None
        until_label = None
        if since_raw:
            since_date = _parse_local_date(since_raw, "SINCE")
            oldest = _local_midnight_epoch(since_date)
            since_label = since_date.isoformat()
        if until_raw:
            until_date = _parse_local_date(until_raw, "UNTIL")
            latest = _local_end_of_day_epoch(until_date)
            until_label = until_date.isoformat()
        # Fill in labels for open-ended sides so the filename/log are complete.
        if since_label is None:
            since_label = "beginning"
        if until_label is None:
            until_label = datetime.date.today().isoformat()
        return oldest, latest, since_label, until_label, True

    if recent_raw:
        try:
            days = int(recent_raw)
        except ValueError:
            raise DateRangeError(
                "Invalid RECENT_DAYS value {0!r}. Expected a positive integer "
                "(e.g. 2 for yesterday + today).".format(recent_raw)
            )
        if days < 1:
            raise DateRangeError(
                "Invalid RECENT_DAYS value {0!r}. Expected a positive integer "
                ">= 1.".format(recent_raw)
            )
        today = datetime.date.today()
        start_date = today - datetime.timedelta(days=days - 1)
        oldest = _local_midnight_epoch(start_date)
        # Upper bound is "now" (open-ended); label it as today for the filename.
        return oldest, None, start_date.isoformat(), today.isoformat(), True

    return None, None, None, None, False


def ts_in_range(ts, oldest, latest):
    """Return True if the message ``ts`` falls within [oldest, latest].

    Bounds that are None are treated as open. A ts that cannot be parsed as a
    float is treated as out of range (excluded).
    """
    try:
        value = float(ts)
    except (TypeError, ValueError):
        return False
    if oldest is not None and value < oldest:
        return False
    if latest is not None and value > latest:
        return False
    return True

# Regex catching phone-number-like sequences. This matches common US-style
# formats such as +1 (555) 123-4567, 555-123-4567, 5551234567, as well as
# generic runs of >= 7 digits (allowing spaces, dots, dashes and parentheses as
# separators). The original matched text is preserved for the CSV output.
PHONE_RE = re.compile(
    r"""
    (?<![\w])                     # not preceded by a word char
    (
        \+?\d{1,3}[\s.\-]?          # optional country code
        (?:\(\d{1,4}\)[\s.\-]?)?    # optional area code in parentheses
        (?:\d[\s.\-]?){6,}\d        # >= 7 digits total, with separators
    )
    (?![\w])                       # not followed by a word char
    """,
    re.VERBOSE,
)


class SlackError(Exception):
    """Raised when the Slack API returns ok == false."""

    def __init__(self, error_code, message):
        super().__init__(message)
        self.error_code = error_code
        self.message = message


ERROR_HINTS = {
    "not_in_channel": (
        "The bot is not a member of the channel. Invite it in Slack with "
        "'/invite @YourBotName'."
    ),
    "missing_scope": (
        "The bot token is missing a required scope. Add 'channels:history' "
        "under Bot Token Scopes and re-install the app."
    ),
    "invalid_auth": (
        "The token is invalid or has been revoked. Check SLACK_BOT_TOKEN "
        "(it should start with 'xoxb-')."
    ),
    "channel_not_found": (
        "The channel id was not found. Check SLACK_CHANNEL_ID (and that the "
        "bot can see the channel)."
    ),
    "account_inactive": "The bot's account or app has been deactivated.",
    "token_revoked": "The token has been revoked. Re-install the app.",
    "ratelimited": "Rate limited by Slack. Try again shortly.",
}


def slack_get(method, token, params):
    """Call a Slack Web API method (GET) and return the parsed JSON.

    Handles HTTP 429 rate limiting (respecting Retry-After) and raises
    SlackError when the response body reports ok == false.
    """
    max_attempts = 6
    for attempt in range(1, max_attempts + 1):
        query = urllib.parse.urlencode(params)
        url = "{base}/{method}?{query}".format(
            base=SLACK_API_BASE, method=method, query=query
        )
        req = urllib.request.Request(url)
        req.add_header("Authorization", "Bearer {0}".format(token))
        try:
            with urllib.request.urlopen(req) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                retry_after = int(exc.headers.get("Retry-After", "1") or "1")
                log("Rate limited by Slack, waiting {0}s...".format(retry_after))
                time.sleep(retry_after)
                continue
            raise
        data = json.loads(body)
        if not data.get("ok", False):
            error_code = data.get("error", "unknown_error")
            # Slack can also signal rate limiting in the body.
            if error_code == "ratelimited":
                time.sleep(1)
                continue
            hint = ERROR_HINTS.get(error_code, "See https://api.slack.com/methods")
            raise SlackError(
                error_code,
                "Slack API error from {0}: '{1}'. {2}".format(
                    method, error_code, hint
                ),
            )
        return data
    raise SlackError("ratelimited", "Exceeded retry attempts due to rate limiting.")


def iter_history(token, channel_id, oldest=None, latest=None):
    """Yield all top-level messages in the channel, following pagination.

    When ``oldest`` and/or ``latest`` (Unix epoch floats) are provided they are
    passed to the Slack API to limit the fetched window; ``inclusive=true`` is
    set so messages at the exact boundary timestamps are included.
    """
    cursor = None
    page = 0
    total = 0
    while True:
        params = {"channel": channel_id, "limit": PAGE_LIMIT}
        if oldest is not None:
            params["oldest"] = "{0:.6f}".format(oldest)
        if latest is not None:
            params["latest"] = "{0:.6f}".format(latest)
        if oldest is not None or latest is not None:
            params["inclusive"] = "true"
        if cursor:
            params["cursor"] = cursor
        data = slack_get("conversations.history", token, params)
        page += 1
        messages = data.get("messages", [])
        total += len(messages)
        log("Fetched page {0} - {1} messages so far".format(page, total))
        for message in messages:
            yield message
        cursor = data.get("response_metadata", {}).get("next_cursor", "")
        if not cursor:
            break


def iter_replies(token, channel_id, thread_ts):
    """Yield all reply messages in a thread, following pagination.

    The first message returned by conversations.replies is the thread parent,
    which we skip here since it is already handled from the history call.
    """
    cursor = None
    while True:
        params = {"channel": channel_id, "ts": thread_ts, "limit": PAGE_LIMIT}
        if cursor:
            params["cursor"] = cursor
        data = slack_get("conversations.replies", token, params)
        for message in data.get("messages", []):
            if message.get("ts") == thread_ts:
                continue
            yield message
        cursor = data.get("response_metadata", {}).get("next_cursor", "")
        if not cursor:
            break


def reaction_names(message):
    """Return the set of distinct reaction emoji names on a message."""
    names = set()
    for reaction in message.get("reactions", []) or []:
        name = reaction.get("name")
        if name is not None:
            names.add(name)
    return names


def has_x_reaction(message):
    """Return True if the message has an :x: reaction."""
    for reaction in message.get("reactions", []) or []:
        if reaction.get("name") == X_REACTION_NAME:
            return True
    return False


def extract_numbers(text):
    """Return a list of phone-number-like strings found in text."""
    if not text:
        return []
    matches = []
    for match in PHONE_RE.finditer(text):
        candidate = match.group(1).strip()
        digit_count = sum(ch.isdigit() for ch in candidate)
        if digit_count >= 7:
            matches.append(candidate)
    return matches


def collect_flagged_messages(
    token, channel_id, include_threads=False, oldest=None, latest=None
):
    """Return a de-duplicated list of messages (by ts) that have an :x: reaction.

    By default only the top-level messages from conversations.history are
    scanned. When ``include_threads`` is True, any message advertising thread
    replies is also expanded via conversations.replies so numbers inside threads
    are captured.

    When ``oldest`` and/or ``latest`` (Unix epoch floats) are provided, messages
    whose ts falls outside the inclusive ``[oldest, latest]`` window are dropped
    *before* the :x: reaction check. This is an in-code safety filter that keeps
    results exact even if the Slack API bounds are loose.
    """
    seen_ts = set()
    flagged = []
    threads_to_fetch = []
    # Diagnostic tallies (informational only; do not affect flagging).
    reaction_message_counts = collections.Counter()
    x_with_check_overlap = 0

    for message in iter_history(token, channel_id, oldest, latest):
        ts = message.get("ts")
        if ts and ts not in seen_ts and ts_in_range(ts, oldest, latest):
            seen_ts.add(ts)
            names = reaction_names(message)
            reaction_message_counts.update(names)
            if X_REACTION_NAME in names:
                flagged.append(message)
                if CHECK_REACTION_NAME in names:
                    x_with_check_overlap += 1
        if include_threads:
            # Queue threads (parent messages that have replies).
            reply_count = message.get("reply_count", 0)
            thread_ts = message.get("thread_ts")
            if reply_count or (thread_ts and thread_ts == ts):
                parent_ts = thread_ts or ts
                if parent_ts and ts_in_range(parent_ts, oldest, latest):
                    threads_to_fetch.append(parent_ts)

    if include_threads:
        total_threads = len(threads_to_fetch)
        log("Fetching thread replies for {0} threads...".format(total_threads))
        for index, thread_ts in enumerate(threads_to_fetch, start=1):
            for message in iter_replies(token, channel_id, thread_ts):
                ts = message.get("ts")
                if ts and ts not in seen_ts and ts_in_range(ts, oldest, latest):
                    seen_ts.add(ts)
                    names = reaction_names(message)
                    reaction_message_counts.update(names)
                    if X_REACTION_NAME in names:
                        flagged.append(message)
                        if CHECK_REACTION_NAME in names:
                            x_with_check_overlap += 1
            if index % 10 == 0 or index == total_threads:
                log("  ...scanned {0}/{1} threads".format(index, total_threads))
    else:
        log("Skipping thread replies (set INCLUDE_THREADS=1 to include them).")

    log("Scanned {0} messages total.".format(len(seen_ts)))
    log("Found {0} messages with an :x: reaction.".format(len(flagged)))
    log(
        "  ...of those, {0} also carried a :{1}: reaction.".format(
            x_with_check_overlap, CHECK_REACTION_NAME
        )
    )

    # Informational: how many messages carry each distinct reaction emoji.
    log(
        "Reaction breakdown (across {0} scanned messages):".format(len(seen_ts))
    )
    if reaction_message_counts:
        for name, count in sorted(
            reaction_message_counts.items(), key=lambda item: (-item[1], item[0])
        ):
            log("    {0}: {1} messages".format(name, count))
    else:
        log("    (no reactions found)")

    return flagged


def main():
    token = os.environ.get("SLACK_BOT_TOKEN")
    if not token:
        sys.stderr.write(
            "Error: SLACK_BOT_TOKEN is not set.\n"
            "Create a Slack app with the 'channels:history' bot scope, install "
            "it, then export the bot token:\n"
            "    export SLACK_BOT_TOKEN='xoxb-...'\n"
        )
        return 1

    channel_id = os.environ.get("SLACK_CHANNEL_ID", DEFAULT_CHANNEL_ID)
    include_threads = env_flag_enabled("INCLUDE_THREADS")

    try:
        oldest, latest, since_label, until_label, date_filter_active = (
            resolve_date_range()
        )
    except DateRangeError as exc:
        sys.stderr.write("Error: {0}\n".format(exc))
        return 1

    # Resolve the output filename. An explicit OUTPUT_FILE always wins; otherwise
    # a date-filtered run gets a dated filename so it never clobbers the
    # full-history x_numbers.csv.
    output_file = os.environ.get("OUTPUT_FILE", "").strip()
    if not output_file:
        if date_filter_active:
            output_file = "x_numbers_{0}_to_{1}.csv".format(
                since_label, until_label
            )
        else:
            output_file = OUTPUT_CSV

    log("Connecting to Slack, channel {0}...".format(channel_id))

    if date_filter_active:
        start_disp = (
            "the beginning" if oldest is None
            else "{0} 00:00".format(since_label)
        )
        log(
            "Filtering to messages from {0} through {1} 23:59 (local time).".format(
                start_disp, until_label
            )
        )
    else:
        log("No date filter (scanning full channel history).")

    try:
        flagged = collect_flagged_messages(
            token, channel_id, include_threads, oldest, latest
        )
    except SlackError as exc:
        sys.stderr.write(exc.message + "\n")
        return 1
    except urllib.error.URLError as exc:
        sys.stderr.write("Network error contacting Slack: {0}\n".format(exc))
        return 1

    # Build rows: one row per extracted number.
    rows = []
    for message in flagged:
        text = message.get("text", "")
        ts = message.get("ts", "")
        posted_by = message.get("user", "") or message.get("bot_id", "")
        numbers = extract_numbers(text)
        for number in numbers:
            rows.append(
                {
                    "number": number,
                    "message_ts": ts,
                    "posted_by": posted_by,
                    "permalink": "",
                    "message_text": text.replace("\n", " ").strip(),
                }
            )

    log("Extracted {0} numbers from flagged messages.".format(len(rows)))
    log("Writing results to {0}...".format(output_file))

    with open(output_file, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "number",
                "message_ts",
                "posted_by",
                "permalink",
                "message_text",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)

    log("Done! Wrote {0} numbers to {1}".format(len(rows), output_file))

    # Print a plain numbered list of the found numbers plus a summary.
    print("DNC numbers flagged with :x: in channel {0}:".format(channel_id))
    if rows:
        for index, row in enumerate(rows, start=1):
            print("{0}. {1}".format(index, row["number"]))
    else:
        print("(none found)")

    print(
        "\nSummary: {0} number(s) across {1} flagged message(s). "
        "Written to {2}.".format(len(rows), len(flagged), output_file)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
