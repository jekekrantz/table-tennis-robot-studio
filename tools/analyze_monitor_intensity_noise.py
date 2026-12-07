"""Measure lag-dependent luma repeatability inside tagged real 720p240 windows."""
import argparse
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np


INTENSITY_EDGES = [32, 64, 96, 128, 160, 192, 224]
GRADIENT_EDGES = [-4, -1, 1, 4]
COMPONENTS = ("raw", "frameMean", "tileMeansAroundFrameMean", "withinTile")


def variogram_parts(samples, tiles, cells=None):
    """Return sums of squared differences / 2 and counts, separately at each lag."""
    samples = np.asarray(samples, dtype=np.float64)
    if samples.ndim != 2 or samples.shape[0] < 2 or samples.shape[1] == 0:
        raise ValueError("A variogram needs at least two frames and one pixel")
    _, tiles, sizes = np.unique(tiles, return_inverse=True, return_counts=True)
    pixels = samples.shape[1]
    if len(tiles) != pixels:
        raise ValueError("Tile count does not match pixel count")
    # Removing a separate mean from every tile includes some genuine pixel noise.
    # These are descriptive decompositions of precisely the same pixel support.
    tile_means = np.stack([np.bincount(tiles, x, minlength=len(sizes))/sizes for x in samples])
    means = samples.mean(axis=1)
    n_lags = samples.shape[0]-1
    stats = np.zeros((n_lags, 1+len(COMPONENTS)))
    conditional = None
    if cells is not None:
        n_cells = (len(INTENSITY_EDGES)+1)*(len(GRADIENT_EDGES)+1)**2
        cell_counts = np.bincount(cells, minlength=n_cells)
        conditional = np.zeros((n_cells, n_lags, 3))
    for k in range(1, n_lags+1):
        diff = samples[k:]-samples[:-k]
        md = means[k:]-means[:-k]
        td = tile_means[k:]-tile_means[:-k]
        pixel = diff-td[:, tiles]
        raw_sse = np.einsum("ij,ij->j", diff, diff)
        pixel_sse = np.einsum("ij,ij->j", pixel, pixel)
        stats[k-1] = (diff.size, .5*raw_sse.sum(), .5*pixels*(md @ md),
                      .5*np.sum((td-md[:, None])**2*sizes), .5*pixel_sse.sum())
        if conditional is not None:
            conditional[:, k-1, 0] = cell_counts * len(diff)
            conditional[:, k-1, 1] = .5*np.bincount(cells, raw_sse, minlength=n_cells)
            conditional[:, k-1, 2] = .5*np.bincount(cells, pixel_sse, minlength=n_cells)
    return stats, conditional


def plateau_variance(variogram, relative_tolerance=.1):
    """Candidate variance when three separated late lags agree, in variance units."""
    g = np.asarray(variogram, float)
    if len(g) < 5 or not np.isfinite(g).all() or np.any(g < 0):
        return None
    idx = np.linspace((len(g)-1)//2, len(g)-1, 3).round().astype(int)
    tail = g[idx]
    variance = float(tail.mean())
    if variance <= 0 or np.ptp(tail) > relative_tolerance*variance:
        return None
    return variance


def mean_variance(variance, variogram, n):
    """Variance of a stationary n-frame mean with Cov(k) = variance-G(k)."""
    if variance is None:
        return None
    if n < 1 or len(variogram) < n-1:
        raise ValueError("Missing lags needed for the requested mean length")
    lags = np.arange(1, n)
    cov = variance - np.asarray(variogram, float)[:n-1]
    value = (n*variance + 2*np.dot(n-lags, cov))/n**2
    return float(value) if value >= 0 else None


def reference_mean_candidates(variance, variogram):
    return {
        "candidateSaved3FrameMeanVarianceCode2": mean_variance(variance, variogram, 3),
        "candidateReferenceMeanVarianceCode2": mean_variance(variance, variogram, 10),
    }


def summarize(stats):
    sums = np.asarray(stats)
    variograms = sums[:, 1:]/sums[:, :1]
    result = {"framePairsTimesPixels": sums[:, 0].astype(int).tolist(),
              "variogramCode2": {name: v.tolist() for name, v in zip(COMPONENTS, variograms.T)}}
    for name in ("raw", "withinTile"):
        g = result["variogramCode2"][name]
        variance = plateau_variance(g)
        result[name+"Noise"] = {
            "status": "unidentified" if variance is None else "candidate-within-window-plateau",
            "candidateSigmaCode": None if variance is None else variance**.5,
            **reference_mean_candidates(variance, g)}
    return result


def conditional_summary(conditional):
    rows = []
    for i, a in enumerate(conditional):
        # At lag 9 there is one frame pair per 10-frame window.
        if a[-1, 0] < 100:
            continue
        ii, gx, gy = np.unravel_index(i, (len(INTENSITY_EDGES)+1,)+(len(GRADIENT_EDGES)+1,)*2)
        raw, pixel = (a[:, 1:]/a[:, :1]).T
        variance = plateau_variance(raw)
        rows.append({"intensityBin": int(ii), "gxBin": int(gx), "gyBin": int(gy),
                     "sampledPixelWindows": int(a[-1, 0]),
                     "rawVariogramCode2": raw.tolist(), "withinTileVariogramCode2": pixel.tolist(),
                     "candidateSigmaCode": None if variance is None else variance**.5,
                     **reference_mean_candidates(variance, raw)})
    return rows


def capture_windows(video_path, captures):
    """Sequential decode avoids repeated seek/decode across H.264 GOPs."""
    video = cv2.VideoCapture(str(video_path))
    try:
        video.set(cv2.CAP_PROP_ORIENTATION_AUTO, 0)
        if not video.isOpened():
            raise ValueError(f"Cannot open {video_path}")
        if (int(video.get(cv2.CAP_PROP_FRAME_WIDTH)), int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))) != (1280,720):
            raise ValueError(f"Unexpected image size in {video_path}")
        index = 0
        for row in sorted(captures, key=lambda x:x["frameWindow"][0]):
            start, end = row["frameWindow"]
            if start < index or end-start != 10:
                raise ValueError(f"Expected ordered separate 10-frame windows in {video_path}: {start}, {end}")
            stack = []
            while index < end:
                if not video.grab():
                    raise ValueError(f"Could not decode frame {index} in {video_path}")
                if index >= start:
                    ok, bgr = video.retrieve()
                    if not ok:
                        raise ValueError(f"Could not retrieve frame {index} in {video_path}")
                    stack.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY))
                index += 1
            yield row, stack
    finally:
        video.release()


def analyze(session_path, dataset_path, split_path, stride, tile_size, include_holdout):
    if min(stride, tile_size) < 1 or stride >= tile_size:
        raise ValueError("Pixel stride must be positive and smaller than the tile size")
    session, dataset, split = [json.loads(p.read_text()) for p in (session_path, dataset_path, split_path)]
    train, held = set(split["trainingPoses"]), set(split["heldOutPoses"])
    if not train or train & held:
        raise ValueError("Expected a nonempty training split disjoint from held-out poses")
    masks, videos = {}, {}
    for c in dataset["captures"]:
        pose = int(c["pose"])
        path = (dataset_path.parent/c["scoringMaskPath"]).resolve()
        if masks.setdefault(pose, path) != path:
            raise ValueError(f"Dataset has different masks for pose {pose}")
        videos.setdefault(pose,set()).add(Path(c["rawVideoPath"]).resolve())
    seqs = {int(s["pose"]): s for s in session["modes"]["720p240"]["directAlignmentCaptureSequences"]}
    chosen = train | held if include_holdout else train
    if chosen - (masks.keys() & seqs.keys()):
        raise ValueError("Selected pose missing a session sequence or a fixed dataset mask")
    report = {
        "schema": "monitor-window-intensity-noise/v1", "session": str(session_path.resolve()),
        "maskDataset": str(dataset_path.resolve()), "splitSource": str(split_path.resolve()),
        "trainingPoses": sorted(train), "heldOutPoses": sorted(held), "processedPoses": sorted(chosen),
        "excludedSessionPoses": sorted(seqs.keys()-chosen), "lagsFrames": list(range(1, 10)),
        "sampleStridePx": stride, "sampleOriginPx": [0,0], "tileSizePx": tile_size,
        "referenceWindowIndices": {"candidateSaved3FrameMeanVarianceCode2": [4,5,6],
                                   "candidateReferenceMeanVarianceCode2": list(range(10))},
        "intensityBinEdgesCode": INTENSITY_EDGES, "signedGradientBinEdgesCodePerPx": GRADIENT_EDGES,
        "method": "Each variogram entry is sum of squared decoded OpenCV BGR-to-gray pair differences divided by twice the number of pixel-pairs at that lag. Frame mean, tile mean minus frame mean, and residual from tile mean partition raw variance exactly. Tile means include some random noise. Conditional bins use the in-window mean and its native 3x3 Sobel X/Y gradients scaled by 1/8, for descriptive training-only estimates.",
        "noiseInterpretation": "Stationarity gives G(k)=variance-covariance(k). A candidate plateau requires G(5), G(7), G(9) spread <=10% of their mean. It also requires positive variance. A short-window plateau alone cannot prove independent repeats. If there is no plateau, sigma and reference mean variance remain unidentified. Drift and shared H.264 coding can affect all lags. For n=3 or n=10 use Var(mean)=(n*variance+2*sum((n-k)*(variance-G(k))))/n^2 using lags 1 through n-1. The three-frame candidate refers to the saved central frames [4,5,6]. A negative candidate result is omitted. Independent recordings are needed when stationary variance cannot be identified.",
        "maskSource": dataset.get("scoringMaskSource"), "maskHashesByPose": {}, "groups": {}, "windows": []}
    by_group, by_cells = {}, {}
    for pose in sorted(chosen):
        path = masks[pose]
        mask = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if mask is None or mask.shape != (720,1280):
            raise ValueError(f"Mask should be 1280x720: {path}")
        report["maskHashesByPose"][pose] = hashlib.sha256(path.read_bytes()).hexdigest()
        y,x = np.nonzero(mask[::stride,::stride])
        y,x = y*stride,x*stride
        tiles = (y//tile_size)*((1280+tile_size-1)//tile_size)+x//tile_size
        partition = "train" if pose in train else "holdout"
        captures = seqs[pose]["captures"]
        raw_paths = {Path(c["videoPath"]).resolve() for c in captures}
        if len(raw_paths)!=1 or raw_paths != videos[pose]:
            raise ValueError(f"Session video differs from the fixed mask dataset at pose {pose}")
        for row, frames in capture_windows(next(iter(raw_paths)), captures):
            profile = row["profile"]
            setting = f"{row['processingProfile']}/{profile['exposureTimeNs']}ns/ISO{profile['iso']}"
            group = f"{partition}/{setting}/{row['family']}"
            samples = np.stack([f[y,x] for f in frames])
            cells = None
            if pose in train:
                mean = np.mean(frames, axis=0, dtype=np.float32)
                gx = cv2.Sobel(mean,cv2.CV_32F,1,0,ksize=3,scale=.125)[y,x]
                gy = cv2.Sobel(mean,cv2.CV_32F,0,1,ksize=3,scale=.125)[y,x]
                cells = np.ravel_multi_index((np.digitize(mean[y,x],INTENSITY_EDGES),
                                               np.digitize(gx,GRADIENT_EDGES),
                                               np.digitize(gy,GRADIENT_EDGES)),(8,5,5))
            stats, conditional = variogram_parts(samples, tiles, cells)
            if group not in by_group:
                by_group[group] = np.zeros_like(stats)
                if conditional is not None:
                    by_cells[group] = np.zeros_like(conditional)
            by_group[group] += stats
            if conditional is not None:
                by_cells[group] += conditional
            report["windows"].append({"pose": pose, "partition": partition, "target": row["target"],
                "frameWindow": row["frameWindow"], "setting": setting, "family": row["family"],
                "sampledPixels": len(x), **summarize(stats)})
    for name,a in by_group.items():
        report["groups"][name] = summarize(a)
        if name in by_cells:
            report["groups"][name]["trainingConditionalBins"] = conditional_summary(by_cells[name])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("session","dataset","split","output"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--stride", type=int, default=16)
    parser.add_argument("--tile-size", type=int, default=64)
    parser.add_argument("--include-holdout", action="store_true", help="Emit separate holdout diagnostics, without fitting conditional bins to them")
    args = parser.parse_args()
    report = analyze(args.session, args.dataset, args.split, args.stride, args.tile_size, args.include_holdout)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print(f"{len(report['windows'])} windows from {len(report['processedPoses'])} poses -> {args.output}")


if __name__ == "__main__":
    main()
