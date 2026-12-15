// SPDX-License-Identifier: Apache-2.0
// stage.js: the director of `nopekit site reel`.
//
// `reel.py` hands it a storyboard (a list of beats, each with a start and a
// duration) and asks for frames: `await reel.seek(t)` draws the frame at second
// `t` and returns a key that is equal for two frames that look the same. A
// frame depends on `t` alone, so several browsers draw one video's frames in
// parallel, and the same storyboard draws the same video.
//
// It says what the site says (invariant 14). Every status, word, count, value
// and notice here is a baked string of page.json or map.json, drawn by the
// site's own modules; the person's text in site/reel.json arrives checked by
// `reel.py`. Nothing here decides a status or reads a verdict.

import { el } from "/lib/dom.js";
import { tokenChip } from "/lib/format.js";
import { tallyList } from "/lib/verdict.js";
import { renderMap } from "/lib/map.js";
import { renderGauge } from "/lib/boxes.js";
import { drawChart } from "/lib/figures.js";

const FADE = 0.45;               // seconds a scene or its words take to arrive
const GLIDE = 1.5;               // seconds the camera takes between two beats
const RAD = Math.PI / 180;
const TURN = 17 * RAD;           // the slow turn, radians a second
const START = -125 * RAD;        // where the turn begins: it passes the front near the cover frame
const GHOST = 0.1;               // how solid a shell is while a part inside shows

/** Where the model sits in each format, beside its words or above them. */
const FRAMING = {
  landscape: { offset: [0.17, 0], room: [0.63, 0.94] },
  portrait: { offset: [0, -0.17], room: [0.98, 0.6] },
  square: { offset: [0, -0.17], room: [0.96, 0.64] },
};

const clamp = (x) => Math.max(0, Math.min(1, x));
const ease = (x) => { const u = clamp(x); return u * u * (3 - 2 * u); };
const mix = (a, b, k) => a + (b - a) * k;
const frame = () => new Promise((done) => requestAnimationFrame(() => done()));
const json = async (url) => {
  const res = await fetch(url, { cache: "no-store" });
  if (!res.ok) throw new Error(`${url}: ${res.status} ${res.statusText}`);
  return res.json();
};

const stage = document.getElementById("stage");
const reel = { ready: false, error: "", seek: null };
window.reel = reel;
boot().then(() => { reel.ready = true; }, (err) => { reel.error = String((err && err.message) || err); });

async function boot() {
  const [board, page, map] = await Promise.all([
    json("/_reel/storyboard.json"), json("/data/page.json"), json("/data/map.json")]);
  document.documentElement.dataset.theme = board.theme;
  stage.className = board.format;

  const scenes = [];
  const model = board.beats.some((b) => b.scene === "model") ? await modelScene(board, page) : null;
  for (const [i, beat] of board.beats.entries()) {
    if (beat.scene === "model") scenes.push(model.beat(beat, i));
    else if (beat.scene === "card") scenes.push(cardScene(beat, page));
    else if (beat.scene === "map") scenes.push(mapScene(beat, page, map));
    else scenes.push(claimScene(beat, page));
  }
  if (document.fonts && document.fonts.ready) await document.fonts.ready;
  for (const scene of scenes) if (scene.settle) await scene.settle();
  if (model) model.measure();

  reel.seek = async (t) => {
    let i = board.beats.findIndex((b) => t < b.start + b.duration);
    if (i < 0) i = board.beats.length - 1;
    const beat = board.beats[i];
    const local = Math.min(t - beat.start, beat.duration);
    const before = i > 0 ? scenes[i - 1] : null;
    const arriving = before && before.element !== scenes[i].element && local < FADE;
    for (const element of new Set(scenes.map((s) => s.element))) {
      const on = element === scenes[i].element;
      element.style.visibility = on || (arriving && element === before.element) ? "visible" : "hidden";
      element.style.zIndex = on ? "2" : "1";
      element.style.opacity = on && arriving ? String(ease(local / FADE)) : "1";
    }
    if (arriving) before.draw(board.beats[i - 1].duration);
    const key = scenes[i].draw(local);
    await frame();
    return `${i}|${arriving ? local.toFixed(3) : ""}|${key}`;
  };
  // Two frames drawn and thrown away: the first one compiles every shader.
  await reel.seek(0);
  await frame();
}

/** Words that arrive at the start of a beat: their state at `local` seconds. */
function arrive(element, local, duration, leave) {
  const k = ease(local / FADE) * (leave ? 1 - ease((local - duration + FADE * 0.6) / (FADE * 0.6)) : 1);
  element.style.opacity = k.toFixed(3);
  element.style.transform = `translateY(${((1 - ease(local / FADE)) * 1.6).toFixed(3)}vmin)`;
  return k.toFixed(3);
}

const text = (cls, value, tag = "p") => (value ? el(tag, { class: cls, text: value }) : null);

/** The count of each status, and the notice a page behind its design carries. */
function tallyOf(page) {
  const verdict = page.verdict || {};
  return [tallyList(verdict), text("small-print", verdict.stale ? verdict.notice_public || verdict.notice : "")];
}

// --------------------------------------------------------------------------- //
// the model: the name, the source, the exploded view, the features, the end
// --------------------------------------------------------------------------- //

async function modelScene(board, page) {
  const { createViewer } = await import(`/${board.viewer}`);
  const canvas = el("div", { class: "canvas" });
  const element = el("div", { class: "scene model" }, canvas, el("div", { class: "scrim" }));
  stage.appendChild(element);
  const viewer = await new Promise((done, fail) => {
    const made = createViewer({ host: canvas, view: board.view, onReady: (api) => done(api || made), onError: fail });
  });
  const missing = ["pause", "setExplode", "frameOf", "setPose", "ghostExcept"]
    .filter((name) => typeof viewer[name] !== "function");
  if (missing.length) {
    throw new Error(`${board.viewer} has no ${missing.join(", ")}: add lib/pose.js's poseHooks to it ` +
      "(docs/SITE_CONTRACT.md, \"The reel\")");
  }
  viewer.pause(true);
  if (viewer.setFrameShift) viewer.setFrameShift(0);
  if (viewer.resize) viewer.resize();
  await frame();

  const shots = [];              // per beat: the camera and the explode at a local second
  let ghosted = "";

  function measure() {
    const at = (explode, names) => { viewer.setExplode(explode); return viewer.frameOf(names); };
    const whole = at(0, null);
    const open = viewer.canExplode === false ? whole : at(1, null);
    if (!whole) throw new Error("the 3D view holds no part to show");
    // The front is -Y of a Z-up model and +Z of a Y-up one, as CAD draws it.
    const side = board.up === "y" ? 180 * RAD : 0;
    let turn = START + side;
    board.beats.forEach((beat, i) => {
      if (beat.scene !== "model") return;
      if (beat.kind === "end") turn = -90 * RAD + side - (TURN * beat.duration) / 2;
      const start = turn;
      if (beat.kind !== "feature") turn += TURN * beat.duration;
      if (beat.kind === "explode") {
        shots[i] = (s) => {
          const k = ease((s - 0.4) / (beat.duration * 0.42));
          return { ...between(whole, open, k), radius: mix(whole.radius, open.radius * 0.98, k),
            azimuth: start + TURN * s, elevation: mix(28, 16, k) * RAD, explode: k };
        };
      } else if (beat.kind === "feature") {
        const part = at(beat.explode, beat.parts);
        if (!part) throw new Error(`the 3D view holds no part named ${beat.parts.join(", ")}`);
        const look = facing(whole, part, beat);
        // Never closer than a quarter of the whole: a screw that fills the
        // frame no longer says where it is.
        const radius = Math.max(part.radius * 1.25, whole.radius * 0.26) / beat.zoom;
        shots[i] = (s) => ({ centre: part.centre, radius: radius * mix(1.06, 0.97, s / beat.duration),
          azimuth: look.azimuth + (s / beat.duration - 0.5) * 22 * RAD, elevation: look.elevation,
          explode: beat.explode, keep: beat.xray ? beat.parts : null });
      } else {
        shots[i] = (s) => ({ centre: whole.centre, radius: whole.radius * 1.02,
          azimuth: start + TURN * s, elevation: 28 * RAD, explode: 0 });
      }
    });
    viewer.setExplode(0);
  }

  /** The side of the model a part is seen from: the front, turned toward the
   *  part by 35 degrees at most, so words and a screen never read upside down. */
  function facing(whole, part, beat) {
    const [x, y, z] = part.centre.map((c, i) => c - whole.centre[i]);
    const [across, depth, height] = board.up === "y" ? [x, z, y] : [x, y, z];
    const front = board.up === "y" ? 90 * RAD : -90 * RAD;
    const toward = Math.hypot(across, depth) > whole.radius * 0.08 ? Math.atan2(depth, across) - front : 25 * RAD;
    const turned = Math.atan2(Math.sin(toward), Math.cos(toward));
    const auto = front + Math.max(-35 * RAD, Math.min(35 * RAD, turned));
    const lift = height < -whole.radius * 0.08 && !beat.xray ? -24 * RAD : 34 * RAD;
    return { azimuth: beat.azimuth === null ? auto : beat.azimuth * RAD,
      elevation: beat.elevation === null ? lift : beat.elevation * RAD };
  }

  const between = (a, b, k) => ({ centre: a.centre.map((c, i) => mix(c, b.centre[i], k)) });

  function shoot(i, local) {
    const now = shots[i](local);
    let shot = now;
    if (i > 0 && shots[i - 1] && local < GLIDE) {
      const then = shots[i - 1](board.beats[i - 1].duration + local);
      const k = ease(local / GLIDE);
      const swing = Math.atan2(Math.sin(now.azimuth - then.azimuth), Math.cos(now.azimuth - then.azimuth));
      shot = { ...now, ...between(then, now, k),
        radius: Math.exp(mix(Math.log(then.radius), Math.log(now.radius), k)),
        azimuth: then.azimuth + swing * k, elevation: mix(then.elevation, now.elevation, k),
        explode: mix(then.explode, now.explode, k) };
    }
    // A part inside shows through its shell: the shell fades as the camera
    // arrives, and comes back in the first half of the glide away.
    const fade = ease(local / (GLIDE * 0.7));
    let keep = now.keep || null, solid = keep ? mix(1, GHOST, fade) : 1;
    if (i > 0 && shots[i - 1] && local < GLIDE * 0.7) {
      const was = shots[i - 1](0).keep;
      if (was && !keep) { keep = was; solid = mix(GHOST, 1, fade); } else if (was) solid = GHOST;
    }
    const want = keep && solid < 0.995 ? `${keep.join("|")}@${solid.toFixed(2)}` : "";
    if (want !== ghosted) { viewer.ghostExcept(want ? keep : null, solid); ghosted = want; }
    viewer.setExplode(shot.explode);
    viewer.setPose({ ...shot, up: board.up, ...FRAMING[board.format] });
  }

  return {
    measure,
    beat(beat, i) {
      const words = el("div", { class: "words" }, ...modelWords(beat, page));
      element.appendChild(words);
      return {
        element,
        draw(local) {
          for (const other of element.querySelectorAll(".words")) {
            other.style.visibility = other === words ? "inherit" : "hidden";
          }
          arrive(words, i === 0 ? local + FADE : local, beat.duration, beat.leaves);
          shoot(i, local);
          return local.toFixed(4);
        },
      };
    },
  };
}

function modelWords(beat, page) {
  const head = [text("eyebrow", beat.eyebrow), text(beat.kind === "name" || beat.kind === "end" ? "title name" : "title", beat.title, "h1"),
    text("line", beat.line), text("address", beat.address)];
  if (beat.kind === "name") return [...head, ...tallyOf(page)];
  if (beat.kind !== "end") return head;
  return [...head, el("div", { class: "maker" },
    el("img", { src: "/img/made-with-nopekit.png", alt: "" }),
    el("p", {}, "Made with nopekit", el("br"), "github.com/neuman/nopekit"))];
}

/** The same words alone, for a project with no 3D view. */
function cardScene(beat, page) {
  const words = el("div", { class: "words alone" }, ...modelWords(beat, page));
  const element = el("div", { class: "scene" }, words);
  stage.appendChild(element);
  return { element, draw: (local) => arrive(words, beat.start ? local : local + FADE, beat.duration, false) };
}

// --------------------------------------------------------------------------- //
// the test rig: the map, then one claim at a time
// --------------------------------------------------------------------------- //

function mapScene(beat, page, map) {
  const words = el("div", { class: "map-words" }, text("eyebrow", beat.eyebrow), text("title", beat.title, "h1"),
    ...tallyOf(page), text("small-print", (page.verdict || {}).limits));
  const inner = el("div", { class: "map-inner" });
  const port = el("div", { class: "map-window" }, inner);
  const element = el("div", { class: "scene" }, words, port);
  stage.appendChild(element);
  let drawn = null, room = { x: 0, y: 0 }, lit = "";
  return {
    element,
    async settle() {
      const unit = Math.min(innerWidth, innerHeight) / 100;
      const top = words.getBoundingClientRect().bottom + 3 * unit;
      port.style.top = `${top}px`;
      port.style.height = `${innerHeight - top - (innerHeight > innerWidth ? 16 : 4) * unit}px`;
      // A tall frame draws the map wider than itself and travels along it.
      inner.style.width = `${port.clientWidth * (innerWidth > innerHeight ? 1 : 1.9)}px`;
      const draw = () => { if (drawn) drawn.destroy(); drawn = renderMap(inner, map, page, { onRescale: draw }); };
      draw();
      for (let n = 0; n < 6; n += 1) await frame();
      room = { x: Math.max(0, inner.offsetWidth - port.clientWidth), y: Math.max(0, inner.offsetHeight - port.clientHeight) };
      if (!room.y) port.style.height = `${inner.offsetHeight}px`;
    },
    draw(local) {
      const shown = arrive(words, local, beat.duration, false);
      const k = ease((local - beat.duration * 0.18) / (beat.duration * 0.72));
      const x = (-room.x * k).toFixed(2), y = (-room.y * k).toFixed(2);
      inner.style.transform = `translate(${x}px, ${y}px)`;
      // The lines of the claims that follow light up one after the other.
      const from = beat.duration * 0.45;
      const n = local < from ? -1 : Math.floor(((local - from) / (beat.duration - from)) * beat.lit.length);
      const want = n < 0 ? "" : beat.lit[Math.min(n, beat.lit.length - 1)] || "";
      if (want !== lit) { if (want) drawn.select("claim", want); else drawn.clear(); lit = want; }
      return [shown, x, y, lit].join("|");
    },
  };
}

function claimScene(beat, page) {
  const row = (page.claims || {})[beat.claim];
  const said = page.words || {};
  const gauge = (row.gauges || [])[0];
  const picture = pictureOf(beat, said);
  const title = text("title", row.statement || beat.claim, "h1");
  const words = el("div", { class: picture ? "claim-words" : "claim-words alone" },
    text("eyebrow", `${beat.claim} · ${beat.eyebrow}`), title,
    tokenChip(row.token, row.word, { errored: row.errored, marks: row.marks, notices: said.notices, trace: said.trace }),
    gauge ? renderGauge(gauge) : null,
    text("small-print", [row.binding_text, row.cause_text].filter(Boolean).join(" ")));
  const element = el("div", { class: "scene" }, picture, words);
  stage.appendChild(element);
  return {
    element,
    async settle() {
      for (const img of element.querySelectorAll("img")) {
        await img.decode().catch(() => { throw new Error(`${beat.claim}: ${img.getAttribute("src")} did not load`); });
      }
      const chart = element.querySelector(".chart");
      for (let n = 0; chart && !chart.childElementCount && n < 600; n += 1) await frame();
      // The whole statement, smaller, never a cut one: a claim without its
      // last words is another claim.
      let size = 5;
      const spills = () => words.scrollHeight > words.clientHeight + 1 || words.scrollWidth > words.clientWidth + 1;
      do { title.style.fontSize = `${size}vmin`; size -= 0.15; } while (size > 1.6 && spills());
    },
    draw(local) {
      const shown = arrive(words, local, beat.duration, false);
      if (picture) picture.style.opacity = ease((local - 0.15) / FADE).toFixed(3);
      return `${shown}|${picture ? picture.style.opacity : ""}`;
    },
  };
}

/** The claim's picture: its first figure or evidence image, or its chart. */
function pictureOf(beat, said) {
  const shown = beat.picture;
  if (!shown) return null;
  if (shown.src) return el("div", { class: "picture" }, el("img", { src: `/${shown.src}`, alt: "" }));
  const host = el("div", { class: "chart" });
  drawChart(host, shown.chart, (said.figure || {}).chart_offline || "", beat.claim);
  return el("div", { class: "picture" }, host);
}
