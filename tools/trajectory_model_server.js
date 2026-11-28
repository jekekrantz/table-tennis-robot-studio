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

function initialState(request, includeJoints = false) {
  const shot = request.shot || {};
  const pose = request.robotPose || {};
  const installation = {
    geometry:request.geometry,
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
    ...(includeJoints?{joints:[{x:installation.baseX,y:installation.baseY,z:installation.supportZ},Geometry.yawPivot(installation),
                               Geometry.pitchPivot(installation),position],forward:frame.forward,
                       spinAxis:frame.spinAxis}:{}),
  };
}

function bounceInPlane(velocity, omega, radius, options) {
  const bounce = require("../table-bounce.js").applyTableBounce;
  if (!options?.normal) return bounce(velocity, omega, radius, options);
  const z = options.normal;
  const length = Math.hypot(1-z[0]*z[0], z[0]*z[1], z[0]*z[2]);
  const x = [(1-z[0]*z[0])/length, -z[0]*z[1]/length, -z[0]*z[2]/length];
  const y = [z[1]*x[2]-z[2]*x[1], z[2]*x[0]-z[0]*x[2], z[0]*x[1]-z[1]*x[0]];
  const dot = (axis, v) => axis[0]*v.x+axis[1]*v.y+axis[2]*v.z;
  const local = v => ({x:dot(x,v), y:dot(y,v), z:dot(z,v)});
  const world = v => ({x:x[0]*v.x+y[0]*v.y+z[0]*v.z,
                       y:x[1]*v.x+y[1]*v.y+z[1]*v.z,
                       z:x[2]*v.x+y[2]*v.y+z[2]*v.z});
  const result = bounce(local(velocity), local(omega), radius, options);
  return {...result, velocity:world(result.velocity), omega:world(result.omega)};
}

function handle(request) {
  if (request.type === "robotGeometry") return {ok:true, geometry:Geometry.constants};
  if (request.type === "robotLaunchStates") {
    return {ok:true, states:request.shots.map(shot=>initialState({shot,robotPose:request.robotPose,geometry:request.geometry},request.includeJoints))};
  }
  if (request.type === "tableBounceStates") {
    return {ok:true, states:request.impacts.map(({velocity, omega})=>
      bounceInPlane(velocity,omega,request.radiusM,request.tableBounce))};
  }
  if (request.type === "ping") return { ok:true, model:"BallTrajectoryModel" };
  if (request.type === "flightFromImpact") {
    const {impact,calibration,times}=request;
    let position={...impact.position}, velocity={...impact.velocity}, omega={...impact.omega};
    let t=impact.t;
    if(request.rebound){
      const bounce=bounceInPlane(velocity,omega,calibration.physics.ballDiameterM/2,request.tableBounce);
      velocity=bounce.velocity; omega=bounce.omega;
    }
    const samples=times.map(time=>{
      while(Math.abs(time-t)>1e-9){
        const dt=Math.sign(time-t)*Math.min(.006,Math.abs(time-t));
        ({position,velocity}=Model.rk4FlightStep(position,velocity,omega,dt,calibration));
        t+=dt;
      }
      return request.output === "positions" ? [position.x, position.y, position.z] : {position,velocity,omega};
    });
    return request.output === "positions" ? {ok:true,positions:samples} : {ok:true,samples};
  }
  if (request.type === "predictTableRebound") {
    const { impact, calibration, times } = request;
    const radius = calibration.physics.ballDiameterM / 2;
    const contact = require("../table-bounce.js").applyTableBounce(impact.velocity, impact.omega, radius);
    const state = { t:impact.t, position:impact.position, velocity:contact.velocity, omega:contact.omega };
    const simulation = Model.simulate(state, calibration, {
      maxTime:Math.max(impact.t+.05, ...times)+.005, maxBounces:0, timeStep:.002,
    });
    return {ok:true, outgoingVelocity:contact.velocity, outgoingOmega:contact.omega,
      samples:times.map(time=>Model.sampleAt(simulation,time))};
  }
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
