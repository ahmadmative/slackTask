# slackTask

Fetch all the DNC numbers from a Slack channel that were marked with an `:x:`
reaction, and export them as a list (CSV / Excel).

## What it does

`fetch_x_numbers.py` walks the **entire** history of the target Slack channel
(top-level messages plus thread replies, fully paginated start to end), keeps
only the messages that carry an `:x:` reaction, extracts the number(s) from each
message, and writes them to `x_numbers.csv` (and `x_numbers.xlsx` if `openpyxl`
is installed).

Output columns: `number`, `posted_by`, `date_utc`, `x_reaction_count`,
`message_text`, `ts`.

## One-time setup (~5 min)

1. Create a Slack app in your workspace and add a **bot token** (`xoxb-...`).
2. Give it the scope `channels:history` (or `groups:history` if the channel is
   private). Reactions come bundled in the history response, so no extra scope
   is needed.
3. Invite the bot to the channel: `/invite @yourbot` in the target channel.

## Run

```bash
export SLACK_BOT_TOKEN=xoxb-your-token-here
export SLACK_CHANNEL=C0B89MUT0CB   # optional; defaults to the DNC channel
pip install -r requirements.txt    # optional; only for .xlsx output
python3 fetch_x_numbers.py
```

The script prints how many messages it scanned and how many rows it wrote, then
leaves `x_numbers.csv` (and `x_numbers.xlsx`) in the working directory.

## Notes

- The token is read from an environment variable and is never hardcoded or
  committed. Generated output files and `.env` are git-ignored.
- Number extraction matches phone-number-like digit sequences and normalizes
  them (strips spaces, dashes, parentheses). Adjust `PHONE_RE` in the script if
  your numbers use a different format.
