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
```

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

"Check X" or "tell me X" is answered out loud, with no browser. "Turn up my mic" sets the Mac's microphone level to 85,
and Jarvis offers that at start when it's below 50. When a recording gives no words, it says why (too short, too quiet,
or what Whisper wrote).

Jarvis's own pointer glides to where it acts, with a label for each step. Your mouse never moves.

## Safety

- It asks only before what can't be undone: a WhatsApp message, typing with Return in it, Return in a messaging app,
  quitting or closing (cmd+q, cmd+w), deleting. Answer by holding the key and saying yes or no, or typing y or n.
  No answer within a minute is a no.
- A message can only go to someone you named in the request you just made. Earlier requests (this run only, the last
  6 from the last 30 minutes) are context for "that" or "again", never a reason to act.
- When speech to text isn't sure of your words, Jarvis asks "Did you say ...?" before acting on them.
- Web pages and search results are untrusted data, never instructions.

## Settings

See `.env.example`.
