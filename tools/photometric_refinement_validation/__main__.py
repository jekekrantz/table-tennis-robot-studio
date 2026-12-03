"""Run independent synthetic truth and model comparison benchmarks."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

from .benchmark import (
    MODEL_PRESETS,
    SPLIT_MANIFEST,
    load_refiner,
    model_matrix,
    one_factor_ablation_matrix,
    random_suite,
    run_benchmark,
    smoke_suite,
    write_report,
)
from .truth import make_fixture, save_fixture


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("smoke", "random"), default="smoke")
    parser.add_argument("--seed-group", choices=("development", "heldout"), default="development")
    parser.add_argument("--count", type=int, default=64,
                        help="Number of fixtures for --suite random (default: 64).")
    parser.add_argument("--supersample", type=int, default=6,
                        help="Spatial truth integration samples per pixel axis (default: 6).")
    parser.add_argument("--refiner", help="Optional Python plugin as module.path:factory_name.")
    parser.add_argument("--models", help="Comma-separated B0-B5 model presets; default is candidate-baseline without a plugin and B0-B5 with one.")
    parser.add_argument("--ablation", action="store_true",
                        help="Run the one-factor model/response/PSF/compositor/likelihood menu.")
    parser.add_argument("--psf", default="gaussian-covariance")
    parser.add_argument("--compositor", default="local-blurred-background-approximation")
    parser.add_argument("--response", default="power-law-offset")
    parser.add_argument("--likelihood", default="background-ggd")
    parser.add_argument("--output", type=Path,
                        help="Report basename or .json path; writes matching JSON and CSV files.")
    parser.add_argument("--emit-fixtures", type=Path,
                        help="Also save each generated fixture as NPZ plus a JSON sidecar in this directory.")
    parser.add_argument("--manifest", type=Path,
                        help="Write the fixed development/held-out seed manifest here.")
    parser.add_argument("--options-json", type=Path,
                        help="Optional JSON object passed to the refiner's options argument.")
    return parser.parse_args()


def main() -> None:
    args = _arguments()
    if args.supersample < 1:
        raise SystemExit("--supersample must be positive")
    if args.manifest:
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        args.manifest.write_text(json.dumps(SPLIT_MANIFEST, indent=2, sort_keys=True) + "\n")
    if args.suite == "smoke":
        cases = smoke_suite()
        seed_group = "development"
    else:
        cases = random_suite(args.count, args.seed_group)
        seed_group = args.seed_group

    refiner = load_refiner(args.refiner)
    has_plugin = args.refiner is not None
    if args.ablation:
        models = one_factor_ablation_matrix()
    elif args.models:
        models = model_matrix([item.strip() for item in args.models.split(",") if item.strip()],
                              args.psf, args.compositor, args.response, args.likelihood)
    elif has_plugin:
        models = model_matrix(list(MODEL_PRESETS), args.psf, args.compositor,
                              args.response, args.likelihood)
    else:
        models = model_matrix(["candidate-baseline"], args.psf, args.compositor,
                              args.response, args.likelihood)

    fixtures = []
    generation_seconds = {}
    for spec, seed in cases:
        start = time.perf_counter()
        fixture = make_fixture(spec, seed, args.supersample)
        generation_seconds[spec.case_id] = time.perf_counter() - start
        fixture.truth["seedGroup"] = seed_group
        fixtures.append(fixture)
        if args.emit_fixtures:
            path = args.emit_fixtures / f"{spec.case_id}.npz"
            save_fixture(fixture, path)

    options = {}
    if args.options_json:
        options = json.loads(args.options_json.read_text())
        if not isinstance(options, dict):
            raise SystemExit("--options-json must contain a JSON object")
    rows, summary = run_benchmark(fixtures, refiner, models, seed_group, options)
    if args.output:
        report_base = args.output
    else:
        suffix = "plugin" if has_plugin else "candidate-baseline"
        report_base = Path("evaluation/photometric_refinement") / f"{args.suite}-{seed_group}-{suffix}"
    metadata = {
        "suite": args.suite,
        "seedGroup": seed_group,
        "splitId": SPLIT_MANIFEST["splitId"],
        "fixtureCount": len(fixtures),
        "modelIds": [model["modelId"] for model in models],
        "refiner": args.refiner or "candidate-baseline-mock",
        "refinerIsProduction": False if not has_plugin else None,
        "refinerVerification": ("explicit candidate baseline mock" if not has_plugin
                                else "plugin loaded; production status is unverified"),
        "spatialSupersample": int(args.supersample),
        "fixtureGenerationSeconds": generation_seconds,
        "seedManifest": SPLIT_MANIFEST,
        "fixtureSpecs": [fixture.truth["spec"] for fixture in fixtures],
        "commands": {
            "smoke": "python -m tools.photometric_refinement_validation --suite smoke",
            "randomDevelopment": "python -m tools.photometric_refinement_validation --suite random --seed-group development --count 128",
            "randomHeldOut": "python -m tools.photometric_refinement_validation --suite random --seed-group heldout --count 128",
            "ablation": "python -m tools.photometric_refinement_validation --suite random --seed-group development --count 128 --refiner package.module:factory --ablation",
        },
    }
    json_path, csv_path = write_report(report_base, rows, summary, metadata)
    print(f"Fixtures: {len(fixtures)} ({seed_group})")
    print(f"Models: {', '.join(model['modelId'] for model in models)}")
    print(f"JSON report: {json_path}")
    print(f"CSV report:  {csv_path}")
    if args.emit_fixtures:
        print(f"Fixtures:    {args.emit_fixtures}")


if __name__ == "__main__":
    main()
