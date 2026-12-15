# Jarvis — Trust & Reliability Hardening Plan

This document was written after reading the whole codebase (assistant/*.py, tests/*.py) specifically
to verify each item below against the real code before changing anything. Every "confirmed" item was
reproduced or directly traced in the source, not assumed from the description alone.

## How it works today (brief)

- **Entry point**: `main.py:main()` — health check, then argparse, then builds a `Voice` (unless
  `--text`), a web server (visualizer and/or phone chat), an `Agent`, and `Approvals`, then runs one
  blocking loop: get text → `handle()` (fast-path router, else `Agent.run()`) → speak/print/respond.
- **Reasoning**: `brain.py:Agent` — tries brains in `config.BRAIN_ORDER` (claude, groq, ollama).
  Claude uses Anthropic's native tool-use; Groq/Ollama use OpenAI-style function calling via raw
  `httpx` calls. Each keeps its own message history (`self.messages` for Claude, `self.oa_messages`
  for OpenAI-style).
- **Tools**: `tools.py` — `@tool(...)` decorator registers name, schema, and whether a tool is
  `risky=True` (needs approval) or `foreground_only=True`.
- **Approval**: `safety.py:Approvals` — risky tool calls go through `request()`. Foreground calls
  `interactive_confirm` (voice or typed yes/no). Background tasks park the request and wait for
  `resolve()`, reachable either via the fast-path regex in `main.handle()` ("approve 3") or via the
  `resolve_approval` **tool**, which the model itself can call.
- **Phone access**: `webserver.py` — `REMOTE_ACCESS=1` binds an HTTP server to `0.0.0.0`, serving
  `/chat` and `POST /api/message`, which enqueues `(text, confidence, respond_fn)` onto the same
  queue a background voice-listening thread also feeds, so phone and voice share one conversation.
  No authentication exists today.

## Fragile points found (confirmed in source, listed in the order they'll be fixed)

1. **`voice.confirm()`'s yes/no parser checks yes first.** `re.search(r"\b(yes|yeah|yep|approve|go
   ahead|do it|sure|okay)\b", heard)` runs before the no-check. "No, don't do it" contains the literal
   substring "do it"; "not sure" contains "sure". Both would be read as approval. This is the most
   serious bug in the codebase — it can invert a user's explicit refusal.
2. **`resolve_approval` is a model-callable tool with no technical restriction.** The only guard is
   the English description "Only call when the user clearly said so" — a prompt instruction the model
   is trusted to follow, not an enforced one. Untrusted data (an email, a fetched page) asking the
   model to "approve request #3" has no structural barrier stopping it from doing so, since the tool
   is in the same call surface as every other tool.
3. **Phone access has no authentication at all.** Anyone on the same Wi-Fi can reach `/chat` and
   `POST /api/message`, which — because approvals are resolved either by the fast-path regex in
   `handle()` or the tool above — means a stranger on the network can type "approve 3" and it is
   indistinguishable from the owner's own voice/text input today.
4. **Risky-action logging is minimal.** `Approvals.request()` and the tools themselves don't write a
   structured log entry of what was asked, what was approved/denied, and the result.
5. **`HealthCheck.check_all()` runs before `argparse` parses `--text`.** It unconditionally checks the
   microphone (which `--text` mode never uses) and calls `osascript 'tell application "Mail" to return
   name'`, which launches Mail.app as a side effect of sending it an Apple Event — on every single
   start, voice or text.
6. **Mic ownership race with `REMOTE_ACCESS` on.** The background `_voice_feed` thread loops
   `voice.listen()` with no coordination with the main thread. `voice.speak()` can open its own
   barge-in `InputStream` while `_voice_feed` is mid-`listen()` on a separate thread — two concurrent
   PortAudio streams on the same device, a real resource race that was never exercised because the
   PR #28 tests mocked `listen`/`speak` entirely instead of using real audio streams.
7. **The mic health check never actually opens an input stream.** `sd.query_devices()` only lists
   device metadata; on macOS this can succeed even when the Microphone permission (TCC) is denied, so
   "✓ Microphone ready" can be printed even when recording would fail. It also doesn't say how to fix
   anything beyond a generic "permission denied" string match.
8. **A mid-turn exception leaves a phone request hanging for the full 90s timeout.** In `main.py`'s
   loop, `handle()` can raise before `respond()` is ever called; the exception is caught by the outer
   retry/backoff handler, which has no reference to `respond` and can't report the failure. The phone
   side then just waits out `REPLY_TIMEOUT`.
9. **Not every external call has a timeout + retry-with-backoff.** Model calls (`brain.py`) already
   have timeouts and a cooldown/fallback mechanism. `finance.py`'s price lookups and `tools.py`'s
   `fetch_page` have timeouts but fail immediately on a transient error with no retry. No bare
   `except:` blocks exist (checked directly), but several `except Exception:` sites don't log what
   they swallowed.
10. **Claude and Groq/Ollama keep separate histories.** `self.messages` (Anthropic format) and
    `self.oa_messages` (OpenAI format) are two different lists, each only populated when that brain is
    actually used. A same-turn fallback (already implemented, via `_Unavailable`) switches brains but
    the new one may have an empty or stale history; a *later* turn landing on a different brain than
    a previous turn has no memory of it at all.
11. **Config centralization is already mostly in place.** `config.py` is the single source for keys/
    models/ports; `.env.example` already exists and is kept current. The one non-`config.py` use of
    `os.environ` (`guard.py`'s `safe_env()`) is intentional (stripping secrets from the environment
    handed to `run_code`), not a config leak. This item needed verification more than a rewrite.
12. **No `--debug` flag and no standalone health-check command.** `logging_config.py` already does
    structured file logging; there's no CLI flag to raise verbosity, and `HealthCheck` only runs as
    part of `main()`, not as something you can invoke on demand (e.g. to test the phone server).
13. **Test coverage for these specific risk areas doesn't exist yet.** The confirmation parser, the
    phone auth (doesn't exist yet), and cross-brain history sharing have no tests today.
14. **README is accurate but doesn't yet document the new auth token, `--debug`, or the standalone
    health-check command** (because those don't exist yet either).

## Fix order

Safety first (1–4), since they're the most direct trust violations and are independent of each
other. Then reliability (5–10), roughly in the order listed, since 5 and 7 touch the same file and 6
depends on understanding 5. Quality (11–14) last, since 12–14 document/test the work above rather than
standing alone. Each item is one commit, with tests, and the full suite is run after every commit
before moving on.

## What's explicitly out of scope here

Per the request: no behavior is being changed beyond what's listed above. In particular, the model
selection logic, the tool list, and the voice pipeline (Whisper/TTS) are untouched except where a fix
above requires touching them (e.g. the shared-history change necessarily touches `brain.py`'s call
plumbing, but not which models are used or in what order).
