const $ = (id) => document.getElementById(id);

const state = {
  engines: [],
  voices: [],
  projects: [],
  project: null,
  pending: [], // {name, blob} samples waiting in the new-voice form
  pollTimer: null,
  saveTimer: null,
  rendered: new Map(), // section id -> signature, so playing audio is not rebuilt
};

function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) el.append(c);
  return el;
}

async function api(path, options = {}) {
  if (options.json !== undefined) {
    options.body = JSON.stringify(options.json);
    options.headers = { "Content-Type": "application/json" };
  }
  const r = await fetch(`/api${path}`, options);
  if (!r.ok) {
    let message = r.statusText;
    try {
      const detail = (await r.json()).detail;
      message = typeof detail === "string" ? detail : detail.map((d) => d.msg).join("; ");
    } catch {}
    throw new Error(message);
  }
  return r.json();
}

const fmtTime = (s) => {
  s = Math.round(s);
  return s >= 60 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`;
};

// ---------- audio conversion (browser decodes any format, server gets WAV) ----------

function encodeWav(samples, rate) {
  const buf = new DataView(new ArrayBuffer(44 + samples.length * 2));
  const str = (o, s) => [...s].forEach((c, i) => buf.setUint8(o + i, c.charCodeAt(0)));
  str(0, "RIFF"); buf.setUint32(4, 36 + samples.length * 2, true); str(8, "WAVEfmt ");
  buf.setUint32(16, 16, true); buf.setUint16(20, 1, true); buf.setUint16(22, 1, true);
  buf.setUint32(24, rate, true); buf.setUint32(28, rate * 2, true);
  buf.setUint16(32, 2, true); buf.setUint16(34, 16, true);
  str(36, "data"); buf.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const v = Math.max(-1, Math.min(1, samples[i]));
    buf.setInt16(44 + i * 2, v < 0 ? v * 0x8000 : v * 0x7fff, true);
  }
  return new Blob([buf], { type: "audio/wav" });
}

async function toWav(blob) {
  const ctx = new AudioContext();
  try {
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
    const mono = new Float32Array(decoded.length);
    for (let c = 0; c < decoded.numberOfChannels; c++) {
      const data = decoded.getChannelData(c);
      for (let i = 0; i < data.length; i++) mono[i] += data[i] / decoded.numberOfChannels;
    }
    return { blob: encodeWav(mono, decoded.sampleRate), seconds: decoded.duration };
  } finally {
    ctx.close();
  }
}

// ---------- engines ----------

// The offline engine is a separate multi-GB download; this is its install control.
function addonControl() {
  const addon = state.engines.find((e) => e.id === "local")?.addon;
  if (!addon || addon.state === "ready") return [];
  if (addon.state === "installing") {
    return [h("span", { class: "muted", title: addon.detail || "" },
      `Installing offline engine: ${addon.step} · ${fmtTime(addon.seconds)}`)];
  }
  if (addon.state === "absent" && !addon.can_install) return [];
  return [
    addon.state === "error" && h("span", { class: "error", title: addon.error }, "Offline engine install failed."),
    h("button", { class: "small", onclick: installAddon }, addon.state === "error" ? "Try again" : "Install offline engine"),
  ];
}

async function installAddon() {
  const ok = confirm(
    "Install the offline engine?\n\nIt downloads several GB (PyTorch and the voice model) and needs about 10 GB of free disk space. " +
    "This can take a while; you can keep using the app meanwhile."
  );
  if (!ok) return;
  try {
    await api("/engines/local/install", { method: "POST" });
  } catch (e) {
    alert(e.message);
  }
  await refreshEngines();
}

let enginesTimer = null;
async function refreshEngines() {
  clearTimeout(enginesTimer);
  state.engines = (await api("/status")).engines;
  renderEngines();
  const installing = state.engines.some((e) => e.addon?.state === "installing");
  if (installing) enginesTimer = setTimeout(refreshEngines, 2000);
}

function renderEngines() {
  $("engines").replaceChildren(
    ...addonControl(),
    ...state.engines.map((e) =>
      h("span", { class: `pill ${e.available ? "on" : ""}`, title: e.detail }, e.label)
    )
  );
  const chosen = $("engine").value;
  $("engine").replaceChildren(
    ...state.engines.map((e) => h("option", { value: e.id }, e.available ? e.label : `${e.label} (not set up)`))
  );
  if (chosen) $("engine").value = chosen;
}

// ---------- settings ----------

function renderKeyState(settings) {
  const el = settings.elevenlabs;
  $("key-state").textContent = el.has_key
    ? `A key is saved${el.hint ? ` (ending in ${el.hint})` : ""}. Paste a new one to replace it.`
    : "No key saved yet. The ElevenLabs engine and voice picker need one.";
  $("key-remove").hidden = !el.has_key;
  $("key-file").textContent = settings.file;
}

async function openSettings() {
  $("key-input").value = "";
  $("key-error").textContent = "";
  $("key-note").textContent = "";
  $("settings").showModal();
  try {
    renderKeyState(await api("/settings"));
  } catch (e) {
    $("key-error").textContent = e.message;
  }
}

async function changeKey(request) {
  $("key-error").textContent = "";
  $("key-note").textContent = "";
  $("key-save").disabled = true;
  try {
    const settings = await request();
    $("key-input").value = "";
    $("key-note").textContent = settings.note || "";
    renderKeyState(settings);
    await refreshEngines();
    if (!$("library").hidden) await loadLibrary();
  } catch (e) {
    $("key-error").textContent = e.message;
  } finally {
    $("key-save").disabled = false;
  }
}

function saveKey(event) {
  event.preventDefault();
  const key = $("key-input").value.trim();
  if (!key) { $("key-error").textContent = "Paste a key first."; return; }
  changeKey(() => api("/settings/elevenlabs-key", { method: "PUT", json: { key } }));
}

function removeKey() {
  if (!confirm("Remove the saved ElevenLabs key from this PC?")) return;
  changeKey(() => api("/settings/elevenlabs-key", { method: "DELETE" }));
}

// ---------- voices ----------

// One clip at a time: starting a preview stops the one before it.
let player = null;
function play(url) {
  if (player) player.pause();
  player = new Audio(url);
  player.play().catch(() => {});
}

const linkedMeta = (v) => ["ElevenLabs voice", v.category, v.traits].filter(Boolean).join(" · ");

function renderVoices() {
  const items = state.voices.map((v) => {
    const sample = v.linked ? v.preview_url : `/api/voices/${v.id}/samples/${v.samples[0]}`;
    return h("li", {},
      h("div", { class: "grow" },
        h("div", { class: "name" }, v.name),
        h("div", { class: "meta" },
          v.linked ? linkedMeta(v) : `${v.consent.speaker_name} · ${fmtTime(v.sample_seconds)} of samples`)
      ),
      sample && h("button", {
        class: "small", title: v.linked ? "Play ElevenLabs preview" : "Play first sample",
        onclick: () => play(sample),
      }, "Play"),
      h("button", { class: "small danger", onclick: () => deleteVoice(v) }, v.linked ? "Remove" : "Delete")
    );
  });
  $("voices").replaceChildren(...(items.length ? items : [h("li", { class: "none" }, "No voices yet.")]));

  const select = $("voice");
  select.replaceChildren(
    h("option", { value: "" }, "Choose a voice…"),
    ...state.voices.map((v) => h("option", { value: v.id }, v.linked ? `${v.name} (ElevenLabs)` : v.name))
  );
  if (state.project) select.value = state.project.voice_id || "";
}

async function deleteVoice(v) {
  const question = v.linked
    ? `Remove "${v.name}" from this app? It stays in your ElevenLabs account.`
    : `Delete the voice "${v.name}" and its samples? This also removes its ElevenLabs clone, if one was made.`;
  if (!confirm(question)) return;
  await api(`/voices/${v.id}`, { method: "DELETE" });
  await loadVoices();
  if (!$("library").hidden) await loadLibrary();
}

// ---------- ElevenLabs account voices ----------

let library = [];

function renderLibrary() {
  const words = $("library-filter").value.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = library.filter((v) => {
    const text = `${v.name} ${v.category} ${v.traits}`.toLowerCase();
    return words.every((w) => text.includes(w));
  });
  $("library-state").textContent = library.length
    ? `${shown.length} of ${library.length} voices`
    : "";
  $("library-list").replaceChildren(
    ...shown.map((v) =>
      h("li", {},
        h("div", { class: "grow" },
          h("div", { class: "name", title: v.name }, v.name),
          h("div", { class: "meta" }, [v.category, v.traits].filter(Boolean).join(" · "))
        ),
        v.preview_url && h("button", { class: "small", type: "button", onclick: () => play(v.preview_url) }, "Play"),
        h("button", {
          class: "small", type: "button", disabled: !!v.linked_as,
          onclick: (e) => linkVoice(v, e.target),
        }, v.linked_as ? "Added" : "Add")
      )
    )
  );
}

async function loadLibrary() {
  $("library-error").textContent = "";
  $("library-state").textContent = library.length ? $("library-state").textContent : "Loading your ElevenLabs voices…";
  try {
    library = await api("/elevenlabs/voices");
    if (!library.length) $("library-error").textContent = "Your ElevenLabs account has no voices.";
  } catch (e) {
    library = [];
    $("library-error").textContent = e.message;
  }
  renderLibrary();
}

async function linkVoice(v, button) {
  button.disabled = true;
  $("library-error").textContent = "";
  try {
    const voice = await api("/voices/link", { method: "POST", json: { voice_id: v.voice_id } });
    v.linked_as = voice.id;
    await loadVoices();
    if (state.project && !state.project.voice_id) await pickVoice(voice.id);
  } catch (e) {
    $("library-error").textContent = e.message;
  }
  renderLibrary();
}

// A linked voice only works with ElevenLabs, so choosing one switches the engine with it.
function pickVoice(id) {
  const voice = state.voices.find((v) => v.id === id);
  const changes = { voice_id: id };
  if (voice?.linked && state.project.engine !== "elevenlabs") changes.engine = "elevenlabs";
  return saveProject(changes);
}

async function loadVoices() {
  state.voices = await api("/voices");
  renderVoices();
}

function renderPending() {
  $("pending-samples").replaceChildren(
    ...state.pending.map((p, i) =>
      h("li", {},
        h("span", {}, `${p.name} · ${fmtTime(p.seconds)}`),
        h("button", { type: "button", title: "Remove", onclick: () => { state.pending.splice(i, 1); renderPending(); } }, "✕")
      )
    )
  );
}

async function addPending(name, blob) {
  $("voice-error").textContent = "";
  try {
    const wav = await toWav(blob);
    state.pending.push({ name, blob: wav.blob, seconds: wav.seconds });
  } catch {
    $("voice-error").textContent = `Could not read ${name}. Try WAV, MP3 or M4A.`;
  }
  renderPending();
}

let recorder = null;
async function toggleRecording() {
  const button = $("record");
  if (recorder) { recorder.stop(); return; }
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false } });
  } catch {
    $("voice-error").textContent = "Microphone access was blocked.";
    return;
  }
  const chunks = [];
  const started = Date.now();
  recorder = new MediaRecorder(stream);
  recorder.ondataavailable = (e) => chunks.push(e.data);
  const tick = setInterval(() => { $("record-timer").textContent = fmtTime((Date.now() - started) / 1000); }, 500);
  recorder.onstop = async () => {
    clearInterval(tick);
    stream.getTracks().forEach((t) => t.stop());
    recorder = null;
    button.textContent = "Record a sample";
    button.classList.remove("recording");
    $("record-timer").textContent = "";
    const n = state.pending.filter((p) => p.name.startsWith("Recording")).length + 1;
    await addPending(`Recording ${n}`, new Blob(chunks, { type: chunks[0]?.type }));
  };
  recorder.start();
  button.textContent = "Stop recording";
  button.classList.add("recording");
}

function resetVoiceForm() {
  if (recorder) recorder.stop();
  $("voice-form").reset();
  $("voice-form").hidden = true;
  $("voice-error").textContent = "";
  state.pending = [];
  renderPending();
}

async function submitVoice(event) {
  event.preventDefault();
  const form = event.target;
  const error = $("voice-error");
  error.textContent = "";
  if (!state.pending.length) { error.textContent = "Add or record at least one sample."; return; }
  const total = state.pending.reduce((a, p) => a + p.seconds, 0);
  if (total < 10) { error.textContent = "Add at least 10 seconds of speech; 1–3 minutes works best."; return; }

  const body = new FormData();
  body.append("name", form.name.value);
  body.append("speaker_name", form.speaker_name.value);
  body.append("consent", form.consent.checked ? "true" : "false");
  state.pending.forEach((p, i) => body.append("files", p.blob, `sample_${i + 1}.wav`));

  const submit = form.querySelector("button[type=submit]");
  submit.disabled = true;
  try {
    const voice = await api("/voices", { method: "POST", body });
    resetVoiceForm();
    await loadVoices();
    if (state.project && !state.project.voice_id) await saveProject({ voice_id: voice.id });
  } catch (e) {
    error.textContent = e.message;
  } finally {
    submit.disabled = false;
  }
}

// ---------- projects ----------

function renderProjects() {
  const items = state.projects.map((p) =>
    h("li", {
      class: `selectable ${state.project?.id === p.id ? "active" : ""}`,
      onclick: () => openProject(p.id),
    }, h("div", { class: "grow" }, h("div", { class: "name" }, p.title)))
  );
  $("projects").replaceChildren(...(items.length ? items : [h("li", { class: "none" }, "No projects yet.")]));
}

async function loadProjects() {
  state.projects = await api("/projects");
  renderProjects();
}

async function openProject(id) {
  await flushScript();
  state.project = await api(`/projects/${id}`);
  state.rendered.clear();
  $("sections").replaceChildren();
  $("export-result").hidden = true;
  $("project-error").textContent = "";
  $("script").value = state.project.script;
  $("title").value = state.project.title;
  $("script-state").textContent = "";
  localStorage.setItem("project", id);
  renderProjects();
  renderProject();
}

async function saveProject(changes) {
  if (!state.project) return;
  try {
    state.project = await api(`/projects/${state.project.id}`, { method: "PUT", json: changes });
    $("project-error").textContent = "";
  } catch (e) {
    $("project-error").textContent = e.message;
  }
  renderProject();
}

function scheduleScriptSave() {
  $("script-state").textContent = "Editing…";
  clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(flushScript, 700);
}

async function flushScript() {
  clearTimeout(state.saveTimer);
  state.saveTimer = null;
  if (!state.project || $("script").value === state.project.script) return;
  await saveProject({ script: $("script").value });
  $("script-state").textContent = "Saved";
}

const STATUS_LABEL = { idle: "Not narrated", queued: "Queued", generating: "Narrating", done: "Done", error: "Failed" };

function sectionNode(s) {
  const kind = s.stale ? "stale" : s.status;
  let label = s.stale ? "Out of date" : STATUS_LABEL[s.status];
  if (s.status === "generating" && s.progress > 0) label += ` ${Math.round(s.progress * 100)}%`;
  if (s.status === "done" && !s.stale) label += ` · ${fmtTime(s.duration)}`;
  const busy = s.status === "queued" || s.status === "generating";
  const hasAudio = s.gen && !busy;

  return h("div", { class: "para card" },
    h("p", {}, s.text),
    h("div", { class: "para-foot" },
      h("span", { class: `badge ${kind}` }, label),
      hasAudio && h("audio", {
        controls: true, preload: "none",
        src: `/api/projects/${state.project.id}/sections/${s.id}/audio?v=${s.duration}`,
      }),
      h("button", { class: "small", disabled: busy, onclick: () => generate([s.id]) }, s.gen ? "Redo" : "Narrate")
    ),
    s.error && h("p", { class: "error" }, s.error)
  );
}

function renderSections() {
  const container = $("sections");
  const sections = state.project.sections;
  const signature = (s) => JSON.stringify([s.text, s.status, s.progress, s.duration, s.stale, s.error, s.heading, s.starts_heading]);
  const order = sections.map((s) => s.id + (s.starts_heading ? `#${s.heading}` : "")).join();

  if (container.dataset.order !== order) {
    // Structure changed: rebuild everything.
    state.rendered.clear();
    const nodes = [];
    for (const s of sections) {
      if (s.starts_heading && s.heading) nodes.push(h("div", { class: "heading" }, s.heading));
      const node = sectionNode(s);
      node.dataset.id = s.id;
      state.rendered.set(s.id, signature(s));
      nodes.push(node);
    }
    container.replaceChildren(...nodes);
    container.dataset.order = order;
    return;
  }
  for (const s of sections) {
    const sig = signature(s);
    if (state.rendered.get(s.id) === sig) continue;
    const node = sectionNode(s);
    node.dataset.id = s.id;
    container.querySelector(`[data-id="${s.id}"]`).replaceWith(node);
    state.rendered.set(s.id, sig);
  }
}

function renderProject() {
  const p = state.project;
  $("empty").hidden = !!p;
  $("editor").hidden = !p;
  if (!p) return;

  $("voice").value = p.voice_id || "";
  $("engine").value = p.engine;
  $("expressiveness").value = p.settings.expressiveness;
  $("expr-val").textContent = Number(p.settings.expressiveness).toFixed(2);
  $("speed").value = p.settings.speed;
  $("speed-val").textContent = `${Number(p.settings.speed).toFixed(2)}×`;
  $("speed-label").title = p.engine === "elevenlabs" ? ""
    : "Local engine: pace is adjusted after generation. Sounds most natural between 0.85× and 1.10×.";

  renderSections();

  const todo = p.sections.filter((s) => s.status === "idle" || s.status === "error" || s.stale).length;
  const busy = p.sections.filter((s) => s.status === "queued" || s.status === "generating").length;
  const done = p.sections.filter((s) => s.status === "done" && !s.stale);
  $("generate").disabled = !todo || !p.sections.length;
  $("generate").textContent = todo && todo < p.sections.length ? `Generate ${todo} remaining` : "Generate narration";
  $("cancel").hidden = !busy;
  $("export").disabled = !p.sections.length || p.sections.some((s) => s.status !== "done");
  const total = done.reduce((a, s) => a + s.duration, 0);
  $("summary").textContent = p.sections.length
    ? `${done.length} of ${p.sections.length} paragraphs narrated · ${fmtTime(total)}${busy ? ` · ${busy} in progress` : ""}`
    : "";

  clearTimeout(state.pollTimer);
  if (busy) state.pollTimer = setTimeout(poll, 1500);
}

async function poll() {
  if (!state.project) return;
  try {
    const fresh = await api(`/projects/${state.project.id}`);
    if (fresh.id === state.project?.id) state.project = fresh;
  } catch {}
  renderProject();
}

async function generate(sectionIds = null) {
  await flushScript();
  $("project-error").textContent = "";
  $("export-result").hidden = true;
  try {
    const result = await api(`/projects/${state.project.id}/generate`, { method: "POST", json: { section_ids: sectionIds } });
    state.project = result.project;
  } catch (e) {
    $("project-error").textContent = e.message;
  }
  renderProject();
}

async function exportProject() {
  const box = $("export-result");
  $("project-error").textContent = "";
  $("export").disabled = true;
  try {
    const result = await api(`/projects/${state.project.id}/export`, { method: "POST" });
    const base = `/api/projects/${state.project.id}/exports/`;
    box.replaceChildren(
      h("div", {}, `Exported ${fmtTime(result.duration)} of narration: `,
        ...result.files.map((f) => h("a", { href: base + encodeURIComponent(f), download: f }, f))),
      h("div", { class: "muted" }, "Saved in ", h("code", {}, result.folder))
    );
    box.hidden = false;
  } catch (e) {
    $("project-error").textContent = e.message;
  }
  renderProject();
}

// ---------- wiring ----------

$("new-voice-toggle").onclick = () => { $("voice-form").hidden = !$("voice-form").hidden; };
$("settings-open").onclick = openSettings;
$("settings-close").onclick = () => $("settings").close();
$("key-form").onsubmit = saveKey;
$("key-remove").onclick = removeKey;
$("library-toggle").onclick = () => {
  $("library").hidden = !$("library").hidden;
  if (!$("library").hidden) loadLibrary();
};
$("library-close").onclick = () => { $("library").hidden = true; if (player) player.pause(); };
$("library-filter").oninput = renderLibrary;
$("voice-cancel").onclick = resetVoiceForm;
$("voice-form").onsubmit = submitVoice;
$("record").onclick = toggleRecording;
$("voice-files").onchange = async (e) => {
  for (const file of e.target.files) await addPending(file.name, file);
  e.target.value = "";
};

$("new-project").onclick = async () => {
  const title = prompt("Project title", "Untitled video");
  if (!title?.trim()) return;
  const project = await api("/projects", { method: "POST", json: { title: title.trim() } });
  await loadProjects();
  await openProject(project.id);
};
$("delete-project").onclick = async () => {
  if (!confirm(`Delete "${state.project.title}" and all its narration?`)) return;
  clearTimeout(state.saveTimer);
  await api(`/projects/${state.project.id}`, { method: "DELETE" });
  state.project = null;
  localStorage.removeItem("project");
  renderProject();
  await loadProjects();
};

$("title").onchange = async (e) => {
  if (!e.target.value.trim()) { e.target.value = state.project.title; return; }
  await saveProject({ title: e.target.value });
  await loadProjects();
};
$("voice").onchange = (e) => pickVoice(e.target.value);
$("engine").onchange = (e) => saveProject({ engine: e.target.value });
const saveSettings = () =>
  saveProject({ settings: { expressiveness: Number($("expressiveness").value), speed: Number($("speed").value) } });
$("expressiveness").onchange = saveSettings;
$("speed").onchange = saveSettings;
$("expressiveness").oninput = (e) => { $("expr-val").textContent = Number(e.target.value).toFixed(2); };
$("speed").oninput = (e) => { $("speed-val").textContent = `${Number(e.target.value).toFixed(2)}×`; };

$("script").oninput = scheduleScriptSave;
$("generate").onclick = () => generate(null);
$("cancel").onclick = async () => {
  state.project = await api(`/projects/${state.project.id}/cancel`, { method: "POST" });
  renderProject();
};
$("export").onclick = exportProject;

(async function init() {
  await refreshEngines();
  await Promise.all([loadVoices(), loadProjects()]);
  const last = localStorage.getItem("project");
  if (last && state.projects.some((p) => p.id === last)) await openProject(last);
  else renderProject();
})();
