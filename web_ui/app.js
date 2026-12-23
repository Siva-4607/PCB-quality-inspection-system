const $ = (id) => document.getElementById(id);
let latestState = null;
let refreshing = false;
let noticeTimer = null;
let piLiveActive = false;
let piLiveTimer = null;

function selectPageFromHash() {
  const page = location.hash === "#visual-inspection" ? "visual-inspection" : "automation";
  for (const tab of document.querySelectorAll("[data-page-tab]")) {
    const active = tab.dataset.pageTab === page;
    if (active) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  $("automation-page").hidden = page !== "automation";
  $("inspection-page").hidden = page !== "visual-inspection";
}

window.addEventListener("hashchange", selectPageFromHash);
selectPageFromHash();

const driveFlags = {};
const flagNames = ["Enabled", "Fault", "In Position", "Moving", "Jogging", "Stopping", "Alarm", "Homing", "Q Running"];
const flagBits = [0, 2, 3, 4, 5, 6, 9, 10, 14];
for (const name of flagNames) {
  const led = document.createElement("span");
  led.className = "drive-led";
  led.textContent = name;
  $("drive-leds").appendChild(led);
  driveFlags[name] = led;
}

const inputLeds = [];
for (let i = 0; i < 8; i++) {
  const led = document.createElement("span");
  led.className = "input-bit";
  led.textContent = `X${i}\nM${i}`;
  $("plc-inputs").appendChild(led);
  inputLeds.push(led);
}

const outputButtons = [];
for (let i = 0; i < 8; i++) {
  const button = document.createElement("button");
  button.className = "output-bit";
  button.textContent = `Y2${i}\nM${10 + i}`;
  button.dataset.index = String(i);
  button.addEventListener("click", () => post("/api/plc/output/toggle", { index: i }));
  $("plc-outputs").appendChild(button);
  outputButtons.push(button);
}

function showNotice(message, isError = true) {
  const notice = $("notice");
  notice.textContent = message || "";
  notice.style.color = isError ? "#b3261e" : "#188038";
  if (noticeTimer) clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice.textContent = ""; }, 5000);
}

async function post(path, body = {}) {
  try {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      cache: "no-store",
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Request failed (${response.status})`);
    showNotice(result.message || "OK", false);
    await refreshState();
    return true;
  } catch (error) {
    showNotice(error.message);
    return false;
  }
}

function renderInspectionScores(container, scores) {
  container.replaceChildren();
  for (const item of scores) {
    const row = document.createElement("div");
    row.className = "inspection-score";
    const label = document.createElement("span");
    label.textContent = item.label;
    const bar = document.createElement("progress");
    bar.max = 1;
    bar.value = item.confidence;
    const confidence = document.createElement("span");
    confidence.className = "inspection-confidence";
    confidence.textContent = `${(item.confidence * 100).toFixed(1)}%`;
    row.append(label, bar, confidence);
    container.appendChild(row);
  }
}

function renderInspectionPrediction(element, result) {
  const isUnknown = result.prediction === "unknown" || result.status === "NO PCB DETECTED";
  const isOk = result.status ? result.status === "OK" : result.prediction === "normal";
  const count = Array.isArray(result.detections) ? result.detections.length : 0;
  element.textContent = isUnknown
    ? "Result: NO PCB DETECTED — no new verdict; the last detected verdict remains valid for up to 3 seconds."
    : `Result: ${isOk ? "OK" : "NOT OKAY"} — ${count} detection${count === 1 ? "" : "s"}, ${(result.confidence * 100).toFixed(1)}% confidence`;
  element.classList.toggle("inspection-ok", isOk);
  element.classList.toggle("inspection-not-ok", !isOk && !isUnknown);
  element.classList.toggle("inspection-unknown", isUnknown);
}

function updatePiCameraControls() {
  const camera = latestState && latestState.camera;
  const available = Boolean(camera && typeof camera.connected === "boolean");
  const connected = Boolean(available && camera.connected);
  $("pi-camera-status").textContent = !available
    ? "Restart the web app when the hardware is safe to enable camera support."
    : connected ? `Connected to ${camera.address}` : "Camera not connected.";
  $("pi-camera-connect").disabled = !available || connected || piLiveActive;
  $("pi-camera-disconnect").disabled = !available || !connected || piLiveActive;
  $("pi-live-start").disabled = !available || !connected || piLiveActive;
  $("pi-live-stop").disabled = !piLiveActive;
}

function stopPiLiveInspection(status = "Live inspection stopped.") {
  piLiveActive = false;
  if (piLiveTimer) clearTimeout(piLiveTimer);
  piLiveTimer = null;
  $("pi-live-status").textContent = status;
  updatePiCameraControls();
}

async function capturePiFrame() {
  if (!piLiveActive) return;
  try {
    const response = await fetch("/api/inspection/camera/frame", { cache: "no-store" });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Camera inspection failed (${response.status})`);
    $("pi-camera-preview").src = `data:image/jpeg;base64,${result.image_base64}`;
    $("pi-camera-preview").hidden = false;
    renderInspectionPrediction($("pi-camera-prediction"), result);
    renderInspectionScores($("pi-camera-scores"), result.scores);
    $("pi-camera-result").hidden = false;
    $("pi-live-status").textContent = "Inspecting live camera feed (about 1 frame/second).";
  } catch (error) {
    stopPiLiveInspection(`Live inspection stopped: ${error.message}`);
    return;
  }
  if (piLiveActive) piLiveTimer = setTimeout(capturePiFrame, 1000);
}

function startPiLiveInspection() {
  if (!latestState || !latestState.camera || !latestState.camera.connected) {
    showNotice("Connect the Pi camera before starting live inspection.");
    return;
  }
  piLiveActive = true;
  $("pi-live-status").textContent = "Starting camera capture...";
  updatePiCameraControls();
  capturePiFrame();
}

function fillPorts(ports, selectId) {
  const select = $(selectId);
  const selected = select.value;
  select.replaceChildren();
  if (!ports.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "No ports found";
    select.appendChild(option);
    return;
  }
  for (const port of ports) {
    const option = document.createElement("option");
    option.value = port;
    option.textContent = port;
    select.appendChild(option);
  }
  if (ports.includes(selected)) select.value = selected;
}

function setLink(element, connected, online, connectedText, disconnectedText) {
  element.classList.remove("online", "offline", "disconnected");
  if (!connected) {
    element.classList.add("disconnected");
    element.textContent = `● ${disconnectedText}`;
  } else if (online) {
    element.classList.add("online");
    element.textContent = `● ${connectedText}`;
  } else {
    element.classList.add("offline");
    element.textContent = "● No response";
  }
}

function renderDrive(state) {
  const drive = state.drive;
  setLink($("drive-link"), drive.connected, drive.online, "Online", "Disconnected");
  $("drive-connect").textContent = drive.connected ? "Disconnect" : "Connect";
  $("drive-connect").classList.toggle("disconnect", drive.connected);

  const status = drive.status;
  const keys = ["drive-alarm", "drive-status", "drive-pos", "drive-vel", "drive-temp", "drive-bus", "drive-di", "drive-do"];
  if (!drive.connected || !status) {
    for (const key of keys) $(key).textContent = "-";
    $("drive-alarm").classList.remove("alarm");
    for (const led of Object.values(driveFlags)) led.classList.remove("on", "warn", "fault");
    return;
  }

  $("drive-alarm").textContent = `0x${status.alarm.toString(16).toUpperCase().padStart(8, "0")}`;
  $("drive-alarm").classList.toggle("alarm", Boolean(status.alarm));
  $("drive-status").textContent = `0x${status.status.toString(16).toUpperCase().padStart(8, "0")}`;
  $("drive-pos").textContent = String(status.pos);
  $("drive-vel").textContent = status.vel.toFixed(2);
  $("drive-temp").textContent = status.temp.toFixed(1);
  $("drive-bus").textContent = status.bus.toFixed(1);
  $("drive-di").textContent = status.di.toString(2).padStart(12, "0");
  $("drive-do").textContent = status.do.toString(2).padStart(12, "0");
  for (let i = 0; i < flagNames.length; i++) {
    const name = flagNames[i];
    const on = Boolean(status.status & (1 << flagBits[i]));
    const isFault = name === "Fault" || name === "Alarm";
    driveFlags[name].classList.toggle("fault", on && isFault);
    driveFlags[name].classList.toggle("on", on && !isFault);
    if (!on) driveFlags[name].classList.remove("on", "fault");
  }
}

function renderPlc(state) {
  const plc = state.plc;
  setLink($("plc-link"), plc.connected, plc.online, "Online", "Disconnected");
  $("plc-connect").textContent = plc.connected ? "Disconnect PLC" : "Connect PLC";
  const snapshot = plc.snapshot;
  const online = plc.connected && plc.online && snapshot;
  const autoButton = $("plc-auto");
  autoButton.disabled = !online;
  if (!snapshot) {
    autoButton.textContent = "AUTO (M20) OFF";
    autoButton.classList.remove("on");
    $("y20-led").textContent = "Y20 OFF";
    $("y21-led").textContent = "Y21 OFF";
    $("y22-led").textContent = "Y22 OFF";
    $("y23-led").textContent = "Y23 OFF";
    $("y24-led").textContent = "Y24 OFF";
    $("y20-led").classList.remove("on");
    $("y21-led").classList.remove("on");
    $("y22-led").classList.remove("on");
    $("y23-led").classList.remove("on");
    $("y24-led").classList.remove("on");
    for (const led of inputLeds) led.classList.remove("on", "warn");
    for (const button of outputButtons) {
      button.disabled = true;
      button.classList.remove("on", "warn");
    }
    return;
  }

  autoButton.textContent = `AUTO (M20) ${snapshot.auto ? "ON" : "OFF"}`;
  autoButton.classList.toggle("on", snapshot.auto);
  $("y20-led").textContent = `Y20 ${snapshot.y[0] ? "ON" : "OFF"}`;
  $("y21-led").textContent = `Y21 ${snapshot.y[1] ? "ON" : "OFF"}`;
  $("y22-led").textContent = `Y22 ${snapshot.y[2] ? "ON" : "OFF"}`;
  $("y23-led").textContent = `Y23 ${snapshot.y[3] ? "ON" : "OFF"}`;
  $("y24-led").textContent = `Y24 ${snapshot.y[4] ? "ON" : "OFF"}`;
  $("y20-led").classList.toggle("on", snapshot.y[0]);
  $("y21-led").classList.toggle("on", snapshot.y[1]);
  $("y22-led").classList.toggle("on", snapshot.y[2]);
  $("y23-led").classList.toggle("on", snapshot.y[3]);
  $("y24-led").classList.toggle("on", snapshot.y[4]);

  for (let i = 0; i < 8; i++) {
    const on = snapshot.x[i];
    const mismatch = snapshot.auto && on !== snapshot.m_in[i];
    inputLeds[i].classList.toggle("on", on && !mismatch);
    inputLeds[i].classList.toggle("warn", mismatch);
  }
  for (let i = 0; i < 8; i++) {
    const on = snapshot.y[i];
    const command = snapshot.m_out[i];
    outputButtons[i].disabled = !online;
    outputButtons[i].classList.toggle("on", on);
    outputButtons[i].classList.toggle("warn", !on && command && snapshot.auto);
  }
}

function render(state) {
  latestState = state;
  if ($("drive-port").options.length === 0) {
    fillPorts(state.ports, "drive-port");
    fillPorts(state.ports, "plc-port");
    if (state.ports.length > 1) $("plc-port").value = state.ports[1];
  } else {
    fillPorts(state.ports, "drive-port");
    fillPorts(state.ports, "plc-port");
  }
  renderDrive(state);
  renderPlc(state);
  updatePiCameraControls();
  const rejection = state.rejection || {};
  $("rejection-verdict").textContent = rejection.camera_verdict || "No fresh camera verdict";
  const y26On = Boolean(state.plc.snapshot && state.plc.snapshot.y[6]);
  $("y26-led").textContent = `Y26 ${y26On ? "ON" : "OFF"}`;
  $("y26-led").classList.toggle("on", y26On);
  $("automation-state").textContent = state.automation.state;
  const log = $("log");
  const text = state.logs.join("\n");
  if (log.value !== text) {
    log.value = text;
    log.scrollTop = log.scrollHeight;
  }
}

async function refreshState() {
  if (refreshing) return;
  refreshing = true;
  try {
    const response = await fetch("/api/state", { cache: "no-store" });
    if (!response.ok) throw new Error(`State request failed (${response.status})`);
    render(await response.json());
  } catch (error) {
    showNotice(`Web app connection lost: ${error.message}`);
  } finally {
    refreshing = false;
  }
}

function driveSettings() {
  return {
    port: $("drive-port").value,
    baud: $("drive-baud").value,
    stop: $("drive-stop").value,
    sid: $("drive-sid").value,
  };
}

function jogSettings() {
  return { ja: $("ja").value, jl: $("jl").value, js: $("js").value };
}

function plcSettings() {
  return {
    port: $("plc-port").value,
    mode: $("plc-mode").value,
    baud: $("plc-baud").value,
    parity: $("plc-parity").value,
    stop: $("plc-stop").value,
    unit: $("plc-unit").value,
  };
}

$("refresh-ports").addEventListener("click", () => post("/api/ports/refresh"));
$("drive-connect").addEventListener("click", () => {
  if (latestState && latestState.drive.connected) post("/api/drive/disconnect");
  else post("/api/drive/connect", driveSettings());
});
$("plc-connect").addEventListener("click", () => {
  if (latestState && latestState.plc.connected) post("/api/plc/disconnect");
  else post("/api/plc/connect", plcSettings());
});
$("apply-speed").addEventListener("click", () => post("/api/drive/apply-jog", jogSettings()));
$("jog-start").addEventListener("click", () => post("/api/drive/command", { ...jogSettings(), command: "CJ" }));
for (const button of document.querySelectorAll("[data-command]")) {
  button.addEventListener("click", () => post("/api/drive/command", { command: button.dataset.command }));
}
$("plc-auto").addEventListener("click", () => post("/api/plc/auto/toggle"));
$("automation-start").addEventListener("click", () => post("/api/automation/start", jogSettings()));
$("automation-stop").addEventListener("click", () => post("/api/automation/stop"));
$("pi-camera-connect").addEventListener("click", async () => {
  const password = $("pi-camera-password").value;
  if (!password) {
    showNotice("Enter the Pi SSH password to connect.");
    $("pi-camera-password").focus();
    return;
  }
  const connected = await post("/api/inspection/camera/connect", {
    host: $("pi-camera-host").value,
    username: $("pi-camera-username").value,
    password,
  });
  if (connected) $("pi-camera-password").value = "";
});
$("pi-camera-disconnect").addEventListener("click", () => post("/api/inspection/camera/disconnect"));
$("pi-live-start").addEventListener("click", startPiLiveInspection);
$("pi-live-stop").addEventListener("click", stopPiLiveInspection);

const inspectionFile = $("inspection-file");
const inspectionButton = $("inspection-run");
let inspectionPreviewUrl = null;
let inspectionFileValid = false;

inspectionFile.addEventListener("change", () => {
  const file = inspectionFile.files[0];
  inspectionFileValid = false;
  if (inspectionPreviewUrl) URL.revokeObjectURL(inspectionPreviewUrl);
  inspectionPreviewUrl = null;
  $("inspection-result").hidden = true;
  $("inspection-scores").replaceChildren();
  inspectionButton.disabled = true;

  if (!file) {
    $("inspection-preview").hidden = true;
    $("inspection-status").textContent = "Choose a JPEG, PNG, or WebP image.";
    return;
  }
  if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
    $("inspection-preview").hidden = true;
    $("inspection-status").textContent = "Use a JPEG, PNG, or WebP image.";
    return;
  }
  if (file.size > 8 * 1024 * 1024) {
    $("inspection-preview").hidden = true;
    $("inspection-status").textContent = "Image exceeds the 8 MB upload limit.";
    return;
  }

  inspectionPreviewUrl = URL.createObjectURL(file);
  $("inspection-preview").src = inspectionPreviewUrl;
  $("inspection-preview").hidden = false;
  inspectionFileValid = true;
  $("inspection-status").textContent = "Ready to inspect. The image stays on this computer.";
  inspectionButton.disabled = false;
});

inspectionButton.addEventListener("click", async () => {
  const file = inspectionFile.files[0];
  if (!file) return;
  inspectionButton.disabled = true;
  inspectionFile.disabled = true;
  $("inspection-status").textContent = "Analyzing image with the local model...";
  try {
    const response = await fetch("/api/inspection/classify", {
      method: "POST",
      headers: { "Content-Type": file.type },
      body: file,
      cache: "no-store",
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Inspection failed (${response.status})`);
    renderInspectionPrediction($("inspection-prediction"), result);
    renderInspectionScores($("inspection-scores"), result.scores);
    if (result.preview_base64) {
      $("inspection-preview").src = `data:image/jpeg;base64,${result.preview_base64}`;
    }
    $("inspection-result").hidden = false;
    $("inspection-status").textContent = "Inspection complete.";
  } catch (error) {
    $("inspection-status").textContent = error.message;
  } finally {
    inspectionFile.disabled = false;
    inspectionButton.disabled = !inspectionFileValid;
  }
});

refreshState();
setInterval(refreshState, 300);
