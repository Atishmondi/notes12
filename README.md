# Note124

Note124 is a **personal knowledge capture and organization bot for Discord**.

> "I can throw anything useful at Note124 and trust that I'll be able to find it again."

Core loop: **Capture → Understand → Tag → Store → Rediscover**

Send it text, screenshots, or images. It saves a structured note (title,
summary, 2–5 tags, note type) while always preserving your original input,
makes everything searchable with semantic search, and sends you a concise
weekly digest of what you saved.

Principles: reliability over cleverness, one AI call per capture, never
hallucinate, never invent relationships between notes, degrade gracefully.

## Stack

- Python >= 3.12, [uv](https://docs.astral.sh/uv/), [discord.py](https://discordpy.readthedocs.io/) (slash commands)
- [google-genai](https://github.com/googleapis/python-genai) for understanding + embeddings (replaceable)
- SQLite for storage (one `notes` table + digest state + settings — no graph tables)
- [Pydantic v2](https://docs.pydantic.dev/) for AI output validation, [pytest](https://docs.pytest.org/), [Ruff](https://docs.astral.sh/ruff/)

## Project structure

```text
.
├── .env.example          # placeholder config (never commit real keys)
├── pyproject.toml        # metadata, deps, pytest config
├── src/note124/          # backend package
│   ├── __init__.py
│   ├── models.py         # NoteType, AIResult, tag normalization
│   ├── config.py         # env resolution (no secrets logged)
│   ├── store.py          # SQLite (notes/digest_state/user_settings, user-scoped)
│   ├── ai.py             # ONE structured Gemini call per capture
│   ├── embeddings.py     # embed_text + cosine similarity
│   ├── search.py         # vector-ranked search with LIKE fallback
│   ├── capture.py        # capture_text/capture_image orchestrator
│   ├── digest.py         # weekly digest builder (honest grouping only)
│   ├── scheduler.py      # due-check + no-duplicate state
│   ├── errors.py         # error codes + short user messages (details logged)
│   ├── startup.py        # startup validation (token/DB errors, AI-key warnings)
│   └── discord_bot.py    # /note slash group + DM/mention capture + digest loop
├── scripts/
│   ├── run_bot.sh        # loads .env, runs the bot
│   └── smoke.py          # capture → search → digest check (needs GEMINI_API_KEY)
└── tests/                # offline pytest suite (all AI/Discord faked)
```

Images are stored under `<db-parent>/images/<user>/<id>.ext` (next to the
SQLite file, not in the DB).

Architecture:

```text
Discord (DM/mention/!note → /note commands)
   ↓
Capture Handler (capture.py)
   ↓
AI Processing — one call: title + summary + tags + note_type (ai.py)
   ↓
Database — original content + AI metadata + embedding (store.py)
   ↓
Search — embedding → cosine rank → LIKE fallback (search.py)
   ↓
Weekly Digest — grouped by tag/type, DM'd on schedule (digest.py + scheduler.py)
```

## Setup

```bash
uv sync
export GEMINI_API_KEY="your-key-here"
export DISCORD_BOT_TOKEN="your-discord-bot-token-here"
# optional: export NOTE124_DB_PATH="data/note124.db"  (default)
# optional: export GEMINI_MODEL="gemini-3.6-flash" GEMINI_EMBED_MODEL="gemini-embedding-001"
```

The bot needs the **Message Content Intent** in the Discord Developer Portal.

Run:

```bash
uv run python -m note124.discord_bot
# or: scripts/run_bot.sh  (loads .env)
```

## Discord UX

Capture: DM the bot, @-mention it, or `!note <text>` (images attachable).
Confirmation is short: `✅ Saved` + title + tags + `/note view <id>`.

| Command | Purpose |
|---|---|
| `/note search <query> [limit] [tag] [type] [when]` | Semantic search; `limit` 1–10 (default 5); `tag` filter; `type`: note/idea/reference/question/task/study; `when`: anytime/today/this_week/this_month (UTC) |
| `/note tags` | Most-used tags with counts |
| `/note tag <tag>` | Notes under a tag |
| `/note retag <id> <tags>` | Replace a note's tags |
| `/note recent [limit]` | Your newest notes (1–10) |
| `/note view <id>` | Full note (Summary / Original / Transcribed text + image when present) |
| `/note delete <id>` | Delete your note (stored image file removed best-effort) |
| `/note digest` | This week's digest on demand |
| `/note settings …` | Show/update digest day, time, timezone, enable/disable |

Settings: `digest_day` 0=Monday..6=Sunday, `digest_time` HH:MM,
`timezone` IANA name. Due when the most recent scheduled slot passed since
the last send; unknown timezone falls back to UTC.

All replies to slash commands are ephemeral; every query is scoped to your
Discord user id — users can never see each other's notes.

## Behavior notes

- AI does one structured call per capture (title/summary/tags/note_type).
  Existing tags are passed in so tags stay reusable (max 5).
- The original input is always stored; AI metadata never replaces it.
- If AI fails: the original is still saved (`ai_ok=False`). If embeddings
  fail: the note stays searchable via keyword fallback. Success is only
  reported after a real DB row id exists.
- Search answers distinguish saved notes (`/note view` refs) from the
  one-line synthesis, which only restates retrieved summaries.
  Answers show Tags + Saved date; each query backfills up to 3 missing
  embeddings as a side effect (never breaks search).
  Ranking is unchanged: `score = cosine_similarity`, threshold 0.15, sorted
  desc; the baseline eval already ranks top-1 so no title/tag boosts were added.
  `when` presets (`anytime`/`today`/`this_week`/`this_month`) are pure UTC windows.
- `/note view` clearly separates `Summary (AI-generated)` / `Original`
  (verbatim) / `Transcribed text (AI-generated, not original)` (image notes only).
- Images: text is transcribed (`extracted_text`); if content can't be read
  confidently the note says so instead of hallucinating. Images are
  persisted to the filesystem (`<db-parent>/images/<user>/<id>.ext`);
  `/note view` attaches the file when present. Legacy `mime;Nbytes`
  references stay text-only.
- Capture warns on exact duplicates only (`Possible duplicate of #N`) —
  never blocks, merges, or deletes.
- `/note delete` removes the DB row and removes the stored image file
  best-effort (cleanup never breaks the reply).
- Digests group by shared tag/type only — never claims connections.
  Each item carries `(#id)` for `/note view` navigation.
  Scheduler state (`digest_state`) prevents duplicate sends. The scheduler
  honors `digest_day`/`digest_time`/`timezone`: due when the most recent
  scheduled slot passed since the last send; unknown timezone falls back
  to UTC.
- Startup validation: missing Discord token or unwritable DB directory
  prints to stderr and exits 2; missing Gemini key only warns (captures
  save without AI titles/tags, search is keyword-only).
- Error codes: CAPTURE/AI/EMBEDDING/DATABASE/DISCORD/SCHEDULER_ERROR.
  User messages stay short; details are logged with the code.

## Development

```bash
uv sync
uv run pytest            # 189 offline tests, no network
uvx ruff check src tests
uv run python scripts/smoke.py   # live capture → search → digest (needs key)
```

Privacy: `.env`, `*.db`, `/data/`, `/logs/` are git-ignored. Logs contain
durations/counts only — never keys, tokens, or note text.

## Legacy note

Versions ≤ 0.1.x extracted knowledge graphs (nodes/edges/relationships) from
notes. That architecture was removed in 0.2.0 for reliability. The old
dev-database backup (`data/note124-legacy-backup.db`) and exported viewer
JSON (`web/data/`) were deleted as part of the rebuild.
