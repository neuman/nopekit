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
// `reel.py`. Nothing here decides a status or reads a verdict. And every frame
// is true by itself, because a person can stop the video on any one: a number
// arrives whole and never counts up, a claim's tile arrives with its own
// colour, and a gauge's dot stops at its baked place and never swings past it.

import { el } from "/lib/dom.js";
import { lookOf, tokenChip } from "/lib/format.js";
import { tallyList } from "/lib/verdict.js";
import { renderMap } from "/lib/map.js";
import { renderGauge } from "/lib/boxes.js";
import { drawChart } from "/lib/figures.js";

const RAD = Math.PI / 180;
const WIPE = 0.24;               // seconds the wipe takes to close, and to open
const PUSH = 0.42;               // seconds one claim takes to push the last one out
const WHIP_OUT = 0.16, WHIP_IN = 0.34;   // seconds a whip cut takes to leave, and to land
const SHUTTER = 0.6;             // the share of a frame's time the shutter is open
const SAMPLES = 14;              // the most exposures in one blurred frame

/** Where the model sits in each format, beside its words or above them. */
const FRAMING = {
  landscape: { offset: [0.18, 0], room: [0.66, 1.04] },
  portrait: { offset: [0, -0.15], room: [1.1, 0.7] },
  square: { offset: [0, -0.15], room: [1.0, 0.74] },
};
/** The exploded view stands taller, with a column of labels on each side. */
const OPENED = {
  landscape: { offset: [0.17, 0.01], room: [0.7, 1.06], columns: [0.4, 0.97], rows: [0.08, 0.92] },
  portrait: { offset: [0, 0.07], room: [1.12, 0.8], columns: [0.05, 0.95], rows: [0.25, 0.84] },
  square: { offset: [0.08, 0.05], room: [1.0, 0.98], columns: [0.04, 0.96], rows: [0.24, 0.95] },
};
const FULL = { offset: [0, 0], room: [1, 1] };

const clamp = (x) => Math.max(0, Math.min(1, x));
const ease = (x) => { const u = clamp(x); return u * u * (3 - 2 * u); };
const land = (x) => 1 - (1 - clamp(x)) ** 4;        // fast, then still
const leave = (x) => clamp(x) ** 3;                 // still, then fast
const mix = (a, b, k) => a + (b - a) * k;
const mixAll = (a, b, k) => a.map((v, i) => mix(v, b[i], k));
const frame = () => new Promise((done) => requestAnimationFrame(() => done()));
const json = async (url) => {
  const res = await fetch(url, { cache: "no-store" });
  if (!res.ok) throw new Error(`${url}: ${res.status} ${res.statusText}`);
  return res.json();
};
const SVG = "http://www.w3.org/2000/svg";
const svg = (tag, attrs = {}) => {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  return node;
};
/** A baked value or limit in print's signs: the same words, set properly. */
const nice = (value) => String(value || "").replace(/<=/g, "≤").replace(/>=/g, "≥").replace(/\bdeg ?C\b/g, "°C");
const text = (cls, value, tag = "p") => (value ? el(tag, { class: cls, text: value }) : null);

const stage = document.getElementById("stage");
const unit = Math.min(innerWidth, innerHeight) / 100;
const reel = { ready: false, error: "", seek: null };
window.reel = reel;
boot().then(() => { reel.ready = true; }, (err) => { reel.error = String((err && err.message) || err); });

async function boot() {
  const [board, page, map] = await Promise.all([
    json("/_reel/storyboard.json"), json("/data/page.json"), json("/data/map.json")]);
  const root = document.documentElement;
  root.dataset.theme = board.theme;
  if (board.accent) root.style.setProperty("--accent", board.accent);
  root.style.setProperty("--on-accent", inkOn(getComputedStyle(root).getPropertyValue("--accent").trim()));
  stage.className = board.format;
  await Promise.all(["800 20px Archivo", "500 20px Archivo"].map((font) => document.fonts.load(font)));

  const scenes = [];
  const model = board.beats.some((b) => b.scene === "model") ? await modelScene(board, page) : null;
  for (const [i, beat] of board.beats.entries()) {
    if (beat.scene === "model") scenes.push(model.beat(beat, i));
    else if (beat.scene === "card") scenes.push(cardScene(beat));
    else if (beat.scene === "tests") scenes.push(testsScene(beat, page, map));
    else if (beat.scene === "map") scenes.push(mapScene(beat, page, map));
    else scenes.push(claimScene(beat, page));
  }
  const wipe = el("div", { class: "wipe" }, el("i", {}), el("i", {}));
  stage.appendChild(wipe);
  await document.fonts.ready;
  for (const scene of scenes) if (scene.settle) await scene.settle();
  if (model) model.measure();

  const elements = [...new Set(scenes.map((s) => s.element))];
  // How beat i arrives: the model's own beats cut inside their scene, a claim
  // pushes the one before it out, and everything else is wiped in.
  const cutInto = board.beats.map((beat, i) => {
    if (!i || scenes[i].element === scenes[i - 1].element) return "";
    return beat.kind === "claim" && board.beats[i - 1].kind === "claim" ? "push" : "wipe";
  });

  reel.seek = async (t) => {
    let i = board.beats.findIndex((b) => t < b.start + b.duration);
    if (i < 0) i = board.beats.length - 1;
    const beat = board.beats[i];
    const local = Math.min(t - beat.start, beat.duration);
    const pushed = cutInto[i] === "push" && local < PUSH ? land(local / PUSH) : 1;
    for (const element of elements) {
      const on = element === scenes[i].element, leaving = pushed < 1 && element === scenes[i - 1].element;
      element.style.visibility = on || leaving ? "visible" : "hidden";
      element.style.zIndex = on ? "2" : "1";
      element.style.transform = pushed < 1 && (on || leaving)
        ? `translateY(${((on ? 1 - pushed : -0.45 * pushed) * 100).toFixed(3)}%)` : "none";
    }
    if (pushed < 1) scenes[i - 1].draw(board.beats[i - 1].duration);
    const key = scenes[i].draw(local);
    // The wipe closes over the end of one beat and opens over the start of the next.
    let across = null;
    if (cutInto[i] === "wipe" && local < WIPE) across = -ease(local / WIPE);
    else if (cutInto[i + 1] === "wipe" && beat.duration - local < WIPE) across = ease((beat.duration - local) / WIPE);
    wipe.style.visibility = across === null ? "hidden" : "visible";
    [...wipe.children].forEach((bar, n) => {
      const lag = n ? Math.sign(across || 0) * 0.16 * Math.abs(across || 0) : 0;
      bar.style.transform = `translateX(${(((across || 0) + lag) * 122).toFixed(3)}%) skewX(-9deg)`;
    });
    await frame();
    return `${i}|${pushed.toFixed(3)}|${across === null ? "" : across.toFixed(3)}|${key}`;
  };
  // Two frames drawn and thrown away: the first one compiles every shader.
  await reel.seek(0);
  await frame();
}

/** Black or white, whichever reads on ``colour`` (#rrggbb). */
function inkOn(colour) {
  const n = parseInt(colour.slice(1), 16) || 0;
  const [r, g, b] = [n >> 16, (n >> 8) & 255, n & 255].map((v) => (v / 255) ** 2.2);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.2 ? "#0b0b0b" : "#ffffff";
}

// --------------------------------------------------------------------------- //
// type that moves: each piece is a function of the local second
// --------------------------------------------------------------------------- //

/** ``node``'s words rise out of their own line, one after the other. */
function rising(node, at, { step = 0.045, over = 0.5 } = {}) {
  if (!node) return () => {};
  const inner = String(node.textContent).split(/\s+/).filter(Boolean).map((word) => el("span", { text: word }));
  node.replaceChildren(...inner.flatMap((span, n) => [n ? " " : "", el("span", { class: "rise" }, span)]));
  return (s) => inner.forEach((span, n) => {
    const k = land((s - at - n * step) / over);
    span.style.transform = `translateY(${((1 - k) * 115).toFixed(2)}%)`;
  });
}

/** ``node`` slides in from the left (or from below) and fades up. */
function sliding(node, at, { from = [-4, 0], over = 0.45 } = {}) {
  if (!node) return () => {};
  return (s) => {
    const k = land((s - at) / over);
    node.style.opacity = k.toFixed(3);
    node.style.transform = `translate(${(from[0] * (1 - k)).toFixed(3)}vmin, ${(from[1] * (1 - k)).toFixed(3)}vmin)`;
  };
}

/** ``node`` grows from nothing to its size. */
function popping(node, at, over = 0.36) {
  return (s) => {
    const k = land((s - at) / over);
    node.style.opacity = clamp((s - at) / 0.08).toFixed(3);
    node.style.transform = `scale(${mix(0.4, 1, k).toFixed(4)})`;
  };
}

/** An address, typed in a bar that opens first. */
function typed(node, at) {
  if (!node) return () => {};
  const whole = node.textContent;
  const bar = el("i", {}), shown = el("b", {}), rest = el("b", { class: "rest", text: whole });   // whole, so it can be measured
  node.replaceChildren(bar, shown, rest);
  return (s) => {
    const n = Math.round(clamp((s - at - 0.2) / Math.max(0.4, whole.length * 0.028)) * whole.length);
    bar.style.transform = `scaleX(${land((s - at) / 0.4).toFixed(4)})`;
    shown.textContent = whole.slice(0, n);
    rest.textContent = whole.slice(n);
  };
}

/** ``node``'s type as large as fits, up to ``most`` vmin: never cut. */
function fit(node, most, fits) {
  let size = most;
  do { node.style.fontSize = `${size}vmin`; size *= 0.965; } while (size > 1.4 && !fits());
}

const number = (cls, value) => {
  const found = /^([<>=≤≥~+-]*\s*[\d.,]+)\s*(.*)$/.exec(nice(value));
  return el("p", { class: cls }, el("b", { text: found ? found[1] : nice(value) }),
    found && found[2] ? el("span", { text: found[2] }) : null);
};

// --------------------------------------------------------------------------- //
// the model: the name, the source, the exploded view, the features, the end
// --------------------------------------------------------------------------- //

async function modelScene(board, page) {
  const { createViewer } = await import(`/${board.viewer}`);
  const floor = el("div", { class: "floor" });
  const back = el("div", { class: "back" });
  const canvas = el("div", { class: "canvas" });
  const blurred = el("canvas", { class: "blurred" });
  const scrim = el("div", { class: "scrim" });
  const marks = svg("svg", { class: "marks", viewBox: `0 0 ${innerWidth} ${innerHeight}` });
  const element = el("div", { class: "scene model" }, floor, back, canvas, blurred, scrim, marks);
  stage.appendChild(element);
  blurred.width = innerWidth;
  blurred.height = innerHeight;
  const exposure = blurred.getContext("2d");
  const viewer = await new Promise((done, fail) => {
    const made = createViewer({ host: canvas, view: board.view, onReady: (api) => done(api || made), onError: fail });
  });
  const missing = ["pause", "setExplode", "frameOf", "setPose", "placeOf", "cutOpen"]
    .filter((name) => typeof viewer[name] !== "function");
  if (missing.length) {
    throw new Error(`${board.viewer} has no ${missing.join(", ")}: add lib/pose.js's poseHooks to it ` +
      "(docs/SITE_CONTRACT.md, \"The reel\")");
  }
  viewer.pause(true);
  if (viewer.setFrameShift) viewer.setFrameShift(0);
  if (viewer.resize) viewer.resize();
  await frame();
  const drawn = canvas.querySelector("canvas");
  const still = FRAMING[board.format], opened = OPENED[board.format];
  const frontOf = board.up === "y" ? 90 * RAD : -90 * RAD;   // -Y of a Z-up model, +Z of a Y-up one

  const shots = [];              // per beat: the whole camera at a local second

  function measure() {
    const at = (explode, names) => { viewer.setExplode(explode); return viewer.frameOf(names); };
    const whole = at(0, null);
    const open = viewer.canExplode === false ? whole : at(1, null);
    if (!whole) throw new Error("the 3D view holds no part to show");
    board.beats.forEach((beat, i) => {
      if (beat.scene !== "model") return;
      const d = beat.duration;
      const base = { centre: whole.centre, radius: whole.radius, azimuth: frontOf, elevation: 28 * RAD,
        explode: 0, lens: 34, roll: 0, shift: [0, 0], frame: still, scrim: 1 };
      if (beat.kind === "name") shots[i] = nameShot(beat, whole, base, at);
      else if (beat.kind === "source") {
        shots[i] = (s) => ({ ...base, elevation: mix(64, 80, land(s / d)) * RAD, radius: whole.radius * mix(0.98, 0.9, s / d),
          azimuth: frontOf + mix(-16, 7, s / d) * RAD, roll: mix(-7, 2, land(s / 1.2)) * RAD });
      } else if (beat.kind === "explode") {
        const shut = d - 0.42;
        shots[i] = (s) => {
          const k = land((s - 0.12) / 1.5) * (1 - leave((s - shut) / 0.34));
          return { ...base, centre: mixAll(whole.centre, open.centre, k), radius: mix(whole.radius, open.radius, k),
            explode: k, azimuth: frontOf + mix(-72, 44, ease(s / d) * 0.4 + (s / d) * 0.6) * RAD,
            elevation: mix(30, 11, land(s / 1.6)) * RAD, lens: 30, frame: opened, scrim: 0 };
        };
      } else if (beat.kind === "feature") shots[i] = featureShot(beat, whole, base, at);
      else {
        const hit = 0.5;         // the second the parts come together
        shots[i] = (s) => {
          const k = viewer.canExplode === false ? 0 : 0.85 * (1 - leave(s / hit));
          const ring = s > hit ? Math.exp(-(s - hit) * 9) * 0.012 : 0;
          return { ...base, explode: k, centre: mixAll(whole.centre, open.centre, k),
            radius: whole.radius * (s < hit ? mix(1.5, 1.12, leave(s / hit)) : mix(1.12, 0.97, land((s - hit) / 1.2))),
            azimuth: frontOf + (s < hit ? mix(-70, -34, s / hit) : mix(-34, -8, land((s - hit) / (d - hit) * 0.8))) * RAD,
            elevation: mix(14, 30, ease(s / (hit * 2))) * RAD,
            shift: [Math.sin(s * 71) * ring, Math.cos(s * 83) * ring] };
        };
      }
    });
    viewer.setExplode(0);
  }

  /** Two parts from close by, a wide lens and a tilted horizon, then a hard cut
   *  to the whole as the camera falls back from it. */
  function nameShot(beat, whole, base, at) {
    const d = beat.duration, first = cutsOf(beat);
    const near = [0, 1].map((n) => (beat.glimpses[n] ? at(0, beat.glimpses[n]) : null) || whole);
    const close = (part) => Math.max(whole.radius * 0.2, Math.min(part.radius * 0.5, whole.radius * 0.34));
    return (s) => {
      if (s < first[0]) {
        const k = s / first[0];
        return { ...base, centre: near[0].centre, radius: close(near[0]) * mix(1.25, 0.85, k), lens: 62, frame: FULL, scrim: 0.8,
          azimuth: frontOf + mix(-52, -24, k) * RAD, elevation: mix(13, 22, k) * RAD, roll: mix(13, 6, k) * RAD };
      }
      if (s < first[1]) {
        const k = (s - first[0]) / (first[1] - first[0]);
        return { ...base, centre: near[1].centre, radius: close(near[1]) * mix(0.8, 1.15, k), lens: 62, frame: FULL, scrim: 0.8,
          azimuth: frontOf + mix(48, 18, k) * RAD, elevation: mix(38, 24, k) * RAD, roll: mix(-12, -5, k) * RAD };
      }
      const k = land((s - first[1]) / 1.1), on = (s - first[1]) / (d - first[1]);
      return { ...base, radius: whole.radius * mix(0.3, 1, k) * mix(1, 0.94, on), lens: mix(58, 34, k),
        azimuth: frontOf + (mix(85, -26, k) + 24 * on) * RAD, elevation: mix(52, 27, k) * RAD, roll: mix(-9, 0, k) * RAD };
    };
  }

  /** One part: it arrives on a whip, by one of four moves in turn, and the
   *  camera never stops. The shell is cut away as it lands. */
  function featureShot(beat, whole, base, at) {
    const part = at(beat.explode, beat.parts);
    if (!part) throw new Error(`the 3D view holds no part named ${beat.parts.join(", ")}`);
    const look = facing(whole, part, beat);
    // Never closer than a quarter of the whole: a screw that fills the frame no
    // longer says where it is. Nor so far that a part as wide as the model is
    // filmed as the model is.
    const radius = Math.max(Math.min(part.radius * 1.12, whole.radius * 0.74), whole.radius * 0.26) / beat.zoom;
    const move = [{ far: 2.3 }, { far: 1.25, turn: 64 }, { far: 1.5, rise: 34 }, { far: 1.7, turn: -40, roll: 14 }][(beat.n - 1) % 4];
    const side = beat.n % 2 ? 1 : -1;
    const [cut] = cutsOf(beat);
    return (s) => {
      const k = land(s / 1.05), on = s / beat.duration;
      const open = beat.xray ? { names: beat.parts, k: ease((s - 0.22) / 0.65), below: look.elevation < 0 } : null;
      if (s >= cut) {            // the second half: closer, lower and from the other side
        const p = (s - cut) / (beat.duration - cut), low = look.elevation < 0 ? 14 : -15;
        return { ...base, centre: part.centre, explode: beat.explode, lens: 52, cut: open,
          radius: Math.max(radius * 0.6, whole.radius * 0.17) * mix(1.12, 0.96, land(p)),
          azimuth: look.azimuth - side * mix(30, 12, p) * RAD, elevation: look.elevation + low * RAD,
          roll: side * mix(7, 4, p) * RAD };
      }
      return { ...base, centre: mixAll(whole.centre, part.centre, land(s / 0.8)), explode: beat.explode, lens: 40,
        radius: radius * mix(move.far, 1, k) * mix(1.03, 0.95, on),
        azimuth: look.azimuth + (mix(move.turn || 0, 0, k) + side * mix(-7, 9, on)) * RAD,
        elevation: Math.min(84 * RAD, look.elevation + mix(move.rise || 0, 0, k) * RAD), roll: mix(move.roll || 0, 0, k) * RAD,
        cut: open };
    };
  }

  /** The side of the model a part is seen from: the front, turned toward the
   *  part by 35 degrees at most, so words and a screen never read upside down. */
  function facing(whole, part, beat) {
    const [x, y, z] = part.centre.map((c, i) => c - whole.centre[i]);
    const [across, depth, height] = board.up === "y" ? [x, z, y] : [x, y, z];
    const toward = Math.hypot(across, depth) > whole.radius * 0.08 ? Math.atan2(depth, across) - frontOf : 25 * RAD;
    const turned = Math.atan2(Math.sin(toward), Math.cos(toward));
    const auto = frontOf + Math.max(-35 * RAD, Math.min(35 * RAD, turned));
    const lift = height < -whole.radius * 0.08 && !beat.xray ? -24 * RAD : 36 * RAD;
    return { azimuth: beat.azimuth === null ? auto : beat.azimuth * RAD,
      elevation: beat.elevation === null ? lift : beat.elevation * RAD };
  }

  const isFeature = (i) => Boolean(board.beats[i]) && board.beats[i].kind === "feature";
  const whips = [[-1, 0], [0, -1], [1, 0], [0, 1]];
  /** The way the picture is thrown at the cut into beat ``i``, or null. */
  const whipInto = (i) => (isFeature(i) && shots[i - 1] ? whips[(board.beats[i].n - 1) % 4] : null);

  function shotAt(i, local) {
    const s = Math.max(0, Math.min(local, board.beats[i].duration));
    let shot = shots[i](s);
    const into = whipInto(i), out = whipInto(i + 1), left = board.beats[i].duration - s;
    // From one shot of the whole to the next the camera flies, and does not cut.
    if (!into && shots[i - 1] && s < 0.7) {
      const then = shots[i - 1](board.beats[i - 1].duration), k = land(s / 0.7);
      const swing = Math.atan2(Math.sin(shot.azimuth - then.azimuth), Math.cos(shot.azimuth - then.azimuth));
      shot = { ...shot, centre: mixAll(then.centre, shot.centre, k), radius: mix(then.radius, shot.radius, k),
        azimuth: then.azimuth + swing * k, scrim: mix(then.scrim, shot.scrim, k),
        frame: { offset: mixAll(then.frame.offset, shot.frame.offset, k), room: mixAll(then.frame.room, shot.frame.room, k) } };
      for (const name of ["elevation", "explode", "lens", "roll"]) shot[name] = mix(then[name], shot[name], k);
    }
    const thrown = (way, k) => { shot.shift = mixAll(shot.shift, way, k * 1.25); };
    if (into && s < WHIP_IN) { shot = { ...shot, shift: [...shot.shift] }; thrown(into.map((v) => -v), 1 - land(s / WHIP_IN)); }
    if (out && left < WHIP_OUT) { shot = { ...shot, shift: [...shot.shift] }; thrown(out, leave(1 - left / WHIP_OUT)); }
    return shot;
  }

  function expose(shot) {
    viewer.setExplode(shot.explode);
    if (shot.cut) viewer.cutOpen(shot.cut.names, shot.cut.k, { up: board.up, below: shot.cut.below });
    else viewer.cutOpen(null);
    viewer.setPose({ ...shot, up: board.up, room: shot.frame.room,
      offset: [shot.frame.offset[0] + shot.shift[0], shot.frame.offset[1] + shot.shift[1]] });
  }

  /** About how many pixels the picture moves between two shots. */
  const travel = (a, b) => innerHeight * (Math.hypot(a.shift[0] - b.shift[0], a.shift[1] - b.shift[1]) +
    0.5 * (Math.abs(a.azimuth - b.azimuth) + Math.abs(a.elevation - b.elevation) + Math.abs(a.roll - b.roll) +
      Math.abs(Math.log(a.radius / b.radius)) + Math.abs(a.explode - b.explode) +
      Math.hypot(...a.centre.map((c, n) => c - b.centre[n])) / b.radius));

  /** One frame: a still one is drawn once; one that moves is the mean of as many
   *  exposures as it needs while the shutter is open, as a camera's is. */
  function shoot(i, local) {
    const now = shotAt(i, local);
    const half = SHUTTER / board.fps / 2;
    // The shutter never spans a cut inside a beat.
    const cuts = [0, ...cutsOf(board.beats[i]), board.beats[i].duration + 1e-6];
    const from = cuts.filter((c) => c <= local).pop(), until = cuts.find((c) => c > local);
    const a = Math.max(from, local - half), b = Math.min(until - 1e-6, local + half);
    const count = Math.min(SAMPLES, Math.ceil(travel(shotAt(i, a), shotAt(i, b)) / 5));
    blurred.style.visibility = count > 1 ? "inherit" : "hidden";
    drawn.style.opacity = count > 1 ? "0" : "1";
    if (count > 1) {
      exposure.globalCompositeOperation = "source-over";
      exposure.clearRect(0, 0, blurred.width, blurred.height);
      exposure.globalCompositeOperation = "lighter";       // premultiplied: a sum of equal shares is the mean
      exposure.globalAlpha = 1 / count;
      for (let n = 0; n < count; n += 1) {
        expose(shotAt(i, mix(a, b, (n + 0.5) / count)));
        exposure.drawImage(drawn, 0, 0, blurred.width, blurred.height);
      }
    }
    if (count <= 1 || now.marked !== false) expose(now);
    scrim.style.opacity = now.scrim.toFixed(3);
    const drift = now.azimuth - frontOf;
    floor.style.backgroundPosition = `${(drift * 22 + now.shift[0] * 60).toFixed(3)}vmin ${(now.elevation * 18 + now.shift[1] * 60).toFixed(3)}vmin`;
    return now;
  }

  return {
    measure,
    beat(beat, i) {
      const words = el("div", { class: `words ${beat.kind}` });
      element.appendChild(words);
      const behind = beat.kind === "name" || beat.kind === "end" ? backdrop(beat.title) : null;
      if (behind) back.appendChild(behind.element);
      const acts = beat.kind === "explode" ? explodeActs(beat, words) : beat.kind === "feature"
        ? featureActs(beat, words) : beat.kind === "name" ? nameActs(beat, words) : beat.kind === "source"
          ? sourceActs(beat, words) : endActs(beat, words);
      for (const other of acts.marks || []) marks.appendChild(other);
      return {
        element,
        settle: acts.settle,
        draw(local) {
          for (const other of element.querySelectorAll(".words")) other.style.visibility = other === words ? "inherit" : "hidden";
          for (const other of back.children) other.style.visibility = behind && other === behind.element ? "inherit" : "hidden";
          for (const other of marks.children) other.style.visibility = (acts.marks || []).includes(other) ? "inherit" : "hidden";
          const next = shots[i + 1];
          words.style.opacity = next ? (1 - clamp((local - beat.duration + 0.14) / 0.12)).toFixed(3) : "1";
          const shot = shoot(i, local);
          if (behind) behind.draw(local, shot);
          acts.draw(local, shot);
          return local.toFixed(4);
        },
      };
    },
  };

  /** The name, huge, in lines that slide against each other behind the model. */
  function backdrop(words) {
    const lines = Array.from({ length: 7 }, () => el("p", { text: `${words}   `.repeat(8) }));
    const made = el("div", { class: "backdrop" }, ...lines);
    return { element: made, draw(s, shot) {
      lines.forEach((line, n) => {
        line.style.transform = `translateX(${(-30 + (n % 2 ? 1 : -1) * (s * 2.6 + 4) + shot.shift[0] * 40).toFixed(3)}vmin)`;
      });
    } };
  }

  function nameActs(beat, words) {
    const cuts = cutsOf(beat);
    const spoken = beat.line.split(/\s+/).filter(Boolean), half = Math.ceil(spoken.length / 2);
    const said = beat.hook.length ? beat.hook : [spoken.slice(0, half).join(" "), spoken.slice(half).join(" ")];
    const hooks = [0, 1].map((n) => text("hook", said[n]) || el("p", {}));
    const eyebrow = text("eyebrow", beat.eyebrow), title = text("title name", beat.title, "h1"), line = text("line", beat.line);
    const named = el("div", { class: "stack" }, eyebrow, title, line);
    words.append(...hooks, named);
    const acts = [rising(hooks[0], 0.02, { step: 0.03, over: 0.3 }), rising(hooks[1], cuts[0] + 0.02, { step: 0.03, over: 0.3 }),
      sliding(eyebrow, cuts[1] + 0.35), rising(title, cuts[1] + 0.12), sliding(line, cuts[1] + 0.5)];
    return {
      settle() {
        fit(title, 15, () => title.scrollWidth <= words.clientWidth + 1);
        for (const hook of hooks) fit(hook, 13, () => hook.scrollHeight <= innerHeight * 0.3);
      },
      draw(s) {
        hooks[0].style.display = s < cuts[0] ? "" : "none";
        hooks[1].style.display = s >= cuts[0] && s < cuts[1] ? "" : "none";
        named.style.display = s >= cuts[1] ? "" : "none";
        for (const act of acts) act(s);
      },
    };
  }

  function sourceActs(beat, words) {
    const eyebrow = text("eyebrow", beat.eyebrow), title = text("title", beat.title, "h1");
    const address = text("address", beat.address), line = text("line", beat.line);
    const tiles = (beat.tiles || []).map((c) => el("li", {}, el("b", { text: String(c.n) }), el("span", { text: c.label })));
    words.append(...[eyebrow, title, address, line, tiles.length ? el("ul", { class: "counts" }, ...tiles) : null].filter(Boolean));
    const acts = [sliding(eyebrow, 0.05), rising(title, 0.08), typed(address, 0.3), sliding(line, 0.5),
      ...tiles.map((tile, n) => sliding(tile, 0.75 + n * 0.12, { from: [0, 6] }))];
    return {
      settle() { if (address) fit(address, 5, () => address.scrollWidth <= words.clientWidth + 1); },
      draw(s) { for (const act of acts) act(s); },
    };
  }

  /** Each group of parts, named at the end of a line from where it is. */
  function explodeActs(beat, words) {
    const title = text("title", beat.title, "h1"), count = number("stat", beat.line);
    words.append(count, title);
    const acts = [sliding(count, 0.1), rising(title, 0.2)];
    const [first, last] = opened.columns.map((x) => x * innerWidth), [top, bottom] = opened.rows.map((y) => y * innerHeight);
    const size = (board.format === "landscape" ? 2.5 : 2.7) * unit, gap = size * 1.9;
    // The exploded view's order runs from the bottom up; the sides take turns.
    const labels = beat.labels.map((label, n) => {
      const right = n % 2 === 1;
      const name = svg("text", { class: "label", "font-size": size, "text-anchor": right ? "end" : "start", x: right ? last : first });
      name.textContent = label.text;
      const line = svg("path", { class: "lead", pathLength: 1 }), dot = svg("circle", { class: "lead-dot", r: 0.6 * unit });
      return { part: label.part, right, name, line, dot, at: 0.45 + n * 0.09, group: svg("g") };
    });
    for (const label of labels) label.group.append(label.line, label.dot, label.name);
    return {
      marks: labels.map((label) => label.group),
      settle() { for (const label of labels) label.width = label.name.getComputedTextLength(); },
      draw(s) {
        for (const act of acts) act(s);
        const gone = 1 - clamp((s - beat.duration + 0.5) / 0.1);
        for (const right of [false, true]) {
          let free = bottom;
          for (const label of labels.filter((l) => l.right === right)) {
            const place = viewer.placeOf([label.part]);
            const k = land((s - label.at) / 0.4) * gone;
            label.group.style.opacity = place ? Math.min(1, k * 3).toFixed(3) : "0";
            if (!place) continue;
            const wide = place.right - place.left;
            const x = (right ? place.right - wide * 0.12 : place.left + wide * 0.12) * innerWidth;
            const y = (place.top + place.bottom) / 2 * innerHeight;
            const row = Math.max(top, Math.min(free, y));
            free = row - gap;
            const start = right ? last - label.width - unit : first + label.width + unit;
            const bend = right ? Math.max(x, start - 5 * unit) : Math.min(x, start + 5 * unit);
            label.name.setAttribute("y", (row + size * 0.35).toFixed(2));
            label.line.setAttribute("d", `M${x.toFixed(2)} ${y.toFixed(2)} L${bend.toFixed(2)} ${row.toFixed(2)} L${start.toFixed(2)} ${row.toFixed(2)}`);
            label.line.setAttribute("stroke-dasharray", `${k.toFixed(4)} 1`);
            label.dot.setAttribute("cx", x.toFixed(2));
            label.dot.setAttribute("cy", y.toFixed(2));
          }
        }
      },
    };
  }

  /** A part's number, name and words, with four corners that close on it and a
   *  line from it to them. */
  function featureActs(beat, words) {
    const steps = el("div", { class: "steps" }, ...Array.from({ length: beat.of }, (_v, n) => el("i", { class: n < beat.n ? "on" : "" })),
      text("eyebrow", beat.eyebrow, "span"));
    const stat = beat.stat ? number("stat", beat.stat) : null;
    const title = text("title", beat.title, "h1"), line = text("line", beat.line);
    words.append(...[steps, stat, title, line].filter(Boolean));
    const acts = [sliding(stat, 0.2, { from: [-9, 0] }), rising(title, 0.14), sliding(line, 0.42)];
    const corners = svg("path", { class: "corners" }), lead = svg("path", { class: "lead", pathLength: 1 });
    const group = svg("g");
    group.append(lead, corners);
    let box = null;
    return {
      marks: [group],
      settle() {
        const r = words.getBoundingClientRect();
        box = { left: r.left, right: r.right, top: r.top, bottom: r.bottom };
      },
      draw(s) {
        for (const act of acts) act(s);
        const k = land((s - 0.55) / 0.4), gone = 1 - clamp((s - beat.duration + 0.26) / 0.1);
        const place = k > 0 ? viewer.placeOf(beat.parts) : null;
        group.style.opacity = place ? (clamp(k * 3) * gone).toFixed(3) : "0";
        if (!place) return;
        const beside = board.format === "landscape", pad = 1.6 * unit + (1 - k) * 12 * unit;
        const x0 = Math.max(beside ? box.right + 2 * unit : 4 * unit, place.left * innerWidth - pad);
        const x1 = Math.min(innerWidth - 4 * unit, place.right * innerWidth + pad);
        const y0 = Math.max(4 * unit, place.top * innerHeight - pad);
        const y1 = Math.min(beside ? innerHeight - 4 * unit : box.top - 4 * unit, place.bottom * innerHeight + pad);
        const arm = Math.min(5 * unit, (x1 - x0) / 4, (y1 - y0) / 4);
        corners.setAttribute("d", [[x0, y0, 1, 1], [x1, y0, -1, 1], [x1, y1, -1, -1], [x0, y1, 1, -1]]
          .map(([x, y, h, v]) => `M${(x + h * arm).toFixed(2)} ${y.toFixed(2)} H${x.toFixed(2)} V${(y + v * arm).toFixed(2)}`).join(" "));
        const row = box.top + 1.2 * unit;
        lead.setAttribute("d", beside ? `M${x0.toFixed(2)} ${((y0 + y1) / 2).toFixed(2)} H${(box.right - unit).toFixed(2)}`
          : `M${x1.toFixed(2)} ${y1.toFixed(2)} V${row.toFixed(2)} H${(box.left + steps.offsetWidth + 2 * unit).toFixed(2)}`);
        lead.setAttribute("stroke-dasharray", `${land((s - 0.75) / 0.35).toFixed(4)} 1`);
      },
    };
  }

  function endActs(beat, words) {
    const title = text("title name", beat.title, "h1"), address = text("address", beat.address), maker = makerRow();
    words.append(...[title, address, maker].filter(Boolean));
    const acts = [rising(title, 0.5), typed(address, 0.75), sliding(maker, 1.5)];
    return {
      settle() {
        fit(title, 15, () => title.scrollWidth <= words.clientWidth + 1);
        if (address) fit(address, 5, () => address.scrollWidth <= words.clientWidth + 1);
      },
      draw(s) { for (const act of acts) act(s); },
    };
  }
}

/** The seconds of the cuts inside a beat: the name's two close shots end at
 *  these, and a feature is two shots. */
const cutsOf = (beat) => (beat.scene !== "model" ? [] : beat.kind === "name" ? [beat.duration * 0.21, beat.duration * 0.42]
  : beat.kind === "feature" ? [beat.duration / 2] : []);

const makerRow = () => el("div", { class: "maker" }, el("img", { src: "/img/made-with-nopekit.png", alt: "" }),
  el("p", {}, "Made with nopekit", el("br"), "github.com/neuman/nopekit"));

/** The same words alone, for a project with no 3D view. */
function cardScene(beat) {
  const title = text(beat.kind === "source" ? "title" : "title name", beat.title, "h1");
  const address = text("address", beat.address), line = text("line", beat.line), eyebrow = text("eyebrow", beat.eyebrow);
  const tiles = (beat.tiles || []).map((c) => el("li", {}, el("b", { text: String(c.n) }), el("span", { text: c.label })));
  const maker = beat.kind === "end" ? makerRow() : null;
  const words = el("div", { class: "words alone" }, eyebrow, title, line, address,
    tiles.length ? el("ul", { class: "counts" }, ...tiles) : null, maker);
  const element = el("div", { class: "scene" }, el("div", { class: "floor" }), words);
  stage.appendChild(element);
  const acts = [sliding(eyebrow, 0.05), rising(title, 0.1), sliding(line, 0.35), typed(address, 0.4), sliding(maker, 1),
    ...tiles.map((tile, n) => sliding(tile, 0.7 + n * 0.12, { from: [0, 6] }))];
  return {
    element,
    settle() {
      fit(title, 15, () => title.scrollWidth <= words.clientWidth + 1 && words.scrollHeight <= innerHeight);
      if (address) fit(address, 5, () => address.scrollWidth <= words.clientWidth + 1);
    },
    draw(s) { for (const act of acts) act(s); return s.toFixed(4); },
  };
}

// --------------------------------------------------------------------------- //
// the test rig: every claim's tile, the map, then one claim at a time
// --------------------------------------------------------------------------- //

function testsScene(beat, page, map) {
  const verdict = page.verdict || {}, rows = page.claims || {};
  const listed = map.nodes.filter((n) => n.kind === "board").flatMap((n) => n.claims || []).filter((c) => rows[c]);
  const order = [...new Set([...listed, ...Object.keys(rows)])];
  const tiles = order.map((id) => {
    const look = lookOf(rows[id].token, { errored: rows[id].errored });
    return el("li", { class: `tile tone-${look.tone}` }, el("b", { text: look.glyph }), el("span", { text: id }));
  });
  const eyebrow = text("eyebrow", beat.eyebrow), title = text("title shout", beat.title, "h1");
  const grid = el("ul", { class: "tiles" }, ...tiles);
  const tally = tallyList(verdict);
  const notes = [text("small-print", verdict.stale ? verdict.notice_public || verdict.notice : ""), text("small-print", verdict.limits)].filter(Boolean);
  const element = el("div", { class: "scene tests" }, el("div", { class: "floor" }), el("div", { class: "say" }, eyebrow, title),
    grid, el("div", { class: "sum" }, tally, ...notes));
  stage.appendChild(element);
  const spread = Math.min(0.06, 1 / Math.max(1, tiles.length));
  const acts = [sliding(eyebrow, 0.1), rising(title, 0.12, { step: 0.09 }), ...tiles.map((tile, n) => popping(tile, 0.85 + n * spread)),
    sliding(tally, 1.5 + spread * tiles.length * 0.5, { from: [0, 4] }), ...notes.map((note) => sliding(note, 1.9, { from: [0, 2] }))];
  return {
    element,
    settle() {
      // As many columns as keep a tile near square in the room there is.
      const { clientWidth: w, clientHeight: h } = grid;
      let best = 1, size = 0;
      for (let n = 1; n <= tiles.length; n += 1) {
        const side = Math.min(w / n, (h / Math.ceil(tiles.length / n)) * 1.5);
        if (side > size) { size = side; best = n; }
      }
      grid.style.gridTemplateColumns = `repeat(${best}, 1fr)`;
      const high = h / Math.ceil(tiles.length / best);
      grid.style.setProperty("--tile", `${Math.min(high * 0.42, (w / best) * 0.27)}px`);
    },
    draw(s) { for (const act of acts) act(s); return s.toFixed(4); },
  };
}

/** The map, ridden: along one claim's line, from what asked for it to its own
 *  row, close enough to read; then back, and across the rest of it. The lines
 *  keep their colours on the way: lit alone, one line crossed a black frame. */
function mapScene(beat, page, map) {
  const eyebrow = text("eyebrow", beat.eyebrow), title = text("title", beat.title, "h1");
  const words = el("div", { class: "map-words" }, eyebrow, title);
  const inner = el("div", { class: "map-inner" });
  const element = el("div", { class: "scene map" }, el("div", { class: "map-window" }, inner), words);
  stage.appendChild(element);
  const acts = [sliding(eyebrow, 0.1), rising(title, 0.15)];
  let drawn = null, path = [], size = [1, 1], lit = null, far = 1, near = 1;
  const ridden = beat.lit[0] || "";
  const box = (node) => {
    const r = node.getBoundingClientRect(), o = inner.getBoundingClientRect();
    return { x: r.left - o.left, y: r.top - o.top, w: r.width, h: r.height };
  };
  return {
    element,
    async settle() {
      // Drawn at the width the pages draw it, so its type is set as they set it.
      inner.style.width = "1240px";
      const draw = () => { if (drawn) drawn.destroy(); drawn = renderMap(inner, map, page, { onRescale: draw }); };
      draw();
      for (let n = 0; n < 6; n += 1) await frame();
      size = [inner.offsetWidth, inner.offsetHeight];
      const room = [innerWidth * 0.92, innerHeight - words.getBoundingClientRect().bottom - 8 * unit];
      const across = room[0] / size[0], down = room[1] / size[1];
      // A tall frame sees the map at its own height, and travels along it.
      far = Math.min(down, across * 2.1);
      // A card, 250 of the map's pixels wide, takes about half the short side.
      near = Math.max(far * 1.25, (innerWidth > innerHeight ? 0.5 : 0.62) * Math.min(innerWidth, innerHeight) / 250);
      const asked = ((page.claims[ridden] || {}).requirements || [])[0];
      const find = (query) => inner.querySelector(query);
      const card = asked ? find(`[data-node="requirement:${CSS.escape(asked)}"]`) : null;
      const track = ridden ? find(`path.track[data-c="${CSS.escape(ridden)}"]`) : null;
      const row = ridden ? find(`g.row[data-c="${CSS.escape(ridden)}"]`) : null;
      if (card) { const b = box(card); path.push([b.x + b.w * 0.6, b.y + b.h / 2]); }
      if (track) {
        const matrix = track.getScreenCTM(), origin = inner.getBoundingClientRect(), long = track.getTotalLength();
        for (let n = 0; n <= 40; n += 1) {
          const p = track.getPointAtLength((long * n) / 40).matrixTransform(matrix);
          path.push([p.x - origin.left, p.y - origin.top]);
        }
      }
      if (row) { const b = box(row); path.push([b.x + b.w * 0.42, b.y + b.h / 2]); }
      if (path.length < 2) path = [[size[0] * 0.2, size[1] / 2], [size[0] * 0.8, size[1] / 2]];
    },
    draw(s) {
      for (const act of acts) act(s);
      const d = beat.duration, ride = ease((s - 0.1) / (d * 0.46)), away = ease((s - d * 0.52) / (d * 0.18));
      const along = pointOn(path, ride);
      const zoom = Math.exp(mix(Math.log(near), Math.log(far), away));
      const half = Math.min(size[0] / 2, innerWidth * 0.48 / far);      // of the frame, in the map's pixels
      const at = mixAll(along, [mix(size[0] - half, half, ease((s - d * 0.62) / (d * 0.36))), size[1] / 2], away);
      const top = words.offsetTop + words.offsetHeight;
      const centre = [innerWidth / 2, mix(innerHeight * 0.56, (innerHeight + top) / 2, away)];
      inner.style.transform = `translate(${(centre[0] - at[0] * zoom).toFixed(2)}px, ${(centre[1] - at[1] * zoom).toFixed(2)}px) scale(${zoom.toFixed(5)})`;
      const want = ride > 0.86 && away < 0.3 ? ridden : "";      // its row is lit as the camera lands on it
      if (want !== lit) { drawn.clear(); if (want) drawn.select("claim", want); lit = want; }
      return s.toFixed(4);
    },
  };
}

/** The point ``k`` of the way along a line of points, by length. */
function pointOn(points, k) {
  const steps = points.slice(1).map((p, n) => Math.hypot(p[0] - points[n][0], p[1] - points[n][1]));
  let left = k * steps.reduce((a, b) => a + b, 0);
  for (const [n, step] of steps.entries()) {
    if (left <= step && step > 0) return mixAll(points[n], points[n + 1], left / step);
    left -= step;
  }
  return points[points.length - 1];
}

function claimScene(beat, page) {
  const row = (page.claims || {})[beat.claim];
  const said = page.words || {};
  const gauge = (row.gauges || [])[0];
  const picture = pictureOf(beat, said);
  const eyebrow = text("eyebrow", `${beat.claim} · ${beat.eyebrow}`);
  const chip = tokenChip(row.token, row.word, { errored: row.errored, marks: row.marks, notices: said.notices, trace: said.trace });
  const value = gauge ? number("stat", gauge.measured_text) : null;
  const against = gauge ? text("against", `limit ${nice(gauge.limit_text)}`) : null;
  const drawn = gauge ? renderGauge(gauge) : null;
  for (const end of drawn ? drawn.querySelectorAll(".nk-gauge-axis") : []) end.textContent = nice(end.textContent);
  const cause = text("small-print", [row.binding_text, row.cause_text].filter(Boolean).join(" "));
  const title = text(gauge ? "statement" : "statement alone", nice(row.statement || beat.claim), "h1");
  const words = el("div", { class: `claim-words${picture ? "" : " alone"}` }, el("div", { class: "claim-head" }, eyebrow, chip),
    value, against, drawn, title, cause);
  const element = el("div", { class: "scene claim" }, el("div", { class: "floor" }), picture, words);
  stage.appendChild(element);
  const acts = [sliding(eyebrow, 0.12), popping(chip, 0.95), sliding(value, 0.18, { from: [-9, 0] }), sliding(against, 0.4), sliding(cause, 0.8, { from: [0, 2] }),
    gauge ? measuring(drawn, gauge, 0.35) : () => {}, gauge ? sliding(title, 0.6, { from: [0, 3] }) : rising(title, 0.15, { step: 0.02 })];
  return {
    element,
    async settle() {
      for (const img of element.querySelectorAll("img")) {
        await img.decode().catch(() => { throw new Error(`${beat.claim}: ${img.getAttribute("src")} did not load`); });
      }
      const chart = element.querySelector(".chart");
      for (let n = 0; chart && !chart.childElementCount && n < 600; n += 1) await frame();
      if (value) fit(value, !picture ? 44 : innerWidth === innerHeight ? 17 : 26, () => value.scrollWidth <= words.clientWidth + 1);
      // The whole statement, smaller, never a cut one: a claim without its
      // last words is another claim.
      fit(title, gauge ? (picture ? 3.6 : 5.4) : 7, () => words.scrollHeight <= words.clientHeight + 1 && words.scrollWidth <= words.clientWidth + 1);
    },
    draw(s) {
      for (const act of acts) act(s);
      words.style.transform = `scale(${mix(1, 1.035, s / beat.duration).toFixed(5)})`;
      if (picture) {
        const k = land((s - 0.3) / 0.8), on = s / beat.duration;
        picture.style.opacity = clamp((s - 0.3) / 0.2).toFixed(3);
        picture.style.transform = `perspective(160vmin) translateY(${((1 - k) * 14).toFixed(3)}vmin) ` +
          `rotateX(${mix(-28, 0, k).toFixed(3)}deg) rotateY(${mix(24, 6 - on * 12, k).toFixed(3)}deg) scale(${mix(0.8, 0.97 + on * 0.06, k).toFixed(4)})`;
      }
      return s.toFixed(4);
    },
  };
}

/** The site's own gauge, drawn in: the range the limit allows opens, the limit
 *  drops in, and the dot runs from that range's far end to its baked place. */
function measuring(node, gauge, at) {
  const part = (name) => [...node.querySelectorAll(name)];
  const [ok] = part(".nk-gauge-ok"), [dot] = part(".nk-gauge-dot"), lines = part(".nk-gauge-limit");
  const wide = ok ? Number(ok.getAttribute("width")) : 0, place = Number(dot.getAttribute("cx"));
  const start = gauge.ok_lo > 0 && gauge.ok_hi >= 1 ? 280 : 0;
  const left = ok ? Number(ok.getAttribute("x")) : 0;
  return (s) => {
    const open = land((s - at) / 0.6), run = land((s - at - 0.3) / 0.9), drop = land((s - at - 0.15) / 0.35);
    if (ok) {
      ok.setAttribute("width", (wide * open).toFixed(2));
      ok.setAttribute("x", (start ? left + wide * (1 - open) : left).toFixed(2));
    }
    for (const line of lines) line.style.opacity = drop.toFixed(3);
    dot.setAttribute("cx", mix(start, place, run).toFixed(2));
    node.style.opacity = clamp((s - at + 0.15) / 0.2).toFixed(3);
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
