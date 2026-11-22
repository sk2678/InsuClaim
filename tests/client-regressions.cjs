// Controlled browser primitives; no real devices or network.
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");

const source = fs.readFileSync(path.join(__dirname, "../live_demo/app.js"), "utf8")
  .replace(/\ncreateSession\(true\);\s*$/, "\n");

function environment() {
  const elements = new Map();
  const storage = new Map();
  const requests = [];
  const spoken = [];
  const element = () => ({
    textContent: "",
    innerHTML: "",
    className: "",
    hidden: false,
    disabled: false,
    href: "",
    value: "",
    dataset: {},
    style: {},
    scrollTop: 0,
    scrollHeight: 0,
    offsetWidth: 0,
    classList: { add() {}, remove() {} },
    querySelector() { return element(); },
    querySelectorAll() { return []; },
    addEventListener() {},
    showModal() {},
    close() {},
    getContext() { return { drawImage() {} }; },
    toDataURL() { return "data:image/jpeg;base64,/9j/"; },
  });
  class Recorder {
    constructor(stream) {
      this.stream = stream;
      this.mimeType = "audio/webm";
      this.state = "inactive";
    }
    start() { this.state = "recording"; }
    stop() {
      this.state = "inactive";
      this.ondataavailable?.({ data: new Blob(["voice"], { type: this.mimeType }) });
      this.onstop?.();
    }
  }
  class Speech {
    constructor(text) { this.text = text; }
  }
  const speechSynthesis = {
    cancel() {},
    speak(utterance) { spoken.push(utterance.text); },
  };
  const window = {
    location: { protocol: "http:", origin: "http://127.0.0.1:4177" },
    speechSynthesis,
    SpeechSynthesisUtterance: Speech,
    MediaRecorder: Recorder,
    addEventListener() {},
  };
  const context = vm.createContext({
    console,
    crypto: { randomUUID: () => crypto.randomUUID() },
    Blob,
    MediaRecorder: Recorder,
    SpeechSynthesisUtterance: Speech,
    document: {
      querySelector(selector) {
        if (!elements.has(selector)) elements.set(selector, element());
        return elements.get(selector);
      },
    },
    window,
    navigator: {},
    sessionStorage: {
      getItem: (key) => storage.get(key),
      setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key),
    },
    fetch: async (url, options = {}) => {
      requests.push({ url, options });
      return { ok: true, json: async () => ({}) };
    },
    setTimeout,
    clearTimeout,
  });
  vm.runInContext(source, context);
  vm.runInContext('state = {...emptyState}; sessionId = "session-test";', context);
  return {
    context,
    elements,
    requests,
    spoken,
    run: (expression) => vm.runInContext(expression, context),
  };
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("claimant name appears in the notebook and transcript", () => {
  const env = environment();
  env.run(`setState({...emptyState, session_id:"session-test", transcript:[{id:"1",speaker:"Claimant",text:"My name is Maya"}], fields:{claimant:{value:"Maya Singh",status:"complete"}}})`);
  assert(env.elements.get("#notes").innerHTML.includes("Maya Singh"));
  assert(env.elements.get("#transcript").innerHTML.includes("My name is Maya"));
});

test("captured evidence is explicitly labeled not analyzed", () => {
  const env = environment();
  env.run(`setState({...emptyState, evidence_photos:[{id:"p1",caption:"Kitchen floor",data_url:"data:image/jpeg;base64,AA==",confirmed:false}]})`);
  assert(env.elements.get("#pinboard").innerHTML.includes("Claimant-submitted · not analyzed"));
  assert(!env.elements.get("#pinboard").innerHTML.includes("Supported by this image"));
});

test("browser speech synthesis speaks Groq replies", () => {
  const env = environment();
  env.run('speakReply("Thanks, Maya.")');
  assert.deepEqual(env.spoken, ["Thanks, Maya."]);
});

test("camera capture posts only a still image and selected evidence label", async () => {
  const env = environment();
  env.run(`cameraStream={}; cameraPreview.videoWidth=320; cameraPreview.videoHeight=240; evidenceType.value="damage_photo"; evidenceCaption.value="Kitchen floor"`);
  env.context.fetch = async (url, options = {}) => {
    env.requests.push({ url, options });
    return {
      ok: true,
      json: async () => ({ state: { ...env.run("emptyState"), session_id: "session-test", evidence_photos: [] } }),
    };
  };
  await env.run("captureEvidence()");
  const request = env.requests[0];
  assert(request.url.endsWith("/evidence"));
  const body = JSON.parse(request.options.body);
  assert.equal(body.document_types[0], "damage_photo");
  assert.equal(body.caption, "Kitchen floor");
  assert(body.image_data_url.startsWith("data:image/jpeg;base64,"));
});

test("recorded audio uploads to the local voice endpoint", async () => {
  const env = environment();
  env.context.navigator.mediaDevices = {
    getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }),
  };
  env.context.fetch = async (url, options = {}) => {
    env.requests.push({ url, options });
    return {
      ok: true,
      json: async () => ({ state: { ...env.run("emptyState"), session_id: "session-test" }, reply: "Hello." }),
    };
  };
  await env.run("startRecording()");
  assert.equal(env.run("isRecording"), true);
  env.run("stopRecording()");
  await new Promise((resolve) => setImmediate(resolve));
  assert(env.requests[0].url.endsWith("/voice"));
  assert.equal(env.requests[0].options.headers["Content-Type"], "audio/webm");
  assert(env.requests[0].options.body instanceof Blob);
});

test("client no longer uses live sockets or avatar playback", () => {
  assert(!source.includes("WebSocket"));
  assert(!source.includes("claimAvatar"));
});

(async () => {
  for (const [name, run] of tests) {
    await run();
    console.log(`PASS ${name}`);
  }
  console.log(`${tests.length} client regression tests passed`);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
