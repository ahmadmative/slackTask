# slackTask

Task to list all the DNC (Do Not Call) numbers from a Slack channel.

`fetch_x_numbers.py` scans a Slack channel's message history, finds every
message that has an `:x:` reaction, extracts the phone-number-like sequences
from those messages, and writes them to `x_numbers.csv`. It also prints a
numbered list of the numbers and a summary count to stdout.

By default the script scans only top-level channel messages — thread replies
are skipped for speed. To also scan thread replies, set `INCLUDE_THREADS=1`
(the values `1`, `true`, `yes`, `on` all enable it):

    INCLUDE_THREADS=1 python3 fetch_x_numbers.py

The script uses **only the Python standard library** — there is nothing to
`pip install`.

## Setup & Usage

1. **Create a Slack app.** Go to <https://api.slack.com/apps> and click
   "Create New App" → "From scratch". Choose a name and your workspace.
2. **Add the bot scope.** In the app settings, open "OAuth & Permissions" and,
   under "Scopes" → "Bot Token Scopes", add:

       channels:history

   This is the only scope required — reactions are returned inline with the
   message history. (For private channels use `groups:history` instead.)
3. **Install the app.** Click "Install to Workspace" and approve. Copy the
   "Bot User OAuth Token" (starts with `xoxb-`).
4. **Invite the bot to the channel** from Slack, otherwise the API returns
   `not_in_channel`:

       /invite @YourBotName

5. **Set the environment** and run:

       export SLACK_BOT_TOKEN="xoxb-..."
       export SLACK_CHANNEL_ID="C0B89MUT0CB"   # optional; this is the default
       python3 fetch_x_numbers.py

The results are written to `x_numbers.csv` with columns:
`number, message_ts, posted_by, permalink, message_text`.
