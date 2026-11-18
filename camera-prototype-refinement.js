(function(root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    root.CameraPrototypeRefinement = api;
})(globalThis, function() {
    'use strict';
    // Powell/Brent follows SciPy's BSD-licensed implementation; see vendor/SCIPY-LICENSE.txt.
    const clamp = (v, a, b) => Math.max(a, Math.min(b, v)),
        dot = (a, b) => a.reduce((s, v, i) => s + v * b[i], 0),
        cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
        unit = a => a.map(v => v / Math.hypot(...a));
    const mean = a => a.length ? a.reduce((s, v) => s + v, 0) / a.length : 0;

    function quantile(a, q) {
        a = a.slice().sort((x, y) => x - y);
        if (!a.length) return 0;
        const t = (a.length - 1) * q,
            i = Math.floor(t);
        return a[i] + (a[Math.min(i + 1, a.length - 1)] - a[i]) * (t - i);
    }

    function robust(a, lo = .12, hi = .18) {
        if (a.length < 6) return 0;
        a = a.slice().sort((x, y) => x - y);
        const start = Math.floor(a.length * lo);
        return mean(a.slice(start, Math.max(start + 1, Math.floor(a.length * (1 - hi)))));
    }

    function sample(array, point, f) {
        const [x, y] = point;
        if (x < 0 || y < 0 || x >= f.width - 1 || y >= f.height - 1) return [0, false];
        const ix = Math.floor(x),
            iy = Math.floor(y),
            dx = x - ix,
            dy = y - iy,
            i = iy * f.width + ix,
            a = array[i],
            b = array[i + 1],
            c = array[i + f.width],
            d = array[i + f.width + 1];
        let v = f.sampling_mode === 'linear' ? (dx + dy <= 1 ? a + (b - a) * dx + (c - a) * dy : d + (c - d) * (1 - dx) + (b - d) * (1 - dy)) : a * (1 - dx) * (1 - dy) + b * dx * (1 - dy) + c * (1 - dx) * dy + d * dx * dy;
        if (f.valid_mask) {
            const mask = sample(f.valid_mask, point, {
                ...f,
                valid_mask: null
            });
            if (!mask[1] || mask[0] <= .999) return [v, false];
        }
        return [Math.fround(v), true];
    }

    function hullArea(points) {
        points = points.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
        if (points.length < 3) return 0;
        const side = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]),
            half = rows => {
                const out = [];
                for (const p of rows) {
                    while (out.length >= 2 && side(out.at(-2), out.at(-1), p) <= 0) out.pop();
                    out.push(p);
                }
                return out;
            };
        const h = [...half(points).slice(0, -1), ...half(points.slice().reverse()).slice(0, -1)];
        return Math.abs(h.reduce((s, p, i) => s + p[0] * h[(i + 1) % h.length][1] - p[1] * h[(i + 1) % h.length][0], 0)) / 2;
    }

    function scoreProjectedGroups(projected, f) {
        const values = {},
            valid = {};
        for (const [name, points] of Object.entries(projected)) {
            if (name.startsWith('net_')) continue;
            values[name] = [];
            valid[name] = [];
            for (let i = 0; i < points.length; i++) {
                let v, ok;
                if (name.endsWith('edge')) {
                    const x = sample(f.gradient_x, points[i], f),
                        y = sample(f.gradient_y, points[i], f),
                        a = points[Math.max(0, i - 1)],
                        b = points[Math.min(points.length - 1, i + 1)],
                        n = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
                    v = Math.abs(x[0] * (-(b[1] - a[1]) / n) + y[0] * (b[0] - a[0]) / n);
                    ok = x[1] && y[1];
                } else [v, ok] = sample(name === 'interior' ? f.table_probability : f.gray, points[i], f);
                values[name].push(v);
                valid[name].push(ok);
            }
        }
        const filtered = (name, start = 0, end = values[name].length) => values[name].slice(start, end).filter((v, i) => valid[name][start + i]);
        const visible = mean(valid.border_white.map(Number));
        if (visible < .34) return {
            score: -2 + visible,
            parts: {
                visible
            }
        };

        function stripe(outer, inner, center, dark, outerDark) {
            const step = f.stripe_sample_stride || 1;
            [outer, inner, center, dark] = [outer, inner, center, dark].map(a => a.filter((_, i) => i % step === 0));
            if (outerDark) outerDark = outerDark.filter((_, i) => i % step === 0);
            const widths = outer.map((p, i) => Math.hypot(inner[i][0] - p[0], inner[i][1] - p[1])),
                normals = outer.map((p, i) => p.map((v, j) => (inner[i][j] - v) / Math.max(widths[i], 1e-6)));
            if (!outerDark) outerDark = outer.map((p, i) => p.map((v, j) => v - .8 * (inner[i][j] - v)));
            let best = null;
            for (const multiplier of f.stripe_offset_count === 3 ? [-1.5, 0, 1.5] : [-1.5, -.75, 0, .75, 1.5]) {
                const paired = [],
                    profile = [],
                    ok = [],
                    quality = [];
                for (let i = 0; i < outer.length; i++) {
                    const shift = p => p.map((v, j) => v + multiplier * Math.max(widths[i], 1) * normals[i][j]),
                        gx0 = sample(f.gradient_x, shift(outer[i]), f),
                        gy0 = sample(f.gradient_y, shift(outer[i]), f),
                        gx1 = sample(f.gradient_x, shift(inner[i]), f),
                        gy1 = sample(f.gradient_y, shift(inner[i]), f),
                        w = sample(f.gray, shift(center[i]), f),
                        a = sample(f.gray, shift(outerDark[i]), f),
                        b = sample(f.gray, shift(dark[i]), f),
                        table = sample(f.table_probability, shift(dark[i]), f);
                    paired[i] = Math.sqrt(clamp(gx0[0] * normals[i][0] + gy0[0] * normals[i][1], 0, 2.5) * clamp(-(gx1[0] * normals[i][0] + gy1[0] * normals[i][1]), 0, 2.5));
                    profile[i] = (2 * w[0] - a[0] - b[0]) / 36;
                    ok[i] = [gx0, gy0, gx1, gy1, w, a, b, table].every(v => v[1]) && table[0] > .30 && widths[i] >= .18;
                    if (ok[i]) quality.push(.55 * paired[i] + .45 * clamp(profile[i], -.5, 2));
                }
                const aggregate = robust(quality, .14, .20);
                if (!best || aggregate > best.aggregate) best = {
                    aggregate,
                    paired,
                    profile,
                    ok,
                    widths
                };
            }
            return best;
        }
        const sideScores = [],
            edgeScores = [],
            contrasts = [],
            pairedScores = [],
            stripeScores = [],
            widths = [];
        let ei = 0,
            bi = 0;
        for (const count of [44, 44, 56, 56]) {
            if (mean(valid.border_white.slice(bi, bi + count).map(Number)) >= .24) {
                const s = stripe(projected.border_edge.slice(ei, ei + count), projected.border_edge.slice(ei + count, ei + 2 * count), projected.border_white.slice(bi, bi + count), projected.border_inner.slice(bi, bi + count));
                const pe = robust(s.paired.filter((v, i) => s.ok[i]), .14, .20),
                    sp = robust(s.profile.filter((v, i) => s.ok[i]), .14, .20),
                    edge = robust(filtered('border_edge', ei, ei + 2 * count));
                const contrast = robust(values.border_white.slice(bi, bi + count).flatMap((v, i) => valid.border_white[bi + i] && valid.border_inner[bi + i] ? [(v - values.border_inner[bi + i]) / 30] : []), .16, .20);
                edgeScores.push(edge);
                contrasts.push(contrast);
                pairedScores.push(pe);
                stripeScores.push(sp);
                widths.push(...s.widths.filter((v, i) => s.ok[i]));
                sideScores.push(.46 * pe + .34 * clamp(sp, -.35, 1.5) + .14 * edge + .06 * clamp(contrast, -.25, 1));
            }
            ei += 2 * count;
            bi += count;
        }
        if (sideScores.length < 2) return {
            score: -1.5 + .1 * sideScores.length,
            parts: {
                visible,
                supported_sides: sideScores.length
            }
        };
        const cn = projected.centre_white.length,
            cs = stripe(projected.centre_edge.slice(0, cn), projected.centre_edge.slice(cn, 2 * cn), projected.centre_white, projected.centre_inner.slice(cn, 2 * cn), projected.centre_inner.slice(0, cn)),
            centerPaired = robust(cs.paired.filter((v, i) => cs.ok[i]), .22, .28),
            centerStripe = robust(cs.profile.filter((v, i) => cs.ok[i]), .22, .28),
            mn = projected.middle_edge.length,
            middleValid = [];
        for (let i = 0; i < mn; i++) {
            const a = sample(f.surface_clear, projected.middle_clear[i], f),
                b = sample(f.surface_clear, projected.middle_clear[i + mn], f);
            middleValid.push(valid.middle_edge[i] && a[1] && b[1] && a[0] > .5 && b[0] > .5);
        }
        const border = .82 * mean(sideScores) + .18 * Math.min(...sideScores),
            middle = robust(values.middle_edge.filter((v, i) => middleValid[i]), .18, .24),
            interior = robust(filtered('interior'), .34, .04),
            centerEdge = robust(filtered('centre_edge'), .2, .3),
            area = hullArea(projected.border_white.filter((v, i) => valid.border_white[i])) / (f.width * f.height),
            af = clamp(area / .08, 0, 1) * clamp((1.45 - area) / .25, 0, 1),
            vf = clamp((visible - .30) / .32, 0, 1);
        const score = (.565 * border + .06 * centerPaired + .05 * clamp(centerStripe, -.5, 1.5) + .02 * centerEdge + .075 * middle + .06 * mean(middleValid.map(Number)) + .17 * interior + .025 * Math.min(1, visible / .62)) * (.30 + .70 * af) * (.25 + .75 * vf);
        return {
            score,
            parts: {
                visible,
                supported_sides: sideScores.length,
                projected_area: area,
                border_edge: mean(edgeScores),
                border_contrast: mean(contrasts),
                border_paired_edge: mean(pairedScores),
                border_stripe_response: mean(stripeScores),
                border_projected_width_px: quantile(widths, .5),
                border_structure: border,
                border_side_mean: mean(sideScores),
                border_side_min: Math.min(...sideScores),
                border_side_q25: quantile(sideScores, .25),
                border_side_median: quantile(sideScores, .5),
                border_side_spread: mean(sideScores) - Math.min(...sideScores),
                border_side_balance: clamp(quantile(sideScores, .25) / Math.max(mean(sideScores), 1e-4), .08, 1),
                centre_edge: centerEdge,
                centre_paired_edge: centerPaired,
                centre_stripe_response: centerStripe,
                centre_projected_width_px: quantile(cs.widths.filter((v, i) => cs.ok[i]), .5),
                net_edge:0,net_paired_edge:0,net_stripe_response:0,net_projected_width_px:0,
                middle_edge: middle,
                middle_clear_fraction: mean(middleValid.map(Number)),
                interior_probability: interior
            }
        };
    }

    function boundedBrent(fn, lo, hi, tol = 2e-4) {
        let a = lo,
            b = hi,
            xf = a + .5 * (3 - Math.sqrt(5)) * (b - a),
            nfc = xf,
            fulc = xf,
            fx = fn(xf),
            fnfc = fx,
            ffulc = fx,
            rat = 0,
            e = 0,
            fu = Infinity;
        for (let i = 0; i < 499; i++) {
            const mid = .5 * (a + b),
                t1 = Math.sqrt(2.2e-16) * Math.abs(xf) + tol / 3,
                t2 = 2 * t1;
            if (Math.abs(xf - mid) <= t2 - .5 * (b - a)) break;
            let golden = true;
            if (Math.abs(e) > t1) {
                const r = (xf - nfc) * (fx - ffulc);
                let q = (xf - fulc) * (fx - fnfc),
                    p = (xf - fulc) * q - (xf - nfc) * r;
                q = 2 * (q - r);
                if (q > 0) p = -p;
                q = Math.abs(q);
                const old = e;
                e = rat;
                if (Math.abs(p) < Math.abs(.5 * q * old) && p > q * (a - xf) && p < q * (b - xf)) {
                    rat = p / q;
                    const x = xf + rat;
                    if (x - a < t2 || b - x < t2) rat = t1 * (Math.sign(mid - xf) || 1);
                    golden = false;
                }
            }
            if (golden) {
                e = xf >= mid ? a - xf : b - xf;
                rat = .5 * (3 - Math.sqrt(5)) * e;
            }
            const x = xf + (Math.sign(rat) || 1) * Math.max(Math.abs(rat), t1);
            fu = fn(x);
            if (fu <= fx) {
                if (x >= xf) a = xf;
                else b = xf;
                fulc = nfc;
                ffulc = fnfc;
                nfc = xf;
                fnfc = fx;
                xf = x;
                fx = fu;
            } else {
                if (x < xf) a = x;
                else b = x;
                if (fu <= fnfc || nfc === xf) {
                    fulc = nfc;
                    ffulc = fnfc;
                    nfc = x;
                    fnfc = fu;
                } else if (fu <= ffulc || fulc === xf || fulc === nfc) {
                    fulc = x;
                    ffulc = fu;
                }
            }
        }
        return {
            x: xf,
            fun: fx
        };
    }

    function lineBounds(x, d, bounds) {
        let lo = -Infinity,
            hi = Infinity;
        for (let i = 0; i < x.length; i++)
            if (d[i]) {
                const a = (bounds[i][0] - x[i]) / d[i],
                    b = (bounds[i][1] - x[i]) / d[i];
                lo = Math.max(lo, Math.min(a, b));
                hi = Math.min(hi, Math.max(a, b));
            } return [lo, hi];
    }
    async function powell(fn, start, bounds, options = {}) {
        let evaluations = 0,
            best = {
                x: start.slice(),
                fun: Infinity
            };
        const call = x => {
            const v = fn(x);
            evaluations++;
            if (v < best.fun) best = {
                x: x.slice(),
                fun: v
            };
            return v;
        };
        let x = start.map((v, i) => clamp(v, ...bounds[i])),
            f = call(x),
            previous = x.slice(),
            directions = x.map((_, i) => x.map((_, j) => +(i === j)));
        const search = d => {
            if (d.every(v => v === 0)) return d;
            const [lo, hi] = lineBounds(x, d, bounds);
            if (lo >= hi) return d;
            const v = boundedBrent(t => call(x.map((v, i) => v + t * d[i])), lo, hi, options.xtol ?? 2e-4),
                move = d.map(q => q * v.x);
            x = x.map((v, i) => v + move[i]);
            f = v.fun;
            return move;
        };
        let iteration = 0;
        for (; iteration < (options.maxiter ?? 28); iteration++) {
            if (options.signal?.aborted) throw Error('Calibration canceled');
            const initial = f;
            let index = 0,
                largest = 0;
            for (let i = 0; i < x.length; i++) {
                const before = f;
                search(directions[i]);
                if (before - f > largest) {
                    largest = before - f;
                    index = i;
                }
            }
            options.onIteration?.({
                iteration,
                cost: f,
                bestCost: best.fun,
                evaluations
            });
            await (options.yieldFn?.() || Promise.resolve());
            if (2 * (initial - f) <= (options.ftol ?? 2e-5) * (Math.abs(initial) + Math.abs(f)) + 1e-20) break;
            const d = x.map((v, i) => v - previous[i]);
            previous = x.slice();
            const [, max] = lineBounds(x, d, bounds), test = call(x.map((v, i) => v + Math.min(max, 1) * d[i]));
            if (initial > test) {
                const t = 2 * (initial + test - 2 * f) * (initial - f - largest) ** 2 - largest * (initial - test) ** 2;
                if (t < 0) {
                    const move = search(d);
                    if (move.some(Boolean)) {
                        directions[index] = directions.at(-1);
                        directions[directions.length - 1] = move;
                    }
                }
            }
        }
        return {
            ...best,
            evaluations,
            iterations: iteration + 1
        };
    }

    function basis(up) {
        const z = unit(up);
        let a = [1, 0, 0].map((v, i) => v - z[i] * z[0]);
        if (Math.hypot(...a) < .2) a = [0, 1, 0].map((v, i) => v - z[i] * z[1]);
        const x = unit(a);
        return [x, cross(z, x), z];
    }

    function pose(parameters, up, camera) {
        const [nx, ny, height, yaw] = parameters, [a, b, z] = basis(up), x = a.map((v, i) => Math.cos(yaw) * v + Math.sin(yaw) * b[i]), y = cross(z, x), ray = [(nx * camera.width - camera.cx) / camera.fx, (ny * camera.height - camera.cy) / camera.fy, 1], depth = -height / dot(z, ray), translation = ray.map(v => v * depth), rotation = [x, y, z];
        return {
            rotation,
            translation,
            cameraCenter: rotation.map(v => -dot(v, translation))
        };
    }

    function projectGroups(parameters, up, camera, frame, samples) {
        const p = pose(parameters, up, camera),
            scale = frame.scale;
        const out = {};
        for (const [name, points] of Object.entries(samples)) {
            if (name.startsWith('net_')) continue;
            out[name] = points.map(q => {
                const v = p.translation.map((v, i) => v + p.rotation.reduce((s, col, j) => s + col[i] * q[j], 0));
                return v[2] > 1e-5 ? [(camera.fx * v[0] / v[2] + camera.cx) * scale, (camera.fy * v[1] / v[2] + camera.cy) * scale] : [-1e6, -1e6];
            });
        }
        return out;
    }

    function parametersFromPose(p, camera, sideName) {
        const side = sideName === 'right' ? 1 : -1,
            h = -side * Math.PI / 2 + p.yawDeg * Math.PI / 180,
            d = p.downDeg * Math.PI / 180,
            r = p.rollDeg * Math.PI / 180,
            forward = [Math.cos(d) * Math.cos(h), Math.cos(d) * Math.sin(h), -Math.sin(d)],
            a = [Math.sin(h), -Math.cos(h), 0],
            b = [Math.sin(d) * Math.cos(h), Math.sin(d) * Math.sin(h), Math.cos(d)],
            rows = [a.map((v, i) => v * Math.cos(r) + b[i] * Math.sin(r)), a.map((v, i) => v * Math.sin(r) - b[i] * Math.cos(r)), forward],
            center = [p.alongM, side * (1.525 / 2 + p.distanceM), p.heightAboveTableM],
            t = rows.map(v => -dot(v, center)),
            up = rows.map(v => v[2]),
            [e1, e2] = basis(up),
            x = rows.map(v => v[0]);
        return {
            up,
            parameters: [(camera.fx * t[0] / t[2] + camera.cx) / camera.width, (camera.fy * t[1] / t[2] + camera.cy) / camera.height, center[2], Math.atan2(dot(e2, x), dot(e1, x))]
        };
    }

    function toPose(parameters, up, camera, sideName) {
        const p = pose(parameters, up, camera),
            side = sideName === 'right' ? 1 : -1,
            c = p.cameraCenter,
            cols = p.rotation;
        if (c[1] * side < 0) {
            for (let j = 0; j < 2; j++) {
                c[j] *= -1;
                cols[j] = cols[j].map(v => -v);
            }
        }
        let yaw = Math.atan2(cols[1][2], cols[0][2]) + side * Math.PI / 2;
        while (yaw > Math.PI) yaw -= 2 * Math.PI;
        while (yaw < -Math.PI) yaw += 2 * Math.PI;
        return {
            alongM: c[0],
            distanceM: Math.abs(c[1]) - 1.525 / 2,
            heightAboveTableM: c[2],
            yawDeg: yaw * 180 / Math.PI,
            downDeg: Math.asin(-cols[2][2]) * 180 / Math.PI,
            rollDeg: Math.atan2(cols[2][0], -cols[2][1]) * 180 / Math.PI,
            fovScale: 1,
            netStringThicknessM: .004
        };
    }

    function covariance(fn, p, steps) {
        const n = p.length,
            h = Array.from({
                length: n
            }, () => Array(n).fill(0)),
            center = fn(p);
        for (let i = 0; i < n; i++) {
            const a = p.slice(),
                b = p.slice();
            a[i] += steps[i];
            b[i] -= steps[i];
            h[i][i] = fn(a) - 2 * center + fn(b);
            for (let j = 0; j < i; j++) {
                let v = 0;
                for (const si of [-1, 1])
                    for (const sj of [-1, 1]) {
                        const q = p.slice();
                        q[i] += si * steps[i];
                        q[j] += sj * steps[j];
                        v += si * sj * fn(q) / 4;
                    }
                h[i][j] = h[j][i] = v;
            }
        }
        const raw = h.map(v => v.slice()),
            vectors = h.map((_, i) => h.map((_, j) => +(i === j)));
        for (let k = 0; k < 100; k++) {
            let a = 0,
                b = 1;
            for (let i = 0; i < n; i++)
                for (let j = i + 1; j < n; j++)
                    if (Math.abs(h[i][j]) > Math.abs(h[a][b])) {
                        a = i;
                        b = j;
                    } if (Math.abs(h[a][b]) < 1e-12) break;
            const theta = .5 * Math.atan2(2 * h[a][b], h[b][b] - h[a][a]),
                c = Math.cos(theta),
                s = Math.sin(theta),
                aa = h[a][a],
                bb = h[b][b],
                ab = h[a][b];
            for (let i = 0; i < n; i++)
                if (i !== a && i !== b) {
                    const u = h[i][a],
                        v = h[i][b];
                    h[i][a] = h[a][i] = c * u - s * v;
                    h[i][b] = h[b][i] = s * u + c * v;
                } h[a][a] = c * c * aa - 2 * s * c * ab + s * s * bb;
            h[b][b] = s * s * aa + 2 * s * c * ab + c * c * bb;
            h[a][b] = h[b][a] = 0;
            for (let i = 0; i < n; i++) {
                const u = vectors[i][a],
                    v = vectors[i][b];
                vectors[i][a] = c * u - s * v;
                vectors[i][b] = s * u + c * v;
            }
        }
        const indices = h.map((_, i) => i).sort((a, b) => h[a][a] - h[b][b]);
        return {
            hessian: raw,
            eigenvalues: indices.map(i => h[i][i]),
            directions: indices.map(i => vectors.map(row => row[i]))
        };
    }

    function objective(parameters, up, camera, frame, samples, globalPriors = true) {
        const state = pose(parameters, up, camera),
            distance = Math.hypot(...state.cameraCenter);
        if (!Number.isFinite(distance)) return 4;
        if (distance > 6 || state.cameraCenter[2] < .12 || state.cameraCenter[2] > 2.6) return 3 + Math.max(0, distance - 6);
        const [nx, ny] = parameters;
        if (globalPriors && (nx < .13 || nx > .87 || ny < .14 || ny > .91)) return 2.5 + Math.max(.13 - nx, nx - .87, .14 - ny, ny - .91, 0);
        let visibility = 1;
        if (globalPriors) {
            let visible = 0;
            for (let i = 0; i < 29; i++) {
                const q = [-1.25 + 2.5 * i / 28, 0, .18 + .62 * Math.sin(Math.PI * i / 28)],
                    v = state.translation.map((v, k) => v + state.rotation.reduce((sum, col, j) => sum + col[k] * q[j], 0)),
                    x = camera.fx * v[0] / v[2] + camera.cx,
                    y = camera.fy * v[1] / v[2] + camera.cy;
                if (v[2] > 0 && x >= 0 && x < camera.width && y >= 0 && y < camera.height) visible++;
            }
            visibility = visible / 29;
            if (visibility < .35) return 2 + (.35 - visibility);
        }
        const score = scoreProjectedGroups(projectGroups(parameters, up, camera, frame, samples), frame).score;
        return -score + (globalPriors ? .025 * (((nx - .5) / .37) ** 2 + ((ny - .55) / .40) ** 2) + .08 * (Math.max(0, .62 - visibility) / .27) ** 2 : 0);
    }
    const DELTAS = [
        [.20, .20, .38, .28],
        [.14, .14, .27, .20],
        [.095, .095, .19, .14],
        [.064, .064, .13, .095],
        [.043, .043, .085, .062],
        [.028, .028, .055, .040]
    ];
    // Reference sampled-anchor guard, including the table's 180-degree symmetry.
    function anchorChange(parameters, anchorParameters, up, camera) {
        const p = pose(parameters, up, camera), a = pose(anchorParameters, up, camera);
        const displacementM = Math.min(...[1, -1].map(sign => Math.hypot(...p.cameraCenter.map((v, i) => v - a.cameraCenter[i] * (i < 2 ? sign : 1)))));
        const rotationDeg = Math.min(...[1, -1].map(sign => {
            const trace = p.rotation.reduce((sum, col, i) => sum + dot(col, a.rotation[i]) * (i < 2 ? sign : 1), 0);
            return Math.acos(clamp((trace - 1) / 2, -1, 1)) * 180 / Math.PI;
        }));
        return {displacementM, rotationDeg, accepted:displacementM <= .30 && rotationDeg <= 8};
    }

    async function refine(options) {
        const {
            camera,
            up,
            samples,
            loadLevel
        } = options, widths = [...new Set((options.widths || [408, 612, 816, 1088, 1360, 1632, camera.width]).map(w => Math.min(w, camera.width)))], beamWidth = options.beamWidth ?? 6, diagnostics = [], history = [], cache = new Map();
        const anchor = options.anchorParameters?.slice();
        const change = p => {
            const drift = anchor ? anchorChange(p, anchor, up, camera) : {displacementM:0, rotationDeg:0, accepted:true};
            return {...drift, accepted:drift.accepted && (options.acceptCandidate?.(p) !== false)};
        };
        let beam = options.candidates.filter(p => change(p).accepted).map(x => x.slice());
        if (anchor) beam.push(anchor.slice());
        if (anchor) history.push(anchor.slice());
        if (!beam.length) throw new Error('No valid refinement candidates');
        const load = async w => {
            if (!cache.has(w)) cache.set(w, await loadLevel(w));
            return cache.get(w);
        };
        const evaluate = (p, frame) => scoreProjectedGroups(projectGroups(p, up, camera, frame, samples), frame),
            bounds = (p, d) => p.map((v, j) => [Math.max(v - d[j], [.08, .12, .12, -Infinity][j]), Math.min(v + d[j], [.92, .94, 2.6, Infinity][j])]);
        for (let level = 0; level < widths.length; level++) {
            const frame = await load(widths[level]),
                delta = DELTAS[Math.min(level, 5)],
                fn = p => objective(p, up, camera, frame, samples, options.globalPriors !== false);
            beam.sort((a, b) => fn(a) - fn(b));
            const ranked = [],
                start = beam[0].slice();
            for (const p of beam.slice(0, beamWidth)) {
                const fit = await powell(fn, p, bounds(p, delta), options);
                ranked.push(fit);
                options.onProgress?.({
                    fraction: (level + .5) / widths.length,
                    message: `Prototype Powell alignment ${level+1}/${widths.length}`
                });
            }
            ranked.sort((a, b) => a.fun - b.fun);
            const base = ranked[0].x,
                steps = delta.map((v, i) => Math.max(v * .1, [.0015, .0015, .004, .002][i])),
                cov = covariance(fn, base, steps),
                weakBounds = bounds(base, delta);
            // Preserve the reference implementation's eigenvector ordering.
            for (const direction of cov.directions.slice().reverse().slice(0, options.weakDirections ?? 2))
                for (const radius of [1.5, 3, 6])
                    for (const sign of [-1, 1]) {
                        const p = base.map((v, i) => clamp(v + sign * radius * steps[i] * direction[i], ...weakBounds[i]));
                        ranked.push(await powell(fn, p, weakBounds, {
                            ...options,
                            maxiter: Math.max(8, Math.floor((options.maxiter ?? 28) / 2))
                        }));
                    }
            ranked.sort((a, b) => a.fun - b.fun);
            beam = [];
            let rejectedByAnchor = 0;
            for (const v of ranked) {
                if (!change(v.x).accepted) { rejectedByAnchor++; continue; }
                if (!beam.some(p => Math.hypot(p[0] - v.x[0], p[1] - v.x[1]) < .035 && Math.abs(p[2] - v.x[2]) < .10 && Math.abs(Math.atan2(Math.sin(p[3] - v.x[3]), Math.cos(p[3] - v.x[3]))) < .035)) beam.push(v.x);
                if (beam.length >= beamWidth) break;
            }
            if (!beam.length) beam.push(anchor.slice());
            history.push(...beam.map(p => p.slice()));
            diagnostics.push({
                level,
                width: frame.width,
                height: frame.height,
                before: {
                    parameters: start,
                    cost: fn(start)
                },
                after: {
                    parameters: beam[0],
                    cost: fn(beam[0]),
                    parts: evaluate(beam[0], frame).parts
                },
                covariance: cov,
                rejectedByAnchor,
                anchorParameters: anchor,
                evaluations: ranked.reduce((n, v) => n + v.evaluations, 0)
            });
            // Preserve an untouched sampled branch through every pyramid level.
            if (anchor && !beam.some(p => p.every((v, i) => Math.abs(v - anchor[i]) < 1e-8))) beam.push(anchor.slice());
            if (frame.width < 1088) cache.delete(widths[level]);
            options.onProgress?.({
                fraction: (level + 1) / widths.length,
                message: `Prototype level ${level+1} complete`
            });
        }
        const validation = widths.filter(w => w >= 1088);
        if (!validation.length) validation.push(...widths.slice(-2));
        const rows = [];
        for (const p of history) {
            const costs = [];
            for (const w of validation) costs.push(objective(p, up, camera, await load(w), samples, options.globalPriors !== false));
            const balance = evaluate(p, await load(validation.at(-1))).parts.border_side_balance ?? 1;
            const consistencyPenalty = .10 * (Math.max(0, .16 - balance) / .08) ** 2;
            const drift = change(p), anchorPenalty = .05 * (drift.displacementM / .30) ** 2 + .0125 * (drift.rotationDeg / 8) ** 2;
            rows.push({
                parameters: p,
                meanValidationCost: mean(costs),
                borderSideBalance: balance,
                consistencyPenalty,
                ...drift,
                anchorPenalty,
                cost: mean(costs) + consistencyPenalty + anchorPenalty
            });
        }
        rows.sort((a, b) => a.cost - b.cost);
        return {
            parameters: rows[0].parameters,
            selectedStage: anchor && rows[0].parameters.every((v, i) => Math.abs(v - anchor[i]) < 1e-8) ? 'sampled-fallback' : 'direct-refinement',
            cost: rows[0].cost,
            levels: diagnostics,
            selection: rows,
            method: 'prototype-paired-stripe-powell',
            objective: options.globalPriors === false ? 'prototype surface score; partial-view RANSAC priors' : 'prototype evaluate including global priors'
        };
    }
    return Object.freeze({
        scoreProjectedGroups,
        sample,
        boundedBrent,
        powell,
        pose,
        projectGroups,
        parametersFromPose,
        toPose,
        covariance,
        anchorChange,
        objective,
        refine
    });
});
