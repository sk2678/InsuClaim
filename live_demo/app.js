const $ = (selector) => document.querySelector(selector);
const transcriptEl = $("#transcript");
const notesEl = $("#notes");
const pinboardEl = $("#pinboard");
const stampEl = $("#stamp");
const penEl = $("#pen");
const neededListEl = $("#neededList");
const teamFeedEl = $("#teamFeed");
const readinessEl = $("#readiness");
const callStatus = $("#callStatus");
const modelLabel = $("#modelLabel");
const pageDate = $("#pageDate");
const micButton = $("#micButton");
const cameraButton = $("#cameraButton");
const cameraStage = $("#cameraStage");
const cameraPreview = $("#cameraPreview");
const frameCanvas = $("#frameCanvas");
const evidenceControls = $("#evidenceControls");
const evidenceType = $("#evidenceType");
const evidenceCaption = $("#evidenceCaption");
const captureButton = $("#captureButton");
const newIntakeButton = $("#newIntakeButton");
const textForm = $("#textForm");
const textInput = $("#textInput");
const fileInput = $("#fileInput");
const packetDialog = $("#packetDialog");
const packetMarkdownEl = $("#packetMarkdown");

const DEFAULT_API_ORIGIN = "http://127.0.0.1:4177";
const API_ORIGIN = window.location.protocol === "file:" ? DEFAULT_API_ORIGIN : window.location.origin;
if (window.location.protocol === "file:") window.location.replace(`${API_ORIGIN}/index.html`);

let generation = 0;
let processing = false;
let micPending = false;
let cameraPending = false;
let resetting = false;
let mediaRecorder = null;
let recordingStream = null;
let recordingChunks = [];
let sendRecordingOnStop = true;
let cameraStream = null;
let isRecording = false;
let sessionId = null;
let state = null;
let writing = false;
const seenNotes = new Set();

const routeLabels = {
  emergency_escalation: ["Escalate to human", "danger"],
  policy_review: ["Policy review", "warning"],
  needs_docs: ["Needs docs", "warning"],
  special_investigation: ["SIU review", "info"],
  ready_for_adjuster: ["Ready for adjuster", "success"],
};

const blockerQuestions = {
  policyholder_name: "Name?",
  policy_number: "Policy number?",
  contact_method: "Best contact?",
  date_of_loss: "When did it happen?",
  loss_location: "Where?",
  loss_description: "What happened?",
};

const teamLabels = {
  local_whisper: "Local Whisper",
  groq_intake: "Groq extraction",
  policy_rules: "Policy rules",
};

const emptyState = {
  route: "needs_docs",
  progress: 0,
  fields: {},
  transcript: [],
  events: [],
  tool_activity: [],
  missing_blockers: [],
  documents: [],
  evidence_photos: [],
  policy: null,
  handoff: {},
  packet_markdown: "# Adjuster handoff\n\nNo packet yet.",
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function isFilled(field) {
  return Boolean(field && field.status !== "missing"
    && !/^(missing:|not captured|not specified|unknown|none)/i.test(String(field.value || "").trim()));
}

function shortBlocker(blocker) {
  if (blockerQuestions[blocker]) return blockerQuestions[blocker];
  let text = String(blocker).replace(/\s*\([^)]*\)/g, "").trim();
  if (text.length > 42) text = `${text.slice(0, 40).trim()}...`;
  return text.endsWith("?") ? text : `${text}?`;
}

function setStatus(text, tone = "") {
  callStatus.textContent = text;
  callStatus.className = `pill ${tone}`.trim();
}

function setWriting(next) {
  writing = next;
  penEl.hidden = !next;
}

function setState(nextState) {
  state = { ...emptyState, ...nextState };
  render();
}

function render() {
  renderTranscript();
  renderNotes();
  renderPinboard();
  renderNeeded();
  renderTeam();
  renderStamp();
  $("#downloadPacket").href = sessionId ? `${API_ORIGIN}/api/sessions/${sessionId}/packet` : "#";
  packetMarkdownEl.textContent = state.packet_markdown || emptyState.packet_markdown;
}

function renderTranscript() {
  transcriptEl.innerHTML = (state.transcript || [])
    .map((turn) => {
      const cls = turn.speaker === "Agent" ? "agent" : turn.speaker === "System" ? "system" : "claimant";
      const who = turn.speaker === "Agent" ? "AI" : turn.speaker === "System" ? "!" : "You";
      return `<article class="turn ${cls}"><span class="who">${who}</span><p>${escapeHtml(turn.text)}</p></article>`;
    })
    .join("");
  transcriptEl.scrollTop = transcriptEl.scrollHeight;
}

function claimantHasSpoken() {
  return (state.transcript || []).some((turn) => turn.speaker === "Claimant" && String(turn.text || "").trim());
}

function buildNotes() {
  const fields = state.fields || {};
  const notes = [];
  const name = isFilled(fields.claimant) ? fields.claimant.value : "";
  const policy = isFilled(fields.policy) ? fields.policy.value : "";
  if (name || policy) {
    notes.push({ key: `title:${name}|${policy}`, cls: "title", text: [name, policy].filter(Boolean).join("  ·  ") });
  }
  const record = state.policy;
  if (record) {
    notes.push({
      key: `policy:${record.policy_number}:${record.status}`,
      cls: record.found && record.status === "active" ? "check" : "flag urgent",
      text: record.found
        ? `${record.policy_line}, ${record.status}. ${(record.coverages || []).slice(0, 1).join("")}`
        : `Policy ${record.policy_number || ""} not found, confirm the number.`,
    });
  }
  const when = isFilled(fields.date) ? fields.date.value : "";
  const where = isFilled(fields.location) ? fields.location.value : "";
  if (when || where) notes.push({ key: `whenwhere:${when}|${where}`, cls: "", text: [where, when].filter(Boolean).join(", ") });
  if (isFilled(fields.description)) notes.push({ key: `desc:${fields.description.value}`, cls: "", text: fields.description.value });
  if (isFilled(fields.injuries)) {
    const urgent = fields.injuries.status === "urgent";
    notes.push({ key: `inj:${fields.injuries.value}`, cls: urgent ? "flag urgent" : "", text: urgent ? `Injury: ${fields.injuries.value}` : fields.injuries.value });
  }
  if (isFilled(fields.contact)) notes.push({ key: `contact:${fields.contact.value}`, cls: "aside", text: `Reach at ${fields.contact.value}` });
  if (isFilled(fields.photos)) notes.push({ key: `ev:${fields.photos.value}`, cls: "aside", text: `Has: ${fields.photos.value}` });
  if (isFilled(fields.police)) notes.push({ key: `rep:${fields.police.value}`, cls: "aside", text: `Report: ${fields.police.value}` });
  if (claimantHasSpoken()) {
    const seen = new Set();
    for (const blocker of state.missing_blockers || []) {
      const question = shortBlocker(blocker);
      const key = question.toLowerCase().replace(/[^a-z]/g, "");
      if (seen.has(key) || seen.size >= 3) continue;
      seen.add(key);
      notes.push({ key: `blank:${blocker}`, cls: "blank", text: question, blank: true });
    }
  }
  if (!notes.length) notes.push({ key: "empty", cls: "aside", text: "Waiting for the claimant. Record a message, show the camera, or type below." });
  return notes;
}

function renderNotes() {
  notesEl.innerHTML = buildNotes().map((note) => {
    const fresh = !seenNotes.has(note.key);
    seenNotes.add(note.key);
    return `<div class="note ${note.cls} ${fresh ? "ink-in" : ""}">${escapeHtml(note.text)}${note.blank ? '<span class="blank-line"></span>' : ""}</div>`;
  }).join("");
}

function renderPinboard() {
  const photos = state.evidence_photos || [];
  const cards = photos.map((photo, index) => `
    <figure class="polaroid" style="--tilt: ${index % 2 ? 2 : -2.5}deg" data-key="${escapeHtml(photo.id)}">
      <img src="${photo.data_url}" alt="Claimant-submitted evidence photo" />
      <figcaption>${escapeHtml(photo.caption)}</figcaption>
      <span class="tag unconfirmed">Claimant-submitted · not analyzed</span>
      <span class="tag">Captured ${escapeHtml(photo.captured_at || "")} · ${escapeHtml(photo.evidence_type || "evidence")}</span>
    </figure>`).join("");
  const currentKeys = [...pinboardEl.querySelectorAll("[data-key]")].map((element) => element.dataset.key).join("|");
  const nextKeys = photos.map((photo) => photo.id).join("|");
  if (currentKeys !== nextKeys) pinboardEl.innerHTML = cards;
}

function renderStamp() {
  const [label, tone] = routeLabels[state.route] || [state.route, "warning"];
  stampEl.hidden = !claimantHasSpoken() || writing;
  stampEl.textContent = label;
  if (stampEl.dataset.route !== state.route) {
    stampEl.dataset.route = state.route;
    stampEl.className = `stamp ${tone}`;
    stampEl.style.animation = "none";
    void stampEl.offsetWidth;
    stampEl.style.animation = "";
  }
}

function renderNeeded() {
  const items = [];
  for (const blocker of state.missing_blockers || []) {
    items.push({ text: shortBlocker(blocker).replace(/\?$/, ""), cls: "blocker" });
  }
  for (const document of state.documents || []) {
    items.push({ text: `${document.item} — ${document.status || "unknown"}`, cls: document.already_provided ? "done" : "" });
  }
  neededListEl.innerHTML = items.length
    ? items.map((item) => `<li class="${item.cls}"><span class="tick-box"></span><span>${escapeHtml(item.text)}</span></li>`).join("")
    : '<li class="empty">The checklist fills in as claim information is collected.</li>';
  const progress = Number(state.progress || 0);
  readinessEl.textContent = `${progress}% collected`;
  readinessEl.className = `pill ${progress >= 80 ? "" : progress >= 40 ? "warning" : "neutral"}`;
}

function renderTeam() {
  const activity = [...(state.tool_activity || [])].slice(-6).reverse();
  teamFeedEl.innerHTML = activity.length
    ? activity.map((item) => {
      const phase = item.phase || "running";
      const meta = phase === "running" ? "working" : item.duration_ms != null ? `${item.duration_ms} ms` : "";
      return `<li><span class="team-dot ${phase}"></span><span><span class="team-name">${escapeHtml(teamLabels[item.name] || item.name)}</span> · ${escapeHtml(item.headline || "")}</span><span class="team-meta">${escapeHtml(meta)}</span></li>`;
    }).join("")
    : '<li class="empty">Whisper transcribes locally. Groq extracts claim facts, then deterministic policy rules update the intake.</li>';
  setWriting(processing || activity.some((item) => item.phase === "running"));
}

function appendSystem(text) {
  setState({ ...state, transcript: [...(state.transcript || []), { id: crypto.randomUUID(), speaker: "System", text }] });
}

function mergeTranscript(authoritative, local) {
  const byId = new Map((authoritative || []).map((turn) => [turn.id, turn]));
  for (const turn of local || []) if (!byId.has(turn.id)) byId.set(turn.id, turn);
  return [...byId.values()];
}

function applyServerState(nextState) {
  if (!nextState || nextState.session_id !== sessionId) return;
  setState({
    ...nextState,
    transcript: mergeTranscript(nextState.transcript, state?.transcript),
  });
}

function upsertTurn(speaker, text, id = crypto.randomUUID()) {
  const transcript = [...(state.transcript || [])];
  const index = transcript.findIndex((turn) => turn.id === id);
  const turn = { id, speaker, text };
  if (index >= 0) transcript[index] = turn;
  else transcript.push(turn);
  setState({ ...state, transcript });
}

async function api(path, options = {}) {
  const headers = { ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.headers || {}) };
  const response = await fetch(`${API_ORIGIN}${path}`, { ...options, headers });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.detail || payload.error || `Request failed with status ${response.status}`);
  return payload;
}

async function requestWithState(path, options) {
  const response = await fetch(`${API_ORIGIN}${path}`, options);
  const payload = await response.json().catch(() => ({}));
  if (payload.state) applyServerState(payload.state);
  if (!response.ok) {
    const error = new Error(payload.error || payload.detail || `Request failed with status ${response.status}`);
    error.stateIncluded = Boolean(payload.state);
    throw error;
  }
  return payload;
}

function speakReply(text) {
  if (!text || !("speechSynthesis" in window) || !window.SpeechSynthesisUtterance) return;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(new SpeechSynthesisUtterance(text));
}

async function sendClaimantTurn(text) {
  if (!sessionId || processing) {
    textInput.value = text;
    if (processing) appendSystem("Please wait for the current response to finish.");
    return;
  }
  const turnId = crypto.randomUUID();
  window.speechSynthesis?.cancel();
  upsertTurn("Claimant", text, turnId);
  processing = true;
  setStatus("Groq is updating the claim…", "warning");
  render();
  try {
    const payload = await requestWithState(`/api/sessions/${sessionId}/turn`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, turn_id: turnId }),
    });
    speakReply(payload.reply);
    setStatus("Ready", "");
  } catch (error) {
    if (!error.stateIncluded) {
      textInput.value = text;
      state.transcript = (state.transcript || []).filter((turn) => turn.id !== turnId);
      render();
    }
    appendSystem(error.message);
    setStatus("Update failed", "danger");
  } finally {
    processing = false;
    render();
  }
}

function releaseRecordingStream() {
  recordingStream?.getTracks().forEach((track) => track.stop());
  recordingStream = null;
  mediaRecorder = null;
  recordingChunks = [];
  isRecording = false;
  micButton.classList.remove("active");
  micButton.querySelector(".round-label").textContent = "Record";
}

async function sendVoiceRecording(blob) {
  if (!sessionId || processing) return;
  processing = true;
  setStatus("Transcribing locally…", "warning");
  render();
  try {
    const payload = await requestWithState(`/api/sessions/${sessionId}/voice`, {
      method: "POST",
      headers: { "Content-Type": blob.type || "audio/webm" },
      body: blob,
    });
    speakReply(payload.reply);
    setStatus("Ready", "");
  } catch (error) {
    appendSystem(error.message);
    setStatus("Voice update failed", "danger");
  } finally {
    processing = false;
    render();
  }
}

async function startRecording() {
  if (micPending || isRecording || processing) return;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    appendSystem("This browser cannot record microphone audio. Type your response instead.");
    return;
  }
  try {
    micPending = true;
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    if (resetting) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    recordingStream = stream;
    recordingChunks = [];
    sendRecordingOnStop = true;
    mediaRecorder = new MediaRecorder(stream);
    mediaRecorder.ondataavailable = (event) => {
      if (event.data.size) recordingChunks.push(event.data);
    };
    mediaRecorder.onstop = () => {
      const blob = new Blob(recordingChunks, { type: mediaRecorder?.mimeType || "audio/webm" });
      const shouldSend = sendRecordingOnStop;
      releaseRecordingStream();
      if (shouldSend && blob.size) void sendVoiceRecording(blob);
    };
    mediaRecorder.start();
    isRecording = true;
    micButton.classList.add("active");
    micButton.querySelector(".round-label").textContent = "Stop";
    setStatus("Recording · tap to stop", "");
  } catch (error) {
    const denied = error.name === "NotAllowedError" || /denied|permission/i.test(error.message);
    appendSystem(denied ? "Microphone access was denied. Allow it for this site or type instead." : `Recording failed: ${error.message}`);
    releaseRecordingStream();
  } finally {
    micPending = false;
  }
}

function stopRecording(send = true) {
  sendRecordingOnStop = send;
  if (mediaRecorder?.state === "recording") {
    mediaRecorder.stop();
  } else {
    releaseRecordingStream();
  }
}

async function startCamera() {
  if (cameraPending || cameraStream) return;
  if (!navigator.mediaDevices?.getUserMedia) {
    appendSystem("This browser cannot access a camera.");
    return;
  }
  try {
    cameraPending = true;
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { width: { ideal: 640 }, height: { ideal: 480 }, facingMode: "environment" },
    });
    if (resetting) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    cameraStream = stream;
    stream.getVideoTracks().forEach((track) => track.addEventListener("ended", stopCamera, { once: true }));
    cameraPreview.srcObject = stream;
    cameraStage.hidden = false;
    evidenceControls.hidden = false;
    cameraButton.classList.add("active");
    cameraButton.querySelector(".round-label").textContent = "Stop camera";
    captureButton.disabled = false;
    setStatus("Camera preview · capture manually", "");
  } catch (error) {
    const denied = error.name === "NotAllowedError" || /denied|permission/i.test(error.message);
    appendSystem(denied ? "Camera access was denied. Allow it for this site to capture evidence." : `Camera failed: ${error.message}`);
    stopCamera();
  } finally {
    cameraPending = false;
  }
}

function stopCamera() {
  cameraStream?.getTracks().forEach((track) => track.stop());
  cameraStream = null;
  cameraPreview.srcObject = null;
  cameraStage.hidden = true;
  evidenceControls.hidden = true;
  captureButton.disabled = true;
  cameraButton.classList.remove("active");
  cameraButton.querySelector(".round-label").textContent = "Camera";
}

async function captureEvidence() {
  if (!cameraStream || !cameraPreview.videoWidth || processing) return;
  const maxWidth = 640;
  const scale = Math.min(1, maxWidth / cameraPreview.videoWidth);
  frameCanvas.width = Math.round(cameraPreview.videoWidth * scale);
  frameCanvas.height = Math.round(cameraPreview.videoHeight * scale);
  const context = frameCanvas.getContext("2d");
  context.drawImage(cameraPreview, 0, 0, frameCanvas.width, frameCanvas.height);
  const imageDataUrl = frameCanvas.toDataURL("image/jpeg", 0.65);
  const documentType = evidenceType.value;
  const caption = evidenceCaption.value.trim();
  processing = true;
  captureButton.disabled = true;
  setStatus("Saving evidence…", "warning");
  render();
  try {
    const payload = await requestWithState(`/api/sessions/${sessionId}/evidence`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        image_data_url: imageDataUrl,
        caption,
        document_types: documentType ? [documentType] : [],
      }),
    });
    evidenceCaption.value = "";
    setStatus("Evidence saved · not analyzed", "");
  } catch (error) {
    appendSystem(error.message);
    setStatus("Evidence capture failed", "danger");
  } finally {
    processing = false;
    captureButton.disabled = !cameraStream;
    render();
  }
}

function stopAllMedia() {
  generation += 1;
  stopRecording(false);
  stopCamera();
  window.speechSynthesis?.cancel();
}

async function createSession(resume = false) {
  if (resetting) return;
  resetting = true;
  newIntakeButton.disabled = true;
  const previous = sessionId || sessionStorage.getItem("intakeSession");
  stopAllMedia();
  const epoch = generation;
  seenNotes.clear();
  setStatus("Connecting", "neutral");
  sessionId = null;
  setState(emptyState);
  pageDate.textContent = `Claim intake notes · ${new Date().toLocaleDateString([], { month: "short", day: "numeric" })}`;
  try {
    let payload;
    if (resume && previous) {
      try {
        payload = await api(`/api/sessions/${previous}`);
      } catch {
        sessionStorage.removeItem("intakeSession");
      }
    } else if (previous) {
      await api(`/api/sessions/${previous}`, { method: "DELETE" }).catch(() => {});
    }
    payload = payload || await api("/api/sessions", { method: "POST" });
    if (epoch !== generation) return;
    sessionId = payload.session_id;
    sessionStorage.setItem("intakeSession", sessionId);
    setState(payload.state);
    const health = await api("/api/health");
    modelLabel.textContent = `Whisper ${health.whisper_model} locally · ${health.model} · browser speech`;
    setStatus(payload.has_api_key ? "Ready" : "Groq API key required", payload.has_api_key ? "" : "danger");
    textInput.focus();
  } catch (error) {
    setStatus("Backend unavailable", "danger");
    appendSystem(error.message);
  } finally {
    resetting = false;
    newIntakeButton.disabled = false;
  }
}

function imageFileToJpeg(file, maxWidth = 640, quality = 0.65) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      URL.revokeObjectURL(url);
      const scale = Math.min(1, maxWidth / img.naturalWidth);
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(img.naturalWidth * scale);
      canvas.height = Math.round(img.naturalHeight * scale);
      canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
      resolve(canvas.toDataURL("image/jpeg", quality));
    };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("Could not load the selected image.")); };
    img.src = url;
  });
}

fileInput.addEventListener("change", async () => {
  const file = fileInput.files?.[0];
  fileInput.value = "";
  if (!file || !sessionId || processing) return;
  processing = true;
  setStatus("Saving attachment…", "warning");
  render();
  try {
    const dataUrl = await imageFileToJpeg(file);
    await requestWithState(`/api/sessions/${sessionId}/evidence`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ image_data_url: dataUrl, caption: file.name, document_types: [] }),
    });
    setStatus("Photo attached · not analyzed", "");
  } catch (error) {
    appendSystem(error.message);
    setStatus("Attachment failed", "danger");
  } finally {
    processing = false;
    render();
  }
});

micButton.addEventListener("click", () => (isRecording ? stopRecording() : startRecording()));
cameraButton.addEventListener("click", () => (cameraStream ? stopCamera() : startCamera()));
captureButton.addEventListener("click", captureEvidence);
newIntakeButton.addEventListener("click", () => createSession(false));
window.addEventListener("pagehide", stopAllMedia);
textForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const value = textInput.value.trim();
  if (!value) return;
  textInput.value = "";
  void sendClaimantTurn(value);
});
$("#dashboardButton").addEventListener("click", () => { location.href = "/dashboard"; });
$("#openPacket").addEventListener("click", () => packetDialog.showModal());
$("#closePacket").addEventListener("click", () => packetDialog.close());

createSession(true);
