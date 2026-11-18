'use strict';
const assert = require('node:assert/strict'),
    fs = require('node:fs'),
    P = require('./camera-prototype-refinement.js');
const root = process.argv[2] || 'artifacts/camera-pipeline/javascript-prototype-parity-20261117/';
const hasFixture = fs.existsSync(root + '/fixture.json');
if (process.argv[2] && !hasFixture) throw Error('Missing requested parity fixture');
const camera = {
    width: 3840,
    height: 2160,
    fx: 2790,
    fy: 2790,
    cx: 1919.5,
    cy: 1079.5
};
(async () => {
    let report = {
        passed: true,
        realImageParity: false
    };
    if (hasFixture) {
        const fixture = JSON.parse(fs.readFileSync(root + '/fixture.json')),
            frame = {
                ...fixture
            };
        for (const name of ['gray', 'gradient_x', 'gradient_y', 'table_probability', 'surface_clear']) {
            const b = fs.readFileSync(root + '/' + name + '.f32');
            frame[name] = new Float32Array(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength));
        }
        const evaluate = p => P.scoreProjectedGroups(P.projectGroups(p, fixture.up, fixture.camera, frame, fixture.samples), frame);
        let maxError = 0;
        for (const c of fixture.cases) {
            const got = evaluate(c.parameters);
            assert(Math.abs(got.score - c.score) < 2e-5);
            for (const [key, v] of Object.entries(got.parts)) {
                assert(key in c.parts, key);
                maxError = Math.max(maxError, Math.abs(v - c.parts[key]));
                assert(Math.abs(v - c.parts[key]) < 2e-5, key);
            }
        }
        const o = fixture.optimizer,
            result = await P.powell(p => -evaluate(p).score, o.start, o.bounds);
        assert(result.fun <= o.expectedCost + 2e-4, 'retained best objective should not regress');
        fs.writeFileSync(root + '/javascript-result.json', JSON.stringify({
            ...result,
            maxTermError: maxError
        }));
        report = {
            ...report,
            realImageParity: true,
            maxTermError: maxError,
            jsPowellCost: result.fun,
            pythonPowellCost: o.expectedCost,
            evaluations: result.evaluations
        };
    }
    const fit = await P.powell(x => (x[0] + 2 * x[1] - 3) ** 2 + 4 * (2 * x[0] - x[1] + 1) ** 2, [0, 0], [
        [-2, 2],
        [-2, 2]
    ], {
        xtol: 1e-8,
        ftol: 1e-10
    });
    assert(fit.fun < 1e-10, 'coupled direction minimization');
    for (const side of ['left', 'right']) {
        const original = {
            alongM: .2,
            distanceM: 1,
            heightAboveTableM: .6,
            yawDeg: 12,
            downDeg: 20,
            rollDeg: -4
        };
        const converted = P.parametersFromPose(original, camera, side),
            back = P.toPose(converted.parameters, converted.up, camera, side);
        for (const key of Object.keys(original)) assert(Math.abs(back[key] - original[key]) < 1e-8, key);
    }
    const covariance = P.covariance(x => x[0] ** 2 + 2 * x[1] ** 2 + 3 * x[2] ** 2 + 4 * x[3] ** 2, [0, 0, 0, 0], [1, 1, 1, 1]);
    const original={alongM:-.61,distanceM:.94,heightAboveTableM:.346,yawDeg:29.5,downDeg:15.1,rollDeg:-1.65};
    const anchor=P.parametersFromPose(original,camera,'right');
    assert(P.anchorChange(anchor.parameters,anchor.parameters,anchor.up,camera).accepted);
    const wrong=P.parametersFromPose({...original,distanceM:1.99,heightAboveTableM:.72},camera,'right');
    assert(!P.anchorChange(wrong.parameters,anchor.parameters,anchor.up,camera).accepted,'reject the observed false-scale basin');
    const symmetric=anchor.parameters.slice();symmetric[3]+=Math.PI;
    assert(P.anchorChange(symmetric,anchor.parameters,anchor.up,camera).accepted,'table symmetry');
    assert.deepEqual(covariance.eigenvalues, [2, 4, 6, 8]);
    console.log(JSON.stringify(report));
})().catch(e => {
    console.error(e);
    process.exitCode = 1;
});
