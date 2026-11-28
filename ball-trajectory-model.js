(function (root, factory) {
  const bounce = typeof module === "object" && module.exports ? require("./table-bounce.js") : root.TableBounce;
  const api = factory(bounce);
  if (typeof module === "object" && module.exports) module.exports = api;
  root.BallTrajectoryModel = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function (TableBounce) {
  "use strict";

  const DRAG_ROWS = Object.freeze([
    Object.freeze({ speed:2.5, spinRatio:Object.freeze([0,.3,.7,.95,1.5,2]), cd:Object.freeze([.55,.55,.55,.55,.55,.55]) }),
    Object.freeze({ speed:7.5, spinRatio:Object.freeze([0,.4,.75,1.1,1.3,2]), cd:Object.freeze([.49,.49,.55,.48,.53,.53]) }),
    Object.freeze({ speed:12.5, spinRatio:Object.freeze([0,.4,.62,.95,1.3,2]), cd:Object.freeze([.47,.47,.53,.41,.48,.48]) }),
    Object.freeze({ speed:17.5, spinRatio:Object.freeze([0,.4,.5,.84,1.2,2]), cd:Object.freeze([.47,.47,.51,.37,.45,.45]) }),
  ]);
  const MAGNUS_ROWS = Object.freeze([
    Object.freeze({ speed:2, m:0, s:.08, omegaBreak:150, a:-1.852e-7, b:-1.296e-4, c:.0983 }),
    Object.freeze({ speed:3.5, m:-1.1e-3, s:.31, omegaBreak:200, a:-1.667e-7, b:-3.333e-5, c:.1 }),
    Object.freeze({ speed:7.5, m:-8e-4, s:.37, omegaBreak:350, a:-2e-7, b:1.7e-4, c:.0587 }),
    Object.freeze({ speed:10.5, m:-6.58e-4, s:.375, omegaBreak:440, a:-2.604e-7, b:3.646e-4, c:-.0225 }),
    Object.freeze({ speed:13.5, m:-5.6e-4, s:.383, omegaBreak:550, a:-3.571e-7, b:5.357e-4, c:-.0893 }),
    Object.freeze({ speed:17, m:-4.48e-4, s:.371, omegaBreak:650, a:-1e-7, b:2.3e-4, c:-.0375 }),
  ]);

  const finite = (value, fallback = 0) => Number.isFinite(Number(value)) ? Number(value) : fallback;
  const clamp = (value, low, high) => Math.max(low, Math.min(high, finite(value, low)));
  const cloneRows = rows => rows.map(row => ({ ...row, spinRatio:row.spinRatio?.slice(), cd:row.cd?.slice() }));

  function dragCoefficientModel() { return cloneRows(DRAG_ROWS); }
  function magnusCoefficientModel() { return cloneRows(MAGNUS_ROWS); }

  function airProperties(calibration) {
    const p = calibration.physics;
    const temperatureK = p.airTemperatureC + 273.15;
    const pressurePa = p.airPressureKpa * 1000;
    const density = pressurePa / (p.dryAirGasConstant * temperatureK);
    const dynamicViscosity = p.sutherlandMu0
      * Math.pow(temperatureK / p.sutherlandT0, 1.5)
      * (p.sutherlandT0 + p.sutherlandS) / (temperatureK + p.sutherlandS);
    return { temperatureK, pressurePa, density, dynamicViscosity, kinematicViscosity:dynamicViscosity / density };
  }

  function interpolatePiecewise(x, xs, ys) {
    if (x <= xs[0]) return ys[0];
    for (let index = 1; index < xs.length; index += 1) {
      if (x <= xs[index]) {
        const ratio = (x - xs[index - 1]) / (xs[index] - xs[index - 1] || 1);
        return ys[index - 1] + ratio * (ys[index] - ys[index - 1]);
      }
    }
    return ys.at(-1);
  }

  function dragCoefficientAt(speed, omegaMagnitude, calibration) {
    const clippedSpeed = clamp(speed, DRAG_ROWS[0].speed, 30);
    const radius = calibration.physics.ballDiameterM / 2;
    const spinRatio = clippedSpeed > 1e-9 ? radius * omegaMagnitude / clippedSpeed : 0;
    const rowValue = row => interpolatePiecewise(spinRatio, row.spinRatio, row.cd);
    if (clippedSpeed <= DRAG_ROWS[0].speed) return rowValue(DRAG_ROWS[0]) * calibration.physics.dragScale;
    if (clippedSpeed <= DRAG_ROWS.at(-1).speed) {
      for (let index = 1; index < DRAG_ROWS.length; index += 1) {
        const right = DRAG_ROWS[index], left = DRAG_ROWS[index - 1];
        if (clippedSpeed <= right.speed) {
          const ratio = (clippedSpeed - left.speed) / (right.speed - left.speed || 1);
          return (rowValue(left) + ratio * (rowValue(right) - rowValue(left))) * calibration.physics.dragScale;
        }
      }
    }
    const left = DRAG_ROWS.at(-2), right = DRAG_ROWS.at(-1);
    const ratio = (clippedSpeed - right.speed) / (right.speed - left.speed || 1);
    return clamp(rowValue(right) + ratio * (rowValue(right) - rowValue(left)), .15, .9) * calibration.physics.dragScale;
  }

  function magnusRowValue(row, omegaMagnitude, blendWidth) {
    const delta = omegaMagnitude - row.omegaBreak;
    if (Math.abs(delta) < blendWidth) {
      const linear = row.m * omegaMagnitude + row.s;
      const quadratic = row.a * omegaMagnitude * omegaMagnitude + row.b * omegaMagnitude + row.c;
      const t = .5 + delta / (2 * blendWidth);
      return Math.max(0, linear + (quadratic - linear) * t * t * (3 - 2 * t));
    }
    return Math.max(0, delta <= 0 ? row.m * omegaMagnitude + row.s
      : row.a * omegaMagnitude * omegaMagnitude + row.b * omegaMagnitude + row.c);
  }

  function magnusCoefficientAt(speed, omegaMagnitude, calibration) {
    const blendWidth = calibration.physics.magnusBreakpointBlendRadPerSec ?? 0;
    const clippedSpeed = clamp(speed, MAGNUS_ROWS[0].speed, MAGNUS_ROWS.at(-1).speed);
    if (clippedSpeed <= MAGNUS_ROWS[0].speed) return magnusRowValue(MAGNUS_ROWS[0], omegaMagnitude, blendWidth) * calibration.physics.magnusScale;
    for (let index = 1; index < MAGNUS_ROWS.length; index += 1) {
      const right = MAGNUS_ROWS[index], left = MAGNUS_ROWS[index - 1];
      if (clippedSpeed <= right.speed) {
        const ratio = (clippedSpeed - left.speed) / (right.speed - left.speed || 1);
        const leftValue = magnusRowValue(left, omegaMagnitude, blendWidth);
        const rightValue = magnusRowValue(right, omegaMagnitude, blendWidth);
        return Math.max(0, leftValue + ratio * (rightValue - leftValue)) * calibration.physics.magnusScale;
      }
    }
    return magnusRowValue(MAGNUS_ROWS.at(-1), omegaMagnitude, blendWidth) * calibration.physics.magnusScale;
  }

  function aerodynamicState(velocity, omega, calibration) {
    const p = calibration.physics;
    const air = airProperties(calibration);
    const relativeVelocity = { x:velocity.x-p.wind.x, y:velocity.y-p.wind.y, z:velocity.z-p.wind.z };
    const speed = Math.hypot(relativeVelocity.x, relativeVelocity.y, relativeVelocity.z);
    const omegaMagnitude = Math.hypot(omega.x, omega.y, omega.z);
    const radius = p.ballDiameterM / 2;
    return {
      air,
      relativeVelocity,
      speed,
      omegaMagnitude,
      reynolds:speed * p.ballDiameterM / air.kinematicViscosity,
      spinRatio:speed > 1e-9 ? radius * omegaMagnitude / speed : 0,
      dragCoefficient:dragCoefficientAt(speed, omegaMagnitude, calibration),
      magnusCoefficient:magnusCoefficientAt(speed, omegaMagnitude, calibration),
    };
  }

  function flightAcceleration(velocity, omega, calibration) {
    const p = calibration.physics;
    const aero = aerodynamicState(velocity, omega, calibration);
    const radius = p.ballDiameterM / 2;
    const area = Math.PI * radius * radius;
    const volume = 4/3 * Math.PI * radius * radius * radius;
    const dragFactor = -.5 * aero.dragCoefficient * aero.air.density * area * aero.speed / p.ballMassKg;
    const v = aero.relativeVelocity;
    const omegaCrossVelocity = {
      x:omega.y*v.z-omega.z*v.y,
      y:omega.z*v.x-omega.x*v.z,
      z:omega.x*v.y-omega.y*v.x,
    };
    const magnusFactor = aero.magnusCoefficient * aero.air.density * volume / p.ballMassKg;
    return {
      x:dragFactor*v.x + magnusFactor*omegaCrossVelocity.x,
      y:dragFactor*v.y + magnusFactor*omegaCrossVelocity.y,
      z:dragFactor*v.z + magnusFactor*omegaCrossVelocity.z - calibration.gravity,
    };
  }

  function rk4FlightStep(position, velocity, omega, dt, calibration) {
    const a1=flightAcceleration(velocity,omega,calibration);
    const v2={x:velocity.x+a1.x*dt/2,y:velocity.y+a1.y*dt/2,z:velocity.z+a1.z*dt/2};
    const a2=flightAcceleration(v2,omega,calibration);
    const v3={x:velocity.x+a2.x*dt/2,y:velocity.y+a2.y*dt/2,z:velocity.z+a2.z*dt/2};
    const a3=flightAcceleration(v3,omega,calibration);
    const v4={x:velocity.x+a3.x*dt,y:velocity.y+a3.y*dt,z:velocity.z+a3.z*dt};
    const a4=flightAcceleration(v4,omega,calibration);
    return {
      velocity:{
        x:velocity.x+dt/6*(a1.x+2*a2.x+2*a3.x+a4.x),
        y:velocity.y+dt/6*(a1.y+2*a2.y+2*a3.y+a4.y),
        z:velocity.z+dt/6*(a1.z+2*a2.z+2*a3.z+a4.z),
      },
      position:{
        x:position.x+dt/6*(velocity.x+2*v2.x+2*v3.x+v4.x),
        y:position.y+dt/6*(velocity.y+2*v2.y+2*v3.y+v4.y),
        z:position.z+dt/6*(velocity.z+2*v2.z+2*v3.z+v4.z),
      },
    };
  }

  function interpolateVector(a, b, ratio) {
    return { x:a.x+ratio*(b.x-a.x), y:a.y+ratio*(b.y-a.y), z:a.z+ratio*(b.z-a.z) };
  }

  function simulate(initial, calibration, options = {}) {
    const dt = finite(options.timeStep, calibration.timeStep || .004);
    const maxTime = finite(options.maxTime, calibration.maxFlightTime || 4);
    const radius = calibration.physics.ballDiameterM / 2;
    const table = calibration.table;
    const maxBounces = Math.max(0, Math.round(finite(options.maxBounces, 3)));
    let position={...initial.position}, velocity={...initial.velocity}, omega={...initial.omega};
    let t=finite(initial.t,0), bounces=0;
    const points=[{...position,t,velocity:{...velocity},omega:{...omega},bounceCount:bounces}];
    const bounceEvents=[];
    while (t < maxTime) {
      const previous={...position}, previousVelocity={...velocity};
      const advanced=rk4FlightStep(position,velocity,omega,dt,calibration);
      position=advanced.position; velocity=advanced.velocity;
      const nextT=t+dt;
      const onTableXY = position.x >= 0 && position.x <= table.length && Math.abs(position.y) <= table.width/2;
      if (TableBounce && bounces < maxBounces && onTableXY && previous.z > radius && position.z <= radius && position.z < previous.z) {
        const ratio=(previous.z-radius)/(previous.z-position.z || 1);
        const contactPosition={...interpolateVector(previous,position,ratio),z:radius};
        const contactVelocity=interpolateVector(previousVelocity,velocity,ratio);
        const contactTime=t+ratio*dt;
        const contact=TableBounce.applyTableBounce(contactVelocity,omega,radius);
        bounceEvents.push({t:contactTime,position:contactPosition,incomingVelocity:contactVelocity,outgoingVelocity:{...contact.velocity},incomingOmega:{...omega},outgoingOmega:{...contact.omega},contactMode:contact.contactMode});
        position=contactPosition; velocity={...contact.velocity}; omega={...contact.omega}; bounces+=1;
        const remainder=Math.max(0,nextT-contactTime);
        if (remainder > 1e-9) {
          const after=rk4FlightStep(position,velocity,omega,remainder,calibration);
          position=after.position; velocity=after.velocity;
        }
      }
      t=nextT;
      points.push({...position,t,velocity:{...velocity},omega:{...omega},bounceCount:bounces});
      if (position.z < -1 || Math.abs(position.x) > 15 || Math.abs(position.y) > 10) break;
    }
    return {points,bounces:bounceEvents,final:{position,velocity,omega,t}};
  }

  function sampleAt(simulation, time) {
    const points=simulation.points;
    if (time < points[0].t || time > points.at(-1).t) return null;
    let low=0, high=points.length-1;
    while (low+1 < high) {
      const middle=(low+high)>>1;
      if (points[middle].t <= time) low=middle; else high=middle;
    }
    const left=points[low], right=points[high];
    // Position is continuous at contact, but velocity/spin jump. Never blend
    // pre-impact and post-impact states across the whole integration step.
    const contact=left.bounceCount!==right.bounceCount
      ? simulation.bounces?.find(event=>event.t>left.t && event.t<=right.t) : null;
    if(contact){
      const after=time>=contact.t;
      const a=after?contact.position:left,b=after?right:contact.position;
      const ta=after?contact.t:left.t,tb=after?right.t:contact.t;
      const fraction=(time-ta)/(tb-ta || 1);
      return {
        t:time,position:interpolateVector(a,b,fraction),
        velocity:interpolateVector(after?contact.outgoingVelocity:left.velocity,after?right.velocity:contact.incomingVelocity,fraction),
        omega:{...(after?contact.outgoingOmega:contact.incomingOmega)},
        bounceCount:after?right.bounceCount:left.bounceCount,
      };
    }
    const ratio=(time-left.t)/(right.t-left.t || 1);
    return {
      t:time,
      position:interpolateVector(left,right,ratio),
      velocity:interpolateVector(left.velocity,right.velocity,ratio),
      omega:interpolateVector(left.omega,right.omega,ratio),
      bounceCount:ratio < .5 ? left.bounceCount : right.bounceCount,
    };
  }

  return Object.freeze({
    dragCoefficientModel,
    magnusCoefficientModel,
    airProperties,
    dragCoefficientAt,
    magnusCoefficientAt,
    aerodynamicState,
    flightAcceleration,
    rk4FlightStep,
    simulate,
    sampleAt,
  });
});
