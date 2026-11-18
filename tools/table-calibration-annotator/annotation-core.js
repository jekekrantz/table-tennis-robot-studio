(function installAnnotationCore(root, factory) {
  const api = factory();
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root) root.TableAnnotationCore = api;
}(typeof globalThis !== "undefined" ? globalThis : this, function createAnnotationCore() {
  "use strict";

  function deepCopy(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function pointsEqual(first, second) {
    return JSON.stringify(first) === JSON.stringify(second);
  }

  function lineIntersection(firstA, firstB, secondA, secondB) {
    const rx = firstB[0] - firstA[0];
    const ry = firstB[1] - firstA[1];
    const sx = secondB[0] - secondA[0];
    const sy = secondB[1] - secondA[1];
    const denominator = rx * sy - ry * sx;
    const scale = Math.max(1, Math.hypot(rx, ry) * Math.hypot(sx, sy));
    if (Math.abs(denominator) < scale * 1e-7) return null;
    const qx = secondA[0] - firstA[0];
    const qy = secondA[1] - firstA[1];
    const t = (qx * sy - qy * sx) / denominator;
    const result = [firstA[0] + t * rx, firstA[1] + t * ry];
    return result.every(Number.isFinite) ? result : null;
  }

  function pointSegmentDistance(point, first, second) {
    const dx = second[0] - first[0];
    const dy = second[1] - first[1];
    const lengthSquared = dx * dx + dy * dy;
    if (lengthSquared <= 1e-12) {
      return Math.hypot(point[0] - first[0], point[1] - first[1]);
    }
    const ratio = Math.max(0, Math.min(1,
      ((point[0] - first[0]) * dx + (point[1] - first[1]) * dy) / lengthSquared));
    return Math.hypot(
      point[0] - (first[0] + ratio * dx),
      point[1] - (first[1] + ratio * dy),
    );
  }

  function lineTargets(points) {
    const targets = [];
    ["outer", "inner"].forEach((group) => {
      for (let index = 0; index < 4; index += 1) {
        targets.push({
          target: `${group}:${index}`,
          first: points[group][index],
          second: points[group][(index + 1) % 4],
        });
      }
    });
    targets.push({ target: "doubles:0", first: points.doubles[0], second: points.doubles[1] });
    targets.push({ target: "seam:0", first: points.seam[0], second: points.seam[1] });
    return targets;
  }

  function interpolate(first, second, ratio) {
    return [
      first[0] + (second[0] - first[0]) * ratio,
      first[1] + (second[1] - first[1]) * ratio,
    ];
  }

  function clipSegmentToImage(first, second, width, height) {
    if (!Number.isFinite(width) || !Number.isFinite(height)) {
      return [first.slice(), second.slice()];
    }
    const dx = second[0] - first[0];
    const dy = second[1] - first[1];
    let minimum = 0;
    let maximum = 1;
    const boundaries = [
      [-dx, first[0]],
      [dx, width - first[0]],
      [-dy, first[1]],
      [dy, height - first[1]],
    ];
    for (const [direction, distance] of boundaries) {
      if (Math.abs(direction) < 1e-12) {
        if (distance < 0) return null;
        continue;
      }
      const ratio = distance / direction;
      if (direction < 0) minimum = Math.max(minimum, ratio);
      else maximum = Math.min(maximum, ratio);
      if (minimum > maximum) return null;
    }
    return [interpolate(first, second, minimum), interpolate(first, second, maximum)];
  }

  function initializeLineControls(points, width = Infinity, height = Infinity) {
    const controls = {};
    lineTargets(points).forEach(({ target, first, second }) => {
      const visible = clipSegmentToImage(first, second, width, height);
      const segment = visible || [first, second];
      controls[target] = [
        interpolate(segment[0], segment[1], .25),
        interpolate(segment[0], segment[1], .75),
      ];
    });
    return controls;
  }

  function derivePointsFromLineControls(controls) {
    const points = { outer: [], inner: [], doubles: [], seam: [] };
    for (const group of ["outer", "inner"]) {
      for (let index = 0; index < 4; index += 1) {
        const previous = controls[`${group}:${(index + 3) % 4}`];
        const current = controls[`${group}:${index}`];
        const corner = lineIntersection(previous[0], previous[1], current[0], current[1]);
        if (!corner) {
          return { ok: false, error: `${group} edges ${(index + 3) % 4 + 1} and ${index + 1} are nearly parallel` };
        }
        points[group].push(corner);
      }
    }
    const doubles = controls["doubles:0"];
    const seam = controls["seam:0"];
    const innerEdges = [0, 1, 2, 3].map((index) => controls[`inner:${index}`]);
    points.doubles = [innerEdges[3], innerEdges[1]].map((edge) =>
      lineIntersection(doubles[0], doubles[1], edge[0], edge[1]));
    points.seam = [innerEdges[0], innerEdges[2]].map((edge) =>
      lineIntersection(seam[0], seam[1], edge[0], edge[1]));
    if ([...points.doubles, ...points.seam].some((point) => !point)) {
      return { ok: false, error: "A middle line is nearly parallel to its table boundary" };
    }
    return { ok: true, points };
  }

  function moveLineControl(sourceControls, targetValue, index, point) {
    const current = sourceControls[targetValue];
    if (!current || ![0, 1].includes(index)) {
      return { ok: false, error: "Unknown line control point" };
    }
    const controls = deepCopy(sourceControls);
    controls[targetValue][index] = point.slice();
    const pair = controls[targetValue];
    if (Math.hypot(pair[1][0] - pair[0][0], pair[1][1] - pair[0][1]) < 3) {
      return { ok: false, error: "Line control points must remain separated" };
    }
    const derived = derivePointsFromLineControls(controls);
    return derived.ok ? { ok: true, controls, points: derived.points } : derived;
  }

  function commitHistory(history, before, after, limit = 100) {
    if (!before || pointsEqual(before, after)) return false;
    history.undo.push(deepCopy(before));
    if (history.undo.length > limit) history.undo.shift();
    history.redo = [];
    return true;
  }

  function undoHistory(history, current) {
    if (!history.undo.length) return { changed: false, points: current };
    history.redo.push(deepCopy(current));
    return { changed: true, points: history.undo.pop() };
  }

  function redoHistory(history, current) {
    if (!history.redo.length) return { changed: false, points: current };
    history.undo.push(deepCopy(current));
    return { changed: true, points: history.redo.pop() };
  }

  return {
    clipSegmentToImage,
    commitHistory,
    deepCopy,
    derivePointsFromLineControls,
    initializeLineControls,
    lineIntersection,
    moveLineControl,
    pointSegmentDistance,
    pointsEqual,
    redoHistory,
    undoHistory,
  };
}));
