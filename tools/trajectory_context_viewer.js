"use strict";
(() => {
  const payload = JSON.parse(document.getElementById("context-data").textContent);
  const $ = id => document.getElementById(id);
  const state = { dataset: 0, index: 0, metric: "sumAbsY", colorMax: 1, background: null, backgroundFrame: null, loadToken: 0 };
  const hasDisk = payload.datasets.every(d => d.frames.every(f => f.finiteDisk));
  const diskDatasets = hasDisk ? payload.datasets.map(d => {
    const frames = d.frames.map(f => ({...f, ...f.finiteDisk}));
    return {...d, frames, model: d.finiteDiskModel, totalSumAbsY: frames.reduce((n,f) => n + f.sumAbsY, 0)};
  }) : [];
  state.appearance = hasDisk && new URLSearchParams(location.search).get("appearance") === "disk" ? "disk" : "baseline";
  $("appearance").value = state.appearance;
  $("appearance").querySelector('[value="disk"]').disabled = !hasDisk;
  const imageCache = new Map();
  const metricInfo = {
    sumAbsY: { label: "Summed absolute residual", unit: "Y × pixels" },
    excessSumAbsY: { label: "Residual excess above noise", unit: "Y × pixels" },
    ratioToNoise: { label: "Residual / matched noise", unit: "× noise" },
    maeY: { label: "Mean absolute residual", unit: "Y / pixel" }
  };
  const number = (value, digits = 1) => Number(value).toLocaleString(undefined, { maximumFractionDigits: digits });
  const shot = () => (state.appearance === "disk" ? diskDatasets : payload.datasets)[state.dataset];
  const frame = () => shot().frames[state.index];
  const included = f => $("showFlags").checked || f.valid;
  const value = f => Math.max(0, f[state.metric]);
  function limit() { return Math.max(1e-9, ...[...payload.datasets, ...diskDatasets].flatMap(d => d.frames.filter(included).map(value))); }
  function color(f) {
    const max = state.colorMax, v = value(f);
    let t = $("logColors").checked ? Math.log1p(v) / Math.log1p(max) : v / max;
    t = Math.max(0, Math.min(1, t));
    const stops = [[37, 99, 235], [234, 179, 8], [220, 38, 38]];
    const a = t < .5 ? stops[0] : stops[1], b = t < .5 ? stops[1] : stops[2], u = t < .5 ? t * 2 : (t - .5) * 2;
    return `rgb(${a.map((x, j) => Math.round(x * (1 - u) + b[j] * u)).join(",")})`;
  }
  function line(ctx, a, b, stroke, width = 2) {
    ctx.strokeStyle = stroke; ctx.lineWidth = width; ctx.beginPath(); ctx.moveTo(...a); ctx.lineTo(...b); ctx.stroke();
  }
  function coloredPath(ctx, points, width = 3) {
    const fs = shot().frames; ctx.lineCap = "round";
    for (let i = 1; i < points.length; i++) {
      if (!included(fs[i - 1]) || !included(fs[i])) continue;
      if (fs[i].frame - fs[i - 1].frame > 2) continue;
      const a = points[i - 1], b = points[i], mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      line(ctx, a, mid, color(fs[i - 1]), width); line(ctx, mid, b, color(fs[i]), width);
    }
    points.forEach((p, i) => {
      if (!included(fs[i])) return;
      ctx.strokeStyle = color(fs[i]); ctx.lineWidth = 1.5;
      if (fs[i].valid) { ctx.beginPath(); ctx.arc(...p, 2.5, 0, Math.PI * 2); ctx.stroke(); }
      else { line(ctx, [p[0] - 3, p[1] - 3], [p[0] + 3, p[1] + 3], color(fs[i]), 1.5); line(ctx, [p[0] - 3, p[1] + 3], [p[0] + 3, p[1] - 3], color(fs[i]), 1.5); }
    });
    const selected = points[state.index];
    ctx.strokeStyle = "#111"; ctx.lineWidth = 5; ctx.beginPath(); ctx.arc(...selected, 8, 0, Math.PI * 2); ctx.stroke();
    ctx.strokeStyle = "#fff"; ctx.lineWidth = 3; ctx.beginPath(); ctx.arc(...selected, 8, 0, Math.PI * 2); ctx.stroke();
  }
  function paintScene() {
    const canvas = $("scene"), ctx = canvas.getContext("2d"), f = frame();
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (state.background) ctx.drawImage(state.background, 0, 0, canvas.width, canvas.height);
    const fs = shot().frames;
    if ($("showSource").checked) {
      ctx.setLineDash([8, 6]);
      for (let i = 1; i < fs.length; i++) line(ctx, fs[i - 1].sourceProjectedCenterPx, fs[i].sourceProjectedCenterPx, "rgba(220,225,230,.85)", 2);
      ctx.setLineDash([]);
    }
    coloredPath(ctx, fs.map(f => f.displayCenterPx), 3);
    const [x0, y0, x1, y1] = f.roi;
    ctx.strokeStyle = "#111"; ctx.lineWidth = 4; ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
    ctx.strokeStyle = "white"; ctx.lineWidth = 2; ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
    const sweep = f.exposureSweepPx;
    for (let i = 1; i < sweep.length; i++) line(ctx, sweep[i - 1], sweep[i], "#ffe45c", 2);
    const dx = sweep.at(-1)[0] - sweep[0][0], dy = sweep.at(-1)[1] - sweep[0][1], norm = Math.max(Math.hypot(dx, dy), 1e-9);
    for (const p of [sweep[0], sweep.at(-1)]) line(ctx, [p[0] - dy / norm * 5, p[1] + dx / norm * 5], [p[0] + dy / norm * 5, p[1] - dx / norm * 5], "#ffe45c", 2);
    if (state.backgroundFrame !== `${shot().name}:${f.frame}`) {
      ctx.fillStyle = "rgba(255,255,255,.9)"; ctx.fillRect(8, 8, 330, 30); ctx.fillStyle = "#333"; ctx.font = "16px sans-serif"; ctx.fillText("Loading exact source frame…", 16, 29);
    }
    document.dispatchEvent(new Event("trajectory-inspector-render"));
  }
  function worldProject(p) {
    const yaw = -.65, elevation = .48, scale = 205;
    const x = p[0] - shot().table.length / 2, y = p[1], z = p[2];
    return [450 + scale * (Math.cos(yaw) * x + Math.sin(yaw) * y), 182 - scale * (-Math.sin(yaw) * Math.sin(elevation) * x + Math.cos(yaw) * Math.sin(elevation) * y + Math.cos(elevation) * z)];
  }
  function paintWorld() {
    const c = $("world"), ctx = c.getContext("2d"), table = shot().table;
    ctx.clearRect(0, 0, c.width, c.height);
    const L = table.length, W = table.width / 2;
    const corners = [[0, -W, 0], [L, -W, 0], [L, W, 0], [0, W, 0]].map(worldProject);
    ctx.beginPath(); ctx.moveTo(...corners[0]); corners.slice(1).forEach(p => ctx.lineTo(...p)); ctx.closePath(); ctx.fillStyle = "#e2e7e9"; ctx.fill(); ctx.strokeStyle = "#8b949c"; ctx.lineWidth = 2; ctx.stroke();
    line(ctx, worldProject([L / 2, -W, table.netHeight]), worldProject([L / 2, W, table.netHeight]), "#6c7781", 2);
    for (const y of [-W, W]) line(ctx, worldProject([L / 2, y, 0]), worldProject([L / 2, y, table.netHeight]), "#8b949c", 1);
    coloredPath(ctx, shot().frames.map(f => worldProject(f.worldPositionM)), 3);
    ctx.fillStyle = "#52616c"; ctx.font = "13px sans-serif"; ctx.fillText("x = 0", ...worldProject([0, -W - .12, 0])); ctx.fillText(`x = ${L} m`, ...worldProject([L, -W - .12, 0]));
    const p = frame().worldPositionM; ctx.fillText(`Source fit: x ${p[0].toFixed(3)}, y ${p[1].toFixed(3)}, z ${p[2].toFixed(3)} m`, 12, 22);
  }
  function noiseValue(f) {
    if (state.metric === "ratioToNoise") return 1;
    if (state.metric === "excessSumAbsY") return 0;
    return state.metric === "maeY" ? f.noiseSumAbsY / f.maskPixels : f.noiseSumAbsY;
  }
  const timelineBounds = () => ({ left: 75, right: 980, top: 20, bottom: 183 });
  function paintTimeline() {
    const c = $("timeline"), ctx = c.getContext("2d"), fs = shot().frames, bounds = timelineBounds();
    ctx.clearRect(0, 0, c.width, c.height);
    const t0 = fs[0].timeSeconds, span = Math.max(1e-9, fs.at(-1).timeSeconds - t0), max = Math.max(1, ...fs.map(value));
    const x = t => bounds.left + (t - t0) / span * (bounds.right - bounds.left), y = v => bounds.bottom - Math.max(0, v) / max * (bounds.bottom - bounds.top);
    ctx.font = "12px sans-serif";
    for (let j = 0; j <= 3; j++) {
      const v = max * j / 3; line(ctx, [bounds.left, y(v)], [bounds.right, y(v)], "#dce1e7", 1); ctx.fillStyle = "#52616c"; ctx.fillText(number(v), 4, y(v) + 4);
    }
    for (let i = 1; i < fs.length; i++) {
      line(ctx, [x(fs[i - 1].timeSeconds), y(value(fs[i - 1]))], [x(fs[i].timeSeconds), y(value(fs[i]))], included(fs[i]) ? color(fs[i]) : "#ccd1d7", 2);
      line(ctx, [x(fs[i - 1].timeSeconds), y(noiseValue(fs[i - 1]))], [x(fs[i].timeSeconds), y(noiseValue(fs[i]))], "#222", 1);
    }
    const bounce = shot().modelBounceTimeSeconds;
    if (bounce >= t0 && bounce <= fs.at(-1).timeSeconds) { ctx.setLineDash([5, 4]); line(ctx, [x(bounce), 15], [x(bounce), bounds.bottom], "#777", 1); ctx.setLineDash([]); ctx.fillStyle = "#555"; ctx.fillText("model bounce", Math.min(875, x(bounce) + 4), 13); }
    const selectedX = x(frame().timeSeconds); line(ctx, [selectedX, bounds.top], [selectedX, bounds.bottom], "#17202b", 1.5);
    ctx.fillStyle = color(frame()); ctx.beginPath(); ctx.arc(selectedX, y(value(frame())), 5, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = "#52616c"; ctx.fillText(`${t0.toFixed(3)} s`, bounds.left, 210); ctx.fillText(`${fs.at(-1).timeSeconds.toFixed(3)} s`, bounds.right - 40, 210); ctx.fillText(metricInfo[state.metric].unit, 430, 210);
  }
  function paint() { paintScene(); paintWorld(); paintTimeline(); }
  function loadBackground() {
    const f = frame(), key = `${shot().name}:${f.frame}`, token = ++state.loadToken;
    const display = image => { if (token !== state.loadToken) return; state.background = image; state.backgroundFrame = key; paintScene(); };
    if (imageCache.has(key)) { display(imageCache.get(key)); return; }
    const image = new Image(); image.onload = () => { imageCache.set(key, image); while (imageCache.size > 8) imageCache.delete(imageCache.keys().next().value); display(image); };
    image.onerror = () => { if (token === state.loadToken) $("frameStatus").textContent = "Source image could not be loaded: " + f.path; };
    image.src = f.path + "/full-frame.png";
  }
  function patchImage(id, file) { const image = $(id); image.style.opacity = ".4"; image.onload = () => { image.style.opacity = "1"; }; image.src = frame().path + "/" + file; }
  function renderNumbers() {
    const f = frame(), ds = shot(), items = [
      ["Summed absolute residual", `${number(f.sumAbsY)} Y × px`], ["Share of this shot's residual", `${number(100 * f.sumAbsY / ds.totalSumAbsY, 2)}%`],
      ["Matched noise / ratio", `${number(f.noiseSumAbsY)} / ${number(f.ratioToNoise, 3)}×`], ["Mean residual / mask area", `${number(f.maeY, 3)} Y / ${f.maskPixels} px`],
      ["Reference center at nominal time", `${number(f.referenceCenterPx[0], 2)}, ${number(f.referenceCenterPx[1], 2)} px`], [state.appearance === "disk" ? "Shift from previous reference" : "Final center refinement", `${number(f.finalIncrementPx[0], 3)}, ${number(f.finalIncrementPx[1], 3)} px`]
    ];
    $("numbers").replaceChildren(...items.map(([title, text]) => { const cell = document.createElement("div"), label = document.createElement("span"), value = document.createElement("strong"); label.textContent = title; value.textContent = text; cell.append(label, value); return cell; }));
    $("patchHeading").textContent = `Frame ${f.frame} · ${f.timeSeconds.toFixed(6)} s`;
    $("frameLabel").textContent = `${state.index + 1} / ${ds.frames.length} · frame ${f.frame} · ${f.timeSeconds.toFixed(6)} s`;
    const phase = ds.modelBounceTimeSeconds === null ? "bounce unavailable" : (f.timeSeconds < ds.modelBounceTimeSeconds ? "before model bounce" : "after model bounce");
    $("frameStatus").textContent = `${ds.name} · ${phase} · ${f.status} · source block: ${f.split}`;
    $("frameStatus").className = f.valid ? "" : "flag";
    $("provenance").textContent = JSON.stringify({ sourceVideo: ds.sourceVideo, sourceDataset: ds.sourceDataset, sourceFit: ds.sourceFit, sourceFrame: f.frame, videoTimestampSeconds: f.timeSeconds,
      exposureMs: ds.exposureMs, imageResolution: [f.width, f.height], patchRoiXYXY: f.roi, renderer: ds.model, appearance: state.appearance, lampHeightRadiusHypothesesM: ds.lampHeightRadiusHypothesesM, modelBounceSeconds: ds.modelBounceTimeSeconds,
      audioImpactEstimateSeconds: ds.audioImpactTimeSeconds, reference: "2D image-aligned; 3D context remains source physical fit" }, null, 2);
    const links = [["Exact patches", f.path + "/" + (f.arraysFile || "patches.npz")], ["Cost surface", f.path + "/cost-surface.png"], ["Fit metadata", f.path + "/" + (f.metadataFile || "metrics.json")], ["Full source image", f.path + "/full-frame.png"]];
    $("links").replaceChildren(...links.map(([name, href]) => { const a = document.createElement("a"); a.textContent = name; a.href = href; return a; }));
  }
  function renderRanks() {
    const ranked = shot().frames.map((f, i) => ({ f, i })).filter(r => included(r.f)).sort((a, b) => value(b.f) - value(a.f)).slice(0, 10);
    $("worstFrames").replaceChildren(...ranked.map(({ f, i }) => {
      const li = document.createElement("li"), button = document.createElement("button"), a = document.createElement("span"), b = document.createElement("span");
      a.textContent = `Frame ${f.frame} · ${f.timeSeconds.toFixed(3)} s${f.valid ? "" : " ⚑"}`; b.textContent = `${number(value(f), 2)} ${metricInfo[state.metric].unit}` + (state.metric === "sumAbsY" ? ` · ${number(100 * f.sumAbsY / shot().totalSumAbsY, 1)}%` : "");
      button.title = `${f.status}; ${number(100 * f.sumAbsY / shot().totalSumAbsY, 2)}% of shot SAD`; button.className = i === state.index ? "selected-rank" : "";
      button.append(a, b); button.onclick = () => select(i); li.append(button); return li;
    }));
    $("rankMode").textContent = metricInfo[state.metric].label;
  }
  function select(index, changeHash = true) {
    state.index = Math.max(0, Math.min(shot().frames.length - 1, Math.round(index)));
    $("scrubber").value = state.index; $("previous").disabled = state.index === 0; $("next").disabled = state.index === shot().frames.length - 1;
    renderNumbers(); renderRanks(); patchImage("observed", "observed-patch.png"); patchImage("predicted", frame().predictedFile || "predicted-patch.png"); patchImage("foreground", "observed-minus-background.png");
    patchImage("residual", frame()[$("residualStage").value === "before" ? "residualBeforeFile" : "residualAfterFile"] || "residual-" + $("residualStage").value + ".png"); $("residualCaption").textContent = "Residual " + $("residualStage").value + " final direct alignment";
    if (changeHash) history.replaceState(null, "", "#" + frame().path);
    paint(); loadBackground(); document.dispatchEvent(new Event("trajectory-inspector-select"));
  }
  function setDataset(index, targetFrame) {
    state.dataset = index; $("dataset").value = index; $("scrubber").max = shot().frames.length - 1;
    const target = shot().frames.findIndex(f => f.frame === targetFrame); state.background = null; state.backgroundFrame = null;
    select(target >= 0 ? target : 0);
  }
  function refreshMetric() {
    state.metric = $("metric").value; state.colorMax = limit(); $("colorLow").textContent = "0"; $("colorHigh").textContent = number(state.colorMax, 2); $("colorUnits").textContent = metricInfo[state.metric].unit + " · common scale across shots and appearance models";
    renderRanks(); paint();
  }
  function nearestPath(point, points, dragging) {
    let best = { distance: Infinity, index: state.index };
    for (let i = 1; i < points.length; i++) {
      if (!included(shot().frames[i]) || !included(shot().frames[i - 1])) continue;
      const a = points[i - 1], b = points[i], dx = b[0] - a[0], dy = b[1] - a[1];
      const u = Math.max(0, Math.min(1, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / Math.max(1e-9, dx * dx + dy * dy)));
      const distance = Math.hypot(point[0] - a[0] - u * dx, point[1] - a[1] - u * dy);
      const index = u < .5 ? i - 1 : i;
      const preference = dragging ? Math.min(1, Math.abs(index - state.index) * .015) : 0;
      if (distance + preference < best.distance) best = { distance: distance + preference, index };
    }
    return best;
  }
  function bindPath(canvas, points) {
    let dragging = false, pending = null, raf = null;
    const coordinate = event => { const r = canvas.getBoundingClientRect(); return [(event.clientX - r.left) * canvas.width / r.width, (event.clientY - r.top) * canvas.height / r.height]; };
    const update = event => { const nearest = nearestPath(coordinate(event), points(), dragging); pending = nearest.index; if (!raf) raf = requestAnimationFrame(() => { raf = null; if (pending !== state.index) select(pending); }); };
    canvas.addEventListener("pointerdown", event => {
      const nearest = nearestPath(coordinate(event), points(), false); const scale = canvas.width / canvas.getBoundingClientRect().width;
      if (nearest.distance > 28 * scale) return;
      dragging = true; canvas.classList.add("dragging"); canvas.setPointerCapture(event.pointerId); select(nearest.index); event.preventDefault();
    });
    canvas.addEventListener("pointermove", event => { if (dragging) update(event); });
    const end = () => { dragging = false; canvas.classList.remove("dragging"); };
    canvas.addEventListener("pointerup", end); canvas.addEventListener("pointercancel", end);
  }
  function bindTimeline() {
    const canvas = $("timeline"); let dragging = false;
    function update(event) {
      const rect = canvas.getBoundingClientRect(), x = (event.clientX - rect.left) / rect.width * canvas.width, b = timelineBounds(), fs = shot().frames;
      const t = fs[0].timeSeconds + Math.max(0, Math.min(1, (x - b.left) / (b.right - b.left))) * (fs.at(-1).timeSeconds - fs[0].timeSeconds);
      let best = 0; fs.forEach((f, i) => { if (Math.abs(f.timeSeconds - t) < Math.abs(fs[best].timeSeconds - t)) best = i; }); select(best);
    }
    canvas.addEventListener("pointerdown", e => { dragging = true; canvas.setPointerCapture(e.pointerId); update(e); }); canvas.addEventListener("pointermove", e => { if (dragging) update(e); });
    canvas.addEventListener("pointerup", () => { dragging = false; }); canvas.addEventListener("pointercancel", () => { dragging = false; });
  }
  payload.datasets.forEach((d, i) => { const option = document.createElement("option"); option.value = i; option.textContent = `${d.name} · ${d.frames.length} frames · ${d.exposureMs} ms`; $("dataset").append(option); });
  $("dataset").onchange = () => setDataset(+$("dataset").value);
  $("appearance").onchange = () => {
    state.appearance = $("appearance").value;
    const url = new URL(location.href); url.searchParams.set("appearance", state.appearance);
    history.replaceState(null, "", url); select(state.index); refreshMetric();
  };
  $("previous").onclick = () => select(state.index - 1); $("next").onclick = () => select(state.index + 1);
  $("worst").onclick = () => { let best = state.index; shot().frames.forEach((f, i) => { if (included(f) && (!included(shot().frames[best]) || value(f) > value(shot().frames[best]))) best = i; }); select(best); };
  $("scrubber").oninput = () => select(+$("scrubber").value);
  $("residualStage").onchange = () => select(state.index);
  for (const id of ["metric", "logColors", "showFlags"]) $(id).onchange = refreshMetric;
  $("showSource").onchange = paintScene;
  document.addEventListener("keydown", event => {
    if (["SELECT", "INPUT", "TEXTAREA"].includes(event.target.tagName)) return;
    if (["ArrowLeft", "ArrowRight"].includes(event.key)) { event.preventDefault(); select(state.index + (event.key === "ArrowRight" ? 1 : -1)); }
  });
  bindPath($("scene"), () => shot().frames.map(f => f.displayCenterPx)); bindPath($("world"), () => shot().frames.map(f => worldProject(f.worldPositionM))); bindTimeline();
  const hash = decodeURIComponent(location.hash.slice(1)), initialDataset = payload.datasets.findIndex(d => hash.startsWith(d.name + "/"));
  const initialFrame = Number(hash.split("frame-").at(-1)); setDataset(initialDataset >= 0 ? initialDataset : 0, Number.isFinite(initialFrame) ? initialFrame : undefined); refreshMetric();
  window.trajectoryInspector = {
    getState: () => ({ appearance: state.appearance, dataset: shot().name, index: state.index, frame: frame().frame, metric: state.metric, path: frame().path, backgroundFrame: state.backgroundFrame }),
    setScoreOverrides: lookup => {
      for(const datasets of [payload.datasets,diskDatasets])for(const ds of datasets){for(const f of ds.frames){const r=lookup[ds.name+":"+f.frame];if(!r)continue;const model=datasets===diskDatasets?"after":"before",v=r[model];Object.assign(f,{sumAbsY:v.sumAbsY,ratioToNoise:v.ratioToNoise,maeY:v.maeY,excessSumAbsY:v.excessSumAbsY,noiseSumAbsY:r.noiseSumAbsY,maskPixels:r.pixels});}ds.totalSumAbsY=ds.frames.reduce((n,f)=>n+f.sumAbsY,0);}
      refreshMetric();select(state.index,false);
    },
    selectFrame: index => select(index), selectDataset: index => setDataset(index),
    scenePoint: index => shot().frames[index].displayCenterPx, worldPoint: index => worldProject(shot().frames[index].worldPositionM)
  };
})();
