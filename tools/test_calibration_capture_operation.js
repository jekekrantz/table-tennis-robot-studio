// Exercise the app's actual headless operation with a deterministic native bridge.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const Calibration = require('../camera-extrinsic-calibration.js');
const source = fs.readFileSync(path.join(__dirname, '..', 'app.js'), 'utf8');
const start = source.indexOf('  let cameraSweepOperation = null;');
const end = source.indexOf('  function automationCameraSweepStatus', start);
async function scenario(options = {}) {
  let now = 0;
  const calls = [];
  const context = {
    performance:{now:() => now}, Date, Number, Math, String, Object, Array, JSON, Error,
    setTimeout:(fn, ms) => ms === 400 ? setTimeout(fn, 0) : setTimeout(fn, ms), clearTimeout,
    isNativeAndroidHost:() => true, safeAnalysisValue:value => value,
    shotDatasetCaptureRunning:false, shotDatasetCaptureStarting:false, shotSingleCaptureRunning:false,
    clamp:(v, lo, hi) => Math.max(lo, Math.min(hi, v)), finite:(v, fallback) => Number.isFinite(v) ? v : fallback,
    NativeApp:{captureNativeCalibrationStill:() => {}, cancelNativeCalibrationStill:() => {}},
    activeNativeCalibrationRequestId:'native-test', nativeMotionCaptureActive:false,
    CameraExtrinsicCalibration:Calibration,
    nativeJson:(method, name) => {
      if (method === 'getCameraMetadata') return {cameras:[{cameraId:'0',sensitivityIsoRange:{lower:options.minIso || 100,upper:4000},exposureTimeRangeNs:{lower:50000,upper:250000000}}]};
      if (method === 'startMotionCapture') return {sessionId:name};
      if (method === 'stopMotionCapture') return {samples:Array.from({length:4}, (_,i) => [4,i,i,i,3,options.motion ? 1 : .001,0,0])};
      if (method === 'storeDeveloperText') return {sourceName:name};
      return {cameraOpen:true, cameraId:'0', profile:options.profile || 'shot-analysis',
              trackingExposureTimeNs:1500000, appliedSettings:{focusDistanceDiopters:0,exposureTimeNs:20000000,iso:500}};
    },
    nativeCameraCommand:async (method, types, ...args) => {
      calls.push([method, ...args]);
      if (method !== 'captureNativeCalibrationStill') return {};
      now += options.latencyMs || 10;
      const controls = JSON.parse(args[1]);
      if (options.cancel) context.cancelCalibrationCapture('test');
      return {sourceName:args[0]+'.jpg', imageTimestampNs:10000,
        appliedSettings:{sensorTimestampNs:10000, exposureTimeNs:controls.exposureTimeNs,
                         iso:controls.iso, focusDistanceDiopters:options.missingFocus ? null : 0}};
    },
  };
  vm.createContext(context);
  vm.runInContext(source.slice(start, end) + '\nthis.getOperation = () => calibrationCaptureOperation; this.setSweep = () => { cameraSweepOperation = {status:"running"}; };', context);
  if (options.sweep) {
    context.setSweep();
    assert.throws(() => context.startCalibrationCapture({operationId:'test'}), /already active/);
    return;
  }
  context.startCalibrationCapture({operationId:'test', mode:'bracket'});
  await context.getOperation().promise;
  return {operation:context.getOperation(), calls};
}
(async () => {
  let result = await scenario();
  assert.equal(result.operation.status, 'complete');
  assert.equal(result.operation.captures.length, 9);
  assert.deepEqual(Array.from(result.operation.captures.slice(0,3), c => c.requestedExposureTimeNs), [30000000,100000000,250000000]);
  result = await scenario({minIso:40});
  assert.equal(result.operation.status, 'complete');
  assert.equal(result.operation.exposureSelection.selectedIso, 40);
  assert.equal(result.operation.captures.length, 6); // duplicate clipped shutters are removed
  result = await scenario({missingFocus:true});
  assert.equal(result.operation.status, 'error');
  assert.equal(result.operation.captures.length, 1); // failed evidence retained
  result = await scenario({cancel:true});
  assert.equal(result.operation.status, 'canceled');
  assert.equal(result.operation.captures.length, 1);
  result = await scenario({latencyMs:1000});
  assert.equal(result.operation.status, 'incomplete');
  assert.equal(result.operation.captures.length, 3); // no partial scheduled group
  result = await scenario({profile:'tracking-locked'});
  assert.equal(result.operation.status, 'complete');
  assert.ok(result.calls.some(c => c[0] === 'setNativeTrackingProfile' && c[2] === 1500));
  result = await scenario({motion:true});
  assert.equal(result.operation.status, 'incomplete');
  assert.equal(result.operation.incompleteReason, 'imu-motion-detected');
  assert.ok(result.operation.motionSourceName);
  await scenario({sweep:true});
  console.log('Calibration capture operation: PASS (completion, missing metadata, cancellation, budget, restoration, exclusion)');
})().catch(error => { console.error(error); process.exitCode = 1; });
