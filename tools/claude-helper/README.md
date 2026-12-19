# Wally Claude helper

Lets Wally use the Claude Code that is already installed and signed in on your server, so AI
help works on a Claude plan with no API key. Wally never sees your Claude login.

How it works: the helper asks Wally "any job?" every few seconds (nothing connects to the
helper), runs `claude -p` with the job's prompt, and posts the JSON answer back. One file,
Python standard library only.

## What each run is allowed to do

- The prompt goes on standard input. Row text is data, never part of the command line.
- No built-in tools (`--tools ""`), no MCP servers (`--strict-mcp-config` with an empty list),
  and `--permission-mode dontAsk`, so nothing can be approved. Saved sessions and slash commands
  (including built-in skills, which safe mode does not cover) are off.
- `--restricted` ignores your Claude settings files (no hooks, no `apiKeyHelper`, no `env` block) and
  `--safe-mode` turns off CLAUDE.md, plugins, skills and custom commands. Your own settings are never edited.
- It runs in a fresh empty folder under `~/.cache/wally-claude-helper` (not the shared `/tmp`), with a time
  limit. Cancelling in Wally, the time limit, Ctrl+C and `systemctl stop` all stop Claude and anything it started.
- Before each job the helper runs `claude auth status` and goes on only for a claude.ai plan login (`authMethod` `claude.ai`) or a
  plan token (`oauth_token`). If the plan login has expired, Claude Code could otherwise fall back to another saved login
  that is billed separately. The output holds account details, so only two fields are read and nothing is
  logged. Anything else is reported to Wally as "signed out".
- Claude only receives an allowlist of environment variables (home, path, language, proxy and certificate
  settings, `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN`). Any API key variable is left out, otherwise Claude
  Code would bill the key instead of your plan. `--bare` is not used because it ignores the plan login.
  Note that proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`) are passed on to Claude Code, and a
  proxy address can contain a username and password. Keep them out of the helper's environment unless you need them.
- Every run uses `--model haiku --effort high`. To change that, set `CLAUDE_MODEL` and `CLAUDE_EFFORT` (low, medium, high,
  xhigh or max) in the helper's `.env`; a value that does not look right is ignored and the default is used.
- At start, and whenever Claude Code's version changes, the helper checks that `claude --help` defines every
  option above, and refuses to run if one is missing.
- It refuses to run as root.

## Set up

1. Make a token: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`
2. In Wally's `.env`, set `WALLY_AI_PROVIDER=claude-code`, `WALLY_AI_HELPER_TOKEN=<token>`
   and `WALLY_AI_PEOPLE=<names allowed to use it>`. Sign-in must be turned on in Wally.
3. Copy `.env.example` to `.env` in this folder (`chmod 600 .env`) and set `WALLY_HELPER_URL`
   and the same token. This file is git-ignored; never commit it.
4. If `claude` is not on the service's PATH, set `CLAUDE_BIN` in `.env` to its full path (`which claude`).
5. Sign in once (below), then try it: `python3 claude_helper.py`, or install the service from
   `wally-claude-helper.service.example`.

### One-time sign-in, in a configuration folder of its own

The example service gives the helper its own Claude Code configuration folder, through `CLAUDE_CONFIG_DIR`.
Per Claude Code's documentation, that folder then holds the helper's settings, session history, plugins,
`.claude.json` and `.credentials.json`, with its own claude.ai login, so your normal `~/.claude` settings never
apply (and the service cannot even see them). The one thing the documentation says stays in `~/.claude` is
the log folder of `claude remote-control`, which the helper never uses. Claude Code also writes scratch files under
`/tmp/claude-<uid>`, which is the service's private `/tmp`.

Sign in once as the same user, with the same folder:

    sudo mkdir -p /var/lib/wally-claude-helper && sudo chown YOUR_USER: /var/lib/wally-claude-helper
    sudo -u YOUR_USER env HOME=/var/lib/wally-claude-helper CLAUDE_CONFIG_DIR=/var/lib/wally-claude-helper/claude claude auth login

Follow the prompts and sign in with your Claude plan account. (If you start the service first, systemd creates
the folder for you.) The login lasts a while but does expire; `claude auth status --text` shows when. Run the
same command again to renew it. Do not run `claude auth status` in a shared terminal or log: it prints account details.

## Messages you may see in Wally

- Helper not running: nothing polled Wally recently. Start the service.
- Signed out: the helper's own login ended. Sign in again with the one-time sign-in command above (the one with `CLAUDE_CONFIG_DIR`), not with a plain `claude` in your own terminal, which only renews your normal login.
- Limit reached (for example "You've hit your session limit"): your plan's usage limit. Try later. Rows already filled in stay.

## Protocol with Wally (all with `Authorization: Bearer <token>`)

| Request | Meaning |
|---|---|
| `GET /api/ai/helper/next` | Waits up to 25 s. 204 for no job, else `{"id","prompt","schema","timeout"}` |
| `POST /api/ai/helper/{id}/result` | `{"ok":true,"output":{...}}` or `{"ok":false,"error":"signed_out"\|"limit"\|"timeout"\|"failed"}` |
| `GET /api/ai/helper/{id}` | `{"cancelled":true\|false}`, checked every few seconds during a run |

When Wally is unavailable the helper retries with waits that grow up to a minute. Redirects are not followed.

## Tests

`python3 -m pytest tools/claude-helper` uses a fake `claude` program and a local fake Wally.
It never runs the real Claude Code.
