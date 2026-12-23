/**
 * Lightweight Three.js office scene for the 3D Office Dashboard.
 * Webginet Team original: low-poly floor, desks, glass meeting room,
 * call booths, lounge and walking avatars. Avatar movement is a
 * visual simulation from real LocalBotz statuses, not tracking.
 */
import { useEffect, useRef } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import {
  assignSpots,
  deskPosition,
  initials,
  walkPath,
  STATUS_COLORS,
  type TeamMember,
} from "../lib/office3d";

export interface SceneSelection {
  kind: "member" | "desk";
  id: string;
  label: string;
}

interface Props {
  members: TeamMember[];
  dark: boolean;
  paused: boolean;
  lowQuality: boolean;
  onSelect: (sel: SceneSelection) => void;
}

const SKIN = [0xf2c9a0, 0xd9a066, 0x8d5524, 0xffdbac, 0xc68642];
const SHIRTS = [0x0f766e, 0x2563eb, 0x7c3aed, 0xdb2777, 0xea580c, 0x059669, 0x475569, 0xb45309];

function labelSprite(text: string, color: string): THREE.Sprite {
  const canvas = document.createElement("canvas");
  canvas.width = 256;
  canvas.height = 72;
  const ctx = canvas.getContext("2d")!;
  ctx.fillStyle = "rgba(15,23,42,0.82)";
  const r = 18;
  ctx.beginPath();
  ctx.roundRect(28, 8, 200, 44, r);
  ctx.fill();
  ctx.fillStyle = color;
  ctx.beginPath();
  ctx.arc(52, 30, 9, 0, Math.PI * 2);
  ctx.fill();
  ctx.fillStyle = "#fff";
  ctx.font = "600 24px system-ui, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  const shown = text.length > 14 ? `${text.slice(0, 13)}…` : text;
  ctx.fillText(shown, 140, 31);
  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(
    new THREE.SpriteMaterial({ map: tex, transparent: true, depthTest: false }),
  );
  sprite.scale.set(1.9, 0.53, 1);
  sprite.position.y = 2.05;
  return sprite;
}

function box(
  w: number, h: number, d: number, color: number, x = 0, y = 0, z = 0,
  opts: { transparent?: boolean; opacity?: number; roughness?: number } = {},
): THREE.Mesh {
  const mesh = new THREE.Mesh(
    new THREE.BoxGeometry(w, h, d),
    new THREE.MeshStandardMaterial({
      color,
      roughness: opts.roughness ?? 0.85,
      transparent: opts.transparent ?? false,
      opacity: opts.opacity ?? 1,
    }),
  );
  mesh.position.set(x, y, z);
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

interface AvatarRig {
  group: THREE.Group;
  legL: THREE.Mesh;
  legR: THREE.Mesh;
  armL: THREE.Mesh;
  armR: THREE.Mesh;
  path: { x: number; z: number }[];
  speed: number;
  phase: number;
}

function makeAvatar(member: TeamMember, index: number): AvatarRig {
  const group = new THREE.Group();
  const shirt = SHIRTS[index % SHIRTS.length];
  const skin = SKIN[index % SKIN.length];
  const torso = box(0.52, 0.72, 0.3, shirt, 0, 1.02, 0);
  const head = new THREE.Mesh(
    new THREE.SphereGeometry(0.24, 20, 16),
    new THREE.MeshStandardMaterial({ color: skin, roughness: 0.7 }),
  );
  head.position.y = 1.62;
  head.castShadow = true;
  const hair = new THREE.Mesh(
    new THREE.SphereGeometry(0.25, 20, 12, 0, Math.PI * 2, 0, Math.PI * 0.55),
    new THREE.MeshStandardMaterial({ color: 0x2b2118, roughness: 0.95 }),
  );
  hair.position.y = 1.66;
  const legGeo = new THREE.BoxGeometry(0.17, 0.68, 0.2);
  const legMat = new THREE.MeshStandardMaterial({ color: 0x334155, roughness: 0.9 });
  const legL = new THREE.Mesh(legGeo, legMat);
  const legR = new THREE.Mesh(legGeo, legMat);
  legL.position.set(-0.14, 0.34, 0);
  legR.position.set(0.14, 0.34, 0);
  const armGeo = new THREE.BoxGeometry(0.13, 0.6, 0.15);
  const armMat = new THREE.MeshStandardMaterial({ color: shirt, roughness: 0.85 });
  const armL = new THREE.Mesh(armGeo, armMat);
  const armR = new THREE.Mesh(armGeo, armMat);
  armL.position.set(-0.34, 1.05, 0);
  armR.position.set(0.34, 1.05, 0);
  [legL, legR, armL, armR].forEach((m) => { m.castShadow = true; });
  const ring = new THREE.Mesh(
    new THREE.RingGeometry(0.34, 0.44, 32),
    new THREE.MeshBasicMaterial({
      color: new THREE.Color(STATUS_COLORS[member.status]),
      transparent: true, opacity: 0.9, side: THREE.DoubleSide,
    }),
  );
  ring.rotation.x = -Math.PI / 2;
  ring.position.y = 0.02;
  group.add(torso, head, hair, legL, legR, armL, armR, ring);
  group.add(labelSprite(`${initials(member.name)} · ${member.name}`, STATUS_COLORS[member.status]));
  group.userData = { kind: "member", id: member.id, label: member.name };
  group.traverse((o) => { o.userData.pickRoot = group; });
  return { group, legL, legR, armL, armR, path: [], speed: 1.5 + (index % 5) * 0.12, phase: index * 1.7 };
}

export default function Office3DScene({ members, dark, paused, lowQuality, onSelect }: Props) {
  const mountRef = useRef<HTMLDivElement>(null);
  const stateRef = useRef({ paused, onSelect });
  stateRef.current = { paused, onSelect };
  const membersKey = members.map((m) => `${m.id}:${m.status}`).join("|");

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;
    const scene = new THREE.Scene();
    scene.background = new THREE.Color(dark ? 0x0b1220 : 0xdfeeea);
    scene.fog = new THREE.Fog(dark ? 0x0b1220 : 0xdfeeea, 30, 60);

    const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 120);
    camera.position.set(13, 12, 16);
    const renderer = new THREE.WebGLRenderer({ antialias: !lowQuality });
    renderer.setPixelRatio(lowQuality ? 1 : Math.min(window.devicePixelRatio, 2));
    renderer.shadowMap.enabled = !lowQuality;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    mount.appendChild(renderer.domElement);
    renderer.domElement.style.display = "block";
    renderer.domElement.style.borderRadius = "16px";

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.target.set(0.5, 0.6, 0.5);
    controls.enableDamping = true;
    controls.maxPolarAngle = Math.PI * 0.49;
    controls.minDistance = 7;
    controls.maxDistance = 38;

    scene.add(new THREE.HemisphereLight(dark ? 0x93c5fd : 0xffffff, dark ? 0x1e293b : 0x9db8a6, dark ? 0.75 : 1.05));
    const sun = new THREE.DirectionalLight(dark ? 0xbfdbfe : 0xfff2d9, dark ? 0.9 : 1.9);
    sun.position.set(10, 16, 7);
    sun.castShadow = !lowQuality;
    sun.shadow.mapSize.set(2048, 2048);
    sun.shadow.camera.left = -16; sun.shadow.camera.right = 16;
    sun.shadow.camera.top = 16; sun.shadow.camera.bottom = -16;
    scene.add(sun);
    if (dark) {
      const warm = new THREE.PointLight(0xffc37a, 55, 26);
      warm.position.set(0, 5.5, 0);
      scene.add(warm);
    }

    const floorColor = dark ? 0x1c2a3a : 0xe8e2d4;
    const floor = box(21, 0.24, 15, floorColor, 0.5, -0.12, 0.5, { roughness: 0.95 });
    floor.castShadow = false;
    scene.add(floor);
    // Walkway + zone rugs
    scene.add(box(20, 0.03, 1.5, dark ? 0x274156 : 0xcfe3d8, 0.5, 0.02, 1.9));
    scene.add(box(8.6, 0.03, 4.6, dark ? 0x243447 : 0xf3e8cf, -3.9, 0.02, 4.9));
    scene.add(box(5.6, 0.03, 4.4, dark ? 0x2a2340 : 0xe4def7, 6.9, 0.02, -2.4));

    // Back + side walls with window strips
    const wall = dark ? 0x16233a : 0xf4f1e8;
    scene.add(box(21, 4.6, 0.25, wall, 0.5, 2.3, -7));
    scene.add(box(0.25, 4.6, 15, wall, -10, 2.3, 0.5));
    for (let i = 0; i < 5; i++) {
      scene.add(box(3.2, 2.2, 0.08, dark ? 0x1d3a5f : 0xbfe3f2, -7.4 + i * 4, 2.7, -6.85,
        { transparent: true, opacity: dark ? 0.95 : 0.75, roughness: 0.2 }));
    }

    // Desks with monitors + chairs
    const deskTop = dark ? 0x8a6a4a : 0xc9a06c;
    for (let i = 0; i < 12; i++) {
      const { x, z } = deskPosition(i);
      const desk = new THREE.Group();
      desk.add(box(2.2, 0.1, 1.05, deskTop, 0, 0.78, 0));
      desk.add(box(0.09, 0.74, 0.9, 0x475569, -1.0, 0.38, 0));
      desk.add(box(0.09, 0.74, 0.9, 0x475569, 1.0, 0.38, 0));
      const screen = box(0.95, 0.58, 0.05, 0x0f172a, -0.25, 1.22, -0.28);
      const glow = box(0.86, 0.49, 0.02, dark ? 0x155e75 : 0x67e8f9, -0.25, 1.22, -0.25,
        { roughness: 0.25 });
      desk.add(screen, glow, box(0.7, 0.04, 0.26, 0xe2e8f0, -0.25, 0.85, 0.12));
      desk.add(box(0.55, 0.08, 0.55, 0x0f766e, 0.55, 0.5, 0.95));
      desk.add(box(0.55, 0.65, 0.08, 0x115e59, 0.55, 0.9, 1.22));
      desk.position.set(x, 0, z);
      desk.userData = { kind: "desk", id: `desk-${i + 1}`, label: `Desk ${i + 1}` };
      desk.traverse((o) => { o.userData.pickRoot = desk; });
      scene.add(desk);
    }

    // Glass meeting room (right-back) + table
    const glass = { transparent: true, opacity: 0.28, roughness: 0.15 };
    scene.add(box(0.08, 3.1, 5.2, 0x9fd8e8, 4.35, 1.55, -2.4, glass));
    scene.add(box(5.8, 3.1, 0.08, 0x9fd8e8, 7.2, 1.55, 0.25, glass));
    scene.add(box(5.8, 0.14, 0.14, 0x0f766e, 7.2, 3.16, 0.25));
    scene.add(box(0.14, 0.14, 5.2, 0x0f766e, 4.35, 3.16, -2.4));
    const mTable = box(3.1, 0.12, 1.5, dark ? 0x6b4f35 : 0xa97c50, 6.9, 0.8, -2.4);
    scene.add(mTable, box(2.6, 0.72, 1.1, 0x475569, 6.9, 0.38, -2.4));
    scene.add(box(2.4, 1.3, 0.07, 0x0f172a, 6.9, 2.1, -6.8));
    scene.add(box(2.25, 1.15, 0.03, dark ? 0x134e4a : 0x99f6e4, 6.9, 2.1, -6.75, { roughness: 0.3 }));

    // Call booths (right-front)
    for (let i = 0; i < 3; i++) {
      const x = 6.4 + (i % 2) * 1.8;
      const z = i < 2 ? 3.4 : 5.2;
      const booth = new THREE.Group();
      booth.add(box(1.35, 2.5, 0.08, dark ? 0x1e3a5f : 0xbfdbfe, 0, 1.25, -0.65, glass));
      booth.add(box(0.08, 2.5, 1.35, dark ? 0x1e3a5f : 0xbfdbfe, -0.65, 1.25, 0, glass));
      booth.add(box(1.4, 0.1, 1.4, 0x0284c7, 0, 2.55, 0));
      booth.add(box(0.8, 0.08, 0.4, deskTop, 0, 0.95, -0.4));
      booth.position.set(x, 0, z);
      scene.add(booth);
    }

    // Lounge sofas + plants
    for (const x of [-5.8, -1.4, 3.0]) {
      scene.add(box(2.6, 0.55, 1.0, dark ? 0x155e63 : 0x5fb3a9, x, 0.42, 6.15));
      scene.add(box(2.6, 0.75, 0.22, dark ? 0x0f4c4f : 0x4a9a90, x, 0.85, 6.6));
    }
    for (const [x, z] of [[-9, 6.4], [3.9, -6.2], [9.8, 6.4], [-9, -6.2]] as const) {
      const pot = new THREE.Mesh(
        new THREE.CylinderGeometry(0.34, 0.26, 0.55, 14),
        new THREE.MeshStandardMaterial({ color: 0xb45309, roughness: 0.9 }),
      );
      pot.position.set(x, 0.28, z);
      pot.castShadow = true;
      const leaves = new THREE.Mesh(
        new THREE.IcosahedronGeometry(0.62, 1),
        new THREE.MeshStandardMaterial({ color: dark ? 0x166534 : 0x2f9e5f, roughness: 0.9, flatShading: true }),
      );
      leaves.position.set(x, 1.25, z);
      leaves.castShadow = true;
      scene.add(pot, leaves);
    }

    // Avatars
    const spots = assignSpots(members);
    const rigs: AvatarRig[] = members.map((m, i) => {
      const rig = makeAvatar(m, i);
      const spot = spots.get(m.id) ?? { x: 0, z: 2 };
      // Start at lounge door, walk to their zone spot.
      rig.group.position.set(-9.2, 0, 1.9);
      rig.path = walkPath({ x: -9.2, z: 1.9 }, spot);
      scene.add(rig.group);
      return rig;
    });

    // Picking
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    let downAt = 0;
    const onDown = () => { downAt = performance.now(); };
    const onUp = (ev: PointerEvent) => {
      if (performance.now() - downAt > 260) return; // drag = orbit
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.x = ((ev.clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((ev.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, camera);
      const hits = raycaster.intersectObjects(scene.children, true);
      for (const hit of hits) {
        const root = hit.object.userData.pickRoot as THREE.Object3D | undefined;
        if (root?.userData.kind) {
          stateRef.current.onSelect({
            kind: root.userData.kind,
            id: root.userData.id,
            label: root.userData.label,
          });
          return;
        }
      }
    };
    renderer.domElement.addEventListener("pointerdown", onDown);
    renderer.domElement.addEventListener("pointerup", onUp);

    const resize = () => {
      const w = mount.clientWidth || 800;
      const h = Math.max(420, Math.min(620, w * 0.58));
      renderer.setSize(w, h);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(mount);

    const clock = new THREE.Clock();
    let raf = 0;
    const animate = () => {
      raf = requestAnimationFrame(animate);
      const dt = Math.min(clock.getDelta(), 0.05);
      const t = clock.elapsedTime;
      if (!stateRef.current.paused) {
        for (const rig of rigs) {
          const target = rig.path[0];
          if (target) {
            const pos = rig.group.position;
            const dx = target.x - pos.x;
            const dz = target.z - pos.z;
            const dist = Math.hypot(dx, dz);
            const step = rig.speed * dt;
            if (dist <= step) {
              pos.x = target.x; pos.z = target.z;
              rig.path.shift();
            } else {
              pos.x += (dx / dist) * step;
              pos.z += (dz / dist) * step;
              rig.group.rotation.y = Math.atan2(dx, dz);
            }
            const swing = Math.sin(t * 9 + rig.phase) * 0.55;
            rig.legL.rotation.x = swing;
            rig.legR.rotation.x = -swing;
            rig.armL.rotation.x = -swing * 0.8;
            rig.armR.rotation.x = swing * 0.8;
            rig.group.position.y = Math.abs(Math.sin(t * 9 + rig.phase)) * 0.045;
          } else {
            // Idle breathing / typing sway
            const sway = Math.sin(t * 1.8 + rig.phase) * 0.06;
            rig.armL.rotation.x = -0.5 + sway;
            rig.armR.rotation.x = -0.5 - sway;
            rig.legL.rotation.x = 0;
            rig.legR.rotation.x = 0;
            rig.group.position.y = Math.sin(t * 2 + rig.phase) * 0.012;
          }
        }
      }
      controls.update();
      renderer.render(scene, camera);
    };
    animate();

    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      controls.dispose();
      renderer.domElement.removeEventListener("pointerdown", onDown);
      renderer.domElement.removeEventListener("pointerup", onUp);
      scene.traverse((o) => {
        const mesh = o as THREE.Mesh;
        mesh.geometry?.dispose?.();
        const mat = mesh.material as THREE.Material | THREE.Material[] | undefined;
        if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
        else mat?.dispose?.();
      });
      renderer.dispose();
      mount.removeChild(renderer.domElement);
    };
    // Rebuild scene when roster/status/theme/quality changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [membersKey, dark, lowQuality]);

  return <div ref={mountRef} className="w-full" aria-label="3D office scene" />;
}
