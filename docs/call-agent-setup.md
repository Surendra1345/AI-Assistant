# Away mode and the call agent: setup

Away mode works in two steps, and the second is off until you turn it on.

| Step | What it does | Needs |
|---|---|---|
| 1. Log and alert (default) | While you're away, every WhatsApp call on the Mac is logged. Someone calling again within 5 minutes counts as urgent and your phone rings with an ntfy alert. When you're back, Jarvis tells you who called. | `NTFY_TOPIC` for alerts |
| 2. Answer (`CALL_ANSWER=1`) | A call still ringing after 12 s is answered by the call agent: it says it's Jarvis, your AI assistant, takes a message, and hangs up. | Gemini key, two virtual audio devices, WhatsApp's audio settings |

Only WhatsApp calls reach the Mac. Your Android phone's normal calls never do.

**Before step 2:** automating a personal WhatsApp account may go against WhatsApp's terms and could get the account restricted. Read their current terms first. I haven't checked them.

## 1. Alerts on your phone (ntfy, free)

1. Install **ntfy** from the Play Store.
2. Make up a long random topic name, like `jarvis-` followed by 20 random letters. Anyone who knows the name can read and post to it, so treat it like a password.
3. In the ntfy app, subscribe to that topic.
4. In Jarvis's `.env`: `NTFY_TOPIC=your-topic-name`
5. In Android Settings > Notifications > Do Not Disturb, allow ntfy so urgent alerts ring through.
6. Test: `curl -H "Priority: urgent" -d "Jarvis test" https://ntfy.sh/your-topic-name` should ring your phone.

An alert says only who called and when ("Urgent: Ramya called at 8:52, call back."), at most once per caller every 10 minutes.

## 2. Check that Jarvis can see a ringing call

`python -m assistant --call-watch-test`, then have someone call your Mac on WhatsApp and don't pick up. It should print `ringing: caller 'Name', accept button 'Accept'`. If it doesn't, paste the `buttons:` lines to me; your WhatsApp version may name the buttons differently (`CALL_ACCEPT_LABELS`, `CALL_DECLINE_LABELS`, `CALL_END_LABELS`).

## 3. Audio routing (the risky part: test this before anything else)

Jarvis has to become both ends of the call, so it needs two virtual audio devices. Two, not one, so it never hears its own voice.

1. Install BlackHole (free, open source): `brew install blackhole-2ch blackhole-16ch`, then restart the Mac.
2. In WhatsApp > Settings > Calls (or the audio menu during a call):
   - **Speaker / Output:** BlackHole 2ch. The caller's voice goes there, and Jarvis listens to it (`CALL_IN_DEVICE`).
   - **Microphone / Input:** BlackHole 16ch. Jarvis speaks into it, and the caller hears it (`CALL_OUT_DEVICE`).
3. **The one-hour test:** have a friend call your Mac on WhatsApp and pick up yourself. Then run `python -m assistant --call-audio-test`. It plays a sentence into the call and records 20 s of the caller to `~/Assistant/call-audio-test.wav`.
   - Pass: your friend heard the sentence, and the recording has their voice.
   - If not, the call agent can't work yet, and we've lost an hour, not a week. Tell me what happened.
4. **When you're home:** set WhatsApp's speaker and microphone back to your normal devices, or you won't hear calls. I haven't confirmed whether WhatsApp follows the Mac's default devices or keeps its own setting, so for now this switch is manual.

## 4. Turn on answering

In `.env`: `CALL_ANSWER=1` (optional: `CALL_ANSWER_AFTER=12`, `CALL_MAX_SECONDS=120`, `CALL_VOICE=Sulafat`). Start Jarvis, say "I'm going for breakfast, back in an hour", and have a friend call.

The call agent's wall is enforced in code. It's given only one line: "Surendra is away until about 9:30" for saved contacts, or "Surendra can't take your call right now" for anyone else. It never sees your away note, memory, contacts or files. Its only tools are "take a message" and "end the call". It says it's an AI first, and hangs up after 2 minutes.
