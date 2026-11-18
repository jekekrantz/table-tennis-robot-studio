"use strict";

const assert = require("node:assert/strict");
const core = require("./table-calibration-annotator/annotation-core.js");

function samplePoints() {
  return {
    outer: [[0, 0], [10, 0], [10, 10], [0, 10]],
    inner: [[1, 1], [9, 1], [9, 9], [1, 9]],
    doubles: [[1, 5], [9, 5]],
    seam: [[5, 1], [5, 9]],
  };
}

{
  const original = samplePoints();
  const controls = core.initializeLineControls(original);
  const result = core.moveLineControl(controls, "outer:0", 0, [2.5, -5]);
  assert.equal(result.ok, true);
  assert.notDeepEqual(result.points.outer[0], original.outer[0]);
  assert.notDeepEqual(result.points.outer[1], original.outer[1]);
  assert.deepEqual(original.outer[0], [0, 0], "input must remain immutable");
}

{
  const controls = core.initializeLineControls(samplePoints());
  const result = core.moveLineControl(controls, "doubles:0", 0, [3, 4]);
  assert.equal(result.ok, true);
  assert.notDeepEqual(result.points.doubles, samplePoints().doubles);
}

{
  const original = samplePoints();
  const controls = core.initializeLineControls(original);
  const result = core.moveLineControl(controls, "inner:0", 0, [3, -2]);
  assert.equal(result.ok, true);
  assert.notDeepEqual(result.points.inner[0], original.inner[0]);
  assert.notDeepEqual(result.points.inner[1], original.inner[1]);
  assert.deepEqual(result.points.doubles, original.doubles,
    "independently controlled middle lines must retain their own line equation");
  assert.notDeepEqual(result.points.seam[0], original.seam[0],
    "derived seam endpoints must follow the changed inside boundary");
}

{
  const controls = core.initializeLineControls(samplePoints(), 6, 6);
  assert.equal(Object.keys(controls).length, 10);
  assert.deepEqual(controls["outer:0"], [[1.5, 0], [4.5, 0]],
    "controls must use quarter points of the finite visible segment");
  assert.deepEqual(controls["doubles:0"], [[2.25, 5], [4.75, 5]]);
  assert.equal(Object.values(controls).reduce((count, pair) => count + pair.length, 0), 20);
}

{
  assert.deepEqual(core.clipSegmentToImage([-10, 2], [10, 2], 8, 6), [[0, 2], [8, 2]]);
  assert.equal(core.clipSegmentToImage([-10, 9], [10, 9], 8, 6), null,
    "a finite segment outside the image has no visible portion");
}

{
  assert.equal(core.pointSegmentDistance([5, 3], [0, 0], [10, 0]), 3);
  assert.equal(core.pointSegmentDistance([-4, 0], [0, 0], [10, 0]), 4,
    "line hit testing must stop at the rendered segment endpoints");
  assert.equal(core.pointSegmentDistance([4, 6], [4, 6], [4, 6]), 0,
    "degenerate segments must remain safe to hit-test");
}

{
  const controls = core.initializeLineControls(samplePoints());
  const moved = core.moveLineControl(controls, "outer:0", 0, [2.5, -5]);
  assert.equal(moved.ok, true);
  assert.deepEqual(moved.controls["outer:0"][0], [2.5, -5]);
  assert.notDeepEqual(moved.points.outer[0], [0, 0]);
  assert.notDeepEqual(moved.points.outer[1], [10, 0]);
  assert.deepEqual(moved.points.inner, samplePoints().inner,
    "moving an outer line must not alter independent inner lines");
}

{
  const controls = core.initializeLineControls(samplePoints());
  const result = core.moveLineControl(controls, "outer:0", 0, [7.5, -5]);
  assert.equal(result.ok, false, "a parallel adjacent edge must fail without corrupting points");
}

{
  const before = samplePoints();
  const controls = core.initializeLineControls(before);
  const after = core.moveLineControl(controls, "outer:0", 0, [2.5, -5]).points;
  const history = { undo: [], redo: [] };
  assert.equal(core.commitHistory(history, before, after), true);
  assert.equal(history.undo.length, 1);
  const undone = core.undoHistory(history, after);
  assert.equal(undone.changed, true);
  assert.deepEqual(undone.points, before);
  assert.equal(history.redo.length, 1);
  const redone = core.redoHistory(history, undone.points);
  assert.equal(redone.changed, true);
  assert.deepEqual(redone.points, after);
  assert.equal(history.undo.length, 1);
}

{
  const points = samplePoints();
  const history = { undo: [], redo: [samplePoints()] };
  assert.equal(core.commitHistory(history, points, points), false);
  assert.equal(history.redo.length, 1, "a no-op must not clear redo history");
}

console.log("table calibration annotator core: PASS");
