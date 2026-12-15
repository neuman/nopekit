// SPDX-License-Identifier: Apache-2.0
// pose.js: the three camera and x-ray calls `nopekit site reel` drives a 3D
// viewer with (docs/SITE_CONTRACT.md, "The reel").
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
  const saved = new Map();       // Mesh -> its own material, while it is a ghost
  const ghosts = new Set();      // the materials cloned for the ghosts

  function clearGhosts() {
    for (const [mesh, material] of saved) mesh.material = material;
    for (const material of ghosts) material.dispose();
    saved.clear();
    ghosts.clear();
  }

  return {
    /** The sphere around ``names`` (nodes or movers; none: the whole model) at
     *  the explode the model has now: ``{centre: [x, y, z], radius}``, or null
     *  when no such part is in the model. */
    frameOf(names) {
      const { THREE, root, nodesFor } = parts();
      if (!root) return null;
      root.updateMatrixWorld(true);
      const box = new THREE.Box3();
      const objects = names && names.length ? nodesFor(names) : [root];
      for (const object of objects) box.expandByObject(object);
      if (box.isEmpty()) return null;
      const radius = box.getSize(new THREE.Vector3()).length() / 2;
      return { centre: box.getCenter(new THREE.Vector3()).toArray(), radius };
    },

    /** Look at ``centre`` from ``azimuth`` and ``elevation`` (radians), at the
     *  distance that fits a sphere of ``radius`` in ``room`` (the share of the
     *  canvas's width and height left for the model), and draw. ``offset``
     *  moves the picture right and down by a share of the canvas, so words can
     *  stand beside the model and a close-up still fills the frame. ``up`` is
     *  the model's up axis, "z" or "y". */
    setPose({ centre, radius, azimuth, elevation, up = "z", offset = [0, 0], room = [1, 1] }) {
      const { THREE, renderer, scene, camera } = parts();
      if (!renderer || !scene || !camera) return;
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
      camera.near = distance / 200;
      camera.far = distance * 50;
      const w = 1000 * aspect, h = 1000;
      camera.setViewOffset(w, h, -offset[0] * w, -offset[1] * h, w, h);   // updates the projection
      renderer.render(scene, camera);
    },

    /** Draw every part but ``names`` at ``opacity``, so a part inside shows
     *  through its shell; null gives every part its own material back. It draws
     *  nothing: the next `setPose` does. Not for use beside `highlight` or
     *  `tint`, which own the same materials. */
    ghostExcept(names, opacity = 0.12) {
      const { root, nodesFor } = parts();
      clearGhosts();
      if (!root || !names || !names.length || opacity >= 1) return;
      const keep = new Set(nodesFor(names));
      const kept = (object) => {
        for (let node = object; node; node = node.parent) if (keep.has(node)) return true;
        return false;
      };
      const ghost = (material) => {
        const clone = material.clone();
        clone.transparent = true;
        clone.opacity = (material.transparent ? material.opacity : 1) * opacity;
        clone.depthWrite = false;
        ghosts.add(clone);
        return clone;
      };
      root.traverse((mesh) => {
        if (!mesh.isMesh || kept(mesh)) return;
        saved.set(mesh, mesh.material);
        mesh.material = Array.isArray(mesh.material) ? mesh.material.map(ghost) : ghost(mesh.material);
      });
    },
  };
}
