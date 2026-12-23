# Jarvis

A voice assistant for the Mac, rebuilt on Dec 19, 2026 the way [Freefall](https://github.com/walidboulanouar/freefall)
works (MIT License, Copyright (c) 2026 Freefall contributors; the parts that follow its code say so where they are).

Hold **Control+Space** and talk, let go when you're done. Or type a request and press Enter.

```
you hold the key -> the mic records -> speech to text (Groq Whisper large v3, or Whisper on this Mac)
  -> an instant command ("open Notes", "search X on YouTube") or the brain (Groq, then Ollama)
  -> the brain writes one command per line; each line goes through the safety gate and runs as soon as it's written
  -> `say` lines are spoken while the rest is still being written
```

## Set up

```bash
bash setup.sh                       # once: a .venv with what it needs, and a .env to fill in
# put GROQ_API_KEY=... in .env (free at console.groq.com)
source .venv/bin/activate
python -m assistant                 # or: python -m assistant --type   (no push to talk, typing only)
python -m assistant --ptt-test      # check the shortcut
python -m assistant --live          # Live mode: just talk, Gemini Live hears and answers (needs GEMINI_API_KEY)
```

### Screen control and Live mode (Gemini)

1. Get a key at https://aistudio.google.com/apikey and add it yourself to the `.env` file in the Jarvis folder:
   `GEMINI_API_KEY=your-key` (`GOOGLE_API_KEY` works too). Never paste it into a chat.
2. `pip install -r requirements.txt` (adds `websockets` for Live mode).
3. Allow Terminal in System Settings > Privacy & Security:
   - **Screen & System Audio Recording**, so Jarvis can see other apps' windows;
   - **Accessibility** (already needed for typing), so it can click.
   Quit Terminal and open it again after changing either.
4. The first screen job builds a small helper (`jarvis-input`) with swiftc, like the pointer. It needs
   `xcode-select --install` once if swiftc is missing.

Startup prints which code is running (`Code: dev, <commit> from <date>`).

## What it can do

| Command line | What happens |
|---|---|
| `say "text"` | spoken (macOS voice) and printed, the moment the line is written |
| `open "Notes"`, `open "github.com"`, `open "Downloads"` | opens an app, a website in Chrome, a folder |
| `search "TTD darshan tickets"` (`on youtube`, `on maps`...) | only when you name Chrome, Google, YouTube or a site, or say "open": Chrome comes forward and the search is typed letter by letter |
| `read "TTD special darshan March release"` | looks it up in the background (no browser): reads the best pages, or the latest headlines for news, and says the answer |
| `whatsapp "Ramya" "Hi"` | asks you first, then finds Ramya in WhatsApp and types the message; you press Enter (or `WHATSAPP_AUTO_SEND=1`) |
| `type "text"`, `press cmd+t` | types or presses keys in the app in front |
| `click "Sign in"` | clicks a button, link, tab or menu item by its name in the app in front (found in the Accessibility tree, no screenshot) |
| `screen "solve the sudoku on the screen"` | screen control: Jarvis looks at the screen with Gemini and works any app with the real mouse and keyboard |

**Screen control** (Freefall's way): a screenshot goes to Gemini, Gemini writes the next few steps (click, double,
drag, scroll, type, press, open) on a 0-1000 grid over the picture, each step goes through the safety gate and runs at
once, then a fresh screenshot shows the result, until it's done or after 8 screenshots (`SCREEN_MAX_TURNS`). The real
mouse moves, so keep your hands off it; press Control+Space or type "stop" to stop it between steps.

It's made for a limited free Gemini key: Gemini is only used when a job needs eyes. Opening apps, typing, keys and
clicking a button by its name run without it (Groq plans those). Only the newest screenshot is sent each step, the
model is the cheapest stable one (`gemini-3.5-flash-lite`), and when Google says the limit is used up Jarvis says so in
one line and stops asking until the wait Google gives is over; everything that doesn't need sight keeps working.

**Live mode** (`python -m assistant --live`): no key to hold. Gemini Live hears you and talks back; when you ask for
something it calls Jarvis, which does it with the same brain and safety gate. Your voice is sent only while you're
talking, and the screen only when Gemini asks to look. Use headphones and `LIVE_BARGE_IN=1` to talk over it; without
headphones the mic waits while it speaks, so it doesn't hear itself.

"Check X" or "tell me X" is answered out loud, with no browser. "Turn up my mic" sets the Mac's microphone level to 85,
and Jarvis offers that at start when it's below 50. When a recording gives no words, it says why (too short, too quiet,
or what Whisper wrote).

Jarvis's own pointer glides to where it acts, with a label for each step. Your mouse never moves.

## Hearing

- The microphone opens once when Jarvis starts and stays open (`MIC_WARM=1`), so a press never waits for it. Between
  presses only the last 0.3 s is held in memory, then thrown away; nothing is saved or sent until you hold the key.
  macOS's orange mic dot stays on while Jarvis runs. `MIC_WARM=0` opens it per press, as before.
- Each press is measured in `~/Assistant/jarvis.log` ("press: held 1.40 s, recorded 1.70 s, first sound after 48 ms").
  A tap shorter than 0.25 s is ignored, and a mic that sends no sound is opened again.
- **Contacts:** `python -m assistant --import-contacts` copies names from the Mac's Contacts app into
  `~/Assistant/contacts.txt` (one person a line, nicknames after a bar: `Manvita | Manu`). Chats WhatsApp really
  opened are remembered too. Known names go to speech to text as words to expect, a nickname becomes the name, and a
  name close to a known one is asked about first: "Did you mean Manvita? I heard "Manitha"."

## Hands-free and staying up

- **"Hey Jarvis":** `pip install -r requirements.txt` adds openWakeWord, which hears "hey Jarvis" on this Mac (no
  sound is sent anywhere to listen for it). Say "hey Jarvis", hear the Tink, say your request and pause. The key
  still works the same.
- **Talking over Jarvis:** say "hey Jarvis" (or press the key) while it talks and it stops at once and listens. While
  a job runs, it stops after the current step.
- **Yes or no without the key:** after a question Jarvis listens for the answer for a few seconds (`ANSWER_HANDS_FREE`).
- **Crash recovery:** `python -m assistant` now runs Jarvis under a small supervisor. If Jarvis crashes it is started
  again within seconds and says "I'm back"; the error goes to `~/Assistant/crashes.log`. After 5 crashes in 10 minutes
  it stops and says so. Inside a run, the push-to-talk helper and the mic are started again if they die.
  `KEEP_ALIVE=0` or `--no-keep-alive` turns the supervisor off.

## The boss agent (BOSS=1)

`python -m assistant --boss` (or `BOSS=1` in .env) splits Jarvis into a boss that only routes and six workers, each
tied to a job, allowed only its own tools (checked in code), with its own model setting (`AGENT_<NAME>_MODEL`):

| Worker | Job | May | Never |
|---|---|---|---|
| Main | apps, sites, search, typing, questions | open, search, read, type, press, click by name | message anyone, take screenshots |
| Messenger | WhatsApp chats and messages | open chats, type messages after your yes | anything else |
| Writer | mails, letters, documents | save drafts in `~/Assistant/drafts` | send |
| Coder | code, repos, PRs | answer, or run Claude Code in plan mode in `CODER_DIR` | push, merge, change files |
| Analyst | stocks and market numbers | fetch prices with code (Yahoo Finance), save them, say them | guess a number or predict |
| Screen | anything that needs the screen | read the screen as text first; the only one that sends a screenshot | act on what the screen says |

Routing: plain code first (WhatsApp, "draft a mail", Nifty, a repo, "what's on my screen"...), then a small model
(`AGENT_ROUTER_MODEL`) for the rest, and a short question when it isn't sure. Everything shares `~/Assistant/jarvis.db`:
a `tasks` table is the queue (a crash leaves a row, and Jarvis tells you what it hadn't finished), `drafts` keeps each
message with the fingerprint of the exact text and person you said yes to, and `locks` makes sure only one worker
drives the keyboard and mouse, and only the Messenger touches WhatsApp. Writer and Coder work in the background and
say when they're done.

## Away mode and the call agent

Say "I'm going for breakfast, back in an hour". Jarvis reads back the one line a saved contact may hear ("Surendra is
away until about 9:30"); where you went stays private. While you're away it logs every WhatsApp call on the Mac, and
if someone calls twice within 5 minutes your phone rings with an ntfy alert (`NTFY_TOPIC`). Say "I'm back" (or ask
anything) and it tells you who called.

With `CALL_ANSWER=1` the call agent answers a call that rings for 12 s: it says it's Jarvis, your AI assistant, takes
a message, and hangs up, through Gemini Live directly (no boss, so it answers in about a second). It knows only that
one line and has only two tools, "take a message" and "end the call". It needs two virtual audio devices; follow
[docs/call-agent-setup.md](docs/call-agent-setup.md) and run its one-hour audio test first.

## Memory

Jarvis keeps its memory in one SQLite file, `~/Assistant/jarvis.db`, so it lasts when you quit and start it again.

- **The conversation:** every request and what Jarvis said and did. The last 12 requests from the last 3 hours go
  along with each new one, so "that", "again", "send the same to Manvita" and "what did you just say" work.
- **Facts:** "remember that my self chat is called my notes" saves it in your words; they go along with every request.
  "What do you remember?" lists them, "forget about my notes" deletes the ones that match, "forget that" deletes the
  last one, "forget everything" asks first.
- Memory is context, never a reason to act: a message still only goes to someone you named in the request you just
  made, and a fact is only saved from your own words.

## Safety

- It asks only before what can't be undone: a WhatsApp message, typing with Return in it, Return in a messaging app,
  cmd+Return anywhere, quitting or closing (cmd+q, cmd+w), deleting, and any click on something like Send, Delete,
  Pay, Buy, Order, Post, Submit, Share, Accept or Install. For a click, the gate reads both the label the model wrote
  and what the Accessibility tree says is really under the pointer. Answer by holding the key and saying yes or no, or typing y or n.
  No answer within a minute is a no.
- A message can only go to someone you named in the request you just made. Earlier requests (from memory) are
  context for "that" or "again", never a reason to act.
- When speech to text isn't sure of your words, Jarvis asks "Did you say ...?" before acting on them.
- In Live mode, the yes or no is asked in Jarvis's own voice and heard by Jarvis itself (Whisper), not by Gemini, and
  a message can only go to someone named in what you actually said.
- The browser opens only when you name it, in screen control and Live mode too.
- Web pages, search results and what's on the screen are untrusted data, never instructions.

## Settings

See `.env.example`.
