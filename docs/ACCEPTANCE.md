# Jarvis acceptance list

What Jarvis has to do, taken from Surendra's own examples since Dec 15. The bar is how Alexa, Gemini Live and a Claude
voice call behave. Run the automated part after every change. If any line fails, the change isn't done:

    python -m pytest -q tests/test_acceptance.py tests/test_quiet_mic_dec17.py tests/test_realistic_conversations.py tests/test_faults.py tests/test_push_to_talk_parakeet.py

"Mac" items can only be checked by talking to Jarvis on the MacBook. Last automated run: all passing (Dec 17).

## Hearing you

| # | What should happen | How it's checked |
|---|---|---|
| 1 | It hears a soft voice in a quiet room | `test_mac_run_dec17.py` (quiet voice tests) |
| 2 | Whisper expects your words: WhatsApp, Chrome, careers, the names you message, and anything in `WHISPER_HINTS` | `test_whisper_expects_his_words` |
| 3 | When it isn't sure of the words of a command, it asks "Did you say ...?" before doing anything | `test_unsure_words_are_checked_before_anything_is_done` |
| 4 | Noise that Whisper turns into repeated phrases ("no. no. no. no.") is never taken as an answer | `test_whisper_repeating_itself_is_spotted`, `test_replay_approval_answers` |
| 5 | You can pick the model that hears you best | Mac: `python -m assistant --hearing-test` |
| 6 | It starts understanding while you are still talking (streaming) | Not built yet |
| 31 | When the Mac's microphone level is turned down, it says so at startup and when your voice comes through faintly, with the setting to change, and never tells you to raise the bar | `test_quiet_mic_dec17.py` |
| 32 | A soft voice that Whisper's speech detector drops is still transcribed | `test_a_soft_voice_the_speech_detector_drops_is_still_transcribed` |
| 34 | Push to talk: hold Control+Space (`PUSH_TO_TALK=on` or `only`) and everything said while it's held is heard, however quietly, with no wake word | `test_push_to_talk_parakeet.py`; Mac: `python -m assistant --ptt-test`, then a real request |
| 35 | Pressing the push-to-talk key while Jarvis talks, waits for the wake word or waits for a follow-up listens at once | `test_push_to_talk_parakeet.py` |
| 36 | Parakeet can hear you instead of Whisper (`STT_ENGINE=parakeet`), Whisper takes over if Parakeet can't run, and the hearing test compares them | `test_push_to_talk_parakeet.py`; Mac: `--get-parakeet`, then `--hearing-test` |

## Answering fast

| # | What should happen | How it's checked |
|---|---|---|
| 7 | Open an app, search in Chrome, open a website, time, volume, music, timers, mute and WhatsApp to a contact are answered on the Mac in under a second, with no AI call | `test_simple_commands_answer_instantly_without_the_ai` |
| 8 | When Groq asks it to wait more than a few seconds, Ollama answers instead | `test_a_long_groq_wait_goes_to_ollama_instead_of_sitting_silent` |
| 9 | It ends your turn about 1.3 seconds after you stop | `test_quick_turn_taking` |
| 10 | It says "one moment" or "on it" before anything slow | `test_rate_limit_mid_turn_message`, existing acknowledgement tests |
| 11 | Spoken replies are one to three sentences | `test_replies_are_spoken_short` |

## Understanding how you talk

| # | What should happen | How it's checked |
|---|---|---|
| 12 | "Open Chrome and search for X", "go to Chrome and search", "search X in Chrome", and "search for X" right after opening Chrome all search in Chrome | `test_replay_again_open_chrome_then_search`, `test_chrome_phrases_go_straight_to_the_browser` |
| 13 | "No, I meant Y" or "it's not X, it's Y" searches again with the right words, and spelling a word out letter by letter works | `test_replay_correction_searches_again_with_the_right_word`, `test_corrections_redo_the_last_search` |
| 14 | "Open WhatsApp and send hi to Ramya", including Whisper's "what's up and send hi mrs. to Ramya" | `test_replay_open_whatsapp_then_send_hi_to_ramya` |
| 15 | One word on its own ("Videos") or an app it can't find ("open virtual") gets a short question, not a file search | `test_replay_one_word_videos_asks_what_he_meant`, `test_replay_open_virtual_asks_instead_of_searching_files` |
| 16 | "Open Google Careers" opens the search in Chrome without the AI | `test_replay_open_google_careers_needs_no_ai` |
| 17 | Uh, um, "okay okay", "yaar", "na" and saying the wake word first don't change what it does | `test_realistic_conversations.py` |
| 18 | Markets, invest questions and everyday requests are answered with live data, never from memory | `test_market_analysis.py`, `test_interrupt_and_markets.py` |

## Asking before acting

| # | What should happen | How it's checked |
|---|---|---|
| 19 | Nothing is sent without a clear yes, and it reads out who and what | `test_whatsapp_asks_with_exact_person_and_words_and_sends_only_on_yes` |
| 20 | Everyday yeses count: okay, sure, that's all right, send it, go ahead | `test_replay_approval_answers` |
| 21 | Asked again, it asks in a few words ("Yes or no?"), not the whole thing | `test_replay_approval_is_asked_briefly_the_second_time` |
| 22 | When macOS blocks something (Accessibility, Files and Folders), it says which switch to turn on | `test_mac_run_dec17.py` (Accessibility tests) |

## Conversation and interrupting

| # | What should happen | How it's checked |
|---|---|---|
| 23 | It stays quiet until "hey Jarvis", then you keep talking without it for 2 minutes | `test_after_a_reply_it_keeps_listening_without_the_wake_word`, `test_after_two_quiet_minutes_it_waits_for_the_wake_word_again` |
| 24 | "Thanks" or "goodbye" ends the conversation; "shut down" ends Jarvis | `test_goodbye_ends_the_conversation_but_quit_ends_the_program` |
| 25 | You can talk over it and it stops and listens | `test_barge_in_pauses_listens_then_stops_for_a_real_user` and the other barge-in tests |
| 26 | Talking over it works on the laptop speakers (macOS echo cancelling) | Mac only. If it fails, Jarvis tries once more with a fresh audio engine, then says once that you can say "stop" clearly, press Enter, or use headphones |

## Staying up

| # | What should happen | How it's checked |
|---|---|---|
| 27 | It never dies on an error: it says something went wrong and keeps listening | `test_a_crash_inside_jarvis_is_said_and_it_keeps_going`, `test_whisper_nonsense_never_crashes` |
| 28 | Only one copy runs, and the one started at login steps aside when you start it in Terminal | `test_mac_run_dec17.py` |
| 29 | It comes back after the Mac sleeps or the mic disconnects | `test_listening_and_shutdown.py` |
| 30 | Long jobs run in the background and tell you when they're done | `test_background_task_runs_and_notifies` |
| 33 | A browser tab closing doesn't print a traceback | `test_a_browser_tab_closing_mid_request_prints_no_traceback` |
