// SPDX-License-Identifier: Apache-2.0
// boxes.js: native renderer for viewer-agnostic visual boxes under
// `site/boxes/<id>/box.json`, baked into `page.json` by `nopekit site build`.
//
// Renders image, video, and sandboxed custom HTML boxes identically on static
// GitHub Pages sites and local `nopekit site serve`, and renders compact
// embedded previews inside the grounded state diagram's claim popup linking
// straight to the full box (`#box-<id>`) in the page below.
//
// Pure presentation of baked metadata — computes no status, margin or truth.

import { el } from "./dom.js";

const IMAGE_EXT = /\.(png|jpe?g|gif|webp|svg)(?:[?#].*)?$/i;

let _frameListenerInstalled = false;

function currentThemeHash() {
  const mode = document.documentElement.dataset.theme || "";
  if (mode === "dark" || mode === "light") return `#${mode}`;
  const dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  return dark ? "#dark" : "#light";
}

function ensureFrameListener() {
  if (_frameListenerInstalled) return;
  _frameListenerInstalled = true;
  window.addEventListener("message", (event) => {
    const data = event && event.data;
    if (!data || typeof data !== "object") return;
    if (data.nopekit !== "ready" && data.eddy !== "ready") return;
    document.querySelectorAll("iframe.nk-box-iframe").forEach((iframe) => {
      if (iframe.contentWindow === event.source) {
        const host = iframe.closest(".nk-box-stage");
        if (host) host.classList.add("is-ready");
      }
    });
  });
}

/** True when ``href`` points to a static image file. */
export function isImageHref(href) {
  return IMAGE_EXT.test(String(href || ""));
}

/** One full visual box figure anchored at ``#box-<id>`` for the page below. */
export function renderBox(box) {
  const aspect = String(box.aspect || "4/3");
  let media;
  if (box.kind === "image") {
    media = el("a", { class: "nk-box-media", href: box.src, target: "_blank", rel: "noopener" },
      el("img", { src: box.src, alt: box.title || box.id, loading: "lazy" }));
  } else if (box.kind === "video") {
    media = el("div", { class: "nk-box-media" },
      el("video", {
        src: box.src,
        poster: box.thumbnail || "",
        controls: true,
        playsinline: true,
        preload: "metadata",
      }));
  } else {
    ensureFrameListener();
    media = el("div", { class: "nk-box-stage", style: `aspect-ratio:${aspect}` },
      box.thumbnail
        ? el("img", { class: "nk-box-thumb", src: box.thumbnail, alt: box.title || box.id, loading: "lazy" })
        : null,
      el("iframe", {
        class: "nk-box-iframe",
        sandbox: "allow-scripts",
        src: `${box.src}${currentThemeHash()}`,
        title: box.title || box.id,
        loading: "lazy",
      }));
  }
  const headBits = [
    el("span", { class: "nk-box-title", text: box.title || box.id }),
    box.about ? el("code", { class: "mono nk-box-about", text: box.about }) : null,
  ];
  return el("figure", { class: `nk-box nk-box-${box.kind}`, id: `box-${box.id}` },
    el("div", { class: "nk-box-head" }, ...headBits),
    media,
    box.detail ? el("figcaption", { class: "nk-box-cap", text: box.detail }) : null);
}

/** Compact embedded visual cards for the grounded state diagram's claim popup:
 *  shows a thumbnail/preview right inside the popup and links straight to the
 *  full visual (`#box-<id>` or `#fig-<claim>`) in the page below. */
export function drawerVisualItem(box) {
  const thumb = box.thumbnail || (box.kind === "image" ? box.src : "");
  const jumpHref = `${location.pathname}#box-${box.id}`;
  return el("div", { class: "nk-drawer-visual" },
    thumb
      ? el("a", { class: "nk-drawer-thumb-link", href: jumpHref },
          el("img", { class: "nk-drawer-thumb", src: thumb, alt: box.title || box.id, loading: "lazy" }))
      : null,
    el("div", { class: "nk-drawer-visual-meta" },
      el("a", { class: "nk-drawer-visual-title", href: jumpHref, text: box.title || box.id }),
      box.detail ? el("p", { class: "muted small", text: box.detail }) : null,
      el("p", { class: "nk-drawer-visual-links small" },
        el("a", { href: jumpHref, text: "Jump to visual below" }),
        " · ",
        el("a", { href: box.src, target: "_blank", rel: "noopener", text: "View file" }))));
}

/** Filter baked boxes matching a given view (``"engineering"`` or ``"marketing"``). */
export function boxesForView(page, viewName) {
  const list = (page && page.boxes) || [];
  return list.filter((b) => b && (b.view === "both" || b.view === viewName));
}

const SVG_NS = "http://www.w3.org/2000/svg";

function svgEl(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== null && v !== undefined) node.setAttribute(k, String(v));
  }
  if (text !== null) node.textContent = String(text);
  return node;
}

/** Deterministic measured-vs-limit falsifier gauge rendered strictly from
 *  baked 0..1 coordinates in `page.json` (zero browser math). */
export function renderGauge(g) {
  const W = 280;
  const H = 42;
  const yTrack = 16;
  const xOf = (t) => (t * W).toFixed(1);
  const svg = svgEl("svg", {
    class: "nk-gauge-svg",
    viewBox: `0 0 ${W} ${H}`,
    role: "img",
    "aria-label": `${g.gate}: ${g.measured_text} against ${g.limit_text}`,
  });
  svg.appendChild(svgEl("rect", { class: "nk-gauge-track", x: 0, y: yTrack - 4, width: W, height: 8, rx: 4 }));
  const okX = Number(g.ok_lo) * W;
  const okW = Math.max(0, (Number(g.ok_hi) - Number(g.ok_lo)) * W);
  if (okW > 0) {
    svg.appendChild(svgEl("rect", {
      class: "nk-gauge-ok",
      x: okX.toFixed(1),
      y: yTrack - 4,
      width: okW.toFixed(1),
      height: 8,
      rx: 4,
    }));
  }
  svg.appendChild(svgEl("line", {
    class: "nk-gauge-limit",
    x1: xOf(Number(g.limit_pos)),
    x2: xOf(Number(g.limit_pos)),
    y1: yTrack - 9,
    y2: yTrack + 9,
  }));
  if (g.limit_hi_pos !== null && g.limit_hi_pos !== undefined) {
    svg.appendChild(svgEl("line", {
      class: "nk-gauge-limit",
      x1: xOf(Number(g.limit_hi_pos)),
      x2: xOf(Number(g.limit_hi_pos)),
      y1: yTrack - 9,
      y2: yTrack + 9,
    }));
  }
  svg.appendChild(svgEl("circle", {
    class: `nk-gauge-dot tone-${g.tone || "good"}`,
    cx: xOf(Number(g.measured_pos)),
    cy: yTrack,
    r: 5.5,
  }));
  svg.appendChild(svgEl("text", { class: "nk-gauge-axis", x: 2, y: H - 3, "text-anchor": "start" }, g.axis_lo_text || ""));
  svg.appendChild(svgEl("text", { class: "nk-gauge-axis", x: W - 2, y: H - 3, "text-anchor": "end" }, g.axis_hi_text || ""));
  return el("div", { class: `nk-gauge tone-${g.tone || "good"}` },
    el("div", { class: "nk-gauge-head" },
      el("code", { class: "mono nk-gauge-gate", text: g.gate || "" }),
      el("span", { class: "nk-gauge-val", text: `${g.measured_text || ""} · limit ${g.limit_text || ""}` })),
    svg);
}
