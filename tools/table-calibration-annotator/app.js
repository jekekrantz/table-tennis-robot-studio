"use strict";

const canvas = document.querySelector("#canvas");
const viewport = document.querySelector("#viewport");
const ctx = canvas.getContext("2d");
const annotationCore = window.TableAnnotationCore;

const elements = {
  filename: document.querySelector("#filename"),
  counter: document.querySelector("#counter"),
  previous: document.querySelector("#previous"),
  next: document.querySelector("#next"),
  saveState: document.querySelector("#saveState"),
  zoomReadout: document.querySelector("#zoomReadout"),
  showProposed: document.querySelector("#showProposed"),
  showAnnotation: document.querySelector("#showAnnotation"),
  showRefit: document.querySelector("#showRefit"),
  showGlobalRefit: document.querySelector("#showGlobalRefit"),
  showHandles: document.querySelector("#showHandles"),
  reliabilityList: document.querySelector("#reliabilityList"),
  reliabilitySummary: document.querySelector("#reliabilitySummary"),
  resetReliability: document.querySelector("#resetReliability"),
  resetNoise: document.querySelector("#resetNoise"),
  runName: document.querySelector("#runName"),
  newRun: document.querySelector("#newRun"),
  undo: document.querySelector("#undo"),
  redo: document.querySelector("#redo"),
  refit: document.querySelector("#refit"),
  refitAll: document.querySelector("#refitAll"),
  review: document.querySelector("#review"),
  reset: document.querySelector("#reset"),
  reviewState: document.querySelector("#reviewState"),
  frameMetrics: document.querySelector("#frameMetrics"),
  globalMetrics: document.querySelector("#globalMetrics"),
  overallMetrics: document.querySelector("#overallMetrics"),
  toast: document.querySelector("#toast"),
};

const groupOrder = ["outer", "inner", "doubles", "seam"];
const groupColours = {
  outer: "#4ad7ff",
  inner: "#ffd35a",
  doubles: "#ff76c8",
  seam: "#7ee29a",
};
const lineDefinitions = [
  ...[0, 1, 2, 3].map((index) => ({ target: `outer:${index}`, label: `Outer edge ${index + 1}`, group: "outer" })),
  ...[0, 1, 2, 3].map((index) => ({ target: `inner:${index}`, label: `Inner edge ${index + 1}`, group: "inner" })),
  { target: "doubles:0", label: "Doubles centre", group: "doubles" },
  { target: "seam:0", label: "Table seam", group: "seam" },
];

const state = {
  manifest: null,
  index: 0,
  frame: null,
  image: null,
  points: null,
  initialPoints: null,
  lineControls: null,
  lineReliability: null,
  lineControlNoisePx: null,
  lineControlNoiseSet: null,
  refit: null,
  globalRefit: null,
  reviewed: false,
  dirty: false,
  saving: false,
  savePromise: null,
  editVersion: 0,
  zoom: 1,
  pan: { x: 0, y: 0 },
  dragging: null,
  noiseDragging: null,
  panning: null,
  spaceDown: false,
  loadToken: 0,
  histories: new Map(),
};

function deepCopy(value) { return JSON.parse(JSON.stringify(value)); }
function clamp(value, low, high) { return Math.max(low, Math.min(high, value)); }

function setStatus(label, mode = "saved") {
  elements.saveState.dataset.state = mode;
  elements.saveState.lastElementChild.textContent = label;
}

let toastTimer = null;
function toast(message, mode = "info") {
  elements.toast.textContent = message;
  elements.toast.dataset.mode = mode;
  elements.toast.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => elements.toast.classList.remove("visible"), 2600);
}

async function fetchJson(url, options = {}) {
  const response = await fetch(url, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || `${response.status} ${response.statusText}`);
  return payload;
}

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error(`Could not load ${url}`));
    image.src = `${url}?v=${Date.now()}`;
  });
}

function canvasSize() { return { width: canvas.clientWidth, height: canvas.clientHeight }; }

function fitScale() {
  if (!state.image) return 1;
  const size = canvasSize();
  return Math.min(size.width / state.image.naturalWidth, size.height / state.image.naturalHeight);
}

function transform() {
  const size = canvasSize();
  const scale = fitScale() * state.zoom;
  const width = state.image ? state.image.naturalWidth : 0;
  const height = state.image ? state.image.naturalHeight : 0;
  return {
    scale,
    x: (size.width - width * scale) / 2 + state.pan.x,
    y: (size.height - height * scale) / 2 + state.pan.y,
  };
}

function imageToScreen(point) {
  const view = transform();
  return [view.x + point[0] * view.scale, view.y + point[1] * view.scale];
}

function screenToImage(point) {
  const view = transform();
  return [(point[0] - view.x) / view.scale, (point[1] - view.y) / view.scale];
}

function eventPoint(event) {
  const rect = canvas.getBoundingClientRect();
  return [event.clientX - rect.left, event.clientY - rect.top];
}

function resizeCanvas() {
  const rect = canvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(1, Math.round(rect.width * ratio));
  const height = Math.max(1, Math.round(rect.height * ratio));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  draw();
}

function drawPolyline(points, colour, width, dash = [], closed = false, alpha = 1) {
  if (!points?.length) return;
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.strokeStyle = colour;
  ctx.lineWidth = width;
  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  ctx.setLineDash(dash);
  ctx.beginPath();
  let connected = false;
  points.forEach((point) => {
    if (!point) {
      connected = false;
      return;
    }
    const screen = imageToScreen(point);
    if (connected) ctx.lineTo(screen[0], screen[1]);
    else ctx.moveTo(screen[0], screen[1]);
    connected = true;
  });
  if (closed) ctx.closePath();
  ctx.stroke();
  ctx.restore();
}

function drawGeometry(geometry, colour, width, dash, alpha) {
  if (!geometry) return;
  groupOrder.forEach((group) => {
    (geometry[group] || []).forEach((line) => drawPolyline(line, colour, width, dash, false, alpha));
  });
}

function drawHandle(point, colour, active, reliable = true, isSet = true) {
  const screen = imageToScreen(point);
  ctx.save();
  ctx.beginPath();
  ctx.arc(screen[0], screen[1], active ? 4.5 : 3.5, 0, Math.PI * 2);
  ctx.fillStyle = reliable && isSet ? colour : "#69777d";
  ctx.fill();
  ctx.lineWidth = active ? 2 : 1.25;
  ctx.strokeStyle = active ? "#ffffff" : "rgba(8, 18, 26, .9)";
  ctx.stroke();
  if (!reliable) {
    ctx.beginPath();
    ctx.moveTo(screen[0] - 2, screen[1] - 2);
    ctx.lineTo(screen[0] + 2, screen[1] + 2);
    ctx.moveTo(screen[0] + 2, screen[1] - 2);
    ctx.lineTo(screen[0] - 2, screen[1] + 2);
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#2a1719";
    ctx.stroke();
  }
  ctx.beginPath();
  ctx.arc(screen[0], screen[1], 1.1, 0, Math.PI * 2);
  ctx.fillStyle = "#ffffff";
  ctx.globalAlpha = .95;
  ctx.fill();
  ctx.restore();
}

function drawNoiseCircle(point, noisePx, colour, reliable, active, isSet) {
  const screen = imageToScreen(point);
  const radius = Math.max(10, noisePx * transform().scale);
  ctx.save();
  ctx.beginPath();
  ctx.arc(screen[0], screen[1], radius, 0, Math.PI * 2);
  ctx.fillStyle = reliable && isSet ? colour : "#829097";
  ctx.globalAlpha = active ? .22 : isSet ? .09 : .035;
  ctx.fill();
  ctx.globalAlpha = active ? .95 : .52;
  ctx.strokeStyle = reliable && isSet ? colour : "#829097";
  ctx.lineWidth = active ? 2 : 1;
  ctx.setLineDash(active ? [] : isSet ? [3, 3] : [2, 5]);
  ctx.stroke();
  if (active) {
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    ctx.font = "600 12px system-ui, sans-serif";
    ctx.fillStyle = "#ffffff";
    ctx.fillText(`σ ${noisePx.toFixed(1)} px`, screen[0] + radius + 7, screen[1] - 7);
  }
  ctx.restore();
}

function linePoints(target) {
  const [group, rawIndex] = target.split(":");
  const index = Number(rawIndex);
  if (group === "outer" || group === "inner") {
    return [state.points[group][index], state.points[group][(index + 1) % 4]];
  }
  return state.points[group];
}

function annotationPolyline(target) {
  const camera = state.frame?.overlayCamera;
  const controls = state.lineControls?.[target];
  if (!camera || !controls) return linePoints(target);
  const [group, rawIndex] = target.split(":");
  const lineIndex = Number(rawIndex);
  const proposedLine = state.frame.proposed.geometry[group]?.[
    group === "outer" || group === "inner" ? lineIndex : 0
  ];
  // A manually extended correction line is not evidence that a physically
  // invisible table edge enters the image. Respect the 3D frustum projection.
  if (!proposedLine?.some(Boolean)) return [];
  const [fx, fy, cx, cy, k1, k2, p1, p2, k3] = camera.parameters;
  function distort([x, y]) {
    const r2 = x*x + y*y;
    const radial = 1 + r2*(k1 + r2*(k2 + r2*k3));
    return [x*radial + 2*p1*x*y + p2*(r2 + 2*x*x),
      y*radial + p1*(r2 + 2*y*y) + 2*p2*x*y];
  }
  function unproject([u, v]) {
    const raw = [(u-cx)/fx, (v-cy)/fy];
    let ray = raw.slice();
    for (let i = 0; i < 15; i++) {
      const predicted = distort(ray);
      ray = ray.map((value, axis) => value + raw[axis] - predicted[axis]);
    }
    return ray;
  }
  const rayControls = Object.fromEntries(Object.entries(state.lineControls).map(([key, pair]) =>
    [key, pair.map(unproject)]));
  const index = lineIndex;
  const current = rayControls[target];
  if (!current) return [];
  let endpointPairs;
  if (group === "outer" || group === "inner") {
    const previous = rayControls[`${group}:${(index + 3) % 4}`];
    const next = rayControls[`${group}:${(index + 1) % 4}`];
    endpointPairs = [
      annotationCore.lineIntersection(previous[0], previous[1], current[0], current[1]),
      annotationCore.lineIntersection(current[0], current[1], next[0], next[1]),
    ];
  } else {
    const adjacent = group === "doubles" ? ["inner:3", "inner:1"] : ["inner:0", "inner:2"];
    endpointPairs = adjacent.map((key) => {
      const edge = rayControls[key];
      return annotationCore.lineIntersection(current[0], current[1], edge[0], edge[1]);
    });
  }
  if (endpointPairs.some((point) => !point)) return [];
  const [a, b] = current;
  const delta = b.map((value, axis) => value - a[axis]);
  const length2 = delta[0]**2 + delta[1]**2;
  if (!Number.isFinite(length2) || length2 < 1e-12) return [];
  // Intersect the finite, corrected table edge with the image frustum in
  // undistorted ray space. Pixel-space corner intersections are invalid under
  // lens distortion and can send the correction line in the wrong direction.
  const fov = camera.rayFov;
  if (!Array.isArray(fov) || fov.length < 4) return [];
  const fovExtent = fov.map((ray) =>
    ((ray[0]-a[0])*delta[0] + (ray[1]-a[1])*delta[1])/length2);
  const endpointExtent = endpointPairs.map((ray) =>
    ((ray[0]-a[0])*delta[0] + (ray[1]-a[1])*delta[1])/length2);
  const lo = Math.max(Math.min(...endpointExtent), Math.min(...fovExtent));
  const hi = Math.min(Math.max(...endpointExtent), Math.max(...fovExtent));
  if (!Number.isFinite(lo) || !Number.isFinite(hi) || lo > hi) return [];
  function insideFov([x, y]) {
    let inside = false;
    for (let i = 0, j = fov.length - 1; i < fov.length; j = i++) {
      const [xi, yi] = fov[i];
      const [xj, yj] = fov[j];
      if ((yi > y) !== (yj > y)
          && x < (xj - xi) * (y - yi) / (yj - yi) + xi) inside = !inside;
    }
    return inside;
  }
  const points = [];
  let inside = false;
  for (let i = 0; i <= 256; i++) {
    const t = lo + (hi-lo)*i/256;
    const ray = a.map((value, axis) => value + t*delta[axis]);
    const currentInside = insideFov(ray);
    if (!currentInside) {
      if (inside) points.push(null);
      inside = false;
      continue;
    }
    inside = true;
    const [x, y] = distort(ray);
    points.push([fx*x+cx, fy*y+cy]);
  }
  return points;
}

function drawAnnotationLine(definition) {
  const reliability = state.lineReliability?.[definition.target] || [true, true];
  const included = reliability.filter(Boolean).length;
  drawPolyline(
    annotationPolyline(definition.target),
    groupColours[definition.group],
    included === 0 ? 1.4 : 2.4,
    included === 2 ? [] : [6, 5],
    false,
    included === 0 ? .28 : included === 1 ? .62 : 1,
  );
}

function draw() {
  const ratio = window.devicePixelRatio || 1;
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  const size = canvasSize();
  ctx.clearRect(0, 0, size.width, size.height);
  if (!state.image || !state.frame) return;
  const view = transform();
  ctx.drawImage(state.image, view.x, view.y,
    state.image.naturalWidth * view.scale, state.image.naturalHeight * view.scale);
  if (elements.showProposed.checked) {
    drawGeometry(state.frame.proposed.geometry, "#ff9d42", 2, [8, 6], 0.92);
  }
  if (elements.showRefit.checked && state.refit?.geometry) {
    drawGeometry(state.refit.geometry, "#6dff97", 2.5, [], 0.95);
  }
  if (elements.showGlobalRefit.checked && state.globalRefit?.geometry) {
    drawGeometry(state.globalRefit.geometry, "#b69cff", 2.5, [3, 3], 0.98);
  }
  if (elements.showAnnotation.checked && state.points) {
    lineDefinitions.forEach(drawAnnotationLine);
    if (elements.showHandles.checked) {
      Object.entries(state.lineControls || {}).forEach(([target, pair]) => {
        const group = target.split(":")[0];
        pair.forEach((point, index) => {
          const active = (state.dragging?.target === target && state.dragging?.index === index)
            || (state.noiseDragging?.target === target && state.noiseDragging?.index === index);
          drawNoiseCircle(
            point,
            state.lineControlNoisePx?.[target]?.[index] ?? 4,
            groupColours[group],
            state.lineReliability?.[target]?.[index] !== false,
            state.noiseDragging?.target === target && state.noiseDragging?.index === index,
            state.lineControlNoiseSet?.[target]?.[index] === true,
          );
          drawHandle(
            point, groupColours[group], active,
            state.lineReliability?.[target]?.[index] !== false,
            state.lineControlNoiseSet?.[target]?.[index] === true,
          );
        });
      });
    }
  }
  elements.zoomReadout.textContent = `${Math.round(state.zoom * 100)}%`;
}

function resetView() {
  state.zoom = 1;
  state.pan = { x: 0, y: 0 };
  draw();
}

function hitHandle(screenPoint) {
  if (!state.lineControls || !elements.showAnnotation.checked || !elements.showHandles.checked) return null;
  let best = null;
  Object.entries(state.lineControls).forEach(([target, pair]) => pair.forEach((point, index) => {
    const screen = imageToScreen(point);
    const distance = Math.hypot(screen[0] - screenPoint[0], screen[1] - screenPoint[1]);
    if (distance <= 13 && (!best || distance < best.distance)) best = { target, index, distance };
  }));
  return best;
}

function hitNoiseCircle(screenPoint) {
  if (!state.lineControls || !elements.showAnnotation.checked || !elements.showHandles.checked) return null;
  const scale = transform().scale;
  let best = null;
  Object.entries(state.lineControls).forEach(([target, pair]) => pair.forEach((point, index) => {
    const centre = imageToScreen(point);
    const radius = Math.max(10, (state.lineControlNoisePx?.[target]?.[index] ?? 4) * scale);
    const radialDistance = Math.hypot(
      centre[0] - screenPoint[0], centre[1] - screenPoint[1]);
    const distance = Math.abs(radialDistance - radius);
    if (distance <= 6 && (!best || distance < best.distance)) {
      best = { target, index, distance };
    }
  }));
  return best;
}

function hitLine(screenPoint) {
  if (!state.points || !elements.showAnnotation.checked) return null;
  let best = null;
  lineDefinitions.forEach((definition) => {
    const points = annotationPolyline(definition.target);
    let distance = Infinity;
    for (let i = 1; i < points.length; i++) {
      if (points[i-1] && points[i]) {
        distance = Math.min(distance, annotationCore.pointSegmentDistance(
          screenPoint, imageToScreen(points[i-1]), imageToScreen(points[i])));
      }
    }
    if (distance <= 12 && (!best || distance < best.distance)) {
      best = { target: definition.target, distance };
    }
  });
  return best;
}

async function excludeReliability(target, index = null) {
  if (!state.lineReliability?.[target]) return;
  const before = annotationSnapshot();
  if (index === null) {
    if (state.lineReliability[target].every((included) => !included)) {
      toast("Line is already marked unreliable");
      return;
    }
    state.lineReliability[target] = [false, false];
  } else {
    if (!state.lineReliability[target][index]) {
      toast("Control is already marked unreliable");
      return;
    }
    state.lineReliability[target][index] = false;
  }
  commitHistory(before);
  markDirty();
  renderReliability();
  draw();
  await saveAnnotation();
  toast(index === null ? "Line marked unreliable" : `Control P${index + 1} marked unreliable`);
}

function initializeControls() {
  if (!state.points || !state.image) return;
  state.lineControls = annotationCore.initializeLineControls(
    state.points, state.image.naturalWidth, state.image.naturalHeight);
  if (state.frame.originalStill) Object.assign(state.lineControls, controlsFromGeometry(state.frame.proposed.geometry));
}

function restoreStoredControls(value) {
  if (!value || typeof value !== "object") return false;
  const keys = [
    "outer:0", "outer:1", "outer:2", "outer:3",
    "inner:0", "inner:1", "inner:2", "inner:3",
    "doubles:0", "seam:0",
  ];
  const valid = keys.every((key) => Array.isArray(value[key]) && value[key].length === 2
    && value[key].every((point) => Array.isArray(point) && point.length === 2
      && point.every(Number.isFinite)));
  if (valid) state.lineControls = deepCopy(value);
  return valid;
}

function defaultReliability() {
  return Object.fromEntries(lineDefinitions.map(({ target }) => [target, [true, true]]));
}

function defaultControlNoise() {
  return Object.fromEntries(lineDefinitions.map(({ target }) => [target, [4, 4]]));
}

function defaultControlNoiseSet() {
  return Object.fromEntries(lineDefinitions.map(({ target }) => [target, [false, false]]));
}

function restoreStoredReliability(value) {
  const valid = value && typeof value === "object" && lineDefinitions.every(({ target }) =>
    Array.isArray(value[target]) && value[target].length === 2
    && value[target].every((included) => typeof included === "boolean"));
  state.lineReliability = valid ? deepCopy(value) : defaultReliability();
}

function restoreStoredControlNoise(value) {
  const valid = value && typeof value === "object" && lineDefinitions.every(({ target }) =>
    Array.isArray(value[target]) && value[target].length === 2
    && value[target].every((noise) => Number.isFinite(noise) && noise <= 1000));
  state.lineControlNoisePx = valid
    ? Object.fromEntries(lineDefinitions.map(({ target }) => [
      target, value[target].map((noise) => Math.max(1, noise)),
    ]))
    : defaultControlNoise();
}

function restoreStoredControlNoiseSet(value) {
  const valid = value && typeof value === "object" && lineDefinitions.every(({ target }) =>
    Array.isArray(value[target]) && value[target].length === 2
    && value[target].every((isSet) => typeof isSet === "boolean"));
  state.lineControlNoiseSet = valid ? deepCopy(value) : defaultControlNoiseSet();
}

function controlsFromGeometry(geometry) {
  if (!geometry || !state.frame) return null;
  const [width, height] = state.frame.imageSize;
  const controls = {};
  for (const definition of lineDefinitions) {
    const [group, rawIndex] = definition.target.split(":");
    const index = Number(rawIndex);
    const polyline = geometry[group]?.[group === "outer" || group === "inner" ? index : 0];
    if (!polyline?.length) continue;
    if (state.frame.originalStill) {
      const visible = polyline.filter((point) => point && point[0] >= 0 && point[1] >= 0
        && point[0] < width && point[1] < height);
      if (visible.length >= 2) {
        controls[definition.target] = [.25, .75].map(t => visible[Math.round(t * (visible.length - 1))]);
        continue;
      }
    }
    const finite = polyline.filter(Boolean);
    if (!finite.length) continue;
    const segment = [finite[0], finite[finite.length - 1]];
    const visible = annotationCore.clipSegmentToImage(
      segment[0], segment[1], width, height);
    const source = visible || segment;
    controls[definition.target] = [
      [source[0][0] * .75 + source[1][0] * .25, source[0][1] * .75 + source[1][1] * .25],
      [source[0][0] * .25 + source[1][0] * .75, source[0][1] * .25 + source[1][1] * .75],
    ];
  }
  return controls;
}

function applyUnsetControlDefaults(geometry) {
  const defaults = controlsFromGeometry(geometry);
  if (!defaults || !state.lineControls || !state.lineControlNoiseSet) return;
  lineDefinitions.forEach(({ target }) => {
    for (let index = 0; index < 2; index += 1) {
      if (defaults[target] && !state.lineControlNoiseSet[target][index]) {
        state.lineControls[target][index] = defaults[target][index].slice();
      }
    }
  });
  const derived = annotationCore.derivePointsFromLineControls(state.lineControls);
  if (derived.ok) state.points = derived.points;
}

function annotationSnapshot() {
  return {
    points: deepCopy(state.points),
    lineControls: deepCopy(state.lineControls),
    lineReliability: deepCopy(state.lineReliability),
    lineControlNoisePx: deepCopy(state.lineControlNoisePx),
    lineControlNoiseSet: deepCopy(state.lineControlNoiseSet),
  };
}

function restoreAnnotationSnapshot(snapshot) {
  if (snapshot?.points && snapshot?.lineControls && snapshot?.lineReliability) {
    state.points = deepCopy(snapshot.points);
    state.lineControls = deepCopy(snapshot.lineControls);
    state.lineReliability = deepCopy(snapshot.lineReliability);
    state.lineControlNoisePx = deepCopy(snapshot.lineControlNoisePx || defaultControlNoise());
    state.lineControlNoiseSet = deepCopy(
      snapshot.lineControlNoiseSet || defaultControlNoiseSet());
  } else {
    state.points = deepCopy(snapshot);
    state.lineReliability = defaultReliability();
    state.lineControlNoisePx = defaultControlNoise();
    state.lineControlNoiseSet = defaultControlNoiseSet();
    initializeControls();
  }
  renderReliability();
}

function renderReliability() {
  if (!state.lineReliability) return;
  elements.reliabilityList.replaceChildren();
  let includedCount = 0;
  lineDefinitions.forEach((definition) => {
    const values = state.lineReliability[definition.target];
    const setValues = state.lineControlNoiseSet?.[definition.target] || [false, false];
    includedCount += values.filter((included, index) => included && setValues[index]).length;
    const row = document.createElement("div");
    row.className = "reliability-row";

    const label = document.createElement("label");
    label.className = "reliability-line";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = values.every(Boolean);
    checkbox.indeterminate = values.some(Boolean) && !values.every(Boolean);
    const swatch = document.createElement("span");
    swatch.className = `handle-dot ${definition.group}`;
    const text = document.createElement("span");
    text.textContent = definition.label;
    label.append(checkbox, swatch, text);
    checkbox.addEventListener("change", () => {
      const before = annotationSnapshot();
      state.lineReliability[definition.target] = [checkbox.checked, checkbox.checked];
      commitHistory(before);
      markDirty();
      renderReliability();
      draw();
      saveAnnotation();
    });
    row.append(label);

    values.forEach((included, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `reliability-point${included ? "" : " unreliable"}`;
      const noise = state.lineControlNoisePx?.[definition.target]?.[index] ?? 4;
      const isSet = setValues[index];
      button.textContent = isSet ? `P${index + 1} · ${noise.toFixed(1)}px` : `P${index + 1} · OFF`;
      button.classList.toggle("unset", !isSet);
      button.title = included
        ? `Exclude point ${index + 1}; Ctrl-drag its covariance ring to change its noise`
        : `Include point ${index + 1}`;
      button.addEventListener("click", () => {
        const before = annotationSnapshot();
        state.lineReliability[definition.target][index] = !included;
        commitHistory(before);
        markDirty();
        renderReliability();
        draw();
        saveAnnotation();
      });
      row.append(button);
    });
    elements.reliabilityList.append(row);
  });
  elements.reliabilitySummary.textContent = `${includedCount} / 20 active`;
  elements.reliabilitySummary.style.color = includedCount < 8 ? "var(--red)" : "var(--accent)";
}

function frameHistory() {
  const name = state.frame?.name;
  if (!name) return { undo: [], redo: [] };
  if (!state.histories.has(name)) state.histories.set(name, { undo: [], redo: [] });
  return state.histories.get(name);
}

function updateHistoryButtons() {
  const history = frameHistory();
  elements.undo.disabled = history.undo.length === 0;
  elements.redo.disabled = history.redo.length === 0;
}

function commitHistory(before) {
  const history = frameHistory();
  if (!annotationCore.commitHistory(history, before, annotationSnapshot())) return false;
  updateHistoryButtons();
  return true;
}

async function undoEdit() {
  const history = frameHistory();
  const result = annotationCore.undoHistory(history, annotationSnapshot());
  if (!result.changed) return;
  restoreAnnotationSnapshot(result.points);
  markDirty();
  updateHistoryButtons();
  draw();
  await saveAnnotation();
  toast("Annotation edit undone");
}

async function redoEdit() {
  const history = frameHistory();
  const result = annotationCore.redoHistory(history, annotationSnapshot());
  if (!result.changed) return;
  restoreAnnotationSnapshot(result.points);
  markDirty();
  updateHistoryButtons();
  draw();
  await saveAnnotation();
  toast("Annotation edit redone");
}

function markDirty() {
  state.editVersion += 1;
  state.dirty = true;
  setStatus("Annotation changed — refit not run", "dirty");
  state.refit = null;
  if (state.globalRefit?.summary) state.globalRefit.summary.stale = true;
  renderFrameMetrics(null, true);
  renderGlobalMetrics(state.globalRefit, true);
}

async function saveAnnotation() {
  if (state.saving) {
    await state.savePromise;
    if (state.dirty) return saveAnnotation();
    return;
  }
  if (!state.dirty || !state.frame) return;
  const name = state.frame.name;
  const points = deepCopy(state.points);
  const lineControls = deepCopy(state.lineControls);
  const lineReliability = deepCopy(state.lineReliability);
  const lineControlNoisePx = deepCopy(state.lineControlNoisePx);
  const lineControlNoiseSet = deepCopy(state.lineControlNoiseSet);
  const reviewed = state.reviewed;
  const editVersion = state.editVersion;
  state.saving = true;
  setStatus("Saving…", "loading");
  state.savePromise = fetchJson("/api/annotations", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name, points, lineControls, lineReliability, lineControlNoisePx,
      lineControlNoiseSet, reviewed,
    }),
  });
  try {
    const response = await state.savePromise;
    if (state.frame?.name === name && state.editVersion === editVersion) {
      state.dirty = false;
      setStatus("Saved", "saved");
    }
    renderOverallMetrics(response.overall);
  } catch (error) {
    setStatus("Save failed", "error");
    toast(error.message, "error");
    throw error;
  } finally {
    state.saving = false;
    state.savePromise = null;
  }
  if (state.dirty && state.frame?.name === name) return saveAnnotation();
}

function metric(label, value, unit = "") {
  return `<div><span>${label}</span><strong>${value}${unit}</strong></div>`;
}
function fixed(value, digits = 2) { return Number.isFinite(value) ? value.toFixed(digits) : "—"; }

function renderFrameMetrics(metrics, stale = false) {
  if (!metrics) {
    elements.frameMetrics.className = "metrics empty";
    elements.frameMetrics.textContent = stale
      ? "Annotation changed. Press R or Update extrinsic calibration to recompute."
      : "Adjust the annotation, then request an extrinsic recalculation.";
    return;
  }
  const lineFit = metrics.fitMode === "line_controls";
  elements.frameMetrics.className = "metrics";
  elements.frameMetrics.innerHTML = [
    metric(lineFit ? "Before control RMS" : "Proposed RMS", fixed(metrics.beforeRmsPx), " px"),
    metric(lineFit ? "After control RMS" : "Refitted RMS", fixed(metrics.afterRmsPx), " px"),
    metric(lineFit ? "Maximum control error" : "Refitted maximum", fixed(metrics.afterMaxPx), " px"),
    metric("Camera-centre change", fixed(metrics.cameraCentreDeltaCm), " cm"),
    metric("Rotation change", fixed(metrics.rotationDeltaDeg, 3), "°"),
    metric(lineFit ? "Reliable controls" : "Ground-truth points", metrics.pointCount),
    ...(lineFit ? [metric("Inactive controls", metrics.excludedControlCount ?? 0)] : []),
    ...(lineFit ? [metric("Unset controls", metrics.unsetControlCount ?? 0)] : []),
    ...(lineFit ? [metric("Weighted RMS", fixed(metrics.afterWeightedRmsSigma), " σ")] : []),
    ...(lineFit ? [metric("Mean annotation noise", fixed(metrics.meanControlNoisePx), " px")] : []),
  ].join("");
}

function renderGlobalMetrics(globalRefit, stale = false) {
  const summary = globalRefit?.summary;
  const frameMetrics = globalRefit?.metrics;
  if (!summary) {
    elements.globalMetrics.className = "metrics empty";
    elements.globalMetrics.textContent = stale
      ? "Annotation changed. Run the all-image refit again when ready."
      : "Refit all annotated images to estimate one shared table-to-SfM transform.";
    return;
  }
  elements.globalMetrics.className = "metrics";
  elements.globalMetrics.innerHTML = [
    metric("Status", summary.stale || stale ? "Stale" : "Current"),
    metric("Annotated frames", summary.frameCount),
    metric("All-image RMS", fixed(summary.afterRmsPx), " px"),
    metric("All-image weighted RMS", fixed(summary.afterWeightedRmsSigma), " σ"),
    metric("Current-image RMS", fixed(frameMetrics?.afterRmsPx), " px"),
    metric("Current-image weighted RMS", fixed(frameMetrics?.afterWeightedRmsSigma), " σ"),
    metric("SfM scale", fixed(summary.worldUnitsPerMetre, 5), " units/m"),
  ].join("");
}

function renderOverallMetrics(metrics) {
  if (!metrics || !metrics.reviewedFrames) {
    elements.overallMetrics.className = "metrics empty";
    elements.overallMetrics.textContent = `0 / ${metrics?.totalFrames || state.manifest?.images.length || 0} reviewed frames`;
    return;
  }
  elements.overallMetrics.className = "metrics";
  elements.overallMetrics.innerHTML = [
    metric("Reviewed", `${metrics.reviewedFrames} / ${metrics.totalFrames}`),
    metric("Proposed median RMS", fixed(metrics.beforeRmsMedianPx), " px"),
    metric("Refitted median RMS", fixed(metrics.afterRmsMedianPx), " px"),
    metric("Median centre change", fixed(metrics.cameraCentreDeltaMedianCm), " cm"),
    metric("Median rotation change", fixed(metrics.rotationDeltaMedianDeg, 3), "°"),
  ].join("");
}

function renderReviewState() {
  elements.reviewState.textContent = state.reviewed ? "Reviewed ground truth" : "Not reviewed";
  elements.reviewState.dataset.reviewed = String(state.reviewed);
  elements.review.textContent = state.reviewed ? "Unmark reviewed (M)" : "Mark reviewed (M)";
}

function renderRunState() {
  elements.runName.textContent = state.manifest?.runLabel || "Legacy annotation run";
  elements.runName.title = state.manifest?.runId || "legacy-run";
}

async function startNewRun() {
  await saveAnnotation();
  const label = window.prompt("Name the new annotation run:", "Annotation run");
  if (label === null) return;
  if (!window.confirm(
    "Archive the current annotations and start a fresh run? This clears the active editor after the archive is written."
  )) return;
  elements.newRun.disabled = true;
  setStatus("Archiving annotation run…", "loading");
  try {
    const result = await fetchJson("/api/new-run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ label: label.trim() || "Annotation run" }),
    });
    state.manifest = result.manifest;
    state.histories.clear();
    renderRunState();
    await loadFrame(state.index);
    console.info("Archived annotation run", result.archive);
    toast(`Previous run archived as ${result.archive}`);
  } catch (error) {
    setStatus("Could not start new run", "error");
    toast(error.message, "error");
  } finally {
    elements.newRun.disabled = false;
  }
}

async function loadFrame(index) {
  if (!state.manifest) return;
  await saveAnnotation().catch(() => {});
  const images = state.manifest.images;
  state.index = clamp(index, 0, images.length - 1);
  const name = images[state.index];
  const token = ++state.loadToken;
  setStatus("Loading image…", "loading");
  elements.filename.textContent = name;
  elements.counter.textContent = `${state.index + 1} / ${images.length}`;
  elements.previous.disabled = state.index === 0;
  elements.next.disabled = state.index === images.length - 1;
  try {
    const frame = await fetchJson(`/api/frame/${encodeURIComponent(name)}`);
    const image = await loadImage(frame.imageUrl);
    if (token !== state.loadToken) return;
    state.frame = frame;
    state.image = image;
    const divisor = greatestCommonDivisor(image.naturalWidth, image.naturalHeight);
    const aspect = `${image.naturalWidth / divisor}:${image.naturalHeight / divisor}`;
    elements.counter.textContent = `${state.index + 1} / ${images.length} · ${image.naturalWidth}×${image.naturalHeight} · ${aspect} full frame`;
    state.points = deepCopy(frame.annotation?.points || frame.proposed.handles);
    state.initialPoints = deepCopy(frame.proposed.handles);
    if (!restoreStoredControls(frame.annotation?.lineControls)) initializeControls();
    restoreStoredReliability(frame.annotation?.lineReliability);
    restoreStoredControlNoise(frame.annotation?.lineControlNoisePx);
    restoreStoredControlNoiseSet(frame.annotation?.lineControlNoiseSet);
    state.refit = frame.refit || null;
    state.globalRefit = frame.globalRefit || (
      frame.globalSummary ? { summary: frame.globalSummary, metrics: null } : null
    );
    applyUnsetControlDefaults(frame.globalRefit?.geometry || frame.proposed.geometry);
    state.reviewed = Boolean(frame.annotation?.reviewed);
    state.dirty = false;
    state.editVersion = 0;
    renderReliability();
    updateHistoryButtons();
    renderReviewState();
    renderFrameMetrics(frame.refit?.metrics || null);
    renderGlobalMetrics(state.globalRefit);
    resetView();
    setStatus(frame.annotation ? "Saved annotation" : "Showing proposed estimate", "saved");
  } catch (error) {
    setStatus("Load failed", "error");
    toast(error.message, "error");
  }
}

async function refitPose() {
  if (!state.frame || !state.points) return;
  elements.refit.disabled = true;
  setStatus("Refitting extrinsic…", "loading");
  try {
    const result = await fetchJson("/api/refit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: state.frame.name,
        points: state.points,
        lineControls: state.lineControls,
        lineReliability: state.lineReliability,
        lineControlNoisePx: state.lineControlNoisePx,
        lineControlNoiseSet: state.lineControlNoiseSet,
        reviewed: state.reviewed,
      }),
    });
    state.refit = result;
    state.dirty = false;
    elements.showRefit.checked = true;
    renderFrameMetrics(result.metrics);
    renderOverallMetrics(result.overall);
    setStatus("Extrinsic refit saved", "saved");
    console.info("Calibration fit against ground truth", state.frame.name, result.metrics);
    toast(`Refitted RMS: ${fixed(result.metrics.afterRmsPx)} px`);
    draw();
  } catch (error) {
    setStatus("Refit failed", "error");
    toast(error.message, "error");
  } finally {
    elements.refit.disabled = false;
  }
}

async function refitAllAnnotated() {
  if (!state.frame) return;
  elements.refitAll.disabled = true;
  setStatus("Jointly refitting annotated images…", "loading");
  try {
    await saveAnnotation();
    const result = await fetchJson("/api/refit-all", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const refreshed = await fetchJson(
      `/api/frame/${encodeURIComponent(state.frame.name)}`);
    state.globalRefit = refreshed.globalRefit || {
      summary: result.summary, metrics: null,
    };
    applyUnsetControlDefaults(refreshed.globalRefit?.geometry || refreshed.proposed.geometry);
    renderReliability();
    elements.showGlobalRefit.checked = true;
    renderGlobalMetrics(state.globalRefit);
    setStatus("All-image joint fit saved", "saved");
    console.info("All-image SfM-constrained ground-truth fit", result.summary);
    toast(`${result.summary.frameCount} images jointly fit: ${fixed(result.summary.afterRmsPx)} px RMS`);
    draw();
  } catch (error) {
    setStatus("All-image refit failed", "error");
    toast(error.message, "error");
  } finally {
    elements.refitAll.disabled = false;
  }
}

async function toggleReviewed() {
  if (!state.frame) return;
  state.reviewed = !state.reviewed;
  state.editVersion += 1;
  state.dirty = true;
  renderReviewState();
  await saveAnnotation();
  toast(state.reviewed ? "Frame marked reviewed" : "Frame removed from reviewed set");
}

async function resetFrame() {
  if (!state.frame) return;
  const before = annotationSnapshot();
  state.points = deepCopy(state.initialPoints);
  initializeControls();
  state.lineReliability = defaultReliability();
  state.lineControlNoisePx = defaultControlNoise();
  state.lineControlNoiseSet = defaultControlNoiseSet();
  state.refit = null;
  commitHistory(before);
  markDirty();
  renderReliability();
  draw();
  await saveAnnotation();
  toast("Correction reset to proposed estimate");
}

async function resetReliability() {
  if (!state.frame) return;
  const before = annotationSnapshot();
  state.lineReliability = defaultReliability();
  if (!commitHistory(before)) return;
  markDirty();
  renderReliability();
  draw();
  await saveAnnotation();
  toast("All line controls marked reliable");
}

async function resetControlNoise() {
  if (!state.frame) return;
  const before = annotationSnapshot();
  state.lineControlNoisePx = defaultControlNoise();
  state.lineControlNoiseSet = defaultControlNoiseSet();
  if (!commitHistory(before)) return;
  markDirty();
  renderReliability();
  draw();
  await saveAnnotation();
  toast("All control covariance cleared");
}

canvas.addEventListener("pointerdown", (event) => {
  canvas.focus();
  const point = eventPoint(event);
  if (event.button === 1 || state.spaceDown) {
    state.panning = { pointerId: event.pointerId, point, pan: { ...state.pan } };
    canvas.classList.add("panning");
    canvas.setPointerCapture(event.pointerId);
    event.preventDefault();
    return;
  }
  if (event.button !== 0) return;
  const centreHit = hitHandle(point);
  const circleHit = hitNoiseCircle(point);
  const onCentreMarker = centreHit && centreHit.distance <= 8;
  const noiseHit = (event.ctrlKey || event.metaKey) && (centreHit || circleHit);
  if (noiseHit) {
      state.noiseDragging = {
        ...noiseHit,
        pointerId: event.pointerId,
        before: annotationSnapshot(),
      };
      canvas.classList.add("noise-dragging");
      canvas.setPointerCapture(event.pointerId);
      draw();
      event.preventDefault();
      return;
  }
  if (onCentreMarker) {
    state.dragging = { ...centreHit, pointerId: event.pointerId, before: annotationSnapshot() };
    canvas.classList.add("dragging");
    canvas.setPointerCapture(event.pointerId);
    draw();
    event.preventDefault();
    return;
  }
  state.panning = { pointerId: event.pointerId, point, pan: { ...state.pan } };
  canvas.classList.add("panning");
  canvas.setPointerCapture(event.pointerId);
  event.preventDefault();
});

canvas.addEventListener("pointermove", (event) => {
  const point = eventPoint(event);
  if (state.panning?.pointerId === event.pointerId) {
    state.pan.x = state.panning.pan.x + point[0] - state.panning.point[0];
    state.pan.y = state.panning.pan.y + point[1] - state.panning.point[1];
    draw();
    return;
  }
  if (state.noiseDragging?.pointerId === event.pointerId) {
    const imagePoint = screenToImage(point);
    const centre = state.lineControls[state.noiseDragging.target][state.noiseDragging.index];
    state.lineControlNoisePx[state.noiseDragging.target][state.noiseDragging.index] = clamp(
      Math.hypot(imagePoint[0] - centre[0], imagePoint[1] - centre[1]), 1, 1000);
    state.lineControlNoiseSet[state.noiseDragging.target][state.noiseDragging.index] = true;
    markDirty();
    draw();
    return;
  }
  if (state.dragging?.pointerId === event.pointerId) {
    const imagePoint = screenToImage(point);
    const result = annotationCore.moveLineControl(
      state.lineControls, state.dragging.target, state.dragging.index, imagePoint);
    if (result.ok) {
      state.lineControls = result.controls;
      state.points = result.points;
      markDirty();
      draw();
    }
    return;
  }
  const centreHover = hitHandle(point);
  const circleHover = hitNoiseCircle(point);
  const centreMarkerHover = centreHover && centreHover.distance <= 8;
  const noiseHover = (event.ctrlKey || event.metaKey) && (circleHover || centreHover);
  canvas.classList.toggle("noise-ready", Boolean(noiseHover));
  canvas.classList.toggle("can-drag", Boolean(centreMarkerHover && !noiseHover));
});

async function finishPointer(event) {
  let shouldSave = false;
  if (state.dragging?.pointerId === event.pointerId) {
    commitHistory(state.dragging.before);
    state.dragging = null;
    canvas.classList.remove("dragging");
    shouldSave = true;
  }
  if (state.noiseDragging?.pointerId === event.pointerId) {
    commitHistory(state.noiseDragging.before);
    state.noiseDragging = null;
    canvas.classList.remove("noise-dragging");
    renderReliability();
    shouldSave = true;
  }
  if (state.panning?.pointerId === event.pointerId) {
    state.panning = null;
    canvas.classList.remove("panning");
  }
  if (canvas.hasPointerCapture(event.pointerId)) canvas.releasePointerCapture(event.pointerId);
  draw();
  if (shouldSave) await saveAnnotation();
}

canvas.addEventListener("pointerup", finishPointer);
canvas.addEventListener("pointercancel", finishPointer);
canvas.addEventListener("dblclick", (event) => {
  if (event.button !== 0 || event.ctrlKey || event.metaKey) return;
  const point = eventPoint(event);
  const control = hitHandle(point);
  if (control) {
    excludeReliability(control.target, control.index);
    event.preventDefault();
    return;
  }
  const line = hitLine(point);
  if (line) {
    excludeReliability(line.target);
    event.preventDefault();
  }
});
canvas.addEventListener("contextmenu", (event) => event.preventDefault());
canvas.addEventListener("wheel", (event) => {
  if (!state.image) return;
  event.preventDefault();
  const cursor = eventPoint(event);
  const anchoredImagePoint = screenToImage(cursor);
  state.zoom = clamp(state.zoom * Math.exp(-event.deltaY * 0.00125), 0.25, 16);
  const size = canvasSize();
  const scale = fitScale() * state.zoom;
  const baseX = (size.width - state.image.naturalWidth * scale) / 2;
  const baseY = (size.height - state.image.naturalHeight * scale) / 2;
  state.pan.x = cursor[0] - baseX - anchoredImagePoint[0] * scale;
  state.pan.y = cursor[1] - baseY - anchoredImagePoint[1] * scale;
  draw();
}, { passive: false });

elements.previous.addEventListener("click", () => loadFrame(state.index - 1));
elements.next.addEventListener("click", () => loadFrame(state.index + 1));
elements.refit.addEventListener("click", refitPose);
elements.refitAll.addEventListener("click", refitAllAnnotated);
elements.review.addEventListener("click", toggleReviewed);
elements.reset.addEventListener("click", resetFrame);
elements.undo.addEventListener("click", undoEdit);
elements.redo.addEventListener("click", redoEdit);
elements.resetReliability.addEventListener("click", resetReliability);
elements.resetNoise.addEventListener("click", resetControlNoise);
elements.newRun.addEventListener("click", startNewRun);
[elements.showProposed, elements.showAnnotation, elements.showRefit,
  elements.showGlobalRefit, elements.showHandles]
  .forEach((element) => element.addEventListener("change", draw));

window.addEventListener("keydown", (event) => {
  if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLSelectElement) return;
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
    if (event.shiftKey) redoEdit();
    else undoEdit();
    event.preventDefault();
    return;
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "y") {
    redoEdit();
    event.preventDefault();
    return;
  }
  if (event.code === "Space") {
    state.spaceDown = true;
    canvas.classList.add("can-pan");
    event.preventDefault();
  } else if (event.key === "ArrowLeft") {
    loadFrame(state.index - 1);
    event.preventDefault();
  } else if (event.key === "ArrowRight") {
    loadFrame(state.index + 1);
    event.preventDefault();
  } else if (event.key.toLowerCase() === "r" || event.key === "Enter") {
    if (event.shiftKey && event.key.toLowerCase() === "r") refitAllAnnotated();
    else refitPose();
    event.preventDefault();
  } else if (event.key.toLowerCase() === "g") {
    const toggle = event.shiftKey ? elements.showGlobalRefit : elements.showRefit;
    toggle.checked = !toggle.checked;
    draw();
  } else if (event.key.toLowerCase() === "m") {
    toggleReviewed();
  } else if (event.key === "Escape") {
    resetFrame();
  } else if (event.key === "0") {
    resetView();
  }
});

window.addEventListener("keyup", (event) => {
  if (event.code === "Space") {
    state.spaceDown = false;
    canvas.classList.remove("can-pan");
  }
});

new ResizeObserver(resizeCanvas).observe(viewport);

function greatestCommonDivisor(first, second) {
  let a = first;
  let b = second;
  while (b) [a, b] = [b, a % b];
  return a;
}

async function start() {
  try {
    state.manifest = await fetchJson("/api/manifest");
    renderRunState();
    renderOverallMetrics(state.manifest.overall);
    await loadFrame(0);
  } catch (error) {
    setStatus("Dataset failed to load", "error");
    toast(error.message, "error");
  }
}

start();
