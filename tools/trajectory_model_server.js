#!/usr/bin/env node
"use strict";

// Newline-delimited JSON bridge used by the image optimizer. Keeping the
// simulator in this process means offline fitting calls the exact same shared
// drag/Magnus/RK4 and table-contact implementation as the application.
const readline = require("readline");
const Model = require("../ball-trajectory-model.js");
const Geometry = require("../robot-geometry.js");

function finite(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function initialState(request) {
  const shot = request.shot || {};
  const pose = request.robotPose || {};
  const installation = {
    baseX:finite(pose.x),
    baseY:finite(pose.y),
    baseYawDeg:finite(pose.yawDeg),
    basePitchDeg:finite(pose.pitchDeg),
    baseRollDeg:finite(pose.rollDeg),
    supportZ:finite(pose.z),
    aimDeg:finite(shot.aimDeg),
    elevationDeg:finite(shot.elevationDeg),
  };
  const position = Geometry.releasePoint(installation);
  const frame = Geometry.launchFrame(installation);
  const speed = finite(shot.speedMps);
  const omegaMagnitude = finite(shot.spinRps) * Math.PI * 2;
  return {
    position,
    velocity:{ x:speed*frame.forward.x, y:speed*frame.forward.y, z:speed*frame.forward.z },
    omega:{ x:omegaMagnitude*frame.spinAxis.x, y:omegaMagnitude*frame.spinAxis.y, z:omegaMagnitude*frame.spinAxis.z },
    t:finite(request.launchTimeSec),
  };
}

function handle(request) {
  if (request.type === "ping") return { ok:true, model:"BallTrajectoryModel" };
  if (request.type !== "simulateRobotShot") throw new Error(`Unsupported request type: ${request.type}`);
  const times = Array.isArray(request.times) ? request.times.map(Number).filter(Number.isFinite) : [];
  const initial = initialState(request);
  const maxTime = Math.max(initial.t + .05, ...times.map(time => time + .05));
  const simulation = Model.simulate(initial, request.calibration, {
    maxTime,
    maxBounces:finite(request.maxBounces, 3),
    timeStep:finite(request.timeStep, request.calibration?.timeStep || .004),
  });
  // Direct patch fitting only needs position, not serialized velocity/rotation
  // for thousands of subframe samples. Preserve the standard response below.
  if (request.output === "positions") {
    return {ok:true,positions:times.map(time => {
      const state=Model.sampleAt(simulation,time);
      return state ? [state.position.x,state.position.y,state.position.z] : null;
    }),bounces:simulation.bounces};
  }
  return {
    ok:true,
    initial,
    samples:times.map(time => Model.sampleAt(simulation, time)),
    bounces:simulation.bounces,
  };
}

const lines = readline.createInterface({ input:process.stdin, crlfDelay:Infinity });
lines.on("line", line => {
  try {
    const request = JSON.parse(line);
    process.stdout.write(`${JSON.stringify(handle(request))}\n`);
  } catch (error) {
    process.stdout.write(`${JSON.stringify({ ok:false, error:error?.message || String(error) })}\n`);
  }
});
