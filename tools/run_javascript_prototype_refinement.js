'use strict';
const fs = require('node:fs'),
    path = require('node:path'),
    P = require('../camera-prototype-refinement.js');
const root = process.argv[2],
    settingsFile = process.argv[3];
if (!root || !settingsFile) throw Error('Usage: node tools/run_javascript_prototype_refinement.js FEATURE_DIRECTORY SETTINGS_JSON');
const f = JSON.parse(fs.readFileSync(path.join(root, 'fixture.json'))),
    s = JSON.parse(fs.readFileSync(settingsFile)),
    R = require('../camera-line-ransac.js');
const candidates = s.calibration.ransac.candidates.map(v => R.toPose(v, s.cameraSide)).filter(p => p.distanceM >= .08 && Math.abs(p.alongM) <= 2 && Math.abs(p.yawDeg) <= 65).map(p => P.parametersFromPose(p, f.camera, s.cameraSide).parameters);
const consensus=R.poseEvaluator(s.calibration.ransac.input,s.cameraSide,{netHeight:Math.max(...s.calibration.ransac.modelLines.filter(v=>v.group==='net').map(v=>v.z))});
const anchorScore=consensus(P.toPose(candidates[0],f.up,f.camera,s.cameraSide)).score;
(async () => {
    let last = -1;
    const start = Date.now();
    const result = await P.refine({
        camera: f.camera,
        up: f.up,
        samples: f.samples,
        candidates,
        anchorParameters: candidates[0],
        acceptCandidate:p=>consensus(P.toPose(p,f.up,f.camera,s.cameraSide)).score>=anchorScore-.15,
        globalPriors: false,
        widths: f.levels.map(v => v.width),
        loadLevel: async width => {
            const frame = {
                ...f.levels.find(v => v.width === width)
            };
            for (const name of ['gray', 'gradient_x', 'gradient_y', 'table_probability', 'surface_clear']) {
                const b = fs.readFileSync(path.join(root, frame.directory, name + '.f32'));
                frame[name] = new Float32Array(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength));
            }
            return frame;
        },
        onProgress: p => {
            const n = Math.floor(p.fraction * 7);
            if (n !== last) {
                last = n;
                process.stdout.write(p.message + '\n');
            }
        }
    });
    result.pose = P.toPose(result.parameters, f.up, f.camera, s.cameraSide);
    result.seconds = (Date.now() - start) / 1000;
    const C=require('../camera-extrinsic-calibration.js');
    const stages=result.levels.map(level=>({level:level.level,width:level.width,height:level.height,metrics:level,
      before:C.modelGeometry(P.toPose(level.before.parameters,f.up,f.camera,s.cameraSide),{...s.calibration.cameraIntrinsics,width:level.width,height:level.height},{length:2.74,width:1.525,netHeight:.1525},s.cameraSide),
      after:C.modelGeometry(P.toPose(level.after.parameters,f.up,f.camera,s.cameraSide),{...s.calibration.cameraIntrinsics,width:level.width,height:level.height},{length:2.74,width:1.525,netHeight:.1525},s.cameraSide)}));
    fs.writeFileSync(path.join(root,'render-stages.json'),JSON.stringify(stages));
    if(process.argv[4])require('node:child_process').execFileSync('python3',[path.join(__dirname,'render_javascript_refinement.py'),root,process.argv[4]],{stdio:'inherit'});

    fs.writeFileSync(path.join(root, 'javascript-pyramid-result.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify({
        pose: result.pose,
        cost: result.cost,
        seconds: result.seconds
    }));
})().catch(e => {
    console.error(e);
    process.exitCode = 1;
});
