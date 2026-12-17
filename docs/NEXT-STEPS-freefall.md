# Next steps from Freefall: Mac app, screen control and Live mode

Written Dec 17, 2026, after push to talk and Parakeet (steps 1 and 2) went into the branch
`feat/push-to-talk-parakeet`. Freefall (github.com/walidboulanouar/freefall, MIT, v0.3.0) does all three of the
steps below, so each one says what we'd borrow, what it takes in Jarvis, what it costs and what can go wrong.

Suggested order: 3, then 4, then 5. Step 3 fixes the permission problems that steps 4 and 5 both depend on.

## Step 3: Jarvis as its own menu bar Mac app

**Why:** today Jarvis runs in Terminal (or a LaunchAgent), so macOS gives Accessibility, Microphone and Input
Monitoring to Terminal, not to Jarvis. That's why Accessibility shows "off for Terminal" and why permissions are
confusing. An app of its own gets its own entries in System Settings and its own mic prompt.

**What it takes**
- A small Swift app (`Jarvis.app`) that lives in the menu bar, with no Dock icon. It starts the Python brain as a
  child process (the same `python -m assistant` we run now) and talks to it over the local web server that
  `webserver.py` already runs.
- The menu shows: listening or not, the push to talk shortcut, the last thing it heard, Mute, Open log, Quit.
- Move the hotkey and mic capture into the app (the `jarvis-hotkey` and `jarvis-audio` helpers already are Swift,
  so this is mostly moving code).
- Replace the LaunchAgent in `autostart.py` with "Open at login" for the app.
- A `make app` script that builds and signs it on his Mac.

**Cost:** no money for personal use. Freefall signs with a self-made certificate (`make app-stable`) so macOS keeps
the permissions between rebuilds; a plain ad-hoc rebuild makes macOS forget them every time. Sharing the app with
other people would need Apple's paid developer membership and notarization; not needed for now.
Work: roughly 2 to 3 focused days.

**Risks**
- Permissions reset on each rebuild if signing isn't stable. Use the self-signed identity from day one.
- Two copies running (the app and an old LaunchAgent) would fight over the mic. `--autostart off` already removes
  old LaunchAgents, so the app's first launch should run it.
- Python packaging inside an app is fiddly. Keeping Python outside the app (the app just runs his existing venv)
  avoids it.

## Step 4: seeing the screen and clicking

**Why:** "click Send", "scroll down", "what's on my screen" without him touching the Mac.

**What it takes**
- Screen capture with ScreenCaptureKit in the Swift app (needs Screen Recording permission, which step 3 makes
  belong to Jarvis).
- A "find" step that reads the target app's accessibility tree first (button names, text fields) and only falls
  back to sending a screenshot to a vision model when the tree doesn't have it. Freefall does this; it's cheaper and
  much more accurate than clicking on pixels.
- An executor that clicks, types and scrolls (needs Accessibility).
- The safety gate, borrowed from Freefall and wired into `safety.py` and `guard.py`:
  - Start in **Dry-run** only: it shows where it would click and clicks nothing.
  - Always ask before sending, deleting, paying or anything with a password, whatever the mode.
  - **Esc twice** stops everything; touching the mouse or keyboard pauses it.
  - Never type into password fields or banking pages (the existing privacy guard already refuses these paths and
    names; extend it to window titles and URLs).
  - A **Guide** mode that only points and explains, never acts, is a good second mode before full control.

**Cost:** screenshots go to a vision model on every step. With Claude as the brain that's a paid call per step. Jarvis's
Groq model (gpt-oss) reads text only, so screen work would run on Claude or another vision model. Reading the
accessibility tree first keeps most steps screenshot-free. Work: roughly 1 to 2 weeks, mostly testing on real apps.

**Risks**
- A wrong click is the main danger (sending a half-written mail, closing unsaved work). Dry-run first, confirmations,
  and Esc twice are the answer; don't skip them to make demos faster.
- Screenshots can show private things (mail, chats, bank pages). They should only leave the Mac when he asks for a
  screen task, never in the background, and the privacy guard should block capture when a banking or password window
  is in front.
- Apps with poor accessibility (some Electron apps, games) will need the screenshot fallback and will be slower.

## Step 5: Live mode (talk and see continuously)

**Why:** a back-and-forth conversation with no "Hey Jarvis" each time, where it can see what he's looking at.

**What it takes**
- One realtime model connection that hears the mic continuously and gets about one screen frame a second while he
  talks. Freefall supports Google's Gemini Live and OpenAI Realtime, and marks its OpenAI path as not yet tested
  against the live service.
- The model acts only through the same tools as step 4 (find, act, check, say), through the same safety gate.
- A clear on/off: a menu bar toggle and "stop live mode" by voice, with an on-screen dot while it's listening.

**Cost (prices read Dec 17, 2026)**
- Gemini Live models have a free tier, where Google says data may be used to improve its products. Paid tier is
  about $0.005 a minute for audio in and $0.018 a minute for audio out, plus $1 per million tokens for screen frames
  (Google's pricing page). Roughly 1 to 2 US cents a minute of talking, before frames.
- OpenAI Realtime counts about 600 input tokens a minute of his speech and 1,200 output tokens a minute of its
  speech (OpenAI's realtime cost guide); audio prices are on each model page. gpt-realtime-mini text is $0.60 in and
  $2.40 out per million tokens.
- Work: roughly 1 to 2 weeks after step 4 exists, since it reuses the same tools and gate.

**Risks**
- Always-on mic and screen streaming is the biggest privacy step of the three. On the free Gemini tier, what he says
  and shows may be used by Google. Keep it off by default and paid-tier only if anything personal is on screen.
- Costs grow with every minute it's on, so it needs an idle timeout (e.g. turn off after 2 minutes of silence).
- Realtime APIs change often and are still in preview; expect breakage and keep the normal wake word and push to
  talk path as the fallback.
- Slow or patchy internet makes it worse than today's local hearing, so Parakeet or Whisper should stay the default.

## Sources
- Freefall README and source, read Dec 17, 2026: https://github.com/walidboulanouar/freefall
- Gemini API pricing: https://ai.google.dev/gemini-api/docs/pricing
- OpenAI realtime cost guide: https://developers.openai.com/api/docs/guides/realtime-costs
- OpenAI gpt-realtime-mini: https://developers.openai.com/api/docs/models/gpt-realtime-mini
