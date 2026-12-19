<div align="center">
<img src="web/assets/wally.png" alt="Wally Logo" width="80" height="80" />
<h1 align="center">Wally</h1>
</div>

<p align="center">
<a href="https://github.com/polius/Wally/actions/workflows/release.yml"><img src="https://github.com/polius/Wally/actions/workflows/release.yml/badge.svg" alt="Release"></a>&nbsp;<a href="https://github.com/polius/Wally/releases"><img alt="GitHub Release" src="https://img.shields.io/github/v/release/polius/Wally"></a>&nbsp;<a href="https://hub.docker.com/r/poliuscorp/wally"><img alt="Docker Pulls" src="https://img.shields.io/docker/pulls/poliuscorp/wally"></a>
</p>

<p align="center">
<b>Wally</b> is a lightweight, self-hosted money log for a household: what came in, where it went, and what's coming.
</p>

<p align="center">
  <img src="assets/dashboards-light.png?version=2.5" alt="Wally's Summary on a computer" width="73%" />
  &nbsp;
  <img src="assets/dashboards-light-mobile.png?version=2.5" alt="Wally's Summary on a phone" width="21%" />
</p>

## Features

- **Summary**: this month against last month, where the money went, what you kept each month and what's coming. Every number opens the transactions behind it.
- **Transactions**: search every month, filter and sort, a calendar, and bulk changes with Undo.
- **Recurring**: rent, subscriptions and salaries, added on their day. Price rises stand out.
- **Budget**: a limit for the month, a category or the year, and what's left of it as you spend, with the bills still to come counted in.
- **Accounts**: your bank, cash, cards and wallets, each with its balance. Pick the account on an expense or income, and move money between your own accounts as a transfer, which never counts as spending or income. Not available with encryption on.
- **Friends**: share a cost with friends and only your own share counts as spending. Wally keeps one running balance per friend, so you see who owes whom. A repayment is a transfer, never income, and can be linked to the expenses it settles, in full or in part. Costs a friend paid for you are kept too. The CSV export is not a backup: a shared cost comes back as your share only, and friends and repayments are not in it. Not available with encryption on.
- **Statements**: upload a bank or UPI statement (PDF with real text, CSV, XLSX or XLS, also with a password). Wally reads it into a scratch pad kept on the server, so a file uploaded on the phone can be corrected later on the PC. Nothing changes any figure until you add it. Rows already in Wally are recognised, so overlapping statements add nothing twice, and Undo takes a whole statement back. Banks are read by plugins (`api/services/statements/parsers`, see its README). You can save a statement's password: set `WALLY_FILE_KEY` (32 random bytes as base64, for example `python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"`) in `.env`. Only the encrypted value is kept in the database and in backups, so keep the key safe and apart from your backups. Not available with encryption on.
- **Details**: every transaction and transfer has a Wally code (such as `W-3F9A12C4`) and can carry bank or UPI references, a longer note, bills and photos, and links to related entries. Photos are shrunk on your phone before they are sent; PDF bills are kept as they are. Searching finds an entry by its code or any reference. Not available with encryption on.
- **AI help** (optional, off until you set it up): the "Fill in with AI" button on a statement fills in categories, names and notes of rows that need attention, marked so you can check them; "Suggest details" and "Find related" on an entry make suggestions you accept or dismiss, with Undo. AI never adds, deletes or changes anything on its own and never sets what is matched or skipped. Only the rows you ask about are sent, with numbers, ids and personal details hidden, and Settings › AI help shows an example of exactly what is sent. Choose a service in `.env` (`WALLY_AI_PROVIDER`: `claude-code`, `openai` or `anthropic`, with `WALLY_AI_URL`, `WALLY_AI_MODEL` and `WALLY_AI_API_KEY`; see `.env.example`). Keys are read from the environment only. `claude-code` runs through the helper in `tools/claude-helper` (its README tells how), needs sign-in, and only for the people named in `WALLY_AI_PEOPLE`. Not available with encryption on.
- **MCP and the phone**: set `WALLY_MCP_TOKEN` in `.env` and Wally answers MCP at `/api/mcp` (a small hand-written JSON-RPC endpoint, no SDK) with seven tools: list statements, get rows, search entries, list open expenses, list names, fill rows and suggest changes. Add it to Claude Code (the options are those of `claude mcp add --help`) with the token read from your environment, so it is kept in your own Claude settings and never in a file of the repository, for example `claude mcp add --transport http wally https://your-wally/api/mcp --header "Authorization: Bearer $WALLY_MCP_TOKEN"`. From the Claude app on a phone you can reach the same Claude Code session with Remote Control. Like the buttons, it never adds or deletes anything.
- **A household**: each person's own spending, and shared costs split evenly, by income or by hand.
- **Month in review**: a recap of last month, ready on the 1st.
- **End-to-end encryption**, on by default with a password: whoever runs the server can't read your data.
- **On your phone**: installs on the home screen and opens full screen. Light and dark, 13 languages.

Wally never connects to a bank: you add what you spend.

## Quick Demo

Want to try Wally quickly? Run this command to start a demo instance with sample data:

```bash
docker run --rm -e DEMO=true -p 80:80 poliuscorp/wally
```

Then open [http://localhost](http://localhost) in your browser.

> **Note:** This runs in demo mode with pre-loaded data. Your changes won't persist after stopping the container. For a permanent installation, see below.

## Installation

Wally keeps its database in the folder you mount at `/wally/data`, so your data stays when the container restarts or is updated. Both examples use a `data` folder next to where you run them.

### Run with Docker CLI

```bash
docker run -d \
  --name wally \
  --restart unless-stopped \
  -p 80:80 \
  -v ./data:/wally/data \
  poliuscorp/wally
```

### Run with Docker Compose

```yaml
services:
  wally:
    image: poliuscorp/wally
    container_name: wally
    restart: unless-stopped
    ports:
      - "80:80"
    volumes:
      - ./data:/wally/data
```

Then open [http://localhost](http://localhost).

### Time zone

Wally counts its days in the household's time zone, and until you set one that is UTC. A recurring charge is added when the server's day changes, so on a UTC server it appears at 5:30 in India, not at midnight, and "today" and the start of each month follow the same clock. Set it in Settings, Region, Time zone, or give the container a `TZ` variable (for example `-e TZ=Asia/Kolkata`, or `environment: - TZ=Asia/Kolkata` in Compose). Settings wins when both are set.

### Updating

Some updates change the database. Before the first one that adds accounts (2.5.6), Wally copies it to `data/backups/pre-accounts-<date>.db`. If the disk is full while it does that, Wally does not start until there is space. This is on purpose: it never changes your data without a copy it has checked.

### Full backup and restore

The nightly backup holds the database only. Bills and photos live in the `attachments` folder of the data folder, so to keep them too, use Settings, Import and export, Full backup: one ZIP with a consistent copy of the database and every attachment. Wally removes the bills of a deleted transaction 30 days after you delete it, so Undo and old backups still find them.

To restore a full backup: stop Wally, unzip the ZIP into the data folder (so that `wally.db` and `attachments/` sit there, replacing what is there), then start Wally.

## Video

<p align="center">
  <a href="https://pol.alzina.dev/videos/wally.mp4">
    <img src="assets/video-poster.png?version=2.5"
      alt="Watch the Wally video — a one-minute tour: adding on a phone, the Summary, search, recurring, a budget, a shared household, encryption and self-hosting">
  </a>
</p>
