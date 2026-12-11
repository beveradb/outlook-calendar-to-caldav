

# Outlook to CalDAV Sync Tool

Synchronize your Microsoft Outlook Calendar to any CalDAV server (e.g., Radicale, Nextcloud, Apple Calendar) using OCR and UI automation on macOS.

**Critical Warning:**
> **When you run `sync_outlook_caldav.py`, _only future events (events that haven't ended yet) in the target CalDAV calendar will be deleted before new events are created_. Past events are preserved and will not be affected.**
> 
> This approach ensures that historical calendar data is maintained while keeping future events synchronized with Outlook. Make sure you are syncing to a dedicated calendar or are comfortable with this behavior for future events.

**Important:**
> The `caldav_url` in your config **must be the full URL to the calendar collection you want to update** (not just the server root or user path). For Radicale, this is typically:
>
> `https://your-server/username/CALENDAR_ID/`
>
> Example:
> `https://calendar.yourdomain.com/somepath/84996a40-5960-433b-9206-98c4032e46a0/`

---


## Features
- Extracts events from Outlook calendar using UI automation and OCR (no Microsoft server/API required)
- Maps and uploads events to a CalDAV server (supports self-hosted and cloud)
- **Deletes only future events (events that haven't ended yet) in the target calendar before uploading new ones (prevents duplicates while preserving past events)**
- Robust error handling, logging, and conflict resolution (Outlook always wins)
- CLI and scheduler support (cron/launchd)

---

## Requirements
- **macOS** with Microsoft Outlook installed and logged-in user session
- **Python 3.11+**
- **Tesseract OCR** (`brew install tesseract`)
- Accessibility permission for automation (System Settings → Privacy & Security → Accessibility)
- A reachable CalDAV server (e.g., Radicale, Nextcloud, Apple Calendar)

---

## Installation
1. **Clone the repository:**
   ```sh
   git clone https://github.com/beveradb/outlook-calendar-to-caldav.git
   cd outlook-calendar-to-caldav
   ```
2. **Set up Python environment:**
   ```sh
   python3 -m venv .venv
   source .venv/bin/activate
   pip install pillow pytesseract caldav pyobjc
   ```
3. **Install Tesseract OCR:**
   ```sh
   brew install tesseract
   ```
4. **Grant Accessibility permissions:**
   - Open System Settings → Privacy & Security → Accessibility
   - Add Terminal (or your Python IDE) to the list and enable access

---

## Configuration
1. **Create/Edit the config file:**
   Copy and edit `config.example.json` to create `config.json`:
   ```json
    {
       "caldav_url": "https://calendar.yourdomain.com/somepath/84996a40-5960-433b-9206-98c4032e46a0/",
       "caldav_username": "your_username",
       "caldav_password": "your_password",
       "outlook_calendar_name": "Calendar",
       "sync_interval_minutes": 15,
       "log_level": "INFO",
       "verify_ssl": false,
       "pushbullet_api_key": "YOUR_PUSHBULLET_API_KEY"
    }
    # Set "verify_ssl": false to disable SSL certificate verification (for self-signed/test servers)
   ```
   - `caldav_url`: Your CalDAV server's calendar URL (ending with `/`)
   - `caldav_username`/`caldav_password`: CalDAV credentials
   - `outlook_calendar_name`: Name of the Outlook calendar to sync
   - `pushbullet_api_key`: (Optional) Your Pushbullet API key. If set, notifications will be sent to your Pushbullet account on successful sync or error.

### Pushbullet Notifications

This tool supports sending push notifications to your devices using Pushbullet. Notifications are sent for both successful syncs and errors, helping you monitor calendar sync status without manually checking logs.

**How Pushbullet Notifications Work:**
- If you provide a Pushbullet API key in your `config.json`, the tool will send notifications to your Pushbullet account.
- On successful sync, you receive a notification like:
   - "Outlook to CalDAV synced successfully, X events created"
- On error, you receive a notification with the error message (e.g., network issues, authentication failures, or sync errors).
- If no API key is set, notifications are disabled and you will only see log output.

**Setup Instructions:**
1. Sign up for Pushbullet and get your API key from https://www.pushbullet.com/#settings
2. Add your API key to `config.json` as `"pushbullet_api_key": "YOUR_PUSHBULLET_API_KEY"`
3. Run the sync tool as usual. Notifications will be sent to all devices linked to your Pushbullet account.

**Security Note:**
- Your Pushbullet API key is sensitive. Never share or commit it to public repositories.
- The tool only sends notifications; it does not access or read your Pushbullet messages.

**Notification Details:**
- Success: "Outlook to CalDAV synced successfully, X events created"
- Error: "Outlook to CalDAV sync failed: <error details>"

**Troubleshooting:**
- If you do not receive notifications, check your API key and device setup in Pushbullet.
- Errors in notification delivery are logged in `logs/calendar_sync.log`.

---

## Running the Tool Manually
1. **Activate your Python environment:**
   ```sh
   source .venv/bin/activate
   ```
2. **Run the sync tool:**
   ```sh
   python sync_outlook_caldav.py
   ```
   - The config file path `config.json` will be used by default, use `--config` to use another path.
   - By default, syncs today's events. Use `--date YYYY-MM-DD` to sync a specific date.

---


## What to Expect
- **Outlook will launch and switch to calendar view automatically.**
- The tool will take a screenshot, run OCR, parse events, and upload them to your CalDAV server.
- **Only future events (events that haven't ended yet) in the target CalDAV calendar will be deleted before new events are created.**
   - This ensures no duplicates while preserving historical calendar data.
   - Past events remain untouched and are not affected by the sync.
- **Log output:**
   - Logs are written to `logs/calendar_sync.log` (and printed to the console)
   - Look for lines like:
      - `INFO - Starting Outlook to CalDAV synchronization.`
      - `INFO - Configuration loaded successfully.`
      - `INFO - Launching Outlook and navigating to calendar...`
      - `INFO - Synchronization completed successfully.`
   - **Errors** will be logged as `ERROR` or `WARNING` lines

---


## Troubleshooting & Tips
- **No events appear on CalDAV?**
   - Check the log file for errors (authentication, network, OCR failures, etc.)
   - Ensure the CalDAV URL and credentials are correct
   - Make sure Outlook is open and accessible
- **OCR errors?**
   - Try increasing screen brightness or calendar font size
   - Check that Tesseract is installed and working
- **Automation errors?**
   - Ensure Terminal/Python has Accessibility permissions
- **Event Deletion & Idempotency:**
   - The tool deletes only future events (events that haven't ended yet) in the target calendar before uploading new ones. Past events are preserved.
   - This avoids duplicates while maintaining historical calendar data.
   - There is no incremental sync; all future events are replaced each run.

---

## Scheduling

On the PG&E Mac this tool is **run by the pgemac agent** (repo `beveradb/home-servers-config`,
`pgemac/agent/`, "Background tasks"), not by cron or launchd. The agent drives Outlook through the
Accessibility API, captures this week and next week, and calls this tool in parse-only mode:

```sh
AWS_PROFILE=PGE-LZCommonVPC-Dev-514712703977 .venv/bin/python sync_outlook_caldav.py \
    --config config.json --images w0.png w1.png --json-result result.json [--dry-run]
```

- `--images`: one Outlook Work Week **List-view** window capture per week. Captures of one scrolled
  week can be joined with `+` (`w0.png+w0_1.png`); they're stitched top to bottom. In this mode the
  tool doesn't launch Outlook or take screenshots, and there's **no OCR fallback**.
- Claude on Bedrock returns each capture's visible **date range** as well as its events. If any
  capture's range can't be read, nothing is deleted or created. Events outside their capture's range
  are dropped.
- **Deletes are limited** to future events whose start date (America/New_York) falls in one of those
  ranges. Struck-through or "Canceled:" rows are skipped.
- `--json-result` writes `{ok, created, deleted, per_image, ranges, error}`. The exit code is 0 when
  `ok`, otherwise 1.
- The `aws sso login` that runs when credentials have expired times out after 120 s.

**Events mode (since 2026-12-11, the agent's main path).** The agent reads Outlook through the
Accessibility API instead and hands over exact events, including each meeting's body and Teams join link:

```sh
.venv/bin/python sync_outlook_caldav.py --config config.json --events events.json \
    --expect-weeks 2026-12-07 2026-12-14 --json-result result.json [--compare-images w0.png w1.png] [--dry-run]
```

- `events.json`: `{"weeks": [{"range": ["YYYY-MM-DD", "YYYY-MM-DD"], "events": [{"title", "start", "end",
  "all_day", "cancelled", "description", "url", "location"}]}]}`. Times are naive America/New_York ISO; all-day
  events run midnight to the exclusive end midnight. Unknown keys are ignored.
- It shares the images mode's safety rails (proven ranges, upload first, deletes only future events inside the
  ranges). Cancelled events aren't written, so an old copy is deleted.
- Each event's `DESCRIPTION` is "Join Teams meeting: <url>", a blank line, then the body; `URL` is the join link.
  iCalendar is built with the `icalendar` library (escaping and folding).
- Events whose CalDAV copy already matches (summary, times, description, URL) aren't PUT again.
- `--compare-images` (shadow check): also reads those captures with Bedrock and adds
  `diff: {only_events, only_images, time_mismatch, details}` to the result. It never changes what's written; an
  extraction failure becomes `diff: {error}`.
- The result gains `unchanged`, `cancelled` and `source` (`events` | `images`).

The old `scripts/` cron/launchd examples remain for other setups; see `scripts/README.md`.

---

## Support & Contributions
- See `quickstart.md` and `specs/002-synchronise-outlook-work/` for more details and advanced usage.
- Issues and PRs welcome!
