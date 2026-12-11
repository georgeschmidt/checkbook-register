"use strict";

// Intake page: photograph register pages with a webcam. A photo is only saved
// (into the same images folder as photos put there by hand) after "Use photo".
// Uses $, api, el, toast and loadOverview from dashboard.js.

const cam = { stream: null, asked: 0, shot: null, turns: 0, countdown: null, saved: 0 };
const REMEMBER = { camera: "register.camera", turns: "register.camera.turns",
  delay: "register.camera.delay" };
const MIN_SHORT_SIDE = 1000;          // pixels; 1080p passes, 720p gets a warning

function cameraProblem(err) {
  return {
    NotAllowedError: "The browser isn't allowed to use the camera. Click the icon at the left end "
      + "of the address bar, allow the camera, then try again. If it's already allowed, check the "
      + "computer's own camera privacy setting.",
    NotFoundError: "No camera was found. Plug one in and try again.",
    NotReadableError: "The camera can't be opened. Another program may be using it, or its "
      + "privacy shutter may be closed.",
  }[err.name] || `The camera can't be used: ${err.message}`;
}

function say(text, isProblem) {
  $("#cam-msg").textContent = text;
  $("#cam-msg").classList.toggle("problem", !!isProblem);
}

function stopCamera() {
  cam.asked++;                        // a camera still being opened is dropped
  clearInterval(cam.countdown);
  cam.countdown = null;
  if (cam.stream) for (const t of cam.stream.getTracks()) t.stop();
  cam.stream = null;
  $("#cam-video").srcObject = null;
}

// What to show: "wait" (no picture yet), "live", "count" (counting down) or "still".
function mode(name) {
  $("#cam-view").classList.remove("full");
  $("#cam-video").classList.toggle("hidden", name === "still");
  $("#cam-still").classList.toggle("hidden", name !== "still");
  $("#cam-count").classList.toggle("hidden", name !== "count");
  for (const b of document.querySelectorAll("#camera [data-when]")) {
    b.classList.toggle("hidden", !b.dataset.when.split(" ").includes(name));
  }
  $("#cam-take").disabled = name === "wait";
  const first = { live: "#cam-take", count: "#cam-cancel", still: "#cam-use" }[name];
  if (first) $(first).focus();
}

async function openCamera(deviceId) {
  stopCamera();
  const mine = cam.asked;
  mode("wait");
  say("Opening the camera…");
  // Ask for more than a webcam has: the browser gives the closest, its largest picture.
  const size = { width: { ideal: 4096 }, height: { ideal: 3072 } };
  const ask = (id) => navigator.mediaDevices.getUserMedia({ audio: false,
    video: { ...size, ...(id ? { deviceId: { exact: id } } : { facingMode: "environment" }) } });
  let stream;
  try {
    try {
      stream = await ask(deviceId);
    } catch (err) {                   // the remembered camera is gone: use any
      if (!deviceId || !["OverconstrainedError", "NotFoundError"].includes(err.name)) throw err;
      stream = await ask("");
    }
  } catch (err) {
    if (mine === cam.asked) say(cameraProblem(err), true);
    return;
  }
  if (mine !== cam.asked) {           // closed, or another camera chosen, meanwhile
    for (const t of stream.getTracks()) t.stop();
    return;
  }
  cam.stream = stream;
  const track = stream.getVideoTracks()[0];
  track.addEventListener("ended", () => {
    if (cam.stream !== stream) return;
    stopCamera();
    if (!cam.shot) { mode("wait"); say("The camera was disconnected.", true); }
  });
  const video = $("#cam-video");
  video.srcObject = stream;
  try { await video.play(); } catch (err) { /* replaced by another stream */ }
  if (mine !== cam.asked) return;
  await listCameras(track.getSettings().deviceId);
  if (mine === cam.asked) live();
}

// Camera names are only given once the browser has allowed a camera.
async function listCameras(current) {
  const found = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
  $("#cam-device").replaceChildren(...found.map((d, i) => {
    const o = el("option", d.label || `Camera ${i + 1}`);
    o.value = d.deviceId;
    return o;
  }));
  $("#cam-device").value = current || "";
  $("#cam-device-label").classList.toggle("hidden", found.length < 2);
}

function live() {
  cam.shot = null;
  if (!cam.stream) { openCamera(localStorage.getItem(REMEMBER.camera)); return; }
  const v = $("#cam-video"), w = v.videoWidth, h = v.videoHeight;
  const small = Math.min(w, h) < MIN_SHORT_SIDE;
  say((cam.saved ? `${cam.saved} saved. Next page: fill` : "Fill")
    + " the picture with one page, flat and evenly lit."
    + (small ? ` This camera's picture is small (${w} × ${h}), so get close and check that the `
      + "writing is sharp. A phone photo may be read better." : ""), small);
  mode("live");
}

function take() {
  if (!$("#cam-delay").checked) { snap(); return; }
  let left = 3;
  $("#cam-count").textContent = left;
  mode("count");
  say("Hold still…");
  cam.countdown = setInterval(() => {
    left -= 1;
    $("#cam-count").textContent = left;
    if (left > 0) return;
    clearInterval(cam.countdown);
    snap();
  }, 1000);
}

function snap() {
  const v = $("#cam-video");
  if (!v.videoWidth) return;
  cam.shot = document.createElement("canvas");
  cam.shot.width = v.videoWidth;
  cam.shot.height = v.videoHeight;
  cam.shot.getContext("2d").drawImage(v, 0, 0);
  drawStill();
  say("Is the writing sharp, and the right way up? Click the picture to see it full size.");
  mode("still");
}

// The photo turned by the chosen quarter turns, which is also what gets saved.
function drawStill() {
  const c = $("#cam-still"), s = cam.shot, side = cam.turns % 2;
  c.width = side ? s.height : s.width;
  c.height = side ? s.width : s.height;
  const g = c.getContext("2d");
  g.translate(c.width / 2, c.height / 2);
  g.rotate(cam.turns * Math.PI / 2);
  g.drawImage(s, -s.width / 2, -s.height / 2);
}

async function use() {
  const shot = cam.shot;
  $("#cam-use").disabled = true;
  try {
    const blob = await new Promise((done) => $("#cam-still").toBlob(done, "image/jpeg", 0.95));
    if (!blob) throw new Error("the browser couldn't make a picture");
    const res = await fetch("/api/intake/photo", {
      method: "POST", headers: { "Content-Type": "image/jpeg" }, body: blob });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
    cam.saved += 1;
    loadOverview().catch((e) => toast("Error: " + e.message));
    if (cam.shot === shot && $("#camera").open) live();
  } catch (err) {                     // the photo stays on screen, to try again
    say("Not saved: " + err.message, true);
    if (!$("#camera").open) toast("Photo not saved: " + err.message);
  } finally { $("#cam-use").disabled = false; }
}

$("#open-camera").addEventListener("click", () => {
  if (!navigator.mediaDevices) {      // only offered on this computer or over https
    toast("The browser only allows the camera at http://127.0.0.1 or an https address.");
    return;
  }
  cam.saved = 0;
  cam.shot = null;
  cam.turns = Number(localStorage.getItem(REMEMBER.turns)) || 0;
  $("#cam-delay").checked = localStorage.getItem(REMEMBER.delay) !== "no";
  $("#camera").showModal();
  openCamera(localStorage.getItem(REMEMBER.camera));
});
$("#cam-device").addEventListener("change", (ev) => {
  localStorage.setItem(REMEMBER.camera, ev.target.value);
  openCamera(ev.target.value);
});
$("#cam-delay").addEventListener("change", (ev) =>
  localStorage.setItem(REMEMBER.delay, ev.target.checked ? "yes" : "no"));
$("#cam-take").addEventListener("click", take);
$("#cam-cancel").addEventListener("click", () => { clearInterval(cam.countdown); live(); });
$("#cam-retake").addEventListener("click", live);
$("#cam-turn").addEventListener("click", () => {
  cam.turns = (cam.turns + 1) % 4;
  localStorage.setItem(REMEMBER.turns, cam.turns);      // the next page is held the same way
  drawStill();
});
$("#cam-use").addEventListener("click", use);
$("#cam-still").addEventListener("click", () => $("#cam-view").classList.toggle("full"));
$("#cam-done").addEventListener("click", () => $("#camera").close());
$("#camera").addEventListener("close", () => { stopCamera(); cam.shot = null; });   // also Esc
window.addEventListener("pagehide", stopCamera);
