// Console wiring: socket in, DOM out. All of the interesting behaviour lives
// in state.js, which has no DOM and is tested on its own.

import {
  apply, bleedStep, BLEED_STEPS, clock, initial, isLive, laneHealth, linkText, medianLatency,
  meterPercent, meterZone, pendingAsk, probeView, reasonText, sourcesFor, speaker, timeline,
} from "./state.js";

const params = new URLSearchParams(location.search);
const TOKEN = params.get("token") ?? "";
const PROFILE = params.get("profile") ?? "";
const LANGUAGE = params.get("language") ?? "en";
const MODE = params.get("mode") ?? "conversational";

const el = {
  session: document.getElementById("session-pill"),
  profile: document.getElementById("profile"),
  record: document.getElementById("record"),
  exportAudio: document.getElementById("export-audio"),
  mic: document.getElementById("lane-mic"),
  far: document.getElementById("lane-far"),
  bleedDown: document.getElementById("bleed-down"),
  bleedUp: document.getElementById("bleed-up"),
  bleedValue: document.getElementById("bleed-value"),
  transcript: document.getElementById("transcript"),
  hintBody: document.getElementById("hint-body"),
  hintMeta: document.getElementById("hint-meta"),
  errors: document.getElementById("errors"),
  start: document.getElementById("start"),
  hint: document.getElementById("hint-button"),
  hintsAuto: document.getElementById("hints-auto"),
  noteForm: document.getElementById("note-form"),
  noteInput: document.getElementById("note-input"),
  noteButton: document.getElementById("note-button"),
  stop: document.getElementById("stop"),
  edit: document.getElementById("edit"),
  new: document.getElementById("new"),
  editor: document.getElementById("editor"),
  editorLabel: document.getElementById("editor-label"),
  editorLanguage: document.getElementById("editor-language"),
  editorMode: document.getElementById("editor-mode"),
  editorResume: document.getElementById("editor-resume"),
  editorRole: document.getElementById("editor-role"),
  editorNotes: document.getElementById("editor-notes"),
  editorSave: document.getElementById("editor-save"),
  editorClose: document.getElementById("editor-close"),
  editorStatus: document.getElementById("editor-status"),
  recordingPill: document.getElementById("recording-pill"),
  latencyPill: document.getElementById("latency-pill"),
  linkPill: document.getElementById("link-pill"),
  modelPill: document.getElementById("model-pill"),
  contextPill: document.getElementById("context-pill"),
  askThread: document.getElementById("ask-thread"),
  askForm: document.getElementById("ask-form"),
  askInput: document.getElementById("ask-input"),
  askButton: document.getElementById("ask-button"),
  askCancel: document.getElementById("ask-cancel"),
  history: document.getElementById("history"),
  historyPanel: document.getElementById("history-panel"),
  historyList: document.getElementById("history-list"),
  historyEmpty: document.getElementById("history-empty"),
  historyClose: document.getElementById("history-close"),
  exportView: document.getElementById("export-view"),
  exportTitle: document.getElementById("export-title"),
  exportText: document.getElementById("export-text"),
  exportDownload: document.getElementById("export-download"),
  exportClose: document.getElementById("export-close"),
  audio: document.getElementById("audio"),
  audioPanel: document.getElementById("audio-panel"),
  audioClose: document.getElementById("audio-close"),
  audioSources: document.getElementById("audio-sources"),
  audioProbe: document.getElementById("audio-probe"),
  audioProbeText: document.getElementById("audio-probe-text"),
  audioProbeUse: document.getElementById("audio-probe-use"),
};
const lanesEl = Object.fromEntries(
  ["mic", "far"].map((lane) => [lane, {
    mini: document.getElementById(`meter-${lane}`),
    select: document.getElementById(`audio-${lane}`),
    meter: document.getElementById(`audio-meter-${lane}`),
    db: document.getElementById(`audio-db-${lane}`),
    note: document.getElementById(`audio-note-${lane}`),
  }]),
);

// The audio panel meters every source on the machine while it is open, so it
// is opened by the user and closed when they are done, never by an event.
let audioOpen = false;

// The editor is opened by the user, not by the arrival of a profile: a
// `profile` event also answers a refresh, and popping the panel open under
// someone mid-call would be hostile.
let historyOpen = false;
// What the console chose to record for the next session; null leaves it to
// the core's configuration. Forgotten after each Start, as the core forgets it.
let recordChoice = null;
// Deleting a transcript is not undoable, so the first click arms the button
// and the second does it. A dialog would be heavier; doing it on one click
// would be worse.
let armedDelete = null;
let editorOpen = false;
let loadedProfile = null;
// Which profile the editor is waiting for. Until it arrives the fields are
// disabled: filling them from a late reply would silently discard anything
// typed in the meantime.
let pendingProfileId = null;

let state = initial();
let socket = null;

function send(message) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${scheme}://${location.host}/console?token=${TOKEN}`);
  socket.addEventListener("open", () => {
    state = apply(state, { type: "connection", connected: true });
    // A core that restarted forgot that this console was watching.
    if (audioOpen) send({ type: "devices.open" });
    // For the record selector's default and whether it may be changed.
    send({ type: "sessions.request" });
    render();
  });
  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    state = apply(state, message);
    // Ten a second: only the bars are redrawn. A full render rebuilds the
    // transcript, and would close a dropdown the user has open.
    if (message.type === "levels") {
      renderMeters();
      return;
    }
    // A fresh listing right after a save is the acknowledgement: the core
    // sends one to the saving console before broadcasting it.
    if (message.type === "profiles" && el.editorStatus.textContent === "saving…") {
      setStatus("saved", "saved");
    }
    if (message.type === "error" && el.editorStatus.textContent === "saving…") {
      setStatus(message.detail, "error");
    }
    render();
    if (message.type === "profiles") savedProfileId = null;
  });
  socket.addEventListener("close", (event) => {
    // Keep trying, and say so. A console that gives up silently mid-call is
    // bad; one that looks connected while it is not is worse, because every
    // control still responds and nothing happens. A refused token is said
    // apart, and retried slowly: only a core restarted with that token helps.
    const refused = event.code === 1008;
    state = apply(state, { type: "connection", connected: false, refused });
    render();
    setTimeout(connect, refused ? 5000 : 1000);
  });
}

function render() {
  el.session.textContent = state.session;
  el.session.dataset.session = state.session;
  for (const lane of ["mic", "far"]) {
    el[lane].dataset.up = String(state.lanes[lane] === "up");
    el[lane].textContent = `${lane} ${state.lanes[lane] === "up" ? "●" : "○"}`;
  }

  renderBleed();
  renderAudio();
  renderMeters();
  renderLatency();
  renderProfiles();
  renderEditor();
  renderHistory();
  renderTranscript();
  renderAsks();
  renderHint();
  renderContext();

  el.linkPill.hidden = state.connected;
  el.linkPill.textContent = linkText(state, TOKEN !== "");
  renderModels();
  // Nothing can be sent while the socket is down, so nothing offers to.
  el.profile.disabled =
    !state.connected || isLive(state) || state.profiles.length === 0;
  el.edit.disabled = !state.connected || !selectedProfile();
  // "New" stays available always, including on a fresh install with no
  // profiles at all -- which is the only way to make the first one.
  el.new.disabled = !state.connected || isLive(state);
  el.start.disabled = !state.connected || isLive(state) || !selectedProfile();
  renderRecord();
  el.stop.disabled = !state.connected || !isLive(state);
  el.hint.disabled = !state.connected || !isLive(state);
  renderHintsAuto();
  const canNote = state.connected && isLive(state);
  el.noteInput.disabled = !canNote;
  el.noteButton.disabled = !canNote;
  const canAsk = state.connected && isLive(state);
  el.askInput.disabled = !canAsk;
  el.askButton.disabled = !canAsk;
  el.askCancel.hidden = !canAsk || !pendingAsk(state);

  el.errors.replaceChildren(
    ...state.errors.map((error) => {
      const div = document.createElement("div");
      div.textContent = `${error.code}: ${error.detail}`;
      return div;
    }),
  );
}

// Rebuilding a <select> under an open dropdown closes it, so this only
// touches the DOM when the options have actually changed.
let renderedProfiles = "";
let savedProfileId = null;

function renderProfiles() {
  // Everything the option renders goes into the signature, not just the id:
  // renaming a profile has to redraw it, and an id-only signature said
  // nothing had changed.
  const signature = state.profiles
    .map((p) => [p.id, p.label, p.language, p.mode].join("\u001f"))
    .join("\u0000");
  if (signature === renderedProfiles) return;
  renderedProfiles = signature;

  // Saving a profile is a deliberate act, so the one just saved is the one
  // chosen; otherwise the user's own choice stays.
  const previous = savedProfileId || el.profile.value || PROFILE;
  // No profile is chosen for the user: the profile fixes the language and the
  // hint mode, and a call that starts in the wrong one is transcribed in the
  // wrong language. Start stays disabled until one is picked on purpose.
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "Choose a profile…";
  placeholder.disabled = true;
  placeholder.selected = true;
  el.profile.replaceChildren(
    placeholder,
    ...state.profiles.map((profile) => {
      const option = document.createElement("option");
      option.value = profile.id;
      option.textContent = `${profile.label} · ${profile.language}`;
      option.dataset.language = profile.language;
      option.dataset.mode = profile.mode;
      return option;
    }),
  );
  if (state.profiles.some((p) => p.id === previous)) el.profile.value = previous;
}

function selectedProfile() {
  return state.profiles.find((p) => p.id === el.profile.value) ?? null;
}

//: A profile that exists only in the editor until it is saved. Without this
//: there is no way to make the first one: Edit needs something selected, and
//: on a fresh install nothing is.
function blankProfile() {
  const stamp = new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-");
  return {
    id: `profile-${stamp}`,
    label: "New profile",
    language: LANGUAGE,
    mode: MODE || "conversational",
    context: { resume: "", role: "", notes: "" },
  };
}

const EDITOR_FIELDS = [
  "editorLabel", "editorLanguage", "editorMode",
  "editorResume", "editorRole", "editorNotes", "editorSave",
];

//: Under a second is the budget the whole design is built around. Showing it
//: during a call is the only way to know a session is inside it, rather than
//: finding out afterwards that every hint arrived too late to read.
const LATENCY_BUDGET_MS = 1000;

//: Hints fail silently from the user's point of view when the model server is
//: down -- the button works, nothing appears. Saying so beats letting them
//: press it again.
function renderModels() {
  if (state.stt === "loading") {
    el.modelPill.hidden = false;
    el.modelPill.dataset.state = "loading";
    el.modelPill.textContent = "loading speech model…";
    return;
  }
  if (state.llm === "unavailable") {
    el.modelPill.hidden = false;
    el.modelPill.dataset.state = "unavailable";
    el.modelPill.textContent = "no model server";
    return;
  }
  el.modelPill.hidden = true;
}

function renderBleed() {
  const ratio = state.bleedRatio;
  const known = ratio !== null;
  el.bleedValue.textContent = !known ? "speakers –" : ratio === 0 ? "speakers off" : `speakers ×${ratio}`;
  el.bleedValue.dataset.off = String(known && ratio === 0);
  // Usable whether or not a session is live: the place to set it is before the
  // call, the moment to change it is during one.
  el.bleedDown.disabled = !state.connected || !known || ratio <= 0;
  el.bleedUp.disabled = !state.connected || !known || ratio >= BLEED_STEPS.at(-1);
}

// The options of a lane's picker, as a string to compare: rebuilding a
// <select> under an open dropdown closes it.
const renderedOptions = { mic: "", far: "" };

function renderAudio() {
  const devices = state.devices;
  el.audio.hidden = devices === null;
  el.audioPanel.hidden = !audioOpen || devices === null;
  if (devices === null || !audioOpen) return;

  for (const lane of ["mic", "far"]) {
    const ui = lanesEl[lane];
    const recommended = devices.recommended?.[lane];
    const options = [["", "— not captured here —"]];
    if (lane === "far") options.push(["auto", "Follow the call (auto)"]);
    for (const source of sourcesFor(state, lane)) {
      const marks = [];
      if (source.name === recommended?.source) marks.push("recommended");
      if (source.default) marks.push("default");
      if (source.apps.length) marks.push(`plays: ${source.apps.join(", ")}`);
      options.push([source.name, source.label + (marks.length ? ` · ${marks.join(" · ")}` : "")]);
    }
    const selected = devices.lanes[lane].selected ?? "";
    const signature = JSON.stringify([options, selected]);
    if (signature !== renderedOptions[lane]) {
      renderedOptions[lane] = signature;
      ui.select.replaceChildren(...options.map(([value, label]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        return option;
      }));
      ui.select.value = selected;
    }
    ui.select.disabled = !state.connected;
  }
  renderProbe();

  el.audioSources.replaceChildren(...devices.sources.map((source) => {
    const item = document.createElement("li");
    item.dataset.name = source.name;
    const name = document.createElement("span");
    name.className = "source-name";
    name.textContent = source.label;
    const meta = document.createElement("span");
    meta.className = "source-meta";
    const uses = ["mic", "far"].filter((lane) => devices.lanes[lane].source === source.name);
    meta.textContent = [
      source.kind === "input" ? "input" : "monitor",
      source.default ? "default" : null,
      source.apps.length ? `plays: ${source.apps.join(", ")}` : null,
      uses.length ? `in use: ${uses.join(", ")}` : null,
    ].filter(Boolean).join(" · ");
    item.append(name, meterElement(), meta);
    return item;
  }));
}

function meterElement() {
  const meter = document.createElement("span");
  meter.className = "meter";
  const fill = document.createElement("span");
  fill.className = "fill";
  const target = document.createElement("span");
  target.className = "target";
  meter.append(fill, target);
  return meter;
}

function paintMeter(meter, level) {
  if (!meter) return;
  const peak = level?.peak ?? null;
  meter.querySelector(".fill").style.width = `${meterPercent(peak)}%`;
  meter.dataset.zone = meterZone(peak);
  meter.dataset.fault = String(Boolean(level?.fault));
}

// The lane pills in the header carry a small bar and turn red on a problem,
// panel open or not: a lane that died mid-call has to be visible at a glance.
function renderMeters() {
  if (state.devices === null) return;
  for (const lane of ["mic", "far"]) {
    const health = laneHealth(state, lane);
    const ui = lanesEl[lane];
    ui.mini.hidden = health.source === null;
    paintMeter(ui.mini, health.level);
    el[lane].dataset.problem = String(health.problem !== null);
    el[lane].title = health.problem ?? health.source ?? "";
    if (!audioOpen) continue;
    paintMeter(ui.meter, health.level);
    ui.db.textContent = health.level ? `${health.level.peak.toFixed(0)} dBFS` : "";
    const recommended = state.devices.recommended?.[lane];
    let note = health.problem;
    if (note && recommended?.source && recommended.source !== health.source) {
      note += ` Try ${labelOf(recommended.source)} (${reasonText(recommended.reason)}).`;
    }
    if (!note && !health.selected) {
      note = recommended?.source
        ? `Not captured. Recommended: ${labelOf(recommended.source)} (${reasonText(recommended.reason)}).`
        : "Not captured.";
    } else if (!note && health.selected === "auto") {
      note = `Following the call: ${labelOf(health.source)}.`;
    }
    ui.note.textContent = note ?? "";
    ui.note.dataset.problem = String(health.problem !== null);
  }
  if (!audioOpen) return;
  for (const item of el.audioSources.children) {
    paintMeter(item.querySelector(".meter"), state.levels[item.dataset.name]);
  }
}

function renderProbe() {
  const probe = probeView(state);
  el.audioProbe.disabled = !state.connected || probe.listening;
  el.audioProbeUse.hidden = !probe.offer;
  if (probe.listening) {
    el.audioProbeText.textContent = `Listening: speak normally for ${probe.seconds} s…`;
  } else if (probe.heard) {
    el.audioProbeText.textContent = probe.offer
      ? `Heard you on ${labelOf(probe.heard)}.`
      : `Heard you on ${labelOf(probe.heard)}, the microphone in use.`;
  } else if (probe.silent) {
    el.audioProbeText.textContent =
      "No input rose while you spoke: is the microphone muted, or too far away?";
  } else {
    el.audioProbeText.textContent = "";
  }
  el.audioProbeText.dataset.problem = String(probe.silent);
}

function labelOf(name) {
  return state.devices?.sources.find((source) => source.name === name)?.label ?? name;
}

function renderLatency() {
  const median = medianLatency(state);
  el.latencyPill.hidden = median === null;
  if (median === null) return;
  el.latencyPill.textContent = `${median} ms`;
  el.latencyPill.dataset.over = String(median > LATENCY_BUDGET_MS);
}

function renderRecord() {
  // Live, the selector shows what is being written; before Start, what will
  // be. Its options never change, so setting the value cannot close it.
  const live = isLive(state);
  const value = live ? state.recordLevel : (recordChoice ?? state.recordDefault);
  if (el.record.value !== value) el.record.value = value;
  el.record.disabled = !state.connected || !state.recordFromConsole;
}

function renderHistory() {
  // Shown whenever the session is being recorded, open panel or not. This is
  // the one indicator the user must not have to go looking for.
  el.recordingPill.hidden = state.recordLevel === "off";
  el.recordingPill.textContent =
    state.recordLevel === "audio" ? "● recording audio" : "● recording";
  el.historyPanel.hidden = !historyOpen;
  if (!historyOpen) return;

  const showingExport = state.export !== null;
  el.exportView.hidden = !showingExport;
  el.historyList.hidden = showingExport;

  if (showingExport) {
    el.exportTitle.textContent = state.export.sessionId;
    el.exportText.textContent = state.export.markdown;
    const blob = new Blob([state.export.markdown], { type: "text/markdown" });
    URL.revokeObjectURL(el.exportDownload.href);
    el.exportDownload.href = URL.createObjectURL(blob);
    el.exportDownload.setAttribute(
      "download",
      `susurro-${state.export.sessionId}.md`,
    );
    const shown = state.sessions.find((s) => s.session_id === state.export.sessionId);
    const audio = shown?.audio_bytes > 0;
    el.exportAudio.hidden = !audio;
    const src = audio
      ? `/sessions/${encodeURIComponent(shown.session_id)}/audio.wav?token=${encodeURIComponent(TOKEN)}`
      : "";
    if (el.exportAudio.getAttribute("src") !== src) {
      if (src) el.exportAudio.setAttribute("src", src);
      else el.exportAudio.removeAttribute("src");
    }
    return;
  }

  el.historyEmpty.hidden = state.sessions.length > 0;
  el.historyEmpty.textContent = state.recording || state.recordFromConsole
    ? "Nothing recorded yet."
    : "Recording is off. Enable [session] record in the core's configuration.";

  el.historyList.replaceChildren(
    ...state.sessions.map((session) => sessionRow(session)),
  );
}

function sessionRow(session) {
  const row = document.createElement("li");
  row.dataset.sessionId = session.session_id;

  const when = document.createElement("span");
  when.className = "when";
  when.textContent = session.started_at.replace("T", " ").replace("+00:00", " UTC");

  const about = document.createElement("span");
  about.className = "about";
  const parts = [session.profile_id, `${session.lines} lines`, `${session.hints} hints`];
  if (session.audio_bytes > 0) {
    const mb = session.audio_bytes / 1e6;
    parts.push(`audio ${mb.toFixed(mb < 10 ? 1 : 0)} MB`);
  }
  about.textContent = parts.join(" · ");

  const spacer = document.createElement("span");
  spacer.className = "spacer";

  const view = document.createElement("button");
  view.type = "button";
  view.className = "view";
  view.textContent = "Open";
  view.addEventListener("click", () =>
    send({ type: "session.export", session_id: session.session_id }),
  );

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "delete";
  const armed = armedDelete === session.session_id;
  remove.textContent = armed ? "Delete?" : "Delete";
  remove.addEventListener("click", () => {
    if (armedDelete === session.session_id) {
      armedDelete = null;
      send({ type: "session.delete", session_id: session.session_id });
    } else {
      armedDelete = session.session_id;
      render();
    }
  });

  row.append(when, about, spacer, view, remove);
  return row;
}

function renderEditor() {
  el.editor.hidden = !editorOpen;
  if (!editorOpen) return;

  const ready = state.editing !== null && state.editing.id === pendingProfileId;
  for (const field of EDITOR_FIELDS) el[field].disabled = !ready;
  if (!ready) {
    setStatus("loading…", "");
    return;
  }
  if (state.editing === loadedProfile) return;

  // Fill the fields once per loaded profile. Rewriting them on every event
  // would move the caret while someone is typing.
  loadedProfile = state.editing;
  el.editorLabel.value = state.editing.label ?? "";
  el.editorLanguage.value = state.editing.language ?? "en";
  el.editorMode.value = state.editing.mode ?? "conversational";
  const context = state.editing.context ?? {};
  el.editorResume.value = context.resume ?? "";
  el.editorRole.value = context.role ?? "";
  el.editorNotes.value = context.notes ?? "";
  setStatus("", "");
}

function setStatus(text, kind) {
  el.editorStatus.textContent = text;
  el.editorStatus.dataset.state = kind;
}

function renderTranscript() {
  // Scroll stays pinned to the bottom unless the reader has scrolled up to
  // look at something, in which case moving it would be rude.
  const pinned =
    el.transcript.scrollHeight - el.transcript.scrollTop - el.transcript.clientHeight < 40;

  const rows = timeline(state).map((row) =>
    row.kind === "note" ? noteRow(row.note) : utterance(row.line.lane, row.line.text, false));
  for (const lane of ["far", "mic"]) {
    const partial = state.partials[lane];
    if (partial) rows.push(utterance(lane, partial.text, true));
  }
  el.transcript.replaceChildren(...rows);

  if (pinned) el.transcript.scrollTop = el.transcript.scrollHeight;
}

function utterance(lane, text, partial) {
  const row = document.createElement("div");
  row.className = partial ? "utterance partial" : "utterance";
  row.dataset.lane = lane;

  const who = document.createElement("span");
  who.className = "who";
  who.textContent = speaker(lane);

  const what = document.createElement("span");
  what.className = "what";
  what.textContent = text;

  row.append(who, what);
  return row;
}

function noteRow(note) {
  const row = document.createElement("div");
  row.className = "utterance note";

  const when = document.createElement("span");
  when.className = "who";
  when.textContent = `note ${clock(note.t)}`;

  const what = document.createElement("span");
  what.className = "what";
  what.textContent = note.text;

  row.append(when, what);
  return row;
}

function renderHintsAuto() {
  const known = state.hintsAuto != null;
  el.hintsAuto.textContent = !known ? "auto hints –" : `auto hints: ${state.hintsAuto ? "on" : "off"}`;
  el.hintsAuto.setAttribute("aria-pressed", String(Boolean(state.hintsAuto)));
  el.hintsAuto.dataset.off = String(known && !state.hintsAuto);
  el.hintsAuto.disabled = !state.connected || !known;
}

function renderAsks() {
  const pinned =
    el.askThread.scrollHeight - el.askThread.scrollTop - el.askThread.clientHeight < 40;
  el.askThread.replaceChildren(...state.asks.map(askRow));
  if (pinned) el.askThread.scrollTop = el.askThread.scrollHeight;
}

function askRow(ask) {
  const row = document.createElement("div");
  row.className = "ask";
  row.dataset.state = ask.failed ? "error" : ask.done ? "done" : "writing";

  const question = document.createElement("div");
  question.className = "q";
  question.textContent = ask.question;

  const answer = document.createElement("pre");
  answer.className = "a";
  answer.textContent = ask.text;

  const meta = document.createElement("div");
  meta.className = "meta";
  const parts = [];
  if (!ask.done) parts.push("writing…");
  else if (ask.failed) parts.push("failed");
  else if (ask.cancelled) parts.push("cancelled");
  if (ask.ttft_ms != null) parts.push(`${ask.ttft_ms} ms to first token`);
  meta.textContent = parts.join(" · ");

  row.append(question, answer, meta);
  return row;
}

function renderContext() {
  // How much of the call a question sees as notes rather than words. Hidden
  // until something has been summarized: before that, a question sees all of
  // it word for word and there is nothing to say.
  const context = state.context;
  const show = isLive(state) && context && (context.notes > 0 || context.compacting || context.omitted);
  el.contextPill.hidden = !show;
  if (!show) return;
  const parts = [`memory: ${context.notes} note${context.notes === 1 ? "" : "s"}`];
  if (context.compacting) parts.push("summarizing…");
  if (context.omitted) parts.push("missing part");
  el.contextPill.textContent = parts.join(" · ");
  el.contextPill.dataset.omitted = String(context.omitted);
  el.contextPill.title = context.omitted
    ? "Summarizing has fallen behind: questions are not seeing the oldest unsummarized lines."
    : "The oldest part of the call is summarized into notes; questions see notes plus the recent transcript word for word.";
}

function renderHint() {
  el.hintBody.textContent = state.hint?.text ?? "";
  if (!state.hint) {
    el.hintMeta.textContent = "";
    return;
  }
  const parts = [state.hint.trigger, state.hint.mode];
  if (state.hint.failed) parts.push("failed");
  else if (!state.hint.done) parts.push("writing…");
  if (state.hint.ttft_ms != null) parts.push(`${state.hint.ttft_ms} ms to first token`);
  el.hintMeta.textContent = parts.join(" · ");
}

el.start.addEventListener("click", () => {
  const profile = selectedProfile();
  if (!profile) return;
  // The profile decides the language and the hint style. Sending the query
  // string's values instead would let the two disagree, and the core rejects
  // that rather than guessing -- correctly, but the console should not put it
  // in that position.
  const config = {
    type: "session.config",
    profile_id: profile.id,
    language: profile.language,
    mode: MODE || profile.mode,
  };
  if (recordChoice !== null && state.recordFromConsole) config.record = recordChoice;
  send(config);
  send({ type: "session.start" });
  recordChoice = null;
});
el.record.addEventListener("change", () => {
  if (isLive(state)) {
    // The core answers with `state`; until then the selector shows the choice.
    send({ type: "recording.set", level: el.record.value });
  } else {
    recordChoice = el.record.value;
  }
});
el.profile.addEventListener("change", render);
el.stop.addEventListener("click", () => send({ type: "session.stop" }));

for (const [button, direction] of [[el.bleedDown, -1], [el.bleedUp, 1]]) {
  button.addEventListener("click", () =>
    send({ type: "bleed.set", ratio: bleedStep(state.bleedRatio, direction) }),
  );
}

el.audio.addEventListener("click", () => {
  audioOpen = !audioOpen;
  send({ type: audioOpen ? "devices.open" : "devices.close" });
  render();
});
el.audioClose.addEventListener("click", () => {
  audioOpen = false;
  send({ type: "devices.close" });
  render();
});
el.audioProbe.addEventListener("click", () => {
  send({ type: "devices.probe", lane: "mic" });
});
el.audioProbeUse.addEventListener("click", () => {
  const heard = probeView(state).heard;
  if (heard) send({ type: "devices.select", lane: "mic", source: heard });
});
for (const lane of ["mic", "far"]) {
  lanesEl[lane].select.addEventListener("change", (event) => {
    const value = event.target.value;
    send({ type: "devices.select", lane, source: value === "" ? null : value });
  });
}

el.history.addEventListener("click", () => {
  historyOpen = true;
  armedDelete = null;
  state = { ...state, export: null };
  send({ type: "sessions.request" });
  render();
});

el.historyClose.addEventListener("click", () => {
  historyOpen = false;
  render();
});

el.exportClose.addEventListener("click", () => {
  state = { ...state, export: null };
  render();
});

el.edit.addEventListener("click", () => {
  const profile = selectedProfile();
  if (!profile) return;
  editorOpen = true;
  loadedProfile = null;
  pendingProfileId = profile.id;
  send({ type: "profile.request", profile_id: profile.id });
  render();
});

el.new.addEventListener("click", () => {
  const draft = blankProfile();
  editorOpen = true;
  loadedProfile = null;
  pendingProfileId = draft.id;
  // Nothing is sent: the profile does not exist on the core until Save. The
  // editor is filled from the draft directly.
  state = { ...state, editing: draft };
  render();
  el.editorLabel.focus();
});

el.editorClose.addEventListener("click", () => {
  editorOpen = false;
  render();
});

el.editorSave.addEventListener("click", () => {
  if (!state.editing) return;
  setStatus("saving…", "");
  savedProfileId = state.editing.id;
  send({
    type: "profile.save",
    profile_id: state.editing.id,
    label: el.editorLabel.value,
    language: el.editorLanguage.value,
    mode: el.editorMode.value,
    context: {
      resume: el.editorResume.value,
      role: el.editorRole.value,
      notes: el.editorNotes.value,
    },
  });
});
el.hint.addEventListener("click", () => send({ type: "hint.request", mode: hintMode() }));
el.hintsAuto.addEventListener("click", () =>
  send({ type: "hints.auto", enabled: !state.hintsAuto }),
);

el.noteForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const text = el.noteInput.value.trim();
  if (!text || !isLive(state)) return;
  send({ type: "note.add", text });
  el.noteInput.value = "";
});

// Same as the question box: Escape gives Space back to the hint key.
el.noteInput.addEventListener("keydown", (event) => {
  if (event.key === "Escape") el.noteInput.blur();
});

el.askForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const question = el.askInput.value.trim();
  if (!question || !isLive(state)) return;
  send({ type: "ask.request", question });
  el.askInput.value = "";
});

el.askCancel.addEventListener("click", () => {
  const ask = pendingAsk(state);
  if (ask) send({ type: "ask.cancel", ask_id: ask.id });
});

// Escape leaves the question box, so Space is the hint key again. Without it
// the only way back is a tap somewhere else, mid-call.
el.askInput.addEventListener("keydown", (event) => {
  if (event.key === "Escape") el.askInput.blur();
});

function hintMode() {
  return MODE || selectedProfile()?.mode || "conversational";
}

// Space is the hint key: it is the largest target on any keyboard and can be
// hit without looking down.
document.addEventListener("keydown", (event) => {
  if (event.code === "Space" && event.target === document.body) {
    event.preventDefault();
    if (isLive(state)) send({ type: "hint.request", mode: hintMode() });
  }
});

render();
connect();
