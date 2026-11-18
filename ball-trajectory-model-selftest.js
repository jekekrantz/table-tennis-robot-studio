"use strict";

const assert = require("assert");
const Model = require("./ball-trajectory-model.js");
const Geometry = require("./robot-geometry.js");

const calibration = {
  gravity:9.80665,
  timeStep:.004,
  maxFlightTime:2,
  table:{ length:2.74, width:1.525, netHeight:.1525 },
  physics:{
    ballDiameterM:.04,
    ballMassKg:.0027,
    airTemperatureC:20,
    airPressureKpa:101.325,
    dryAirGasConstant:287.05,
    sutherlandMu0:1.716e-5,
    sutherlandT0:273.15,
    sutherlandS:110.4,
    dragScale:1,
    magnusScale:1,
    wind:{ x:0, y:0, z:0 },
  },
};

const installation = {
  baseX:0, baseY:0, baseYawDeg:0, basePitchDeg:0, baseRollDeg:0,
  aimDeg:0, elevationDeg:10.3, supportZ:0,
};
const position = Geometry.releasePoint(installation);
const frame = Geometry.launchFrame(installation);
const speed = 5.84;
const initial = {
  position,
  velocity:{ x:speed*frame.forward.x, y:speed*frame.forward.y, z:speed*frame.forward.z },
  omega:{ x:0, y:0, z:0 },
  t:0,
};

const acceleration = Model.flightAcceleration(initial.velocity, initial.omega, calibration);
assert(acceleration.x < 0, "drag should oppose forward velocity");
assert(acceleration.z < -calibration.gravity, "drag should add downward deceleration for an ascending ball");

const result = Model.simulate(initial, calibration, { maxTime:1, maxBounces:2 });
assert.strictEqual(result.bounces.length, 1, "the reference no-spin shot should contact the table once before leaving it");
assert(Math.abs(result.bounces[0].t - .35093) < 1e-3, "reference bounce time drifted");
assert(Math.abs(result.bounces[0].position.x - 2.15774) < 1e-3, "reference bounce position drifted");
assert(result.bounces[0].outgoingVelocity.z > 0, "table contact should reverse vertical velocity");

const sampled = Model.sampleAt(result, .2);
assert(sampled && sampled.position.x > position.x, "sampling should interpolate the simulated trajectory");
assert.strictEqual(Model.dragCoefficientModel().length, 4);
assert.strictEqual(Model.magnusCoefficientModel().length, 6);
const contact=result.bounces[0],before=Model.sampleAt(result,contact.t-1e-8),at=Model.sampleAt(result,contact.t),after=Model.sampleAt(result,contact.t+1e-8);
assert(before.velocity.z<0 && at.velocity.z>0 && after.velocity.z>0,'velocity must jump at the exact contact time');
assert.strictEqual(before.bounceCount,0);assert.strictEqual(at.bounceCount,1);
for(const axis of ['x','y','z']){
  assert(Math.abs(at.position[axis]-contact.position[axis])<1e-10,'exact contact position');
  assert(Math.abs(before.omega[axis]-contact.incomingOmega[axis])<1e-10,'pre-contact spin');
  assert(Math.abs(after.omega[axis]-contact.outgoingOmega[axis])<1e-10,'post-contact spin');
  assert(Math.abs(before.position[axis]-after.position[axis])<1e-5,'continuous contact position');
}

console.log("ball trajectory model self-test: PASS");
