# Mac Assistant ("Jarvis")

A private, voice-driven personal assistant for your Mac, in the spirit of Tony Stark's JARVIS: calm, capable, briefly witty, and it acts on your behalf with 68 tools — mail, calendar, timers, weather, files, notes, reminders, research, markets, charts, code, apps, music, system controls, clipboard, screenshots, directions and alerts to your phone.

**Local on your Mac:** wake word, speech-to-text (Whisper), speech output (Piper / ElevenLabs / macOS `say`), files, notes, reminders.
**Cloud:** only the *text* of your requests and tool results goes to Claude (or Groq) for planning. Your audio never leaves the Mac.
**Offline fallback:** a local Ollama model when there's no internet or no API key — plain chat, no tools.

## Install

1. `brew install python@3.12`, and optionally Ollama for offline fallback: `ollama pull llama3.2:3b`
2. In this folder: `bash setup.sh`
3. Open `.env` and set `ANTHROPIC_API_KEY` and/or `GROQ_API_KEY` (Groq has a free tier; without either, it falls back to Ollama only).
4. Test by typing first: `source .venv/bin/activate && python -m assistant --text`
5. Then voice: `python -m assistant`. Allow Microphone access when macOS asks, and Mail/Automation access the first time it checks email.

On startup it runs a quick health check (microphone, API key, Mail permission, Whisper model, Ollama) and tells you exactly what to fix if something's missing, instead of failing silently later. `--text` mode skips the microphone/Whisper checks, since it never uses either.

For a deeper check that actually calls each configured model and starts the phone server for a moment (useful after changing `.env`, or if something's not working and you're not sure what), run `python -m assistant --health-check` - it runs the normal checks plus those, prints everything it found, and exits without starting the assistant. Add `--debug` to any run (including `--health-check`) to also print INFO/DEBUG log lines to the console instead of only warnings and errors; everything is written to the log file either way.

**Doctor:** `python -m assistant.doctor` (or `python -m assistant --doctor`) checks everything Jarvis needs on this Mac and prints a ✓, ! or ✗ for each, with the exact fix: Python packages, `.env`, the microphone (it records half a second), Whisper, your Groq key and its live limits, Claude and Ollama, the voices, every macOS permission (Contacts, Accessibility, Automation for System Events, Calendar, Mail and Music, Screen Recording), WhatsApp, phone alerts, and anything that starts Jarvis by itself (a LaunchAgent, a Login Item, Jarvis.app or another copy already running), with the command to turn it off. It may open Calendar, Mail and Music once so macOS can ask. `--quick` skips Whisper and the live AI calls.

**When something fails, you see the real error.** Jarvis says a short sentence ("Groq refused my API key. Check the key in your .env file", "macOS blocked that. Allow Terminal in System Settings, Privacy & Security > Accessibility, then restart me") and the terminal prints the error itself, for example `(groq (openai/gpt-oss-120b) failed: HTTP 401: {"error":...})` or `(tool calendar_events failed: ...)`. The full traceback goes to `~/Assistant/assistant.log`. Jarvis keeps running either way.

### Using Gmail

Mail tools go through the Mail app, and check every account you've added there — so Gmail works too, once it's set up as a Mail.app account:

1. In Gmail: Settings → See all settings → Forwarding and POP/IMAP → enable IMAP.
2. On your Mac: System Settings → Internet Accounts → add your Google account (or add it directly inside Mail.app).
3. That's it — `check_mail` and `search_mail` now show messages from every account, Apple's own and Gmail, merged and sorted by date, and label which account each one came from.

## What you can say

| Say | What happens |
|---|---|
| "Research how solid-state batteries work and summarize it" | Several searches, reads pages, saves a note, tells you the summary |
| "Check my mail from the last 10 days for job replies" | Searches across that range, reads the relevant ones, can save a dated note |
| "In the background, compare the top 3 note-taking apps" | Starts task #N, keeps listening, notifies and speaks when done |
| "Organize my Downloads folder" | Shows a plan (nothing moves), asks approval, moves files, can undo |
| "Draft an email to Priya about Friday's meeting" | Opens a draft in Mail for you to review |
| "Send an email to ... saying ..." | Asks "yes or no?" first |
| "Remind me to call the bank tomorrow at 10" | Saved, then spoken + notification at that time |
| "What's the latest in AI today?" | Searches fresh news (last day), reads the best article, summarises with dates |
| "What's 12% of 48,000?" / "50000 at 8% for 10 years" | Exact calculator, no guessing |
| "Which company is going up today?" | Scans large companies, lists top risers and fallers |
| "If I put 50,000 in Tesla, would I earn?" | Real price history: what it would be worth, biggest drop, risk. Data only, never a guarantee |
| "Play some music" / "pause" / "skip" | Controls the Music app |
| "What's on my list?" / "Mark 3 done" | To-do tracker |
| "Write a script that renames my photos by date and run it" | Writes code, shows it, asks approval, runs it, reports output |
| "How's task 2 going?" / "Cancel task 2" | Status / cancel |
| "approve 3" / "deny 3" | Answers an approval a background task is waiting on |
| "Open Chrome and search for cheap flights to Goa" / "search lofi music on YouTube" | Opens Chrome (or your default browser) on the results page |
| "Send a WhatsApp to Amma saying I'll be late" | Finds Amma in Contacts, reads out and shows who and the exact words, sends only on a clear yes |
| "How is the stock market?" / "Analyse the market" | Reads a year of real prices: the Nifty's trend, which big companies and sectors are rising or dropped, recent momentum. Says it in a few sentences and opens a chart page on screen |
| "Which one should I invest in?" | Same analysis, plus two or three companies that are growing steadily, each with its reason and its risk, and the index-fund option. Read-only: it never buys or sells |
| "Every morning at 8, tell me the news and the markets" | Saved as a scheduled message: at 8 Jarvis does it and tells you, on his own |
| "What have you scheduled?" / "Stop scheduled message 2" | Lists or stops scheduled messages |
| "Set a timer for 10 minutes" / "Wake me up at 6:30" / "How much time is left?" | Timers and alarms, instantly and with no AI call; a sound and a notification when they ring |
| "What's on my calendar tomorrow?" / "Put a meeting with Ravi at 3 tomorrow on my calendar" | Reads the Calendar app; adding an event asks first |
| "What's the weather?" / "Will it rain tomorrow in Bangalore?" | Live forecast (Open-Meteo, free, no key). Set `HOME_CITY` so you don't have to name it |
| "Convert 50 dollars to rupees" / "5 miles in km" / "40 degrees in Fahrenheit" | Units, temperatures and live currency rates |
| "Make a chart of rent 12000, food 6000, travel 3000" | A bar or line chart of any numbers, opened on screen, with the highest, lowest and total |
| "Mute" / "Volume up" / "Dark mode on" / "Lock my Mac" / "Battery?" | System controls and status |
| "What did I copy?" / "Copy that" / "Take a screenshot" | Clipboard and screenshots |
| "Type I'll be there in 5 minutes" | Types into the app in front (asks first) |
| "Move my resume to Documents" | Moves a file inside your home folder (asks first, never overwrites) |
| "How do I get to Hitech City?" | Opens directions in Maps |
| "Send this to my phone" | A push alert through the free ntfy app (optional, see `NTFY_TOPIC`) |
| "Book me an Uber" | Says plainly it can't, and offers the nearest thing it can (directions in Maps) |

Jarvis is built around four pieces:

1. **Wake word:** a small listener (openWakeWord) is always running and wakes Jarvis on "hey jarvis". If the mic errors, goes digitally silent or the Mac sleeps, it opens the mic again by itself.
2. **Conversation mode:** after it wakes, you just keep talking (details below).
3. **Talking over it:** on a Mac, Jarvis plays its answers through macOS's own echo cancellation (the voice processing FaceTime uses), so while it talks the mic hears you and not Jarvis, even on the laptop speakers. Say anything and it stops and answers you. The small helper that does this (`assistant/mac_audio/JarvisAudio.swift`) is built on your Mac the first time Jarvis runs, which needs Apple's Swift compiler (`xcode-select --install` once). Without it, Jarvis says so once and judges by loudness instead, which works well with headphones and in the gaps of its speech on the speakers. `ECHO_CANCEL=0` turns the helper off.
4. **Staying alive:** `python -m assistant --autostart on` starts Jarvis at login, in the background, and again after a crash (`--autostart status`, `--autostart off`). A copy you stop on purpose stays stopped until your next login, and one you start in Terminal takes over from it, so the two never fight over the mic. Its log is `~/Assistant/jarvis-login.log`.

**Push to talk** (on by default, from Freefall): hold Control+Space while you talk, and let go when you're done. Nothing has to guess when you started or stopped, so a quiet mic or a noisy room can't cut you off, and you need no wake word. If macOS uses Control+Space to switch your keyboard language, Jarvis uses Control+Shift+Space instead, as Freefall does, and says so at startup. `PUSH_TO_TALK=only` keeps the microphone off except while you hold it, `PUSH_TO_TALK=off` turns it off, and `PTT_KEY` picks another shortcut (e.g. `option+space`). A small helper (`assistant/mac_audio/JarvisHotkey.swift`) watches just that one shortcut through macOS's own hotkey system, so it needs no Accessibility or Input Monitoring permission. Check it with `python -m assistant --ptt-test`.

**Which model hears you:** Whisper (`WHISPER_MODEL`) by default, or NVIDIA's Parakeet with `STT_ENGINE=parakeet`. Parakeet runs on the CPU, is faster than Whisper small and invents fewer words on silence. Get it once with `python -m assistant --get-parakeet` (about 670 MB, every file checked against a fixed checksum), and compare both on your own voice with `python -m assistant --hearing-test`. If Parakeet can't run, Jarvis says why once and uses Whisper.

Conversation mode: say the wake word once, then keep talking. Jarvis keeps listening after every reply until you've been quiet for 2 minutes (`FOLLOWUP_SECONDS` in `.env`) or you say "thanks" or "goodbye", then goes back to waiting for the wake word. Saying "shut down", "quit" or "exit" stops the program (it says "Shutting down" first). Talk over it to interrupt it, with headphones or the laptop speakers: it pauses, checks it isn't hearing its own voice, and stops for good only for your words. Pressing Enter also skips the wake word for one request.

## How a request flows (the central brain)

Every request goes through one place, `assistant/core.py` (`Jarvis.handle`), whether you said it, typed it, or sent it from your phone. It decides what to do, in this order: an "approve N" / "deny N" answer (never from the phone), "quit" (only from the Mac), "stop" / "never mind", "thanks" / "goodbye" (ends the conversation), a simple command the router can do instantly with no AI call (`router.py`: apps, volume, music, Chrome searches, WhatsApp), and otherwise the AI brain with its tools. Requests are handled one at a time, so a phone message never lands in the middle of a spoken one.

Scheduled messages (`assistant/scheduler.py`) come in at their set time and run as a background task with their own short conversation, so they don't mix into whatever you're saying right then. The answer is spoken and shown as a notification. Set `MORNING_BRIEF_AT=08:00` in `.env` for a daily brief (to-dos, top news, markets, information only). A job more than 2 hours late (the Mac was asleep) is skipped rather than run at the wrong time.

**Nothing is ever sent to another person without your yes**, wherever the request came from. WhatsApp and email go through the same approval gate: you hear and see exactly who it goes to and the exact words, and only a clear yes sends it. A request from your phone gets its yes/no on the phone. A scheduled or background job never sends on its own: it waits, and you're told to say "approve N" or "deny N".

### WhatsApp and Chrome on the Mac

- WhatsApp uses the WhatsApp desktop app and your Mac's Contacts. The number always comes from Contacts (10-digit numbers get `DEFAULT_COUNTRY_CODE`, 91 by default), never from the AI. If two contacts match, or a contact has several numbers and none is marked mobile, Jarvis asks which one and sends nothing. If the name isn't in Contacts at all (or Contacts is blocked), Jarvis searches WhatsApp itself for the name, opens the top match and types the message, and you press Enter once you see it's the right chat (the top match of a search can be someone else). "Send hi message to Ramya" works without saying WhatsApp, and a one-word "high" is taken as "hi".
- After your yes, Jarvis opens the chat with the message typed in and presses Enter, but only if WhatsApp is actually in front; otherwise it leaves the message typed in for you to send. Set `WHATSAPP_AUTO_SEND=0` to always press Enter yourself.
- macOS will ask once for: Contacts (to look up numbers), Automation (to control System Events), and Accessibility (to press Enter in WhatsApp). Allow them for Jarvis, or for the terminal you run it from.

## Reliability features

- **Startup health check** (`assistant/health.py`): checks the microphone (by actually opening a short input stream, not just listing devices - that's what macOS's permission gate is really on), API keys, Mail permission, Whisper model, and Ollama before the voice loop starts, with actionable fixes for anything missing. `--text` mode skips the microphone/Whisper checks. `--health-check` runs a deeper pass (live model calls, the phone server) and exits - see "Install" above.
- **One shared conversation history across models**: Claude and Groq/Ollama used to keep two separate histories, so a later turn landing on a different brain than an earlier one had no memory of it. Now there's one canonical history both rebuild their native message format from each turn, so a model switch (same-turn fallback, or just a later turn using a different brain) never starts from a blank slate. One accepted trade-off: a brain can't see the literal tool calls a *different* brain made earlier, only the plain-text gist.
- **Retries with backoff**: every external call (models, Whisper, Mail, market data, page fetches) has a timeout; the ones prone to transient failures (model calls, market data, page fetches) retry with exponential backoff before giving up with a clear error - never a silent hang or a bare `except`.
- **One microphone owner at a time**: with `REMOTE_ACCESS` on, a background thread listens continuously for voice input; it and the assistant's own barge-in detection (while it's talking) now share a lock so they can never both have the microphone open at once.
- **Error logging** (`assistant/logging_config.py`): every request, tool call, and failure is logged to `~/Assistant/assistant.log` for after-the-fact diagnosis. Console shows warnings/errors by default, or everything with `--debug`; the file always has the full detail.
- **Confidence-aware clarification**: Whisper's own confidence score comes along with every transcript. On merely imperfect but understandable speech, nothing changes. On genuinely very low confidence, the model is told to ask a short clarifying question with its best guess — the same judgment it already uses for garbled requests — rather than a hard-coded "did you mean that?" interrupting normal conversation.
- **Conversation memory** (`assistant/chatlog.py`): every exchange is saved to `~/Assistant/assistant.db`, and the last 12 hours are loaded back when Jarvis starts, so a restart doesn't wipe the conversation. Each older day is kept as a one-line summary, and the last week of summaries is given to the model. Secrets are redacted before saving, and raw messages older than 30 days are deleted.
- **Says why it ignored you**: when the mic picked up sound but nothing reached the brain, the terminal says why, for example `(ignored 'what's the time': Whisper wasn't sure enough ...)`, `(heard 'what's the time', but no 'hey jarvis' first)`, `(heard 1.4s of sound but couldn't make out words: ...)` or `(I can hear sound, but it's too quiet to count as speech ... add MIC_THRESHOLD=0.006 to .env)`. It no longer just prints "still listening" again.
- **Clean stop and restart** (`assistant/lifecycle.py`): Ctrl+C, `kill` and closing the Terminal window all close the visualizer's port, stop speech and cancel background tasks before exiting. Starting Jarvis again stops an older copy that is still running (`SINGLE_INSTANCE=0` to turn that off), and if the port is still busy for another reason it uses the next free one, so you never need `pkill`. It never fights a copy that starts by itself: a copy with no terminal leaves the one you're using alone, and a copy that started under 20 seconds ago is never stopped, so two copies can't keep stopping each other (that made Jarvis say "Bye." right after "Listening"). Every exit prints why first, for example `(Stopping because Ctrl+C was pressed.)`, `(Stopping because you said 'shut down'.)` or `(Stopping because a newer Jarvis (process 3955, started by ...) started and asked this one to stop.)`.
- **Market data that holds up** (`assistant/finance.py`): Yahoo Finance answers are reused for 5 minutes, requests go out a few at a time, and when Yahoo says 429 Too Many Requests on both of its servers Jarvis stops asking for a minute (longer if it keeps happening) and uses answers it already has. US stocks and indices then come from Stooq's free daily prices instead.
- **Privacy guard** (`assistant/guard.py`): blocks access to `~/.ssh`, `~/.aws`, Keychains, browser data; detects and redacts passwords, card numbers, API keys and similar secrets in anything read or returned.

## Visualizer (optional)

A small browser page shows a glowing crystal-sphere that reacts live to your voice: gentle idle breathing, ripples with your mic level while listening, pulses with its own speech while talking. It's plain HTML/CSS/Canvas (`assistant/webui/`), served locally by `assistant/webserver.py` and opened in your default browser when you turn it on with `SHOW_VISUALIZER=1` in `.env` (it is off by default).

## Using it from your phone (optional)

Set `REMOTE_ACCESS=1` in `.env` and the same assistant - same conversation, same tools - becomes reachable from any phone on the same Wi-Fi, via a simple text chat page. When it starts, it prints the exact link to open, e.g. `http://192.168.1.23:8765/chat?token=AbC123...` - open that exact link on your phone (same Wi-Fi). Works from any phone's browser, Android included.

- **Every request needs the token** in that link. Set your own with `REMOTE_ACCESS_TOKEN` in `.env`, or leave it blank and a new random one is generated and printed each time the assistant starts. Requests without the right token get a 401 and are never handed to the model.
- **Requests are only accepted from your own network** (RFC1918/loopback addresses) - a request that looks like it came from the public internet (e.g. this got port-forwarded by mistake) is refused outright, token or not.
- **Requests are rate-limited** per phone (`REMOTE_ACCESS_RATE_LIMIT`, default 30/minute) so a stuck page or a stranger who somehow got the link can't hammer the assistant.
- **Background approvals are voice/local-input only.** Even with the right token, typing "approve 3" from the phone chat page is refused - a background task's pending action can only be approved by your own voice or by typing directly on the Mac.
- **Your own phone requests ask on the phone.** If something you typed on the phone needs a yes (sending an email, running code), the question shows on the phone with Approve and Deny buttons instead of being asked out loud on the Mac. No answer within 2 minutes counts as no.
- Voice input on the page uses the *browser's own* speech recognition (not routed through the Mac's Whisper) - note this needs a "secure context" (https, or localhost), so it will likely be unavailable over a plain `http://<lan-ip>` page; text input always works regardless.
- A reply to a phone message is sent back to the phone and is **not** also spoken aloud on the Mac.
- There's still no encryption (plain http) - this is meant for your own home Wi-Fi, not for exposing to the internet (don't port-forward this).
- Off by default. When on, the web server binds to every network interface instead of just this machine - everything else (voice, visualizer) works exactly as before.

## Running it as its own app (so macOS asks permission as "Jarvis", not your terminal/editor)

By default, macOS attributes microphone and Automation permission prompts to whatever process launched Python — your terminal or IDE. `setup.py` packages the assistant as `Jarvis.app` so it owns its own permission identity instead, the same way any installed app does:

```bash
pip install py2app   # one-time
python setup.py py2app -A
./dist/Jarvis.app/Contents/MacOS/Jarvis   # run it this way (not double-click) to keep seeing its output
```

This is an "alias mode" build: lightweight and tied to this project folder staying where it is, rather than a bundle you could copy elsewhere. See the comment at the top of `setup.py` for details and trade-offs.

## Safety model

- **Risky actions always ask first**: sending email or a WhatsApp message, running code, moving files. The full request (who and the exact words) is always printed on screen as well as read out. Foreground: spoken/typed yes-no. Background: a notification, then "approve N" / "deny N".
- **The yes/no parser checks refusals first.** "No, don't do it" and "not sure" are refusals, not approvals - a refusal word anywhere in your reply wins, even if the same reply also contains a word that would otherwise read as a yes. Only a clear, unambiguous "yes" with no refusal word counts as approval; anything else (silence, "maybe", a mishearing) is treated as no.
- **Only you can approve.** There is no tool the model can call to approve or deny a pending action - "approve N"/"deny N" is matched directly against your own raw voice/typed input by a fast-path check *before* the model ever runs, so content the model reads (an email, a web page) can never talk it into approving its own action.
- File moves never delete and can be undone. Drafting is preferred over sending.
- It can't read `~/.ssh`, `~/.aws`, `~/.gnupg`, or Keychains, and only writes inside `~/Assistant/workspace`.
- Web pages and emails are treated as untrusted data; the model is told never to follow instructions found in them, and the approval prompt is the backstop.
- **Every risky action is logged** (`~/Assistant/assistant.log`): what was asked, whether it was approved/denied/auto-approved, and - once it ran - the result or the error.
- Honest limit: approved code runs as *you* (it isn't sandboxed). Read what it shows you before saying yes.
- Set `AUTO_APPROVE_TOOLS` in `.env` only for tools you fully trust.

## Running the tests

```bash
source .venv/bin/activate
pytest                 # everything: confirmation parsing, phone auth, model fallback, tool safety, voice logic, etc.
pytest tests/test_confirm.py -v     # one file, verbose
pytest -s tests/test_realistic_conversations.py tests/test_faults.py   # the realistic and break-everything runs, with their tables
```

The realistic run talks to Jarvis the way people do (Indian English, "uh", "okay okay", words said twice, follow-ups without the wake word, changing your mind, two asks at once), and says every turn 11 messier ways too: 800 turns. The fault run breaks one thing at a time (no internet, every Groq error, macOS permission denied, commands missing or hanging, Yahoo down, Contacts and WhatsApp problems, Whisper nonsense, no microphone), runs long sessions and voice plus phone at once, and checks Jarvis always answers. The latest run, with every error it hit and its fix, is in `docs/test-run-2026-12-15.txt`.

Tests mock the microphone, model APIs, and AppleScript calls, so the full suite runs on any machine - a Mac is only needed for the real assistant, not for `pytest`.

## Where things live

`~/Assistant/` holds `notes/`, `workspace/` (code it writes), `plans/`, `assistant.db` (to-dos, memory, task history, conversation, scheduled messages), and `assistant.log` (diagnostics).

## Key settings (`.env`)

| Setting | Default | What it does |
|---|---|---|
| `ASSISTANT_NAME` | `Jarvis` | What it calls itself and responds to in speech |
| `WAKE_WORD` | `hey_jarvis` | The wake phrase |
| `WAKE_MODE` | `wakeword` | `wakeword` (tiny model), `whisper` (accent-tolerant), or `enter` (press Enter) |
| `BRAIN_ORDER` | `claude,groq,ollama` | Fallback order if one is rate-limited or unavailable |
| `SHOW_VISUALIZER` | `0` | Crystal-sphere browser visualizer on/off (off by default) |
| `USER_NAME` | your Mac account's first name | Your name; it wins over a misheard name the AI remembered |
| `SHOW_STEPS` | `1` | Print each step as it starts ("→ searching Google for ...") |
| `TYPE_SEARCHES` | `1` | Type Google searches into Chrome letter by letter, like Freefall (needs Accessibility; `0` opens the results page directly) |
| `SHOW_POINTER` | `1` | Jarvis's own pointer glides to where it acts (the address bar, the page it reads), with a label for each step, like Freefall. Your mouse never moves |
| `STREAM_REPLIES` | `1` | Print the answer word by word as it arrives (Groq and Ollama) instead of all at once |
| `REMOTE_ACCESS` | `0` | Reach the assistant from your phone over Wi-Fi at `/chat` - see "Using it from your phone" above |
| `REMOTE_ACCESS_TOKEN` | empty | Token phone requests must send; blank = a random one is generated and printed each run |
| `REMOTE_ACCESS_RATE_LIMIT` | `30` | Max phone requests per IP per 60 seconds before they're rejected |
| `WHISPER_DEVICE` | `auto` | `auto` = CPU (reliable). `mps` = Apple GPU, which CTranslate2 calls experimental; Jarvis switches back to the CPU if it gives no words for clear speech |
| `MIC_THRESHOLD` | empty | How loud a sound must be to count as you starting to talk; empty = automatic (just above the room's noise, at most `MIC_THRESHOLD_CAP`, 0.012). Lower it if Jarvis says your speech is too quiet |
| `FOLLOWUP_MIN_CONFIDENCE` | `-1.1` | How sure Whisper must be to accept a follow-up without the wake word |
| `WHISPER_BEAM` | `5` | How many guesses Whisper weighs per word: 5 catches more names and short words, 1 is a little faster |
| `BARGE_IN` | `auto` | Talk over Jarvis to stop it, on headphones and on the laptop speakers. "Stop", "wait" or "hold on" always work. `0` turns it off (Enter still stops it) |
| `ECHO_CANCEL` | `auto` | On a Mac, play answers through macOS echo cancellation so you can talk over Jarvis on the speakers. Built once with `swiftc` into `~/Assistant/bin/jarvis-audio`. `0` turns it off |
| `BARGE_WAKE` | `1` | Saying the wake word while Jarvis talks always stops it and it listens for what you say next. `0` turns that off |
| `HOME_CITY` | empty | Your city, for "what's the weather" with no place named |
| `NTFY_TOPIC` | empty | Turns on alerts to your phone: install the free ntfy app, subscribe to this topic (make it long and random) |
| `NTFY_SERVER` | `https://ntfy.sh` | Your own ntfy server, if you run one |
| `OPEN_CHARTS` | `1` | Open market analysis charts on screen. `0` just saves them in `~/Assistant/charts` |
| `MARKET` | auto | Which stock market "the market" means: `india` or `us`. Defaults to India when `DEFAULT_COUNTRY_CODE` is 91 |
| `SINGLE_INSTANCE` | `1` | Starting Jarvis stops an older copy that is still running |
| `MAX_REQUEST_SECONDS` | `30` | How long a single spoken request can run before it's cut off |
| `AUTO_APPROVE_TOOLS` | empty | Comma-separated tools that skip the yes/no prompt |
| `MORNING_BRIEF_AT` | empty | e.g. `08:00`: a daily spoken brief (to-dos, news, markets); empty = off |
| `BROWSER_APP` | `Google Chrome` | Browser used for "open chrome and search ..." |
| `DEFAULT_COUNTRY_CODE` | `91` | Added to 10-digit Contacts numbers for WhatsApp |
| `WHATSAPP_AUTO_SEND` | `1` | After your yes, press Enter in WhatsApp; `0` = only type the message in |
| `TTS_ENGINE` | `piper` | `piper` (offline), `say` (macOS built-in voices), or `elevenlabs` (most natural, needs an API key) |
| `TTS_VOICE` | `Samantha` | For `TTS_ENGINE=say` - try `Rishi` for Indian English (download it in System Settings > Accessibility > Spoken Content first) |
| `ELEVENLABS_API_KEY` | empty | Enables `TTS_ENGINE=elevenlabs`; defaults to "Vikram," an Indian English voice |

## 8 GB tips

- Whisper `base.en` uses about 0.5 GB; `small.en` is more accurate but slower.
- Close heavy apps (many Chrome tabs) for faster speech recognition.
- Cost: each request is a few small API calls (usually cents or less, and free on Groq's tier). Long research tasks cost more.

## Known limits

- No Messages (iMessage) integration yet; the tool pattern in `assistant/tools.py` makes adding it a small function.
- Groq's free plan allows about 8,000 tokens a minute and 200,000 a day. One AI request costs about 3,000 to 5,000, so that's one or two a minute and roughly 40 to 60 a day; simple commands (time, timers, music, volume, mute, lists) use no AI at all. When the limit is hit Jarvis says how long to wait. A paid Groq key, an Anthropic key or Ollama removes the limit.
- It can't book cabs, order food, pay, or see the camera. It says so and offers the nearest thing it can do.
- Reminders live in this assistant's own list, not the Apple Reminders app.
- The `Jarvis.app` packaging (above) is alias-mode: convenient for permission branding on this one machine, not a distributable/movable app.

## Adding a tool

In `assistant/tools.py`:

```python
@tool("open_app", "Open a macOS app by name.", {"name": {"type": "string"}}, ["name"])
def open_app(name: str) -> str:
    subprocess.run(["open", "-a", name], check=True)
    return f"Opened {name}"
```

Add `risky=True, describe=lambda a: "..."` for anything that changes or sends something.
