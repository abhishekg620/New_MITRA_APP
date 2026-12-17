const messageBox = document.querySelector("#messages");
const chatHistory = [];
const form = document.querySelector("#chat-form");
const input = document.querySelector("#chat-input");
const sendButton = document.querySelector("#send-button");
const statusText = document.querySelector("#chat-status");
const companion = document.querySelector("#companion-toggle");
const speakToggle = document.querySelector("#speak-toggle");
const petPanel = document.querySelector("#pet-panel");
const petToggle = document.querySelector("#pet-toggle");
const petMessages = document.querySelector("#pet-messages");
const petInput = document.querySelector("#pet-input");
const petStatus = document.querySelector("#pet-status");
const petPresence = document.querySelector("#pet-presence");
const petLiveIndicator = document.querySelector("#pet-live-indicator");
const petLiveDot = document.querySelector("#pet-live-dot");
const petForm = document.querySelector("#pet-form");
const petReviewButton = document.querySelector("#pet-review");
const wakeButton = document.querySelector("#pet-wake-toggle");
const gestureButton = document.querySelector("#pet-gesture-toggle");
const installButton = document.querySelector("#install-button");
const gestureView = document.querySelector("#gesture-view");
const gestureVideo = document.querySelector("#gesture-video");
const gestureName = document.querySelector("#gesture-name");
let busy = false;
let activeConversationId = null;
let activeRequestController = null;
let recognizer = null;
let petRecognizer = null;
let petReviewMode = false;
let wakeEnabled = false;
let wakeAwaitingQuestion = false;
let wakePaused = false;
let wakeRecognizer = null;
let wakeStartTimer = null;
let lastAssistantReply = "";
let deferredInstallPrompt = null;
let gestureMode = false;
let gestureStream = null;
let gestureRecognizer = null;
let gestureFrameId = null;
let gestureLastVideoTime = -1;
let gestureLastInferenceAt = 0;
let gestureCandidate = "";
let gestureCandidateCount = 0;
let gestureLastActionAt = 0;
let gestureActionArmed = true;

function addPetMessage(role, text) {
  const paragraph = document.createElement("p");
  paragraph.className = "pet-bubble " + (role === "user" ? "pet-user-message" : "pet-bot-message");
  paragraph.textContent = text;
  petMessages.append(paragraph);
  petMessages.scrollTop = petMessages.scrollHeight;
  return paragraph;
}

function setPetStatus(text, listening = false) {
  petStatus.textContent = text;
  petLiveIndicator.classList.toggle("active", listening || gestureMode);
  petLiveDot.hidden = !(listening || gestureMode);
  petPresence.textContent = gestureMode ? "Gestures on · camera active" : listening ? "Sun raha hoon · Mitra bolo" : "Aapka robo pet";
}

function appendInlineMarkdown(parent, text) {
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|https:\/\/[^\s<>]+)/g;
  let lastIndex = 0;
  for (const match of text.matchAll(pattern)) {
    parent.append(document.createTextNode(text.slice(lastIndex, match.index)));
    const token = match[0];
    if (token.startsWith("**")) {
      const strong = document.createElement("strong"); strong.textContent = token.slice(2, -2); parent.append(strong);
    } else if (token.startsWith("`")) {
      const code = document.createElement("code"); code.textContent = token.slice(1, -1); parent.append(code);
    } else {
      const link = document.createElement("a"); link.href = token.replace(/[),.!?]+$/, "");
      link.textContent = token; link.target = "_blank"; link.rel = "noopener noreferrer"; parent.append(link);
    }
    lastIndex = match.index + token.length;
  }
  parent.append(document.createTextNode(text.slice(lastIndex)));
}

function highlightCode(codeElement, text, language) {
  const python = ["py", "python"].includes(language);
  const tokenPattern = python
    ? /(#.*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:False|True|None|and|as|assert|async|await|class|def|del|elif|else|except|finally|for|from|if|import|in|is|lambda|not|or|pass|raise|return|try|while|with|yield)\b|\b\d+(?:\.\d+)?\b)/g
    : /(\/\/.*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b(?:async|await|break|case|catch|class|const|continue|default|else|export|extends|false|for|from|function|if|import|in|let|new|null|return|switch|this|throw|true|try|var|while|yield)\b|\b\d+(?:\.\d+)?\b)/g;
  let lastIndex = 0;
  for (const match of text.matchAll(tokenPattern)) {
    codeElement.append(document.createTextNode(text.slice(lastIndex, match.index)));
    const token = match[0];
    const span = document.createElement("span");
    span.className = token.startsWith("//") || (python && token.startsWith("#")) ? "code-comment"
      : /^["'`]/.test(token) ? "code-string"
        : /^\d/.test(token) ? "code-number" : "code-keyword";
    span.textContent = token; codeElement.append(span);
    lastIndex = match.index + token.length;
  }
  codeElement.append(document.createTextNode(text.slice(lastIndex)));
}

function renderMarkdown(container, text) {
  container.replaceChildren();
  const chunks = String(text).split(/```([\w-]*)\n?([\s\S]*?)```/g);
  for (let index = 0; index < chunks.length; index += 1) {
    if (index % 3 === 1) continue;
    if (index % 3 === 2) {
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      const language = (chunks[index - 1] || "plain").toLowerCase();
      code.className = "language-" + language;
      if (["js", "javascript", "ts", "typescript", "py", "python"].includes(language)) highlightCode(code, chunks[index], language);
      else code.textContent = chunks[index];
      pre.append(code); container.append(pre); continue;
    }
    const block = chunks[index];
    if (!block) continue;
    for (const paragraphText of block.split(/\n{2,}/)) {
      if (!paragraphText) continue;
      const paragraph = document.createElement("p");
      const lines = paragraphText.split("\n");
      lines.forEach((line, lineIndex) => {
        if (lineIndex) paragraph.append(document.createElement("br"));
        appendInlineMarkdown(paragraph, line);
      });
      container.append(paragraph);
    }
  }
}

function openPetPanel() {
  petPanel.classList.remove("hidden");
  petToggle.setAttribute("aria-expanded", "true");
  petToggle.setAttribute("aria-label", "Mitra robo pet band karein");
}

function closePetPanel() {
  petPanel.classList.add("hidden");
  petToggle.setAttribute("aria-expanded", "false");
  petToggle.setAttribute("aria-label", "Mitra robo pet kholein");
}

petToggle.addEventListener("click", () => petPanel.classList.contains("hidden") ? openPetPanel() : closePetPanel());
document.querySelector("#pet-close").addEventListener("click", closePetPanel);

function addMessage(role, text, metadata = {}) {
  const article = document.createElement("article");
  article.className = "message" + (role === "user" ? " user" : "");
  const avatar = document.createElement("span");
  avatar.className = "avatar";
  avatar.textContent = role === "user" ? "A" : "M";
  const body = document.createElement("div");
  const name = document.createElement("small");
  name.textContent = role === "user" ? "AAP" : "MITRA";
  const paragraph = document.createElement(role === "assistant" ? "div" : "p");
  paragraph.className = "message-content";
  if (role === "assistant") renderMarkdown(paragraph, text);
  else paragraph.textContent = text;
  body.append(name, paragraph);
  const actions = document.createElement("div");
  actions.className = "message-actions";
  if (role === "assistant") {
    const copy = document.createElement("button");
    copy.type = "button"; copy.textContent = "Copy"; copy.title = "Jawab copy karein";
    copy.addEventListener("click", async () => { try { await navigator.clipboard.writeText(paragraph.textContent); statusText.textContent = "Jawab copy ho gaya."; } catch { statusText.textContent = "Copy allow nahi hui."; } });
    const regenerate = document.createElement("button");
    regenerate.type = "button"; regenerate.textContent = "Regenerate"; regenerate.title = "Naya jawab banayein";
    regenerate.addEventListener("click", () => window.mitraRegenerateLast?.(article));
    actions.append(copy, regenerate);
  } else {
    const edit = document.createElement("button");
    edit.type = "button"; edit.textContent = "Edit"; edit.title = "Message edit karein";
    edit.addEventListener("click", () => window.mitraEditMessage?.(activeConversationId, article.dataset.messageId, paragraph.textContent));
    actions.append(edit);
  }
  body.append(actions);
  if (metadata.id) article.dataset.messageId = metadata.id;
  article.append(avatar, body);
  messageBox.append(article);
  messageBox.scrollTop = messageBox.scrollHeight;
  return paragraph;
}

window.mitraNewChat = function () {
  activeConversationId = null;
  chatHistory.length = 0;
  lastAssistantReply = "";
  messageBox.replaceChildren();
  addMessage("assistant", "Namaste! Main Mitra hoon. Sawal poochhein, apna kaam check karayein, ya idea par saath mein kaam karein.");
  petMessages.replaceChildren();
  addPetMessage("assistant", "Nayi chat shuru ho gayi. Main yahin hoon.");
  statusText.textContent = "Nayi chat taiyar hai.";
};

window.mitraLoadConversation = function (conversation, messages) {
  activeConversationId = conversation?.id || null;
  chatHistory.length = 0;
  messageBox.replaceChildren();
  petMessages.replaceChildren();
  for (const item of messages || []) {
    if (item.role !== "user" && item.role !== "assistant") continue;
    chatHistory.push({ role: item.role, content: item.content });
    addMessage(item.role, item.content, { id: item.id });
  }
  if (!chatHistory.length) addMessage("assistant", "Namaste! Main Mitra hoon. Hindi ya Hinglish mein baat karein.");
  addPetMessage("assistant", "Chat khul gayi. Aap yahin se baat jaari rakh sakte hain.");
  statusText.textContent = conversation?.title || "Aapki saved chat khuli hai.";
};
window.mitraConversationId = () => activeConversationId;
window.mitraRegenerateLast = function (article) {
  const lastUser = [...chatHistory].reverse().find((item) => item.role === "user");
  if (!lastUser || busy) return;
  if (chatHistory.at(-1)?.role === "assistant") chatHistory.pop();
  article?.remove();
  return sendMessage(lastUser.content, { regenerate: true });
};

function say(text, onEnd = null) {
  if (!speakToggle.checked || !window.speechSynthesis) {
    onEnd?.();
    return;
  }
  window.speechSynthesis.cancel();
  const voice = new SpeechSynthesisUtterance(text);
  voice.lang = "hi-IN";
  voice.onend = () => onEnd?.();
  voice.onerror = () => onEnd?.();
  window.speechSynthesis.speak(voice);
}

async function sendMessage(text, { viaPet = false, reviewMode = false, onSpeechEnd = null, regenerate = false } = {}) {
  text = text.trim();
  if (!text || busy) {
    onSpeechEnd?.();
    return false;
  }
  if (!window.mitraIsAuthenticated?.()) {
    window.mitraOpenAuth?.("register");
    statusText.textContent = "Chat shuru karne ke liye sign in ya sign up karein.";
    setPetStatus("Pehle sign in karein, phir Mitra chat karega.");
    onSpeechEnd?.();
    return false;
  }
  let userTarget = null;
  if (!regenerate) {
    chatHistory.push({ role: "user", content: text });
    if (viaPet) addPetMessage("user", text);
    else userTarget = addMessage("user", text);
  }
  if (!viaPet) input.value = "";
  busy = true;
  input.disabled = true;
  sendButton.disabled = true;
  sendButton.textContent = "Soch raha...";
  document.querySelector("#stop-button")?.classList.add("is-visible");
  statusText.textContent = "Mitra jawab taiyar kar raha hai...";
  document.querySelector("#pet-send").disabled = true;
  setPetStatus(reviewMode ? "Aapka kaam dhyan se check kar raha hoon..." : "Aapka jawab taiyar kar raha hoon...");
  const replyTarget = viaPet ? addPetMessage("assistant", "") : addMessage("assistant", "");
  activeRequestController = new AbortController();
  try {
    const response = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, conversation_id: activeConversationId, model: window.mitraSelectedModel?.(), companionMode: companion.checked, reviewMode, regenerate, ...(window.mitraChatOptions?.() || {}) }),
      signal: activeRequestController.signal,
    });
    if (!response.ok) {
      const result = await response.json().catch(() => ({}));
      throw new Error(result.error || "Jawab nahi aa paya.");
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    let answer = "";
    let completed = {};
    while (true) {
      const { value, done } = await reader.read();
      pending += decoder.decode(value || new Uint8Array(), { stream: !done });
      const events = pending.split("\n\n");
      pending = events.pop() || "";
      for (const eventText of events) {
        const line = eventText.split("\n").find((part) => part.startsWith("data:"));
        if (!line) continue;
        let event;
        try { event = JSON.parse(line.slice(5).trim()); } catch { continue; }
        if (event.error) throw new Error(event.error);
        if (typeof event.delta === "string") {
          answer += event.delta;
          replyTarget.textContent = answer;
          messageBox.scrollTop = messageBox.scrollHeight;
          petMessages.scrollTop = petMessages.scrollHeight;
        }
        if (event.done) completed = event;
      }
      if (done) break;
    }
    if (!answer.trim()) throw new Error("AI se khaali jawab aaya.");
    renderMarkdown(replyTarget, answer);
    if (completed.conversation_id) activeConversationId = completed.conversation_id;
    if (userTarget?.isConnected && completed.user_message_id) userTarget.closest("article").dataset.messageId = completed.user_message_id;
    chatHistory.push({ role: "assistant", content: answer });
    lastAssistantReply = answer;
    window.dispatchEvent(new CustomEvent("mitra:conversation-updated", { detail: { id: activeConversationId, title: chatHistory.find((item) => item.role === "user")?.content || "Nayi chat" } }));
    statusText.textContent = companion.checked ? "Private Companion mode chalu hai." : "Mitra sun raha hai.";
    setPetStatus(reviewMode ? "Review diya—zaroori jagah dobara verify karein." : "Jawab taiyar hai.");
    say(answer, onSpeechEnd);
  } catch (error) {
    if (replyTarget?.isConnected) replyTarget.closest("article, p")?.remove();
    if (error.name === "AbortError") {
      statusText.textContent = "Jawab rok diya.";
      setPetStatus("Jawab rok diya.");
      onSpeechEnd?.();
      return false;
    }
    const message = error.message || "Kuch gadbad hui. Phir koshish karein.";
    if (viaPet) addPetMessage("assistant", message);
    else addMessage("assistant", message);
    statusText.textContent = error.message || "Dobara koshish karein.";
    setPetStatus(message);
    onSpeechEnd?.();
  } finally {
    busy = false;
    activeRequestController = null;
    document.querySelector("#stop-button")?.classList.remove("is-visible");
    input.disabled = false;
    sendButton.disabled = false;
    sendButton.textContent = "Bhejein ↑";
    document.querySelector("#pet-send").disabled = false;
    if (!viaPet) input.focus();
  }
  return true;
}

document.querySelector("#stop-button")?.addEventListener("click", () => activeRequestController?.abort());

form.addEventListener("submit", (event) => {
  event.preventDefault();
  sendMessage(input.value);
});

document.querySelector("#clear-chat").addEventListener("click", () => {
  window.mitraNewChat();
  window.dispatchEvent(new Event("mitra:new-chat"));
  if (window.speechSynthesis) window.speechSynthesis.cancel();
});

function setReviewMode(active) {
  petReviewMode = active;
  petReviewButton.classList.toggle("active", active);
  petInput.placeholder = active ? "Apna sawal, jawab ya kaam paste karein..." : "Mitra se kuch poochhein...";
  setPetStatus(active ? "Kaam check ke liye question, task aur apna answer paste karein." : "Review mode band hai.");
  if (active) petInput.focus();
}

petReviewButton.addEventListener("click", () => setReviewMode(!petReviewMode));
petForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const reviewMode = petReviewMode;
  const text = petInput.value;
  if (!text.trim() || busy) return;
  petInput.value = "";
  setReviewMode(false);
  sendMessage(text, { viaPet: true, reviewMode });
});

function lastUserTask() {
  return [...chatHistory].reverse().find((message) => message.role === "user")?.content || "";
}

function recheckLastWork() {
  const work = lastUserTask();
  if (!work) {
    openPetPanel();
    setReviewMode(true);
    return;
  }
  sendMessage("Mere pichhle kaam aur uske review ko dobara check karo. Agar pehle galti reh gayi ho to seedha batao, sahi jawab ka reason do, aur agar context kam ho to sawal poochho.", { viaPet: true, reviewMode: true });
}

function speechRecognitionType() {
  return window.SpeechRecognition || window.webkitSpeechRecognition || null;
}

document.querySelector("#pet-mic").addEventListener("click", () => {
  const SpeechRecognition = speechRecognitionType();
  if (!SpeechRecognition) {
    setPetStatus("Is browser mein voice input available nahi hai.");
    return;
  }
  if (petRecognizer) {
    petRecognizer.stop();
    return;
  }
  petRecognizer = new SpeechRecognition();
  petRecognizer.lang = "hi-IN";
  petRecognizer.interimResults = false;
  petRecognizer.onstart = () => {
    document.querySelector("#pet-mic").classList.add("listening");
    setPetStatus("Bolna shuru karein...", true);
  };
  petRecognizer.onresult = (event) => {
    petInput.value = event.results[0][0].transcript;
    petForm.requestSubmit();
  };
  petRecognizer.onerror = (event) => {
    setPetStatus(event.error === "not-allowed" ? "Mic permission allow karke dobara dabayein." : "Awaaz samajh nahi aayi. Dobara koshish karein.");
  };
  petRecognizer.onend = () => {
    petRecognizer = null;
    document.querySelector("#pet-mic").classList.remove("listening");
    if (!wakeEnabled) setPetStatus("Mic band hai.");
  };
  try { petRecognizer.start(); } catch { petRecognizer = null; setPetStatus("Mic shuru nahi hua. Dobara koshish karein."); }
});

function scheduleWakeListening() {
  clearTimeout(wakeStartTimer);
  if (!wakeEnabled || document.hidden || wakePaused) return;
  wakeStartTimer = setTimeout(startWakeListening, 650);
}

function finishWakeSpeech() {
  wakePaused = false;
  scheduleWakeListening();
}

function startWakeListening() {
  const SpeechRecognition = speechRecognitionType();
  if (!wakeEnabled || wakePaused || document.hidden || wakeRecognizer) return;
  if (!SpeechRecognition) {
    stopWakeMode();
    setPetStatus("Wake word ke liye Chrome ya Edge ka supported version chahiye.");
    return;
  }
  const current = new SpeechRecognition();
  current.lang = "hi-IN";
  current.continuous = false;
  current.interimResults = false;
  current.onstart = () => setPetStatus(wakeAwaitingQuestion ? "Haan, ab apna sawal bolein." : "Sun raha hoon—‘Mitra’ bolkar bulayein.", true);
  current.onresult = (event) => {
    const spoken = event.results[0][0].transcript.trim();
    if (wakeAwaitingQuestion) {
      wakeAwaitingQuestion = false;
      wakePaused = true;
      sendMessage(spoken, { viaPet: true, onSpeechEnd: finishWakeSpeech });
      return;
    }
    if (!/\bmitra\b/i.test(spoken)) return;
    const question = spoken.replace(/^.*?\bmitra\b[\s,:;.!-]*/i, "").trim();
    wakePaused = true;
    if (question) {
      sendMessage(question, { viaPet: true, onSpeechEnd: finishWakeSpeech });
    } else {
      wakeAwaitingQuestion = true;
      say("Haan, bolo.", finishWakeSpeech);
    }
  };
  current.onerror = (event) => {
    if (["not-allowed", "service-not-allowed", "audio-capture"].includes(event.error)) {
      stopWakeMode();
      setPetStatus(event.error === "not-allowed" ? "Mic permission allow karke Hey Mitra chalu karein." : "Voice recognition shuru nahi ho paaya.");
    }
  };
  current.onend = () => {
    if (wakeRecognizer === current) wakeRecognizer = null;
    if (wakeEnabled && !wakePaused && !document.hidden) scheduleWakeListening();
  };
  wakeRecognizer = current;
  try { current.start(); } catch {
    wakeRecognizer = null;
    stopWakeMode();
    setPetStatus("Wake word shuru nahi hua. Dobara try karein.");
  }
}

function stopWakeMode() {
  wakeEnabled = false;
  wakeAwaitingQuestion = false;
  wakePaused = false;
  clearTimeout(wakeStartTimer);
  wakeButton.classList.remove("active");
  wakeButton.textContent = "Hey Mitra chalu";
  petLiveIndicator.classList.toggle("active", gestureMode);
  petLiveDot.hidden = !gestureMode;
  if (wakeRecognizer) {
    const current = wakeRecognizer;
    wakeRecognizer = null;
    try { current.stop(); } catch { }
  }
  if (!gestureMode) setPetStatus("Wake mode band hai.");
}

wakeButton.addEventListener("click", () => {
  if (wakeEnabled) {
    stopWakeMode();
    return;
  }
  if (!speechRecognitionType()) {
    setPetStatus("Wake word ke liye Chrome ya Edge use karein.");
    return;
  }
  wakeEnabled = true;
  wakePaused = false;
  wakeAwaitingQuestion = false;
  wakeButton.classList.add("active");
  wakeButton.textContent = "Hey Mitra band";
  setPetStatus("Mic chalu ho raha hai. ‘Mitra’ bolkar bulayein.", true);
  startWakeListening();
});

function gestureLabel(name) {
  return ({
    Open_Palm: "Khula haath · pet kholna",
    Closed_Fist: "Mutthi · pet band karna",
    Thumb_Up: "👍 · aakhri jawab sunna",
    Thumb_Down: "👎 · aakhri kaam dobara check",
    Victory: "✌️ · voice reply on/off",
    Pointing_Up: "Pointing up",
    ILoveYou: "I love you",
    None: "Haath dikhayein",
  })[name] || name;
}

function handleGesture(name) {
  if (name === "Open_Palm") openPetPanel();
  else if (name === "Closed_Fist") closePetPanel();
  else if (name === "Thumb_Up") {
    if (lastAssistantReply) say(lastAssistantReply);
    else setPetStatus("Abhi sunane ke liye koi jawab nahi hai.");
  } else if (name === "Thumb_Down") recheckLastWork();
  else if (name === "Victory") {
    speakToggle.checked = !speakToggle.checked;
    setPetStatus(speakToggle.checked ? "Voice replies chalu hain." : "Voice replies band hain.");
  }
}

function processGestureFrame() {
  if (!gestureMode || !gestureRecognizer) return;
  const now = performance.now();
  if (gestureVideo.readyState >= 2 && gestureVideo.currentTime !== gestureLastVideoTime && now - gestureLastInferenceAt > 100) {
    gestureLastVideoTime = gestureVideo.currentTime;
    gestureLastInferenceAt = now;
    try {
      const result = gestureRecognizer.recognizeForVideo(gestureVideo, now);
      const top = result.gestures?.[0]?.[0];
      const name = top && top.score > 0.75 ? top.categoryName : "None";
      gestureName.textContent = gestureLabel(name);
      if (name === gestureCandidate) gestureCandidateCount += 1;
      else { gestureCandidate = name; gestureCandidateCount = 1; }
      if (name === "None" && gestureCandidateCount >= 3) gestureActionArmed = true;
      if (name !== "None" && gestureCandidateCount >= 3 && gestureActionArmed && now - gestureLastActionAt > 900) {
        gestureLastActionAt = now;
        gestureActionArmed = false;
        handleGesture(name);
      }
    } catch {
      gestureName.textContent = "Gesture frame read nahi hua.";
    }
  }
  gestureFrameId = requestAnimationFrame(processGestureFrame);
}

async function startGestureMode() {
  if (gestureMode) return;
  if (!navigator.mediaDevices?.getUserMedia) {
    setPetStatus("Camera gesture ke liye secure HTTPS site aur supported browser chahiye.");
    return;
  }
  gestureMode = true;
  openPetPanel();
  gestureView.hidden = false;
  gestureButton.classList.add("active");
  gestureButton.textContent = "Gesture band";
  gestureName.textContent = "Camera permission maang raha hoon...";
  setPetStatus("Camera aapke click ke baad chalu hoga. Frames device par hi rehte hain.", true);
  try {
    gestureStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } }, audio: false });
    gestureVideo.srcObject = gestureStream;
    await gestureVideo.play();
    gestureName.textContent = "Gesture model load ho raha hai...";
    const { FilesetResolver, GestureRecognizer } = await import("https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@1.4.0/vision_bundle.mjs");
    const vision = await FilesetResolver.forVisionTasks("https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@1.4.0/wasm");
    const options = { baseOptions: { modelAssetPath: "https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task", delegate: "GPU" }, runningMode: "VIDEO", numHands: 1 };
    try { gestureRecognizer = await GestureRecognizer.createFromOptions(vision, options); }
    catch { options.baseOptions.delegate = "CPU"; gestureRecognizer = await GestureRecognizer.createFromOptions(vision, options); }
    gestureName.textContent = "Haath dikhayein";
    setPetStatus("Gesture mode chalu hai. Camera frames upload nahi hote.", true);
    processGestureFrame();
  } catch (error) {
    stopGestureMode();
    const message = error.name === "NotAllowedError" ? "Camera permission allow karke gesture mode dobara chalu karein." : "Gesture model load nahi hua. Internet/browser check karein.";
    setPetStatus(message);
  }
}

function stopGestureMode() {
  gestureMode = false;
  if (gestureFrameId) cancelAnimationFrame(gestureFrameId);
  gestureFrameId = null;
  if (gestureStream) gestureStream.getTracks().forEach((track) => track.stop());
  gestureStream = null;
  gestureVideo.srcObject = null;
  gestureRecognizer?.close();
  gestureRecognizer = null;
  gestureView.hidden = true;
  gestureButton.classList.remove("active");
  gestureButton.textContent = "✋ Gesture mode";
  petLiveIndicator.classList.toggle("active", wakeEnabled);
  petLiveDot.hidden = !wakeEnabled;
  if (!wakeEnabled) setPetStatus("Gesture mode band hai.");
}

gestureButton.addEventListener("click", () => gestureMode ? stopGestureMode() : startGestureMode());
document.querySelector("#gesture-stop").addEventListener("click", stopGestureMode);

window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  deferredInstallPrompt = event;
  installButton.hidden = false;
});
installButton.addEventListener("click", async () => {
  if (!deferredInstallPrompt) {
    const isAppleMobile = /iphone|ipad|ipod/i.test(navigator.userAgent);
    setPetStatus(isAppleMobile ? "Safari Share menu → Add to Home Screen chunein." : "Browser menu mein ‘Install Mitra app’ chunein.");
    return;
  }
  deferredInstallPrompt.prompt();
  await deferredInstallPrompt.userChoice;
  deferredInstallPrompt = null;
  installButton.hidden = true;
});
if (!("standalone" in navigator && navigator.standalone) && !matchMedia("(display-mode: standalone)").matches) {
  installButton.hidden = false;
}
window.addEventListener("appinstalled", () => { installButton.hidden = true; setPetStatus("Mitra app install ho gayi."); });

if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js").catch(() => setPetStatus("Offline app install setup available nahi hua."));
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    if (wakeRecognizer) { wakePaused = true; try { wakeRecognizer.stop(); } catch { } }
    if (gestureMode) stopGestureMode();
    if (wakeEnabled) setPetStatus("App background mein hai—wake listening pause hai. Wapas aane par resume hoga.");
  } else if (wakeEnabled) {
    wakePaused = false;
    scheduleWakeListening();
  }
});

document.querySelector("#mic-button").addEventListener("click", () => {
  const SpeechRecognition = speechRecognitionType();
  if (!SpeechRecognition) {
    statusText.textContent = "Voice input ke liye latest Chrome ya Edge mein kholkar dekhein.";
    return;
  }
  if (recognizer) {
    recognizer.stop();
    return;
  }
  recognizer = new SpeechRecognition();
  recognizer.lang = "hi-IN";
  recognizer.interimResults = false;
  const button = document.querySelector("#mic-button");
  button.classList.add("listening");
  statusText.textContent = "Sun raha hoon... bolna shuru karein.";
  recognizer.onresult = (event) => {
    input.value = event.results[0][0].transcript;
    form.requestSubmit();
  };
  recognizer.onerror = (event) => {
    statusText.textContent = event.error === "not-allowed" ? "Mic permission allow karke dobara dabayein." : "Awaaz samajh nahi aayi. Phir bolkar dekhein.";
  };
  recognizer.onend = () => {
    recognizer = null;
    button.classList.remove("listening");
  };
  try {
    recognizer.start();
  } catch {
    recognizer = null;
    button.classList.remove("listening");
    statusText.textContent = "Mic shuru nahi hua. Ek pal baad phir koshish karein.";
  }
});

async function enableAlerts() {
  if (!("Notification" in window)) {
    statusText.textContent = "Is browser mein notifications nahi hain.";
    return;
  }
  const permission = await Notification.requestPermission();
  statusText.textContent = permission === "granted" ? "Alerts chalu hain. Reminder ke waqt tab khula rakhein." : "Browser settings mein notifications allow karein.";
  if (permission === "granted") checkReminders();
}
document.querySelector("#alerts-button").addEventListener("click", enableAlerts);
document.querySelector("#alerts-button-secondary").addEventListener("click", enableAlerts);

const reminderKey = "mitra-reminders-v1";
function getReminders() {
  try {
    const data = JSON.parse(localStorage.getItem(reminderKey) || "[]");
    return Array.isArray(data) ? data : [];
  } catch {
    return [];
  }
}
function saveReminders(items) {
  localStorage.setItem(reminderKey, JSON.stringify(items));
}
function timeLabel(timestamp) {
  return new Intl.DateTimeFormat("hi-IN", { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }).format(new Date(timestamp));
}
function renderReminders() {
  const items = getReminders().sort((a, b) => a.at - b.at);
  const list = document.querySelector("#reminder-list");
  list.replaceChildren();
  const pending = items.filter((item) => !item.done).length;
  document.querySelector("#reminder-count").textContent = String(pending);
  document.querySelector("#reminder-list-count").textContent = items.length + (items.length === 1 ? " item" : " items");
  document.querySelector("#empty-reminders").hidden = items.length > 0;
  for (const reminder of items) {
    const row = document.createElement("li");
    row.className = "reminder-item";
    const icon = document.createElement("span");
    icon.className = "reminder-icon";
    icon.textContent = reminder.done ? "✓" : "◷";
    const copy = document.createElement("div");
    copy.className = "reminder-copy";
    const title = document.createElement("b");
    title.textContent = reminder.text;
    const date = document.createElement("small");
    date.textContent = (reminder.done ? "Yaad dilaya · " : "") + timeLabel(reminder.at);
    copy.append(title, date);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "delete";
    remove.textContent = "×";
    remove.setAttribute("aria-label", "Reminder delete karein");
    remove.addEventListener("click", () => {
      saveReminders(getReminders().filter((item) => item.id !== reminder.id));
      renderReminders();
    });
    row.append(icon, copy, remove);
    list.append(row);
  }
}

document.querySelector("#reminder-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = document.querySelector("#reminder-text").value.trim();
  const at = new Date(document.querySelector("#reminder-time").value).getTime();
  if (!text || !Number.isFinite(at) || at <= Date.now()) {
    statusText.textContent = "Aane wala sahi reminder waqt chunein.";
    return;
  }
  const items = getReminders();
  items.push({ id: crypto.randomUUID(), text, at, done: false });
  saveReminders(items);
  event.currentTarget.reset();
  renderReminders();
  statusText.textContent = "Reminder save ho gaya.";
});

function checkReminders() {
  const items = getReminders();
  let changed = false;
  for (const reminder of items) {
    if (reminder.done || reminder.at > Date.now()) continue;
    reminder.done = true;
    changed = true;
    if ("Notification" in window && Notification.permission === "granted") {
      const alert = new Notification("Mitra reminder", { body: reminder.text, tag: reminder.id });
      alert.onclick = () => window.focus();
    }
    addMessage("assistant", "Yaad dilane ka waqt: " + reminder.text);
  }
  if (changed) {
    saveReminders(items);
    renderReminders();
  }
}

document.querySelectorAll("[data-panel]").forEach((button) => {
  button.addEventListener("click", () => {
    const chatMode = button.dataset.panel === "chat";
    document.querySelector("#chat-panel").classList.toggle("hidden", !chatMode);
    document.querySelector("#reminders-panel").classList.toggle("hidden", chatMode);
    document.querySelectorAll(".nav[data-panel]").forEach((item) => item.classList.toggle("active", item === button));
    document.querySelector("#page-title").textContent = chatMode ? "Aaj kya karna hai?" : "Kaam yaad rahega.";
  });
});
renderReminders();
setInterval(checkReminders, 3000);
