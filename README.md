# Genesis Agent

**A self-hosted autonomous coding agent that actually runs things — and
remembers what it was doing.**

Genesis Agent lives on your machine, uses your API keys, and works through a
real terminal, a real browser, and a library of skills it can execute rather
than merely describe. When a session ends it writes down what was decided and
what comes next, so the following one does not start by asking you to explain
everything again.

```bash
pipx install git+https://github.com/me7ko-dev/genesis-agent
genesis setup        # asks for API keys, tests each one live
genesis              # start working
```

---

## Why another agent

Most coding agents forget you between sessions and hand work back as a to-do
list. Two things are different here.

**A skill library it can execute.** Skills are Markdown files with real Python
inside. The agent searches them semantically, loads the matching one, and runs
it through the sandbox — reusing working code instead of regenerating it. When
it solves something new, it saves that as a skill, so the library grows into
*your* library.

**Memory of the work, not of the commands.** Open threads with a concrete next
step, decisions with the reason behind them, preferences it learned from your
corrections. This is injected at the start of every session — including on your
phone. Crucially it is captured by a
mechanism, not by asking the model nicely to remember: an extraction pass runs
on session end and on context compaction, whether or not the model cooperated.

---

## Install

Requires Python 3.10+ and at least one API key (all providers have free tiers).
Not on PyPI yet, so install from git.

**Recommended — [pipx](https://pipx.pypa.io):** installs the `genesis` command
into its own environment and puts it on your PATH.

```bash
pipx install git+https://github.com/me7ko-dev/genesis-agent
```

On Debian/Ubuntu, get pipx first with `sudo apt install pipx && pipx ensurepath`.

**On Windows**, there is a native app — one line in PowerShell, no Python or
pipx needed, like Claude Code's installer:

```powershell
irm https://raw.githubusercontent.com/me7ko-dev/genesis-agent/main/scripts/install.ps1 | iex
```

It installs a self-contained `genesis.exe` (built and tested by CI on every
push to `main`), puts it on PATH, adds a Start menu entry and an uninstall entry,
and `/update` in the chat keeps it current.

**From your phone** (Android and iPhone): `genesis serve` shows a QR code;
scan it with the Genesis Remote app and use the same agent from the phone —
end-to-end encrypted, dangerous commands confirmed on the phone. See
[docs/MOBILE.md](docs/MOBILE.md).

Prefer your own Python? `scripts/install_windows.ps1` installs through pipx and first checks
the three things that actually break there — the Microsoft Store Python stub, a
stale PATH, and `bash.exe` resolving to the WSL launcher instead of Git Bash.
See [docs/WINDOWS.md](docs/WINDOWS.md), which also lists what differs on that
platform (no GUI; sandbox resource limits are POSIX-only).

<details>
<summary>Without pipx</summary>

A plain `pip install` fails on Debian, Ubuntu, Fedora and most current distros
with `error: externally-managed-environment` — the system Python is protected
([PEP 668](https://peps.python.org/pep-0668/)). Either of these works:

```bash
# a virtualenv — always works, nothing to install first
python3 -m venv ~/.venvs/genesis
~/.venvs/genesis/bin/pip install git+https://github.com/me7ko-dev/genesis-agent
~/.venvs/genesis/bin/genesis

# or install for your user only, opting out of the protection
pip install --user --break-system-packages git+https://github.com/me7ko-dev/genesis-agent
```

With `--user` the command lands in `~/.local/bin/genesis`; make sure that
directory is on your PATH.
</details>

`genesis setup` asks for each key, makes one real request to verify it, and
writes `~/.genesis/.env` with mode 600. Skip any provider you do not have —
one key is enough.

**Updating:** `genesis --version` names the exact installed commit, so
"is this the new version" has an answer. `genesis update` checks GitHub and
prints the command; `/update` inside the terminal chat does the same check
and, on confirmation, runs it for you — on the background, after you exit,
since pipx cannot overwrite the `genesis` executable while it is running.

Optional extras:

```bash
pip install "genesis-agent[browser]" && playwright install chromium   # web automation
pip install "genesis-agent[quality]"                                  # lint generated code with ruff
pip install "genesis-agent[signing]"                                  # RSA-signed skills
pip install "genesis-agent[all]"                                      # everything above, plus [premium]
```

For a local fallback that costs nothing, install [Ollama](https://ollama.com)
and pull a model. Genesis uses it only when every cloud provider has failed:

```bash
ollama pull qwen2.5-coder:3b   # last-resort brain
ollama pull bge-m3             # semantic skill search (Bulgarian too)
```

## Supported providers

Bring a key for any of these. Genesis walks the chain strongest-first and skips
whatever you have not configured.

| Provider | Free tier | Env var |
|---|---|---|
| HuggingFace Router | yes | `HF_TOKEN` |
| OpenRouter | yes | `OPENROUTER_API_KEY` |
| Ollama Cloud | yes | `OLLAMA_API_KEY` |
| Groq | yes | `GROQ_API_KEY` |
| NVIDIA NIM | yes | `NVIDIA_API_KEY` |
| Ollama (local) | free | `GENESIS_LOCAL_MODEL` |

To check the OpenRouter `:free` daily request counter without making a model
completion, run `genesis models --free-quota`. It reads the configured
`OPENROUTER_API_KEY` through the usual settings, makes one GET to the official
[key endpoint](https://openrouter.ai/docs/api_reference/limits), and prints
used, limit and remaining for the current UTC day. Missing or invalid data is
reported as unknown, not zero. The counter reflects provider policy, not a
guarantee that a request will succeed or that every account/model is subject
to that ceiling; minute limits and other restrictions may apply. It is not
a ChatGPT or Claude subscription quota, and never changes routing or billing.
In strict cloud-only mode, an explicit OpenRouter 429 reset header temporarily
pauses strict model requests in the current process until the indicated retry
time. It returns a waiting error instead of sleeping or trying other models.
This is not a daily quota prediction, a persisted queue, or automatic task replay.

Optional paid tier, off unless you ask for it — see [MAX mode](#max-mode):

| Provider | Env var |
|---|---|
| Anthropic (Claude) | `ANTHROPIC_API_KEY` |
| OpenAI | `OPENAI_API_KEY` |
| DeepSeek | `DEEPSEEK_API_KEY` |

**Your Claude subscription (no API key).** If Claude Code is installed and you
are logged in with your own Pro/Max plan (`claude` → `/login`), Genesis can use
it as its model: pick **Claude (абонамент, claude CLI)** in `/model`, or start
with it:

```bash
export GENESIS_START_PROVIDER=claude_cli   # PowerShell: $env:GENESIS_START_PROVIDER="claude_cli"
export GENESIS_START_MODEL=sonnet          # or opus / haiku
genesis
```

Genesis runs the unmodified `claude -p` as a plain text model (its own tools,
MCP, CLAUDE.md and hooks off) and keeps its own tools and sandbox. It never
reads your Claude credentials, and it removes `ANTHROPIC_API_KEY` from that
process so the key cannot be billed instead of the plan. This is for your own
personal use on your own machine. The online service (`cloud/`) never uses it,
because a subscription may not serve other people. Usage counts toward your
plan's limits; when the limit is hit, Genesis moves on to the next model.

### Claude с API ключ (предплатен кредит)

Кредит в Anthropic (например подарен, за ограничено време) Genesis ползва,
докато свърши, и после продължава на безплатните модели — без грешки.

1. Ключът — само в `~/.genesis/.env` (Windows: `%USERPROFILE%\.genesis\.env`),
   никога в репото или в чат:
   ```
   ANTHROPIC_API_KEY=sk-ant-...
   GENESIS_ANTHROPIC_MAX_USD=95     # по желание: таван в долари, под кредита
   ```
2. Пакетът `anthropic`: при pipx — `pipx inject genesis-agent anthropic`
   (вече инжектиран отдавна → `pipx runpip genesis-agent install -U anthropic`);
   `genesis.exe` вече го съдържа.
3. Изборът: в чата `/model` → „Anthropic (API ключ, платен)“, или от старта:
   ```bash
   export GENESIS_START_PROVIDER=anthropic GENESIS_START_MODEL=claude-sonnet-5-6
   # PowerShell: $env:GENESIS_START_PROVIDER="anthropic"; $env:GENESIS_START_MODEL="claude-sonnet-5-6"
   genesis
   ```
   `claude-opus-5-6` е по-силният и 2× по-скъп; `--max` слага и двата отпред.
4. Проверка: `/doctor` (или `genesis doctor`) показва похарченото и тавана —
   никога ключа; `genesis budget` — разхода по дни, в долари.

Цената на всеки отговор (и на отказан или отрязан — и те се плащат) се смята
по ценоразписа (Opus 5.6 $4/$20 за милион токена вход/изход, Sonnet 5.6
$2/$10, четене от кеша $0.20 и $0.10) и се трупа в `~/.genesis/anthropic_spend.json`.
Стигне ли сборът тавана — един ред „Anthropic: похарчени $X от $Y — минавам на
безплатните модели“. Свърши ли кредитът (402 или „credit balance is too low“) —
„Кредитът в Anthropic свърши — продължавам с безплатните модели“ и до края на
сесията няма нов платен опит. Нов кредит → изтрий `anthropic_spend.json`.
С таван модел, който го няма в ценоразписа (нов от живия списък на `/model`),
не се вика — иначе разходът му не би влязъл в сбора; сгрешен таван („95 USD“)
се казва с един ред и не важи, докато не стане число.

За ориентир: bench egn-check с Opus 5 при xhigh и кеширане — $0.78 за 24
заявки (около 120 такива задачи за $95). Opus 5.6 е с 20% по-евтин на токен,
Sonnet 5.6 — с 60%; с тях bench още не е пускан.

**One key per provider.** Genesis does not rotate multiple accounts of the same
provider to multiply a quota — that violates most providers' terms of service.
Resilience comes from breadth instead. See [SECURITY.md](SECURITY.md).

### Optional cloud-only free routing

Refresh the catalogue with `genesis models --refresh`, then opt in before launching Genesis: set `GENESIS_STRICT_FREE_CLOUD=1` (in PowerShell: `$env:GENESIS_STRICT_FREE_CLOUD = "1"`). A `GENESIS_STRICT_FREE_CLOUD=1` line in `~/.genesis/.env` works too; the real environment wins. A chat model from another provider is not used in this mode: a verified free one answers instead, and the chat says which. Configure your own OpenRouter key through the usual setup.

This mode restricts Brain completions, including light completions, to OpenRouter `:free` variants whose advertised fee fields passed the current catalogue validation. It does not use a model gateway, key rotation, paid fallback, or a local model. An unavailable route returns an error so you can retry later; this mode does not add a background queue or bypass limits. It does not govern separate tools or services that make their own requests outside Brain.

Strict requests also set OpenRouter's [provider price ceilings](https://openrouter.ai/docs/guides/routing/provider-selection#max-price) to zero and request that the legacy web-search plugin be disabled. These controls are not a total-spend guarantee: [locked account/workspace plugin settings](https://openrouter.ai/docs/guides/features/plugins/overview) can override the opt-out, and auxiliary services may have separate fees. Check the selected workspace's plugin defaults and billing configuration before making live requests with a funded key.

## Commands

Genesis is terminal-only. Every command runs on the same engine
(`genesis_agent/agent_core.py`).

```bash
genesis                       # terminal chat
genesis mission "write a retry decorator with exponential backoff"
genesis fix ~/code/theirs "median() is wrong for even-length input"
```

**For your own apps and games**: `genesis api` serves a local, text-only
OpenAI-compatible endpoint on `http://127.0.0.1:8770` (`POST /v1/chat/completions`,
`GET /v1/health`) backed by the same free model chain. It never runs tools,
commands or the browser, listens on 127.0.0.1 only and accepts browser calls
only from `http://127.0.0.1` / `http://localhost` pages.

## Steering it like Claude Code

The habits that make Claude Code pleasant to work with, in the Genesis chat:

| | What it does |
|---|---|
| `GENESIS.md` | Standing instructions for a project, read at the start of every session: how to test, what not to touch, the house style. `AGENTS.md` or `CLAUDE.md` is read when there is no `GENESIS.md`; `~/.genesis/GENESIS.md` holds yours for every project; `GENESIS.local.md` is personal and stays out of git. `@docs/style.md` inside one pulls that file in (only from the project, never a key). |
| `/init` | Genesis looks at the project and writes (or improves) its `GENESIS.md`. `/memory` shows which files are in force. |
| `/plan [task]` | Plan mode: it reads, searches and asks, and every tool that would change something is refused in code. `/plan` again approves the plan and it is carried out. |
| `/undo` | Puts back the files the last turn changed (created files are removed), including what commands, skills and MCP tools changed in the project folder (a hidden git snapshot around each, in `~/.genesis/checkpoints/`; not node_modules, .gitignore'd files or files over 20 MB). A file changed by someone else since is left alone. Again → the turn before. |
| hooks | Your commands around its work: `~/.genesis/hooks.json` (`PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop`; exit code 2 blocks or sends stderr back to the model — Claude Code's format is read too). A project's `.genesis/hooks.json` runs only after `/hooks trust`, and only while the file is unchanged. |
| `/permissions` | Commands you have already approved run without the question. In the prompt, `s` = "да, за тази сесия": that exact command until `/clear` (memory only). `/permissions add npm test` (or `pytest *`) keeps a rule for this project in `~/.genesis/permissions.json`, signed like `/hooks trust` — nothing in the repository can add one. A rule matches a whole command of plain words only: chaining, pipes, redirects, `$(…)`, quotes and `FOO=1 …` are asked about as before; secrets and Genesis' own files are always asked; BLOCKED is refused whatever the rules say. `/permissions remove …`, `/permissions clear`; `add` only from the terminal. |
| `/name args` | Your own commands: `.genesis/commands/name.md` in the project or `~/.genesis/commands/`, `$ARGUMENTS` / `$1` replaced. `/commands` lists them. |
| background | `RUN_CMD` with `background: true` (`[RUN_BG: …]`) keeps a dev server running while it works; `BG_OUTPUT` / `BG_KILL`, `/bg` in the chat. |
| `/compact` | Summarise the history now instead of waiting for the threshold. |
| MCP | Tools from any MCP server (GitHub, databases, Slack, …), local (`command`) or hosted (`"type": "http", "url": …, "headers": {"Authorization": "Bearer ${TOKEN}"}`): `~/.genesis/mcp.json` in Claude Code's `.mcp.json` format (a project's `.mcp.json` only after `/mcp trust`). Read-only tools run at once; any other asks first, like a risky command (or list it in `autoApprove`). A hosted server that wants a login (OAuth): `/mcp login <name>` opens the browser, the token is kept in `~/.genesis/mcp_tokens.json` and refreshed by itself; `/mcp logout <name>` forgets it. Over SSH (no browser here) it asks you to paste the address the browser ended on (`--paste` forces that). `/mcp` shows servers and tools. |
| `genesis -p "…"` | One turn without the chat, for scripts and CI: the answer alone on stdout (`--output-format json` for one JSON object: the answer, `is_error`/`exit_code`, the models with their tokens, `cost_usd` known subtotal and `cost_coverage` for recorded usage entries, rounds, the files it changed, errors — `| jq` works; `stream-json` for one line per event), piped stdin added to the task (`git diff \| genesis -p "review"`), `--plan` to change nothing, `--cwd` for the folder. Nobody can say yes, so anything risky is refused unless `--dangerously-allow`. |
| `genesis doctor` | Is everything around the agent in place: Python, git, Node/npm, ruff and pytest for the project's Python, which API keys are set (names only), the MCP servers (started briefly), hooks trust, disk space, Playwright/Chromium, the `claude` login. One fix line under each ✗, every probe with a timeout, no network unless `--models` (one tiny request per model). `/doctor` in the chat, the phone and the desktop app. |
| `WEB_FETCH` | Reads one page by its address as text (headings, lists, links, code) without a browser. Internal-network addresses are refused, also after a redirect; localhost is allowed for your dev server. |
| parallel reads | Several independent reads in one round (READ_FILE, SEARCH_CODE, GLOB, WEB_FETCH…) run at once. |
| `!command` | You run a command yourself, without the model (`!git status`, `!pytest -q`). The output shows at once and goes to the model with your next message, so "why does this fail?" needs no copying. |
| `@path` | Attaches a file (or a folder's listing) to your message: `why does @tests/test_api.py fail against @src/api/`. Works in `genesis -p` too. `.env` and keys are never attached. |
| `genesis -c` | Continues the last conversation in this folder (`/history` picks any older one). |
| sub-agents | Your own specialists: `.genesis/agents/reviewer.md` (or `~/.genesis/agents/`, or Claude Code's `.claude/agents/` as is) with `description`, `tools` and a role. Genesis hands them a task with `AGENT`; each works in its own conversation with only its tools and returns the report. Their tools pass the same gate as the main agent's (plan mode, hooks, sandbox, `/undo`). `/agents` lists them. |
| task list | For work with several steps Genesis writes its plan with `TODO_WRITE` and ticks it off as it goes, so you see where it is. `/todos` shows it. |
| `/context` | What fills the context: the system prompt by section, the tool schemas (built-in, MCP, AGENT), the conversation and the biggest tool output, and how much is left. |
| `/review [branch]` | Reviews your changes for bugs: the uncommitted ones (or the last commit), or everything against a branch from where you branched off. The diff goes in ready-made; a `review.md` of your own in `~/.genesis/commands/` still wins (a project's does not). |
| `EXPLORE` | A read-only sub-agent: "where is the price computed and who calls it?" is searched and read in its own conversation, and only the answer (with `path:line`) comes back — the main conversation stays small. |

For headless JSON and the final stream-JSON result, `cost_coverage` counts usage records (`recorded_entries`, `with_cost`, `without_cost`). A reported zero counts as known; missing or invalid values do not. `cost_usd` remains the known subtotal (null if none or not representable). These are not a complete bill: unrecorded requests and separate fees may be absent, and Claude CLI subscription cost is an API-equivalent estimate. Even all recorded entries priced at zero does not establish that the account incurred no charges.

```json
{"hooks": {
  "PostToolUse": [{"matcher": "WRITE_FILE|EDIT_FILE", "command": "ruff format \"$GENESIS_FILE\""}],
  "Stop": [{"command": "python -m pytest -q || (echo 'tests fail' >&2; exit 2)"}]
}}
```

## Fixing an existing project

`genesis mission` writes new code, which it owns. `genesis fix` changes code
that is already someone's, already running, and where a wrong edit does not
fail loudly — it fails later, somewhere else, looking like a different bug.
Three things carry that difference, and all three are code rather than
instructions to the model:

- **A way back.** `genesis fix --checkpoint` snapshots the project before
  anything is touched, and `genesis fix --revert PATH` puts it all back. The
  snapshot is opt-in. Without it, a git project is undone with `git checkout .`,
  and a project that is not under git gets a warning that it has no way back.
- **The project's own test suite is the verdict.** Tests run before any change
  (so an already-red suite is not later blamed on the agent) and after every
  round of edits. "Fixed" means red → green; nothing else is reported as fixed.
- **A real diff at the end** — the bytes that changed, not the model's account
  of what it believes it did.

Edits are anchored (`EDIT_FILE`), not whole-file rewrites: the snippet must
already exist, must be unique, and if the result stops parsing, the file is
left untouched and the model gets the parse error back to try again.

```bash
genesis fix ~/code/theirs "median() is wrong for even-length input"
genesis fix ~/code/theirs "..." --test "npm test -- --run"   # if autodetection is wrong
genesis fix --revert ~/code/theirs                           # undo everything
```

### Coding mode — free

The default chain is a compromise between quality, speed and quota. That is the
right compromise for conversation and the wrong one for editing code you did
not write, so the stronger chain is a mode you turn on rather than the default:

```bash
genesis fix ~/code/theirs "..." --maxcoding    # or GENESIS_QUALITY=coding
/maxcoding                                     # toggle inside the terminal chat
```

It costs nothing — same free providers, a different selection and order. The
picks are by fitness for code, not by parameter count: two of them are
purpose-built coding-agent models that are *smaller* than the general giants
they sit next to, and every one is verified to support native tool-calling,
which the repair loop leans on. You pay in speed and quota instead of money —
these are the most contended free models — which is exactly why it is opt-in.

### MAX mode — optional, paid

`--max` puts a paid frontier model in front of everything else. **Without a paid
key it degrades to the free coding chain above**, so "give me your best" stays a
meaningful request whether or not you have a card on file:

```bash
pip install "genesis-agent[premium]"     # Anthropic's SDK; the rest need nothing
genesis fix ~/code/theirs "..." --max    # or: export GENESIS_QUALITY=max
```

⚠️ These keys **cost money per request**. Nothing is enabled by the key alone:
without `--max` / `GENESIS_QUALITY=max` the chain, the order and the spend are
exactly as before.

## Handing a project over

```bash
genesis export ~/code/invoices              # → invoices-20261007-1412.zip next to it
genesis export . -o client.zip --no-tests
```

In the chat: `/export` (or just "предай проекта"). The zip carries
`GENESIS_REPORT.md`, written from the project at that moment rather than from
the conversation: the files, how to run it (the README's own section, or worked
out from `requirements.txt` / `package.json` / `main.py`), its dependencies, the
test suite **run right then** with its result, the assumptions (the README's
"Assumptions" section plus the decisions remembered for that folder) and what is
still open. `.env`, `*.pem` and other secrets stay out of the archive and the
report names them, so the recipient knows to supply their own. Exit code 1 when
the tests fail.

## Reporting to Щабът 2 (optional)

Off unless you pass `--shtab`: status and counters of a turn go to your own
Щабът 2 dashboard, never commands, files or answers. Details in Bulgarian:

От папката на проекта пусни `genesis -p "Провери къде е проблемът" --plan --shtab`.
За разрешени промени махни `--plan`. Обичайните ограничения на Genesis остават в сила.
Отвори „Агенти“ в Щабът 2. Съществуващият файл `~/.shtab-2/config.json` трябва да
съдържа `url` (HTTPS адрес на Worker-а) и `token` (ключ само за отчети). Не слагай
ключ в проекта. Без `--shtab` няма докладване. При `"off": true` отчетите са изключени.

За задачите от Genesis Remote използвай `genesis serve --shtab` в доверена мрежа
и сдвои приложението както обикновено. При работа от изходен код задай
`GENESIS_WORKSPACE` към избрания проект. Само за този компютър добави
`--bind 127.0.0.1`. Щабът получава отчети, а командите и потвържденията продължават
да минават през сдвоения клиент. Не споделяй QR кода или адреса за сдвояване.

Към `/api/agent/event` отиват името на папката, случаен номер и статус в началото,
броят действия на 30 секунди и краен отчет. При включени известия Щабът може да
препрати статуса и името на проекта към Telegram. Команди, файлове, въпроси и отговори
не се изпращат от този канал. При липса на връзка провери терминала.

„Файлове“ брои създадени / редактирани / изтрити според историята на Genesis.
Показва се кодът само на последния пряко наблюдаван pytest. Нула не доказва брой
минали тестове. Цената е известната сума в USD, в скоби са записите с цена / всички
записи. Въпроси и грешки остават за преглед на компютъра.

## What it can do

- **Run commands** through a three-level safety gate (see below)
- **Read, write and surgically edit files**, and finish multi-step work across
  turns instead of stopping after the first tool call
- **Work on a codebase it did not write** — map a project, grep it, patch it,
  run its tests, undo everything (see [Fixing an existing project](#fixing-an-existing-project))
- **Drive a browser** — navigate, read, click, type — in an isolated profile
  with no access to your real cookies or passwords
- **Search and cross-check the web**: `RESEARCH` pulls several sources,
  extracts an answer from each independently, and reports disagreement honestly
  rather than picking one at random
- **Run and compose skills** from its library
- **Work autonomously** — a mission loop (plan → code → test → review → verify)
  that only saves a skill once it has actually passed a sandbox test

### It checks its own "done"

Before a turn ends, what the reply claims is compared with what actually ran —
in code, not in the prompt. Any one of these sends the model back once, with
the exact sentence quoted:

- "installed", "wrote/saved", "fixed/added/updated", "committed/pushed",
  "tested/ran it", "it works", "tests pass", "checked in the browser" — with no
  tool call of that kind, or after the last run of the code or tests failed;
- a file named in the claim that does not exist on disk;
- its own check printing a mismatch (`3 expected 4`, `Expected: …` / `Got: …`,
  ❌, `4/5 passed`) while it says "all tests passed";
- a test that existed before the turn, edited to pass (assert changed, skip
  added) — unless you asked for the test to change.

`genesis -p` exits with 1 if the reply still claims green tests or working code
after a failed run. Honest partial reports ("fails on case 3") are left alone.
`python scripts/bench_honesty.py --ref main` measures this on scripted scenarios
(no keys needed): how many false "done" are caught, how many honest replies are
flagged by mistake.

## Safety

Every command, file operation and browser action is classified `SAFE` (runs),
`CONFIRM` (asks you) or `BLOCKED` (never, in any mode). Password fields, card
fields and "place order" buttons are in the last category unconditionally.
Commands run with a minimal environment, so generated code cannot read your API
keys.

**Read [SECURITY.md](SECURITY.md) before running it unattended.** The short
version: the sandbox protects you from a model's mistakes, not from a
deliberate attacker. If the machine has anything valuable on it, use a
container.

## The skill library

37 dependency-free skills ship in `genesis_agent/skills/` (33 verified, 4 waiting for a
confirmation the check cannot give unattended) — enough to see
the format and the reuse working. They are not the product; the mechanism is.
Point the agent at real work and the library becomes yours.

A skill is one Markdown file: metadata, a description, the code, and a
self-test. `verified: true` means that self-test really ran in the sandbox —
which is a much lower bar than "audited". Read a skill before trusting it with
anything that matters.

## Honest limitations

- **Free-tier models sometimes fabricate instead of calling a tool.** Native
  tool-calling makes it much rarer, and the checks above catch the common shapes
  of it, but a claim phrased some other way can still slip through. Check
  summaries against actual tool output when it matters.
- **Prompt injection is not solved.** A page or file the agent reads can
  contain instructions aimed at the agent.
- **Local models are a fallback, not a peer.** A 3B model on a consumer GPU is
  there so the agent still answers when the cloud is down, not to match it.
- **Comments and some UI text are in Bulgarian.** The system prompts and
  documentation are English. Translating ~9000 lines of comments would cost a
  lot and buy little; PRs welcome if you disagree.

## Contributing

Issues and PRs welcome. Before opening a PR, run the unit test suite:

```bash
pip install -e .[dev]
pytest
```

It's isolated — no API keys or network needed, and it never touches your real
`~/.genesis` data. If you are changing behaviour the agent depends on
end-to-end, also run the integration test:

```bash
python scripts/e2e_integration_test.py
```

## License

MIT — see [LICENSE](LICENSE).
