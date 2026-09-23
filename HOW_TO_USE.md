# HOW TO USE Note124

A beginner-friendly guide. No experience needed. If you can send a chat
message, you can use Note124.

---

## 1. WHAT IS NOTE124?

Note124 is a small robot (a "bot") that lives inside Discord and remembers
things for you.

Why would you use it? Because during the day you run into useful things —
an idea, a screenshot, something you want to look up later — and then you
forget them. Note124 is the place you throw those things so you can find
them again.

The basic idea is four steps:

1. **You send something** — a message, an idea, a screenshot.
2. **Note124 understands it** — it writes a short title, a summary, and a
   few labels (called "tags").
3. **Note124 saves it** — your original message is always kept.
4. **You find it later** — you search in normal everyday language.

Think of it like a notebook that organizes itself.

---

## 2. BEFORE YOU START

Four things have to be true before Note124 works for you. Here they are in
plain English:

1. **The Discord bot must be running.** Note124 is a program someone runs
   on a computer. If it is not running, it cannot answer you — just like
   texting a friend whose phone is off. (How to start it is in section 3.)
2. **The bot needs an AI key (called a Gemini API key).** Note124 uses an
   AI service to write titles and summaries. Without this key, Note124
   still saves everything you send, but there will be no AI titles, no
   tags, and search will only match exact words instead of meanings.
3. **It needs a database file.** This is just a small file on the
   computer where your notes are stored. Note124 creates it automatically
   the first time it runs. You do not need to install any database
   software. Each person's notes are kept strictly separate — you can
   only ever see your own notes.
4. **Images are saved as files.** When you send a screenshot, Note124
   reads the text in it and also keeps a copy of the picture in a folder
   next to the database. You do not need to set anything up for this.

That is everything. There is nothing to install inside Discord itself.

---

## 3. HOW TO START NOTE124

Normally you set this up once with auto-start (see "Keeping Note124 Running Automatically on Mac" below) — you do not need to do these manual steps every time. The manual steps here are still useful for debugging. Here is what manual start means,
step by step.

**Words you will see, explained simply:**

- A **terminal** is a window where you type text commands to the computer.
- **`uv`** is a helper tool that runs the project. If typing `uv` gives
  an error, install it first (on a Mac: `brew install uv`).
- An **environment variable** is just a named setting you type before a
  command, like telling the program a password. It is only remembered
  for that one run.

**Step 1 — Open a terminal** and go to the project folder:

```bash
cd /Users/atishmondi/Developer/note124
```

Translation: "go into the Note124 folder."

**Step 2 — Tell the bot its two secrets**, then start it:

```bash
export GEMINI_API_KEY="paste-your-key-here"
export DISCORD_BOT_TOKEN="paste-your-bot-token-here"
uv run python -m note124.discord_bot
```

Translation, line by line:

- `export GEMINI_API_KEY=...` — "here is the AI key, so you can
  understand notes."
- `export DISCORD_BOT_TOKEN=...` — "here is your Discord login, so you
  can connect to Discord."
- `uv run python -m note124.discord_bot` — "start Note124."

**Step 3 — Check that it worked.** You should see lines like this:

```text
logging in using static token
Shard ID None has connected to Gateway
slash commands synced
```

Translation: "I am online and my commands are registered." You can now
open Discord and talk to the bot.

**Easier alternative:** if there is a `.env` file (a small text file
holding the two secrets so you don't have to retype them), you can
start the bot with:

```bash
scripts/run_bot.sh
```

Translation: "read the secrets from the file and start Note124." This is
the normal, recommended way if it has been set up.

**What the startup check does:** before connecting, Note124 verifies its
settings. If the Discord login is missing or the database folder cannot
be written, it prints an error and stops with exit code 2 (translation:
"something essential is broken, I refuse to run half-working"). If only
the AI key is missing, it warns you and keeps running in a limited mode:
notes are still saved, but without AI titles or tags.

---

## Keeping Note124 Running Automatically on Mac

**What this does and why:** without this, the bot only runs while your
terminal window is open — if you close the terminal or restart your Mac,
it goes offline and cannot answer in Discord. This setup makes your Mac
start the bot in the background and keep it running, so you do not have
to start it by hand every time.

**What is a LaunchAgent, in one sentence:** a LaunchAgent is Mac's
built-in way to start a program for you when you log in and keep it
running in the background.

This uses label `com.note124.bot` and creates the file
`~/Library/LaunchAgents/com.note124.bot.plist` from the included
template. Safe to re-run — installing again removes the old job first,
so you never get duplicates.

**Step 1 — Open a terminal** and go to the project folder:

```bash
cd /Users/atishmondi/Developer/note124
```

**Step 2 — Install auto-start:**

```bash
sh scripts/install_launch_agent.sh
```

Translation: "Mac, please start Note124 for me and keep it running."
The script uses `sh` because the script starts with `#!/bin/sh`. It
will print its status, where the logs are, and next steps. No secrets
are printed or saved into the plist — only file paths.

**How to check it is running:**

```bash
launchctl print gui/$(id -u)/com.note124.bot | head
```

Translation, piece by piece:

- `launchctl` — "Mac's tool for background jobs."
- `print` — "show me the status."
- `gui/$(id -u)` — "my current login session (`id -u` is just your user
  number)."
- `com.note124.bot` — "the bot's name."
- `| head` — "show only the first lines, to keep it short."

If you see details about the job, it is installed. If you get an error
like "No such process," it is not running.

**Logs — where they are and how to view them:**

- `~/Library/Logs/note124/bot.out.log`
- `~/Library/Logs/note124/bot.err.log`

Translation: normal output and error output, in your home folder's log
folder. To watch them live:

```bash
tail -f ~/Library/Logs/note124/bot.out.log ~/Library/Logs/note124/bot.err.log
```

Translation: "`tail -f` means keep showing new lines as they arrive."
Press `Ctrl-C` to stop watching. The logs stay on disk even after
uninstall.

**What happens if it crashes:** the Mac tries to start it again
automatically (`KeepAlive` is on in the template). To avoid a fast
crash-loop, it waits at least 30 seconds between restarts
(`ThrottleInterval` is 30 in the template).

**What happens after you restart your Mac:** the bot starts again by
itself after you log back in (`RunAtLoad` is on in the template).

- You **must be logged in** — this is a per-user background job, so it
  only runs in your login session.
- When your Mac is **powered off**, the bot is **not running** and
  cannot answer in Discord — just like texting a friend whose phone is
  off.
- Your `.env` file **stays local** in the project folder. It is not
  copied into the plist, and uninstalling never deletes it.

**How to stop it:**

```bash
sh scripts/uninstall_launch_agent.sh
```

Translation: "Mac, please stop Note124 and remove the auto-start."
Run this from the project folder, same as install.

**How to uninstall:** same command as stop — there is no separate step:

```bash
sh scripts/uninstall_launch_agent.sh
```

This stops the job and removes
`~/Library/LaunchAgents/com.note124.bot.plist` if it exists. It does
**not** delete anything else — repo code, `.env`, database, images, and
logs are left intact. Logs remain at `~/Library/Logs/note124/`.

---

## 4. HOW TO SAVE A NOTE

There are three ways to save something. They all do the same thing — pick
whichever is easiest in the moment.

### Way 1 — Send the bot a direct message (DM)

1. In Discord, find Note124 and open a direct-message chat with it.
2. Type anything and press Enter.

Example — you type:

```text
I found a really useful article about process mining, it says event logs
are the starting point for discovering how work actually flows
```

That is it. It is saved.

### Way 2 — Mention (@-mention) the bot in a server

1. In any server channel where the bot is present, type `@Note124`
   followed by your text.

Example:

```text
@Note124 remember that event logs are the starting point for process mining
```

The `@Note124` part just gets the bot's attention. The rest is your note.

### Way 3 — Use the `!note` command

1. Type `!note` followed by a space and your text, anywhere the bot can
   read (DM or server channel).

Example:

```text
!note idea: use spaced repetition for programming concepts
```

### Sending a picture or screenshot

Attach **one image** (png, jpg, jpeg, webp, or gif, up to 20 MB) to your
message — with or without text:

- Just the image alone: ` ` + attached screenshot.
- Image plus a note: `textbook page, focus on the dates` + attached
  screenshot.

If there is an image attached, the image is treated as the main content
and your words are used as a hint. Files that are not images are ignored.

### What Note124 does with your message

1. Reads what you sent.
2. Asks the AI to write a short **title**, a 1–3 sentence **summary**,
   2–5 reusable **tags** (labels like `#sleep` or `#programming`), and a
   **note type** (one of: note, idea, reference, question, task, study).
3. Converts the content into a **searchable form** (an "embedding" — a
   list of numbers that captures meaning, so later searches can match
   ideas even when the words differ).
4. Saves everything.
5. Replies with a short confirmation:

```text
✅ Saved

**Sleep deprivation & memory**

#biology #sleep #memory

`/note view 142`
```

Translation: "Saved. Here is the title, the tags, and the ID number you
can use to open it later (`142` in this example)."

If the AI was unavailable, you will also see:

```text
_(AI summary unavailable — original saved.)_
```

Translation: "I saved your exact message, but I could not write a
summary this time." Your message is never lost because of an AI failure.

If you save something identical to a note you already saved, you will
also see:

```text
Possible duplicate of #12 — delete one if it was accidental.
```

Translation: "You already saved this exact text as note #12. Both copies
are kept — nothing was merged or deleted. Remove one yourself if you
want."

---

## 5. WHAT HAPPENS AFTER I SAVE SOMETHING?

Every note has two halves. Keep them apart in your head:

**Half 1 — WHAT YOU ORIGINALLY SENT.** This is the truth. Note124 never
rewrites it. For a text message, it is your exact words. For a picture,
it is your caption (or a marker like `[image: image/png]` if you wrote
nothing) **plus the saved copy of the picture file**.

**Half 2 — WHAT THE AI GENERATED.** This is just helpful metadata
(extra information *about* your note), and it can be imperfect:

- **Title** — a short name, e.g. `Sleep deprivation and memory
  consolidation`.
- **Summary** — 1–3 sentences describing only what was actually in your
  message. The AI is instructed never to invent details.
- **Tags** — 2–5 short reusable labels, e.g. `#sleep #memory #health`.
  Note124 shows the AI tags you already use so new tags stay consistent.
- **Note type** — exactly one of: `note`, `idea`, `reference`,
  `question`, `task`, `study`.
- **Extracted text** (pictures only) — the readable words the AI could
  see in the image. If it cannot read the image confidently, it says so
  honestly instead of guessing:

```text
Image saved, but I couldn't confidently extract its contents.
```

- **Embedding** (invisible to you) — the numbers version of your note
  used for meaning-based search. If creating it fails, your note is
  still saved and can still be found by exact words.

So: **you sent it = fact. AI wrote about it = helpful guess.** When you
later open a note, the screen clearly labels which is which.

---

## 6. HOW TO FIND SOMETHING AGAIN

Type this in Discord (it is called a "slash command" — just type `/note`
and pick `search` from the menu):

```text
/note search query:things I saved about sleeping
```

Translation: "What do you want to find?" — `query` means your question.
You can use completely different words from what you originally saved.
For example, `things I saved about sleeping` can find a note titled
`Sleep deprivation and memory consolidation`.

You will get an answer like:

```text
I found 2 note(s) related to 'things I saved about sleeping':
1. **Sleep deprivation and memory** — Sleep deprivation may affect memory consolidation.
   Tags: biology, sleep, memory
   Saved: 2026-09-23 · `/note view 142`
2. ...

These notes mention ...
```

Translation: "Here is what I found, with a link-like reference
(`/note view 142`) to open each one." The last sentence only repeats
words from your saved notes — it never invents new facts.

### Limiting the number of results

```text
/note search query:sleep limit:10
```

Translation: "`limit` means how many results to show." Normal is 5.
Maximum is 10. (The search itself can consider up to 25, but Discord
only shows at most 10 to stay readable.)

### Searching inside one tag

```text
/note search query:memory tag:study
```

Translation: "`tag` means only look at notes labeled `#study`." Useful
when a word appears in many different topics.

### Searching one note type

```text
/note search query:python type:study
```

Translation: "`type` means only one kind of note." Allowed types:
`note`, `idea`, `reference`, `question`, `task`, `study`. Anything else
gives an error listing the valid ones.

### Searching a time period

```text
/note search query:sleep when:this_week
```

Translation: "`when` means only notes from a certain time." Allowed
values:

| Value       | Meaning                          |
| ----------- | -------------------------------- |
| `anytime`   | All notes (this is the default)  |
| `today`     | Saved today                      |
| `this_week` | Saved since Monday               |
| `this_month`| Saved since the 1st of the month |

**Important:** these time periods use **UTC** (the world's reference
clock), not your local timezone. So "today" means "since midnight UTC."
Anything else gives an error listing the valid values.

You can combine everything:

```text
/note search query:sleep tag:health type:note when:this_month limit:10
```

Translation: "Find up to 10 plain notes tagged `#health`, saved this
month, about sleep."

If nothing matches, you will see:

```text
I couldn't find anything about '...' in your saved notes.
```

---

## 7. HOW TO VIEW A NOTE

Type:

```text
/note view id:142
```

Translation: "`id` is the note's number — the one from confirmations,
search results, or digests." (In the examples above, `142`.)

You will see something like this:

```text
**Sleep deprivation & memory** _(#142)_
Type: note · Saved: 2026-09-23
Tags: biology, sleep, memory

Summary (AI-generated): Sleep deprivation may negatively affect memory consolidation.

Original: Apparently sleep deprivation can reduce memory consolidation. Need to look into this later.
```

Reading guide, top to bottom:

- **Title + (#ID)** — the AI's short name and the note number.
- **Type · Saved** — the kind of note and the date it was saved.
- **Tags** — the labels (missing entirely if there are none).
- **Summary (AI-generated)** — the AI's description. Remember: helpful
  guess, not your words.
- **Original** — your exact message, word for word. This is the truth.

For a picture note you will additionally see:

```text
Transcribed text (AI-generated, not original):
<words the AI could read in the picture>
```

plus the actual picture attached to the reply. Note the careful wording:
the transcription is **not** the original — the picture is. If the
picture file is missing (for example it was saved before this feature
existed), you simply get the text with no picture and no error.

If the note does not exist (wrong number, or someone else's note — you
can never open another person's notes), you see:

```text
No note #142.
```

---

## 8. HOW TO SEE RECENT NOTES

Type:

```text
/note recent
```

Translation: "Show me my newest notes." Default is 5. For more or fewer:

```text
/note recent limit:10
```

Translation: "`limit` means how many." Between 1 and 10. Each line looks
like:

```text
Recent notes:
#142 Sleep deprivation & memory (2026-09-23)
#141 Spaced repetition idea (2026-09-22)
```

If you have no notes yet: `No notes yet.`

---

## 9. HOW TO USE TAGS

Tags are short labels (like `#sleep` or `#programming`) that group notes
by topic. Three commands work with them.

### See all your tags

```text
/note tags
```

You get your most-used tags with counts:

```text
Your tags:
#programming — 8 notes
#sleep — 5 notes
#ideas — 3 notes
```

Translation: "What topics have I been saving?" If you have no tags yet:
`No tags yet.`

### See all notes with one tag

```text
/note tag tag:sleep
```

Translation: "Show me everything labeled `#sleep`." (Up to 10 newest.)
Each line shows the ID, title, and date. If nothing matches:

```text
No notes tagged #sleep.
```

### Change a note's tags (`retag`)

```text
/note retag id:142 tags:sleep, health, research
```

Translation: "Replace note 142's tags with these three." Separate tags
with commas or spaces. They are cleaned up automatically (lowercase,
extra spaces removed, maximum 5 kept). Reply on success:

```text
Retagged #142: #sleep #health #research
```

If you provide no usable tags: `Provide at least one tag.` If the note
does not exist: `No note #142.`

Simple real examples:

- Clean up after the AI: `/note retag id:7 tags:recipes, dinner`
- Merge two similar topics into one tag so they stay together.
- Remove a wrong tag by retagging with only the correct ones (retag
  *replaces* all tags — anything you leave out is gone).

---

## 10. HOW TO DELETE SOMETHING

Type:

```text
/note delete id:142
```

Translation: "Permanently delete note 142." Reply on success:

```text
Deleted note #142.
```

Reply if it does not exist: `No note #142.`

**Please read this carefully — there is NO confirmation button.** The
moment you run the command, the note is gone immediately. There is no
"are you sure?" step and no trash bin. Double-check the number first
(open it with `/note view` if unsure).

**About pictures:** deleting a note also tries to delete its saved
picture file, so no orphan files pile up. This happens quietly in the
background and can never break the deletion itself. (If the picture was
already missing, nothing extra happens.)

---

## 11. WEEKLY DIGEST

Once a week, Note124 sends you a personal summary message (a DM) of what
you saved. You can also ask for it any time:

```text
/note digest
```

Translation: "Show me this week's summary right now."

It looks like this:

```text
📚 NOTE124 — WEEKLY DIGEST

You saved 6 notes this week.

🏷️ #sleep — 2 notes
• Sleep deprivation & memory (#142)
• REM sleep basics (#138)

🏷️ #programming — 1 notes
• Python decorators (#141)

📌 QUESTIONS TO REVISIT
• How exactly does sleep affect memory? (#139)

6 notes · 2 topics
```

How to read it:

- Notes are grouped by their **first tag** (biggest groups first).
- Every item shows its **ID in parentheses** — use it with
  `/note view 142` to jump straight to the full note. This is the whole
  point of the digest: rediscovering old notes in one tap.
- **Questions to revisit** lists notes you saved as questions.
- The footer counts notes and topics.

What the digest does **not** do: it never claims your notes prove
something, never invents trends about you, never connects two notes
together. It only compresses — counts and titles of what you actually
saved. If you saved nothing that week, it says so plainly.

---

## 12. DIGEST SETTINGS

Type `/note settings` with nothing else to see your current settings.
To change them, add the pieces you want:

```text
/note settings digest_enabled:false
/note settings digest_day:1 digest_time:08:00 timezone:America/New_York
```

Translation of each piece:

- **`digest_enabled`** — `true` means "send me the weekly digest,"
  `false` means "stop sending it." (Discord shows a true/false switch.)
- **`digest_day`** — which weekday it arrives. A number: 0 = Monday, 1 =
  Tuesday, 2 = Wednesday, 3 = Thursday, 4 = Friday, 5 = Saturday,
  6 = Sunday. So `digest_day:1` with the example above means Tuesday.
- **`digest_time`** — what time it arrives, in 24-hour `HH:MM` format,
  e.g. `08:00` means 8 in the morning. Anything else gives an error.
- **`timezone`** — your part of the world, as an official IANA name
  like `America/New_York` or `Europe/Berlin` or simply `UTC`. A made-up
  name gives an error suggesting the correct format.

**How the schedule actually works:** you get a digest when the most
recent weekly slot (your day + time, in your timezone) is newer than the
last digest you received. Unknown or misspelled timezones fall back to
UTC rather than crashing.

**Digest timezone vs. search `when` — an important distinction:**

- Digest `timezone` **is respected**: your Tuesday 08:00 in New York
  really means Tuesday 08:00 in New York.
- Search `when` filters (`today`, `this_week`, `this_month`) are
  **always UTC**: "today" means "since midnight UTC," regardless of
  your digest timezone setting. This is a known limitation, not a bug
  in your settings.

The bot checks for due digests about once an hour, so a digest can
arrive up to an hour after its slot. It is never sent twice for the
same week.

---

## 13. COMMAND CHEAT SHEET

| Command | What it does | Example |
|---|---|---|
| *(send a DM)* | Save a text or picture note | `Apparently sleep affects memory...` |
| *(mention the bot)* | Save from a server channel | `@Note124 remember this: ...` |
| `!note <text>` | Save via prefix command (image attachable) | `!note idea: standing desk` |
| `/note search` | Find notes (see options below) | `/note search query:sleep limit:5` |
| `/note recent` | Newest notes (limit 1–10, default 5) | `/note recent limit:10` |
| `/note view` | Open one full note by ID | `/note view id:142` |
| `/note delete` | Permanently delete a note (no confirm!) | `/note delete id:142` |
| `/note tags` | Your most-used tags with counts | `/note tags` |
| `/note tag` | Notes under one tag (up to 10) | `/note tag tag:sleep` |
| `/note retag` | Replace a note's tags | `/note retag id:142 tags:sleep, health` |
| `/note digest` | This week's summary right now | `/note digest` |
| `/note settings` | Show settings, or update what you pass | `/note settings digest_day:1 digest_time:08:00` |

`/note search` options in detail: `query` (required — your question),
`limit` (1–10, default 5), `tag` (e.g. `health`), `type` (one of
`note, idea, reference, question, task, study`), `when` (one of
`anytime, today, this_week, this_month` — UTC).

All `/note` answers are **ephemeral**: only you can see them, and they
vanish when you close Discord. Capture confirmations (DMs, mentions,
`!note`) are normal visible messages.

---

## 14. "I WANT TO DO X" SECTION

- **"I want to save a thought"** → DM the bot (or `!note`) your
  sentence. Example: `!note the hallway light flickers when it rains`.
- **"I want to save a screenshot"** → attach the picture to a DM (add a
  caption if you like, e.g. ` april electricity bill`).
- **"I want to find something I saved"** → `/note search query:`
  followed by any words describing it, even vague ones.
- **"I want to see my latest notes"** → `/note recent` (or
  `/note recent limit:10`).
- **"I want to see all my tags"** → `/note tags`.
- **"I want notes about one tag"** → `/note tag tag:sleep`.
- **"I want to change a note's tags"** → `/note retag id:142
  tags:sleep, health`.
- **"I want to see one specific note"** → `/note view id:142` (get the
  number from search results, recent list, confirmations, or digests).
- **"I want to delete a note"** → `/note delete id:142` — final, no
  confirmation, picture file removed too.
- **"I want my digest now"** → `/note digest`.
- **"I want to change digest settings"** → `/note settings` to see them;
  `/note settings digest_day:1 digest_time:08:00
  timezone:America/New_York` to change them.

---

## 15. REAL-LIFE EXAMPLE

A full walkthrough. Imagine you learn something about process mining.

**Step 1 — You send it.** You DM the bot:

```text
I found a really useful article about process mining, it says event logs
are the starting point for discovering how work actually flows
```

**Step 2 — Note124 answers.** A few seconds later:

```text
✅ Saved

**Process mining and event logs**

#process-mining #work #research

`/note view 7`
```

Translation: saved as note **#7**. Remember that number.

**Step 3 — A week later you half-remember it.** You type:

```text
/note search query:how does work actually happen
```

Note the totally different words. Answer:

```text
I found 1 note(s) related to 'how does work actually happen':
1. **Process mining and event logs** — Article notes that event logs are the starting point...
   Tags: process-mining, work, research
   Saved: 2026-09-20 · `/note view 7`
```

**Step 4 — You open it.**

```text
/note view id:7
```

```text
**Process mining and event logs** _(#7)_
Type: reference · Saved: 2026-09-20
Tags: process-mining, work, research

Summary (AI-generated): ...

Original: I found a really useful article about process mining, ...
```

You check the **Original** — yes, your exact words. The summary and tags
were the AI's work.

**Step 5 — You tidy the tags.** `#work` feels too vague, so:

```text
/note retag id:7 tags:process-mining, research
```

Reply: `Retagged #7: #process-mining #research`. The old tags are fully
replaced.

**Step 6 — Months later it is useless.** You delete it:

```text
/note delete id:7
```

Reply: `Deleted note #7.` Gone for good. End of story.

---

## 16. TROUBLESHOOTING

Only real behaviors are listed here — the messages below are the actual
texts Note124 sends.

- **"I sent something but nothing happened."** First: is the bot
  program actually running (section 3)? In a server channel (not DM),
  the bot only reacts when you `@Note124`-mention it or use `!note` —
  a plain message without a mention is ignored on purpose. Also, empty
  messages get a usage hint back instead of being saved.
- **"AI didn't understand my image."** If the picture is blurry, tiny,
  or handwritten, the note will honestly say
  `Image saved, but I couldn't confidently extract its contents.` The
  picture itself is still saved and attached whenever you view the
  note. Very large images (over 20 MB) are rejected with
  `Image is too large (limit is 20971520 bytes).`
- **"Search didn't find what I expected."** Try fewer, vaguer words —
  search understands meaning, so `sleeping problems` beats a whole
  copied sentence. Check you are not over-filtering: remove `tag:`,
  `type:`, or `when:` and try again. Remember the default shows only 5
  results — raise `limit:` to 10. And if the note is brand new, its
  embedding may have failed; keyword search still covers its exact
  words.
- **"I don't know the note ID."** Search for it (`/note search`), list
  `/note recent`, browse `/note tags` then `/note tag tag:...`, or open
  `/note digest` — every item everywhere carries its `(#id)`.
- **"The bot isn't online."** It only works while the program from
  section 3 is running on some computer. Restart it. If it crashes
  instantly with an error about `DISCORD_BOT_TOKEN`, the login secret is
  missing — fix the setting and start again.
- **"Gemini/API isn't configured."** Without the AI key, Note124 tells
  you at startup and keeps working in limited mode: everything is
  saved, confirmations carry
  `_(AI summary unavailable — original saved.)_`, tags are empty, and
  search matches exact words only. Add the key and restart for the full
  experience.

---

## 17. IMPORTANT THINGS TO REMEMBER

Honest limitations of the current version — no surprises later:

1. **Search time filters are UTC-based.** `when:today` means "since
   midnight UTC," even if your digest timezone is set to something
   else. Only the *digest schedule* respects your timezone.
2. **No pagination.** Search shows at most 10, tag listings at most 10,
   digests show at most 10 groups × 8 titles. There is no
   "`+N more` → show me the rest" button; narrow with filters instead.
3. **Delete has no confirmation and no trash bin.** One command, gone
   immediately — picture file included.
4. **The digest covers the trailing 7 days**, grouped by each note's
   *first* tag only. A note appears under exactly one group even if it
   has five tags.
5. **Retag replaces all tags.** There is no "add one tag" — always list
   the complete set you want to keep.
6. **Duplicate warnings are exact-match only.** Reworded copies are not
   detected; identical re-sends warn but are still saved twice.
7. **Nobody sees your notes but you.** Not other users, not server
   members — every command only touches your own notes. (The flip side:
   nobody can recover a note you deleted.)
8. **AI output is a guess; your original is the truth.** Summaries can
   be bland or slightly off. When in doubt, read the **Original**
   section.
9. **Some technical fields exist but are unused.** If you ever peek at
   the database: `source_url` is always empty. Harmless, just ignore it.

---

## 18. MENTAL MODEL

Five words for the whole product:

```text
CAPTURE
   ↓
UNDERSTAND
   ↓
TAG
   ↓
STORE
   ↓
FIND AGAIN
```

- **CAPTURE** — "You throw something at the bot: a thought, a picture,
  an idea."
- **UNDERSTAND** — "The AI reads it and writes a title and a short
  summary in its own words."
- **TAG** — "The AI sticks a few topic labels on it so similar things
  stay together."
- **STORE** — "Everything is saved: your exact words, the AI's labels,
  and a meaning-fingerprint for searching."
- **FIND AGAIN** — "Weeks later you ask vaguely, recognize the result,
  and open the original in seconds."

That is all Note124 does — and all it needs to do.
