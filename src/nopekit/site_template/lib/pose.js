// SPDX-License-Identifier: Apache-2.0
// pose.js: the camera and cutaway calls `nopekit site reel` drives a 3D viewer
// with (docs/SITE_CONTRACT.md, "The reel").
//
// The reel renders a video frame by frame, so a frame must be a function of
// its time alone: no damping, no spin, no animation loop. The caller pauses the
// viewer's own loop first (`pause(true)`), and each call here draws at once.
//
// It is a module of its own so a project that forked `viewer3d.js` (a studio
// look, a colour picker) adds the calls in two lines and keeps its fork:
//
//   import { poseHooks } from "../lib/pose.js";
//   const api = { ...poseHooks(() => ({ THREE, renderer, scene, camera, root, nodesFor })), ... };
//
// ``parts`` is a function, because a viewer has none of these until three.js
// and the model have loaded.

export function poseHooks(parts) {
  const saved = new Map();       // Mesh -> its own material, while the model is cut open
  const copies = new Map();      // its own material -> the copy that is cut
  let cutFor = "";               // the parts the cut leaves whole
  let plane = null;              // where the cut is now

  function closeCut() {
    for (const [mesh, material] of saved) mesh.material = material;
    for (const { copy } of copies.values()) copy.dispose();
    saved.clear();
    copies.clear();
    cutFor = "";
  }

  const mix = (a, b, k) => a + (b - a) * k;

  /** The box around ``names`` in the model's own space, or null. */
  function boxOf(names) {
    const { THREE, root, nodesFor } = parts();
    if (!root) return null;
    root.updateMatrixWorld(true);
    const box = new THREE.Box3();
    for (const object of names && names.length ? nodesFor(names) : [root]) box.expandByObject(object);
    return box.isEmpty() ? null : box;
  }

  return {
    /** The sphere around ``names`` (nodes or movers; none: the whole model) at
     *  the explode the model has now: ``{centre: [x, y, z], radius}``, or null
     *  when no such part is in the model. */
    frameOf(names) {
      const { THREE } = parts();
      const box = boxOf(names);
      if (!box) return null;
      const radius = box.getSize(new THREE.Vector3()).length() / 2;
      return { centre: box.getCenter(new THREE.Vector3()).toArray(), radius };
    },

    /** Look at ``centre`` from ``azimuth`` and ``elevation`` (radians), at the
     *  distance that fits a sphere of ``radius`` in ``room`` (the share of the
     *  canvas's width and height left for the model), and draw. ``offset``
     *  moves the picture right and down by a share of the canvas, so words can
     *  stand beside the model and a close-up still fills the frame. ``up`` is
     *  the model's up axis, "z" or "y"; ``lens`` the field of view in degrees
     *  (the sphere stays the same size, so a wide lens comes closer); ``roll``
     *  tilts the horizon, in radians. */
    setPose({ centre, radius, azimuth, elevation, up = "z", offset = [0, 0], room = [1, 1], lens = 0, roll = 0 }) {
      const { THREE, renderer, scene, camera } = parts();
      if (!renderer || !scene || !camera) return;
      if (lens) camera.fov = lens;
      const half = Math.tan((camera.fov * Math.PI) / 360);
      const aspect = camera.aspect || 1;
      const narrow = Math.atan(half * Math.min(room[1], aspect * room[0]));
      const distance = Math.max(radius, 1e-6) / Math.sin(narrow);
      const flat = Math.cos(elevation);
      const a = Math.cos(azimuth) * flat, b = Math.sin(azimuth) * flat, c = Math.sin(elevation);
      const direction = up === "y" ? new THREE.Vector3(a, c, b) : new THREE.Vector3(a, b, c);
      const target = new THREE.Vector3().fromArray(centre);
      camera.up.set(0, up === "y" ? 1 : 0, up === "y" ? 0 : 1);
      camera.position.copy(target).addScaledVector(direction, distance);
      camera.lookAt(target);
      if (roll) camera.rotateZ(roll);
      camera.near = distance / 200;
      camera.far = distance * 50;
      const w = 1000 * aspect, h = 1000;
      camera.setViewOffset(w, h, -offset[0] * w, -offset[1] * h, w, h);   // updates the projection
      renderer.render(scene, camera);
    },

    /** Where the box around ``names`` is in the picture `setPose` last drew, as
     *  shares of the canvas from its top left: ``{left, right, top, bottom}``,
     *  or null. A callout's line and a target's corners stand on it. */
    placeOf(names) {
      const { THREE, camera } = parts();
      const box = boxOf(names);
      if (!box || !camera) return null;
      camera.updateMatrixWorld(true);
      const out = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity };
      for (let n = 0; n < 8; n += 1) {
        const corner = new THREE.Vector3(n & 1 ? box.max.x : box.min.x, n & 2 ? box.max.y : box.min.y,
          n & 4 ? box.max.z : box.min.z).project(camera);
        const x = (corner.x + 1) / 2, y = (1 - corner.y) / 2;
        out.left = Math.min(out.left, x); out.right = Math.max(out.right, x);
        out.top = Math.min(out.top, y); out.bottom = Math.max(out.bottom, y);
      }
      return out;
    },

    /** Cut the model open down to ``names``: every other part is sliced away by
     *  a level plane that has come ``k`` of the way (0 to 1) from the model's
     *  top to the lower part of those parts (the upper, coming from its
     *  underside with ``below``), and what is left of it is drawn ``dim`` as
     *  bright. (To their top first: a board's tallest switch stood above the
     *  shell, so the shell over the board was never cut.) null closes it. It draws
     *  nothing: the next `setPose` does. Not for use beside `highlight` or
     *  `tint`, which own the same materials. *Rejected:* fading the other parts
     *  to a ghost, which laid ten translucent parts over the one to look at. */
    cutOpen(names, k = 1, { up = "z", below = false, dim = 0.5 } = {}) {
      const { THREE, renderer, root, nodesFor } = parts();
      if (!root || !renderer || !names || !names.length || k <= 0) { closeCut(); return; }
      const key = `${names.join("|")}|${up}|${below}`;
      if (key !== cutFor) {
        closeCut();
        cutFor = key;
        renderer.localClippingEnabled = true;
        plane = new THREE.Plane();
        const keep = new Set(nodesFor(names));
        const kept = (object) => {
          for (let node = object; node; node = node.parent) if (keep.has(node)) return true;
          return false;
        };
        const cut = (material) => {
          if (!copies.has(material)) {
            const copy = material.clone();
            copy.clippingPlanes = [plane];
            copy.side = THREE.DoubleSide;        // a sliced wall shows its inside
            copies.set(material, { copy, colour: copy.color ? copy.color.clone() : null });
          }
          return copies.get(material).copy;
        };
        root.traverse((mesh) => {
          if (!mesh.isMesh || kept(mesh)) return;
          saved.set(mesh, mesh.material);
          mesh.material = Array.isArray(mesh.material) ? mesh.material.map(cut) : cut(mesh.material);
        });
      }
      const whole = boxOf(null), part = boxOf(names);
      const axis = up === "y" ? "y" : "z";
      const from = below ? whole.min[axis] : whole.max[axis], to = mix(part.min[axis], part.max[axis], below ? 0.7 : 0.3);
      const at = from + (to - from) * Math.min(1, k);
      plane.normal.set(0, 0, 0);
      plane.normal[axis] = below ? 1 : -1;       // the side of the plane that stays
      plane.constant = below ? -at : at;
      for (const { copy, colour } of copies.values()) {
        if (colour) copy.color.copy(colour).multiplyScalar(1 - (1 - dim) * Math.min(1, k));
      }
    },
  };
}
