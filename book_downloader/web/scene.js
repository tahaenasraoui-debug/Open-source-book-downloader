// The 3D library: an endless spiral of pale shelves, and the books that come out of it.
import * as THREE from "./vendor/three.module.min.js";

const MIST = 0xd3dde3;
const RADIUS = 14; // distance from the middle of the spiral to the book spines
const ROW = 2.05; // height between shelves
const TWIST = 3; // shelves climbed per full turn, which makes the spiral
const LOWEST = -14;
const HIGHEST = 17;
const RESULTS_Y = 13; // far enough up that only pale books surround the results
const SHELF_Y = -11;
const ARC = 6.4; // distance from the camera to the books it is showing
const BOOK_W = 1.1;
const BOOK_H = 1.6;
const BOOK_D = 0.12;
const HEADER = 136; // pixels kept clear for the search bar
const LABEL = 72; // pixels kept clear for the title under each book
const TURN = Math.PI * 2;

const calm = matchMedia("(prefers-reduced-motion: reduce)");
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// Repeatable random numbers, so the library looks the same every time.
function seeded(seed) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function hash(text) {
  let h = 7;
  for (const c of text) h = (Math.imul(h, 31) + c.codePointAt(0)) | 0;
  return h >>> 0;
}

// Critically damped spring: starts and stops smoothly and can be redirected mid-flight.
class Spring {
  constructor(value, time) {
    this.value = this.target = value;
    this.speed = 0;
    this.time = time;
  }
  step(dt) {
    if (calm.matches) {
      const moved = this.value !== this.target;
      this.value = this.target;
      this.speed = 0;
      return moved;
    }
    const omega = 2 / this.time;
    const x = omega * dt;
    const decay = 1 / (1 + x + 0.48 * x * x + 0.235 * x * x * x);
    const change = this.value - this.target;
    const temp = (this.speed + omega * change) * dt;
    this.speed = (this.speed - omega * temp) * decay;
    this.value = this.target + (change + temp) * decay;
    if (Math.abs(this.value - this.target) < 1e-4 && Math.abs(this.speed) < 1e-3) {
      const moved = this.value !== this.target;
      this.value = this.target;
      this.speed = 0;
      return moved;
    }
    return true;
  }
}

const canvas2d = (w, h) => Object.assign(document.createElement("canvas"), { width: w, height: h });

function wrapLines(ctx, text, width, most) {
  const lines = [];
  let line = "";
  for (const word of text.split(/\s+/)) {
    const next = line ? `${line} ${word}` : word;
    if (ctx.measureText(next).width > width && line) {
      lines.push(line);
      line = word;
    } else line = next;
  }
  lines.push(line);
  if (lines.length > most) lines.splice(most - 1, lines.length, `${lines[most - 1]}…`);
  return lines;
}

const luminance = (hex) => {
  const c = new THREE.Color(hex);
  return 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b;
};
const inkOn = (hex) => (luminance(hex) > 0.22 ? "#22313b" : "#f3f5f3");

const CLOTH = ["#8fa3ae", "#a3aeb0", "#7d929f", "#b3b9b3", "#96a69f", "#a9a4ad"];

// A plain cloth cover for books that have no picture, or until it arrives.
function clothCover(book) {
  const color = book.color || CLOTH[hash(book.key) % CLOTH.length];
  const c = canvas2d(330, 480);
  const g = c.getContext("2d");
  g.fillStyle = color;
  g.fillRect(0, 0, 330, 480);
  g.fillStyle = inkOn(color);
  g.textBaseline = "top";
  let size = book.title.length > 60 ? 27 : book.title.length > 24 ? 35 : 45;
  g.font = `700 ${size}px Alegreya`;
  const longest = Math.max(...book.title.split(/\s+/).map((w) => g.measureText(w).width));
  if (longest > 270) size *= 270 / longest;
  g.font = `700 ${size}px Alegreya`;
  let y = 44;
  for (const line of wrapLines(g, book.title, 272, 7)) {
    g.fillText(line, 30, y);
    y += size * 1.08;
  }
  g.font = "500 23px 'Alegreya Sans'";
  const author = wrapLines(g, book.author === "Unknown" ? "" : book.author, 272, 2);
  author.forEach((line, i) => g.fillText(line, 30, 440 - (author.length - 1 - i) * 26));
  return { canvas: c, color };
}

function pictureCover(image) {
  const c = canvas2d(330, 480);
  const g = c.getContext("2d", { willReadFrequently: true });
  g.drawImage(image, 0, 0, 8, 8);
  const px = g.getImageData(0, 0, 8, 8).data;
  const sum = [0, 0, 0];
  for (let i = 0; i < px.length; i += 4) for (let k = 0; k < 3; k++) sum[k] += px[i + k] / 64;
  const color = `#${sum.map((v) => Math.round(v * 0.9).toString(16).padStart(2, "0")).join("")}`;
  g.fillStyle = color;
  g.fillRect(0, 0, 330, 480);
  const ratio = image.width / image.height;
  const fits = Math.abs(ratio - 330 / 480) < 0.2; // crop slightly, but never cut a wide picture
  const scale = (fits ? Math.max : Math.min)(330 / image.width, 480 / image.height);
  const w = image.width * scale;
  const h = image.height * scale;
  g.drawImage(image, (330 - w) / 2, (480 - h) / 2, w, h);
  return { canvas: c, color };
}

function canvasTexture(canvas, anisotropy = 4) {
  const t = new THREE.CanvasTexture(canvas);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = anisotropy;
  return t;
}

const box = new THREE.BoxGeometry(1, 1, 1);
const plane = new THREE.PlaneGeometry(1, 1);
const paper = new THREE.MeshBasicMaterial({ color: 0xf8f9f7, fog: false });
const paperEdge = new THREE.MeshLambertMaterial({ color: 0xe4e6e0 });

// A book that can be moved, turned and opened. It eases towards wherever it is told to go.
class Book {
  constructor(info) {
    this.info = info;
    this.group = new THREE.Group();
    this.cloth = new THREE.MeshLambertMaterial();
    this.face = new THREE.MeshBasicMaterial({ transparent: false });
    const part = (geometry, material, sx, sy, sz, x, y, z, parent = this.group) => {
      const m = new THREE.Mesh(geometry, material);
      m.scale.set(sx, sy, sz);
      m.position.set(x, y, z);
      parent.add(m);
      return m;
    };
    const T = 0.018;
    part(box, this.cloth, BOOK_W * 1.03, BOOK_H * 1.03, T, 0, 0, -BOOK_D / 2);
    part(box, this.cloth, T, BOOK_H, BOOK_D, -BOOK_W / 2, 0, 0);
    part(box, paperEdge, BOOK_W - 0.05, BOOK_H - 0.07, BOOK_D - 0.03, -0.015, 0, 0);
    part(plane, paper, BOOK_W - 0.05, BOOK_H - 0.07, 1, -0.015, 0, BOOK_D / 2 - 0.013);
    this.hinge = new THREE.Group();
    this.hinge.position.set(-BOOK_W / 2, 0, BOOK_D / 2);
    this.group.add(this.hinge);
    part(box, this.cloth, BOOK_W, BOOK_H, T, BOOK_W / 2, 0, 0, this.hinge);
    part(plane, this.face, BOOK_W, BOOK_H, 1, BOOK_W / 2, 0, T / 2 + 0.002, this.hinge);
    const inside = part(
      plane, paper, BOOK_W - 0.05, BOOK_H - 0.07, 1, BOOK_W / 2 - 0.01, 0, -T / 2 - 0.004, this.hinge,
    );
    inside.rotation.y = Math.PI;
    this.wear(clothCover(info));

    this.goal = { position: new THREE.Vector3(), turn: new THREE.Quaternion(), scale: 1 };
    this.open = new Spring(0, 0.34);
    this.wait = 0;
    this.pace = 5.2;
  }
  wear({ canvas, color }) {
    this.face.map?.dispose();
    this.face.map = canvasTexture(canvas);
    this.face.needsUpdate = true;
    this.cloth.color.set(color);
    this.picture = canvas;
  }
  goTo(position, turn, scale = 1, wait = 0) {
    this.goal.position.copy(position);
    this.goal.turn.copy(turn);
    this.goal.scale = scale;
    this.wait = calm.matches ? 0 : wait;
  }
  step(dt) {
    if (this.wait > 0) {
      this.wait -= dt;
      return true;
    }
    let moving = this.open.step(dt);
    this.hinge.rotation.y = -this.open.value * Math.PI;
    const g = this.group;
    const k = calm.matches ? 1 : 1 - Math.exp(-this.pace * dt);
    const far = g.position.distanceTo(this.goal.position);
    const turned = g.quaternion.angleTo(this.goal.turn);
    const sized = Math.abs(g.scale.x - this.goal.scale);
    if (far > 1e-3 || turned > 1e-3 || sized > 1e-3) {
      g.position.lerp(this.goal.position, k);
      g.quaternion.slerp(this.goal.turn, k);
      g.scale.setScalar(g.scale.x + (this.goal.scale - g.scale.x) * k);
      moving = true;
    }
    return moving;
  }
  dispose() {
    this.group.removeFromParent();
    this.face.map?.dispose();
    this.face.dispose();
    this.cloth.dispose();
  }
}

export class LibraryScene {
  constructor(canvas, hooks) {
    this.canvas = canvas;
    this.hooks = hooks; // onFrame, onPickClassic, onHoverClassic, onExplore
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: "high-performance" });
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(MIST);
    this.scene.fog = new THREE.Fog(MIST, 9, 31);
    this.camera = new THREE.PerspectiveCamera(50, 1, 0.05, 60);
    this.camera.rotation.order = "YXZ";
    this.view = {
      yaw: new Spring(0, 0.6), y: new Spring(-3, 0.75), back: new Spring(7.5, 0.7), pitch: new Spring(0.05, 0.6),
    };
    this.view.y.target = 0.6;
    // Mist thickens behind the books being chosen, so they and their labels stand clear.
    this.view.near = new Spring(9, 0.6);
    this.view.far = new Spring(31, 0.6);
    this.mode = "home";
    this.books = new Map();
    this.leaving = [];
    this.classics = [];
    this.reading = null;
    this.quality = Math.min(devicePixelRatio, 2);
    this.slow = 0;

    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x9db0bc, 2.3));
    const sun = new THREE.DirectionalLight(0xffffff, 1.1);
    sun.position.set(2, 9, 4);
    this.scene.add(sun);

    this.resize();
    addEventListener("resize", () => this.resize());
    document.addEventListener("visibilitychange", () => this.wake());
    this.listen();
  }

  // -- Building the shelves --------------------------------------------------
  place(row, angle, r) {
    const y = row * ROW + (angle / TURN) * TWIST * ROW;
    return new THREE.Vector3(Math.sin(angle) * r, y, -Math.cos(angle) * r);
  }

  build(classics) {
    const random = seeded(1941); // the year "The Library of Babel" was published
    const tilt = Math.atan((TWIST * ROW) / (TURN * RADIUS));
    const upright = new THREE.Quaternion();
    const lean = new THREE.Quaternion();
    const out = new THREE.Quaternion();
    const Y = new THREE.Vector3(0, 1, 0);
    const Z = new THREE.Vector3(0, 0, 1);
    const facing = (angle, roll = 0) => {
      upright.setFromAxisAngle(Y, -angle);
      lean.setFromAxisAngle(Z, tilt + roll);
      return out.multiplyQuaternions(upright, lean).clone();
    };

    // Spread the classics over the rows seen from the entrance.
    const rows = [-2, -1, 0, 1, 2, -3];
    const slots = new Map();
    classics.forEach((book, i) => {
      const perRow = Math.ceil(classics.length / rows.length);
      const angle = ((Math.floor(i / rows.length) + 0.15 + random() * 0.7) / perRow) * TURN;
      // Step down a row as the spiral climbs, so the classics stay level all the way round.
      const row = rows[i % rows.length] - Math.floor((angle / TURN) * TWIST);
      if (!slots.has(row)) slots.set(row, []);
      slots.get(row).push({ book, angle });
    });
    for (const list of slots.values()) list.sort((a, b) => a.angle - b.angle);

    const fillers = [];
    const posts = [];
    const POST = TURN / 24;
    const placed = [];
    for (let row = LOWEST; row < HIGHEST; row++) {
      const waiting = [...(slots.get(row) || [])];
      let a = 0;
      for (let bay = 0; bay < 24; bay++) {
        posts.push([row, bay * POST]);
        a = bay * POST + 0.006;
        const end = (bay + 1) * POST - 0.006;
        while (a < end) {
          const next = waiting[0];
          if (next && a >= next.angle - 0.02) {
            const faceOut = placed.length % 4 === 0;
            const width = faceOut ? BOOK_W + 0.12 : 0.36;
            if (a + width / RADIUS < end) {
              waiting.shift();
              placed.push({ book: next.book, row, angle: a + width / 2 / RADIUS, faceOut });
              a += width / RADIUS + 0.002;
              continue;
            }
          }
          if (random() < 0.05) a += (0.2 + random() * 0.7) / RADIUS; // gaps let the light through
          const w = 0.15 + random() * 0.24;
          if (a + w / RADIUS > end) break;
          const h = 1.15 + random() * 0.55;
          fillers.push({ row, angle: a + w / 2 / RADIUS, w, h, d: 0.75 + random() * 0.25, tint: random() });
          a += (w + 0.008) / RADIUS;
        }
      }
    }
    this.buildFillers(fillers, facing);
    this.buildShelves(posts, facing);
    this.buildClassics(placed, facing);
    this.wake();
  }

  buildFillers(fillers, facing) {
    const c = canvas2d(32, 128);
    const g = c.getContext("2d");
    const shade = g.createLinearGradient(0, 0, 0, 128);
    shade.addColorStop(0, "#fff");
    shade.addColorStop(0.75, "#f4f4f4");
    shade.addColorStop(1, "#b9c0c4");
    g.fillStyle = shade;
    g.fillRect(0, 0, 32, 128);
    g.fillStyle = "rgb(60 80 95 / .22)";
    for (const y of [14, 18, 100, 104]) g.fillRect(0, y, 32, 1.5);
    g.fillRect(9, 34, 14, 40);
    g.fillStyle = "rgb(40 60 75 / .2)";
    g.fillRect(0, 0, 2, 128);
    g.fillRect(30, 0, 2, 128);
    const spine = new THREE.MeshLambertMaterial({ map: canvasTexture(c) });
    const side = new THREE.MeshLambertMaterial({ color: 0xc4ced4 });
    const mesh = new THREE.InstancedMesh(box, [side, side, paperEdge, side, spine, side], fillers.length);
    const m = new THREE.Matrix4();
    const size = new THREE.Vector3();
    const tint = new THREE.Color();
    const pale = ["#c6d2d9", "#b7c6cf", "#d6dee2", "#a9bac5", "#ccd3d2", "#bccbce", "#dde2e3"];
    fillers.forEach((f, i) => {
      const p = this.place(f.row, f.angle, RADIUS + f.d / 2);
      p.y += f.h / 2 + 0.05;
      m.compose(p, facing(f.angle, f.tint > 0.96 ? 0.09 : 0), size.set(f.w, f.h, f.d));
      mesh.setMatrixAt(i, m);
      mesh.setColorAt(i, tint.set(pale[Math.floor(f.tint * pale.length)]));
    });
    mesh.frustumCulled = false;
    this.scene.add(mesh);
  }

  buildShelves(posts, facing) {
    const wood = new THREE.MeshLambertMaterial({ color: 0xe9eef0, side: THREE.DoubleSide });
    // One full turn of shelf board, repeated for every row.
    const steps = 192;
    const profile = [[-0.12, 0.05], [1.05, 0.05], [1.05, -0.05], [-0.12, -0.05]];
    const points = [];
    const index = [];
    for (let side = 0; side < 4; side++) {
      const [a, b] = [profile[side], profile[(side + 1) % 4]];
      const start = points.length / 3;
      for (let i = 0; i <= steps; i++) {
        for (const [dr, dy] of [a, b]) {
          const p = this.place(0, (i / steps) * TURN, RADIUS + dr);
          points.push(p.x, p.y + dy, p.z);
        }
        if (i < steps) {
          const n = start + i * 2;
          index.push(n, n + 1, n + 2, n + 1, n + 3, n + 2);
        }
      }
    }
    const board = new THREE.BufferGeometry();
    board.setAttribute("position", new THREE.Float32BufferAttribute(points, 3));
    board.setIndex(index);
    board.computeVertexNormals();
    const boards = new THREE.InstancedMesh(board, wood, HIGHEST - LOWEST + 1);
    const m = new THREE.Matrix4();
    for (let r = LOWEST; r <= HIGHEST; r++) boards.setMatrixAt(r - LOWEST, m.makeTranslation(0, r * ROW, 0));
    boards.frustumCulled = false;

    const uprights = new THREE.InstancedMesh(box, wood, posts.length);
    const size = new THREE.Vector3(0.08, ROW, 1.1);
    posts.forEach(([row, angle], i) => {
      const p = this.place(row, angle, RADIUS + 0.48);
      p.y += ROW / 2;
      uprights.setMatrixAt(i, m.compose(p, facing(angle), size));
    });
    uprights.frustumCulled = false;
    this.scene.add(boards, uprights);
  }

  buildClassics(placed, facing) {
    // All spines share one picture, so 200 readable titles cost a single texture.
    const CW = 128;
    const CH = 512;
    const cols = 32;
    const spines = placed.filter((p) => !p.faceOut);
    const atlas = canvas2d(cols * CW, Math.max(1, Math.ceil(spines.length / cols)) * CH);
    const g = atlas.getContext("2d");
    g.textBaseline = "middle";
    spines.forEach((p, i) => {
      const x = (i % cols) * CW;
      const y = Math.floor(i / cols) * CH;
      p.cell = [x / atlas.width, 1 - (y + CH) / atlas.height, CW / atlas.width, CH / atlas.height];
      g.save();
      g.beginPath();
      g.rect(x, y, CW, CH);
      g.clip();
      g.fillStyle = p.book.color;
      g.fillRect(x, y, CW, CH);
      g.fillStyle = g.strokeStyle = inkOn(p.book.color);
      g.translate(x + CW / 2, y + 26);
      g.rotate(Math.PI / 2);
      let size = 62;
      g.font = `700 ${size}px Alegreya`;
      const w = g.measureText(p.book.title).width;
      if (w > CH - 52) size = Math.max(30, (size * (CH - 52)) / w);
      g.font = `700 ${size}px Alegreya`;
      const lines = wrapLines(g, p.book.title, CH - 40, 2);
      lines.forEach((l, n) => g.fillText(l, 0, (n - (lines.length - 1) / 2) * size));
      g.restore();
    });
    const spineMap = canvasTexture(atlas, this.renderer.capabilities.getMaxAnisotropy());

    for (const p of placed) {
      const h = 1.42 + (hash(p.book.key) % 20) / 100;
      const group = new THREE.Group();
      const cloth = new THREE.MeshLambertMaterial({ color: p.book.color });
      let front;
      if (p.faceOut) {
        front = new THREE.MeshBasicMaterial({ map: canvasTexture(clothCover(p.book).canvas) });
      } else {
        front = new THREE.MeshBasicMaterial({ map: spineMap });
      }
      const body = new THREE.Mesh(box, [cloth, cloth, cloth, cloth, cloth, cloth]);
      const depth = p.faceOut ? 0.22 : 0.9;
      const width = p.faceOut ? BOOK_W : 0.34;
      const height = p.faceOut ? BOOK_H : h;
      body.scale.set(width, height, depth);
      const label = new THREE.Mesh(plane.clone(), front);
      if (p.cell) {
        const uv = label.geometry.attributes.uv;
        const [u, v, du, dv] = p.cell;
        for (let i = 0; i < 4; i++) uv.setXY(i, u + uv.getX(i) * du, v + uv.getY(i) * dv);
      }
      label.scale.set(width, height, 1);
      label.position.z = depth / 2 + 0.004;
      group.add(body, label);
      const home = this.place(p.row, p.angle, RADIUS + depth / 2 - 0.05);
      home.y += height / 2 + 0.05;
      group.position.copy(home);
      group.quaternion.copy(facing(p.angle));
      const inward = new THREE.Vector3(-Math.sin(p.angle), 0, Math.cos(p.angle));
      const item = {
        ...p, group, home, inward, front, cloth, slide: new Spring(0, 0.22), ghost: new Spring(1, 0.2), y: home.y, away: false,
      };
      label.userData.item = body.userData.item = item;
      this.classics.push(item);
      this.scene.add(group);
      if (p.faceOut) this.loadPicture(p.book, (picture) => {
        front.map.dispose();
        front.map = canvasTexture(picture.canvas);
        cloth.color.set(picture.color);
      });
    }
    this.targets = this.classics.map((c) => c.group);
  }

  loadPicture(info, use) {
    if (!info.coverRef) return;
    const image = new Image();
    image.decoding = "async";
    image.onload = () => {
      if (image.width < 40 || image.height < 40) return;
      use(pictureCover(image));
      this.wake();
    };
    image.src = `api/cover?ref=${encodeURIComponent(info.coverRef)}`;
  }

  // -- Views -----------------------------------------------------------------
  turnTo(angle) {
    const yaw = this.view.yaw;
    const from = yaw.value;
    yaw.target = from + Math.atan2(Math.sin(angle - from), Math.cos(angle - from));
  }

  goHome() {
    this.mode = "home";
    this.view.back.target = 7.5;
    this.view.y.target = 0.6;
    this.view.pitch.target = 0.05;
    this.view.near.target = 9;
    this.view.far.target = 31;
    this.clearBooks();
    this.wake();
  }

  // Books already on the shelves light up while you type.
  highlight(items) {
    const chosen = new Set(items);
    for (const c of this.classics) {
      c.slide.target = chosen.has(c) ? 0.9 : 0;
      c.ghost.target = chosen.size && !chosen.has(c) ? 0.14 : 1;
    }
    const first = items[0];
    if (first && this.mode === "home") {
      this.turnTo(first.angle);
      this.view.y.target = clamp(first.y, -6, 6);
      this.view.back.target = items.length === 1 ? 1.5 : 4.5;
    } else if (this.mode === "home") {
      this.view.back.target = 7.5;
    }
    this.wake();
  }

  showArc(mode) {
    this.clearBooks();
    this.mode = mode;
    this.base = this.view.yaw.value + (calm.matches ? 0 : 1.1); // arrive with a turn of the spiral
    this.view.yaw.target = this.base;
    this.view.y.target = mode === "shelf" ? SHELF_Y : RESULTS_Y;
    this.view.back.target = 0;
    this.view.pitch.target = 0;
    this.view.near.target = 6.8;
    this.view.far.target = 18.5;
    this.wake();
  }

  clearBooks() {
    this.leaving.push(...this.books.values());
    for (const b of this.books.values()) {
      const p = b.group.position.clone();
      p.multiply(new THREE.Vector3(2, 1, 2));
      b.goTo(p, b.goal.turn, 0.01);
    }
    this.books.clear();
    this.order = [];
  }

  // Lay books out on an arc in front of the camera. New ones come out of the shelves behind.
  arrange(list) {
    const wide = this.halfWidth(ARC) * 2;
    const step = 1.72;
    const across = Math.max(1, Math.floor((wide - 0.4) / step));
    this.rows = list.length > across && this.camera.aspect > 0.75 ? 2 : 1;
    const columns = Math.ceil(list.length / this.rows);
    const spread = step / ARC;
    this.span = Math.max(0, columns - across) * spread;
    const start = columns > across ? -((across - 1) / 2) * spread : -((columns - 1) / 2) * spread;
    this.order = list.map((b) => b.key);
    // Fit the rows between the search bar and the bottom edge, whatever the window's height.
    const unit = (2 * ARC * Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2))) / this.height;
    const footer = this.mode === "shelf" ? 80 : 10;
    const room = (this.height - HEADER - footer) * unit;
    const label = LABEL * unit;
    const scale = clamp((room / this.rows - label - 0.12) / BOOK_H, 0.35, this.rows === 2 ? 0.9 : 1.2);
    const pitch = BOOK_H * scale + label + 0.12;
    const eyeY = this.mode === "shelf" ? SHELF_Y : RESULTS_Y;
    const middle = eyeY + ((footer - HEADER) / 2) * unit;
    const firstY = middle + (pitch * (this.rows - 1)) / 2 + label / 2;
    const keep = new Set(this.order);
    for (const [key, b] of this.books) {
      if (keep.has(key)) continue;
      b.goTo(b.goal.position, b.goal.turn, 0.01);
      this.leaving.push(b);
      this.books.delete(key);
    }
    list.forEach((info, i) => {
      const column = Math.floor(i / this.rows);
      const row = i % this.rows;
      const offset = start + column * spread;
      const angle = this.base + offset;
      const y = firstY - row * pitch;
      const spot = new THREE.Vector3(Math.sin(angle) * ARC, y, -Math.cos(angle) * ARC);
      const turn = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), -angle);
      let b = this.books.get(info.key);
      if (b) {
        b.info = info;
        if (b !== this.reading) b.goTo(spot, turn, scale);
      } else {
        b = new Book(info);
        this.books.set(info.key, b);
        b.group.position.set(Math.sin(angle) * RADIUS, y, -Math.cos(angle) * RADIUS);
        b.group.quaternion.setFromAxisAngle(new THREE.Vector3(0, 1, 0), -angle + Math.PI / 2);
        b.group.scale.setScalar(0.9);
        b.goTo(spot, turn, scale, 0.12 + Math.min(i, 14) * 0.035);
        this.scene.add(b.group);
        const book = b;
        this.loadPicture(info, (picture) => book.wear(picture));
      }
      b.spot = { position: spot, turn, scale, offset };
    });
    this.wake();
  }

  lookAt(key) {
    const b = this.books.get(key);
    if (!b?.spot) return;
    this.view.yaw.target = clamp(
      this.view.yaw.target,
      this.base + b.spot.offset - 0.42,
      this.base + b.spot.offset + 0.42,
    );
    this.clampArc();
    this.wake();
  }

  // Hide the shelves further so a message in front of them is easy to read.
  thickenMist() {
    this.view.far.target = 15.2;
    this.wake();
  }

  clampArc() {
    this.view.yaw.target = clamp(this.view.yaw.target, this.base, this.base + this.span);
  }

  // -- Reading ---------------------------------------------------------------
  halfWidth(distance) {
    return Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2)) * distance * this.camera.aspect;
  }

  readingSpot() {
    const v = this.view;
    const yaw = v.yaw.target;
    const distance = 3;
    const high = Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2)) * distance * 2;
    const single = this.camera.aspect < 0.95;
    const pages = single ? 1 : 2;
    const scale = Math.min((high * 0.86) / BOOK_H, (high * this.camera.aspect * 0.92) / (BOOK_W * pages));
    const turn = new THREE.Quaternion().setFromEuler(new THREE.Euler(v.pitch.target, -yaw, 0, "YXZ"));
    const eye = this.eye(yaw, v.y.target, v.back.target);
    const position = new THREE.Vector3(single ? 0 : (BOOK_W / 2) * scale, 0, -distance);
    position.applyQuaternion(turn).add(eye);
    return { position, turn, scale, single };
  }

  read(key, fromClassic) {
    let b = this.books.get(key);
    if (fromClassic) {
      b = new Book(fromClassic.book);
      b.group.position.copy(fromClassic.group.position);
      b.group.quaternion.copy(fromClassic.group.quaternion);
      if (!fromClassic.faceOut) {
        b.group.rotateY(Math.PI / 2);
      }
      b.classic = fromClassic;
      fromClassic.away = true;
      fromClassic.group.visible = false;
      this.scene.add(b.group);
      this.loadPicture(fromClassic.book, (picture) => b.wear(picture));
    }
    if (!b) return;
    this.reading = b;
    this.placeReading();
    b.pace = 4.6;
    b.openAfter = calm.matches ? 0 : 0.42;
    this.wake();
  }

  placeReading() {
    const spot = this.readingSpot();
    this.reading.single = spot.single;
    this.reading.goTo(spot.position, spot.turn, spot.scale);
  }

  closeBook() {
    const b = this.reading;
    if (!b) return;
    this.reading = null;
    b.openAfter = undefined;
    b.open.target = 0;
    b.pace = 5.2;
    if (b.classic) {
      const c = b.classic;
      const turn = c.group.quaternion.clone();
      if (!c.faceOut) {
        turn.multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), Math.PI / 2));
      }
      b.goTo(c.home, turn, 0.95);
      b.onArrive = () => {
        c.group.visible = true;
        c.away = false;
      };
      this.leaving.push(b);
    } else {
      b.goTo(b.spot.position, b.spot.turn, b.spot.scale);
    }
    this.wake();
  }

  // Where the open pages are on screen, so real text can sit on them.
  pageRect() {
    const b = this.reading;
    if (!b) return null;
    const left = b.single ? -BOOK_W / 2 : -BOOK_W * 1.5 + 0.04;
    const [right, half, depth] = [BOOK_W / 2 - 0.04, BOOK_H / 2 - 0.035, BOOK_D / 2 - 0.013];
    const a = this.toScreen(b.group.localToWorld(new THREE.Vector3(left, half, depth)));
    const z = this.toScreen(b.group.localToWorld(new THREE.Vector3(right, -half, depth)));
    return { x: a.x, y: a.y, width: z.x - a.x, height: z.y - a.y };
  }

  toScreen(point) {
    const p = point.project(this.camera);
    return { x: ((p.x + 1) / 2) * this.width, y: ((1 - p.y) / 2) * this.height, behind: p.z > 1 };
  }

  bookRect(key) {
    const b = this.books.get(key);
    if (!b) return null;
    const corner = (x, y) => this.toScreen(b.group.localToWorld(new THREE.Vector3(x * BOOK_W, y * BOOK_H, 0)));
    const corners = [corner(-0.5, 0.5), corner(0.5, 0.5), corner(-0.5, -0.5), corner(0.5, -0.5)];
    const xs = corners.map((c) => c.x);
    const ys = corners.map((c) => c.y);
    const x = Math.min(...xs);
    const y = Math.min(...ys);
    const width = Math.max(...xs) - x;
    const height = Math.max(...ys) - y;
    const behind = corners.some((c) => c.behind);
    const near = Math.abs(b.group.position.distanceTo(b.goal.position));
    return { x, y, width, height, behind, settled: near < 0.6 };
  }

  // -- Moving around ---------------------------------------------------------
  listen() {
    const pointer = new THREE.Vector2();
    const ray = new THREE.Raycaster();
    ray.far = 34;
    let drag = null;
    const pick = (e) => {
      if (this.mode !== "home" || this.reading || !this.targets) return null;
      pointer.set((e.clientX / this.width) * 2 - 1, 1 - (e.clientY / this.height) * 2);
      ray.setFromCamera(pointer, this.camera);
      const hit = ray.intersectObjects(this.targets, true)[0];
      return hit ? hit.object.userData.item : null;
    };
    const hover = (item, e) => {
      this.canvas.classList.toggle("pointing", Boolean(item));
      this.hooks.onHoverClassic(item, e);
    };
    this.canvas.addEventListener("pointerdown", (e) => {
      if (this.reading) {
        this.hooks.onOutside();
        return;
      }
      drag = { x: e.clientX, y: e.clientY, far: 0 };
      this.canvas.setPointerCapture(e.pointerId);
    });
    this.canvas.addEventListener("pointermove", (e) => {
      if (!drag) {
        hover(pick(e), e);
        return;
      }
      const dx = e.clientX - drag.x;
      const dy = e.clientY - drag.y;
      drag.far += Math.abs(dx) + Math.abs(dy);
      drag.x = e.clientX;
      drag.y = e.clientY;
      if (drag.far > 5) {
        this.canvas.classList.add("dragging");
        hover(null, e);
        this.explore(-dx * 0.0032, dy * 0.012);
      }
    });
    const release = (e) => {
      if (drag && drag.far <= 5 && e.type === "pointerup") {
        const item = pick(e);
        if (item) this.hooks.onPickClassic(item);
      }
      drag = null;
      this.canvas.classList.remove("dragging");
    };
    this.canvas.addEventListener("pointerup", release);
    this.canvas.addEventListener("pointercancel", release);
    this.canvas.addEventListener("pointerleave", (e) => hover(null, e));
    addEventListener("wheel", (e) => {
      if (this.reading) return;
      const unit = e.deltaMode === 1 ? 24 : 1;
      if (this.mode === "home") {
        const climb = -e.deltaY * unit * 0.004 || 0;
        this.explore(climb * 0.12 + e.deltaX * unit * 0.0015, climb);
      } else {
        this.explore((e.deltaY + e.deltaX) * unit * 0.0016, 0);
      }
    }, { passive: true });
  }

  explore(turn, climb) {
    if (this.reading) return;
    this.view.yaw.target += turn;
    if (this.mode === "home") {
      this.view.y.target = clamp(this.view.y.target + climb, -7, 7);
    } else {
      this.clampArc();
      this.hooks.onExplore();
    }
    this.wake();
  }

  eye(yaw, y, back) {
    return new THREE.Vector3(-Math.sin(yaw) * back, y, Math.cos(yaw) * back);
  }

  // -- Drawing ---------------------------------------------------------------
  resize() {
    this.width = innerWidth;
    this.height = innerHeight;
    this.renderer.setPixelRatio(this.quality);
    this.renderer.setSize(this.width, this.height, false);
    this.camera.aspect = this.width / this.height;
    this.camera.updateProjectionMatrix();
    if (this.books.size && this.order?.length) {
      this.arrange(this.order.map((k) => this.books.get(k).info));
      this.clampArc();
    }
    if (this.reading) this.placeReading();
    this.wake();
  }

  // Frames are drawn only while something moves, so an idle library uses no power.
  wake() {
    if (this.frame || document.hidden) return;
    this.last = performance.now();
    this.frame = requestAnimationFrame((t) => this.draw(t));
  }

  draw(now) {
    this.frame = 0;
    const raw = (now - this.last) / 1000;
    this.last = now;
    // On slow frames take several small steps, so movement keeps its speed.
    let left = clamp(raw, 0.001, 0.3);
    let moving = false;
    while (left > 0) {
      const dt = Math.min(left, 1 / 40);
      left -= dt;
      moving = this.advance(dt);
    }
    this.renderer.render(this.scene, this.camera);
    this.hooks.onFrame(!moving);

    // Lower the resolution on computers that can't keep up.
    this.slow = raw > 0.026 && raw < 0.3 ? this.slow + 1 : Math.max(0, this.slow - 1);
    if (this.slow > 24 && this.quality > 0.75) {
      this.quality = Math.max(0.75, this.quality * 0.75);
      this.slow = 0;
      this.renderer.setPixelRatio(this.quality);
      this.renderer.setSize(this.width, this.height, false);
      moving = true;
    }
    if (moving) this.frame = requestAnimationFrame((t) => this.draw(t));
  }

  advance(dt) {
    let moving = false;
    for (const s of Object.values(this.view)) moving = s.step(dt) || moving;
    this.camera.position.copy(this.eye(this.view.yaw.value, this.view.y.value, this.view.back.value));
    this.camera.rotation.set(this.view.pitch.value, -this.view.yaw.value, 0);
    this.camera.updateMatrixWorld();
    this.scene.fog.near = this.view.near.value;
    this.scene.fog.far = this.view.far.value;

    for (const c of this.classics) {
      if (c.slide.step(dt)) {
        moving = true;
        c.group.position.copy(c.home).addScaledVector(c.inward, c.slide.value);
      }
      if (c.ghost.step(dt)) {
        moving = true;
        for (const m of [c.front, c.cloth]) {
          m.opacity = c.ghost.value;
          m.transparent = c.ghost.value < 0.999;
        }
      }
    }
    for (const b of this.books.values()) moving = b.step(dt) || moving;
    this.leaving = this.leaving.filter((b) => {
      const going = b.step(dt) && b.group.position.distanceTo(b.goal.position) + b.open.value > 0.02;
      if (going && (b.classic || b.group.scale.x > 0.03)) return (moving = true);
      b.onArrive?.();
      b.dispose();
      return false;
    });
    const r = this.reading;
    if (r) {
      if (r.classic) moving = r.step(dt) || moving;
      if (r.openAfter !== undefined) {
        r.openAfter -= dt;
        moving = true;
        if (r.openAfter <= 0) {
          r.openAfter = undefined;
          r.open.target = 1;
        }
      }
    }
    return moving;
  }
}
