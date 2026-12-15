// Mobile chat client for Jarvis: talks to the SAME backend (same conversation, same tools, same
// approval flow) as the voice loop on the Mac, over a plain HTTP POST. Voice input uses the browser's
// own speech recognition (nothing is routed through the Mac's Whisper) - note this only works in a
// "secure context" (https:, or http://localhost): a plain http://<lan-ip> page, which is what this is
// when opened from a phone, will likely have it blocked by the browser. Text input always works.

const log = document.getElementById("log");
const form = document.getElementById("bar");
const input = document.getElementById("text");
const micBtn = document.getElementById("mic");

// The token comes from the link Jarvis prints on the Mac (?token=...), and is remembered per
// browser so reopening the page later doesn't need the link again. Without it every request is
// rejected by the server - this page has no other way to prove it's really you.
const urlToken = new URLSearchParams(location.search).get("token");
if (urlToken) {
  try { localStorage.setItem("jarvisToken", urlToken); } catch (err) { /* private browsing, etc. */ }
}
let authToken = "";
try { authToken = urlToken || localStorage.getItem("jarvisToken") || ""; } catch (err) { authToken = urlToken || ""; }
if (!authToken) {
  addMsg("No access token in this link. Open the exact link Jarvis printed on the Mac when remote access started.", "bot");
}

function addMsg(text, who, pending) {
  const el = document.createElement("div");
  el.className = `msg ${who}` + (pending ? " pending" : "");
  el.textContent = text;
  log.appendChild(el);
  log.scrollTop = log.scrollHeight;
  return el;
}

async function send(text) {
  text = text.trim();
  if (!text) return;
  addMsg(text, "user");
  input.value = "";
  await post("/api/message", { text });
}

// POST to Jarvis and show what comes back: the final reply, or a yes/no question that a risky
// action (sending an email, running code...) needs first. Answering it posts to /api/approval,
// which in turn comes back with the reply (or another question).
async function post(path, payload) {
  const placeholder = addMsg("...", "bot", true);
  try {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Jarvis-Token": authToken },
      body: JSON.stringify(payload),
    });
    if (r.status === 401) {
      placeholder.remove();
      addMsg("Rejected: missing or wrong token. Reopen the link Jarvis printed on the Mac.", "bot");
      return;
    }
    if (r.status === 429) {
      placeholder.remove();
      addMsg("Too many requests - wait a moment and try again.", "bot");
      return;
    }
    const data = await r.json();
    placeholder.remove();
    if (data.approval) {
      askApproval(data.approval);
      return;
    }
    const reply = data.reply || data.error || "(no reply)";
    addMsg(reply, "bot");
    speak(reply);
  } catch (err) {
    placeholder.remove();
    addMsg("Couldn't reach Jarvis - check you're on the same Wi-Fi as the Mac.", "bot");
  }
}

function askApproval(approval) {
  const box = addMsg(`I need your approval to ${approval.description}`, "bot");
  box.classList.add("approval");
  speak(`I need your approval to ${approval.description.split("\n")[0]}`);
  const row = document.createElement("div");
  row.className = "approval-buttons";
  const answer = (approve) => {
    row.remove();
    addMsg(approve ? "Approve" : "Deny", "user");
    post("/api/approval", { id: approval.id, approve });
  };
  for (const [label, approve] of [["Approve", true], ["Deny", false]]) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.className = approve ? "approve" : "deny";
    b.addEventListener("click", () => answer(approve));
    row.appendChild(b);
  }
  box.appendChild(row);
  log.scrollTop = log.scrollHeight;
}

form.addEventListener("submit", (e) => {
  e.preventDefault();
  send(input.value);
});

function speak(text) {
  try {
    if (!("speechSynthesis" in window)) return;
    const u = new SpeechSynthesisUtterance(text);
    speechSynthesis.speak(u);
  } catch (err) {
    // speech synthesis not available: the reply is still shown as text, nothing lost
  }
}

// ---- optional voice input (browser's own recognition, not the Mac's Whisper) ----
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
if (!Recognition) {
  micBtn.remove();
} else {
  const rec = new Recognition();
  rec.lang = "en-US";
  rec.interimResults = false;
  let listening = false;

  micBtn.addEventListener("click", () => {
    if (listening) { rec.stop(); return; }
    try {
      rec.start();
      listening = true;
      micBtn.classList.add("listening");
    } catch (err) {
      addMsg("Voice input needs a secure page (https) - this plain http page can't use the microphone. Type instead.", "bot");
    }
  });
  rec.onresult = (e) => {
    const heard = e.results[0][0].transcript;
    input.value = heard;
    send(heard);
  };
  rec.onerror = (e) => {
    if (e.error === "not-allowed" || e.error === "service-not-allowed") {
      addMsg("Microphone access was blocked - on a plain http page (not https/localhost), Chrome often disables this. Type instead.", "bot");
    }
  };
  rec.onend = () => { listening = false; micBtn.classList.remove("listening"); };
}

addMsg("Connected. Ask me anything, or tap the mic if it's available on your phone.", "bot");
