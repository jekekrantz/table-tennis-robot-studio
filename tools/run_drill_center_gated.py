"""Replay RANSAC and flight refinement over the saved detector outputs."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

import cv2

from tools.analyze_drill_dataset import load_recording
from tools.drill_workspace import read_json, write_json
from tools.inspect_drill_ransac import calculate
from tools.fit_drill_shared_lighting import calculate as fit_shared_lighting
from tools.refine_drill_ransac_hypothesis import refine
from tools.refit_drill_ransac_spin import refit_spin


@lru_cache(maxsize=2)
def recording_data(source):
    return load_recording(source)


def process(task):
    source, folder, output, number, draws, cached, unlinked, sampler = task
    cv2.setNumThreads(1)
    token = source.name.split("-")[2]
    path = output / "ransac-review" / token / f"{number}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    trace_path = output / source.name / "refinement" / f"{number}.json"
    try:
        patches = {} if (not cached and (folder/"detection-refinement.json").is_file()
                          and (folder/"diagnostic-backgrounds"/f"{number}.png").is_file()) else None
        report = calculate(source, folder, number, draws, compact=True, image_patches=patches,
                           unlinked_proposals=unlinked, sampler=sampler)
        label = "Grouped detections + spin"
        if patches and not unlinked:
            try:
                fit_shared_lighting(source,folder,number,report,None,image_patches=patches)
            except ValueError as error:
                report["sharedLightingUnavailable"] = str(error)
            if "Shared lighting + spin" in report["variants"]:
                label = "Shared lighting + spin"
        if label not in report["variants"]:
            candidates = refit_spin(recording_data(source), folder, report, variant="Grouped detections")
            report["variants"][label] = candidates
        else:
            candidates = report["variants"][label]
        write_json(path, report)
        if not candidates:
            return source.name, number, None, "No spin hypothesis with support on both sides"
        result = refine(source, folder, report, number, label)
        tail_trim=result.get("residualStableTailTrim",{})
        if tail_trim.get("applied") and tail_trim.get("rounds"):
            stable_end=min(round_["lastStableFrame"] for round_ in tail_trim["rounds"])
            sample_id=result.get("ransacInitialization",{}).get("sample")
            for hypothesis in report["variants"].get(label,[]):
                if hypothesis.get("id")==sample_id:
                    hypothesis["displayEndFrame"]=min(
                        hypothesis.get("displayEndFrame",stable_end),stable_end)
                    hypothesis["displayEndReason"]="Clipped to final residual-stable rebound endpoint"
                    hypothesis["residualTailTrim"]=tail_trim
                    break
            write_json(path,report)
    except (ValueError, KeyError, IndexError, OSError) as error:
        return source.name, number, None, str(error)
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(trace_path, result.pop("refinement"))
    return source.name, number, result, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", type=Path)
    parser.add_argument("analysis", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=10, choices=range(1, 13))
    parser.add_argument("--draws", type=int, default=150)
    parser.add_argument("--sampler", choices=("weighted","prosac"), default="prosac",
                        help="Candidate sampling: weighted roulette or progressive quality-ranked sampling")
    parser.add_argument("--cached-detections", action="store_true", help="Skip image-backed candidate and lighting refits")
    parser.add_argument("--unlinked-proposals", action="store_true",
                        help="Run RANSAC over every saved per-frame detector proposal, without using temporal links")
    parser.add_argument("--run", action="append", help="Replay only these recording timestamp tokens")
    parser.add_argument("--shot", type=int, action="append", help="Replay only these shot numbers")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    tasks, reports = [], {}
    previous_outcomes = output / "center-gated-outcomes.json"
    outcome_map = ({(row["run"],row["shot"]):row for row in read_json(previous_outcomes)}
                   if previous_outcomes.is_file() else {})
    for source in sorted(args.recordings.resolve().glob("drill-run-*")):
        if args.run and source.name.split("-")[2] not in args.run:
            continue
        folder = args.analysis.resolve() / source.name
        target = output / source.name
        target.mkdir(exist_ok=True)
        for asset in folder.iterdir():
            if asset.name in {"trajectories.json","refinement"}:
                continue
            link = target / asset.name
            if not link.exists():
                link.symlink_to(asset.resolve(), target_is_directory=asset.is_dir())
        existing_output_report = target / "trajectories.json"
        report = read_json(existing_output_report if existing_output_report.is_file()
                           else folder / "trajectories.json")
        reports[source.name] = report
        observations = read_json(folder/"observations.json")["shots"]
        if args.unlinked_proposals:
            proposals = read_json(folder/"candidate-proposals.json")["shots"]
            proposal_counts = {row["number"]:sum(bool(frame["candidates"]) for frame in row["frames"])
                               for row in proposals}
        misfires = source/"shot-outcomes.json"
        excluded = set(read_json(misfires)["misfires"]) if misfires.is_file() else set()
        for shot in observations:
            number = shot["number"]
            if args.shot and number not in args.shot:
                continue
            support_count = proposal_counts.get(number,0) if args.unlinked_proposals else len(shot["observations"])
            if number in excluded or support_count < 23:
                reason=("Recorded misfire" if number in excluded else
                        "Fewer than 23 frames with proposals" if args.unlinked_proposals else
                        "Fewer than 23 detections")
                outcome_map[(source.name,number)]={"run":source.name,"shot":number,
                                                   "updated":False,"reason":reason}
                row=next(row for row in report["shots"] if row["number"]==number)
                row.clear();row.update(number=number,
                                       status="misfire" if number in excluded else "no_track",
                                       fitFailureReason=reason)
                continue
            tasks.append((source,folder,output,number,args.draws,args.cached_detections,
                          args.unlinked_proposals,args.sampler))
    print(f"Replaying {len(tasks)} shots across {len(reports)} recordings", flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for index, (run, number, fit, error) in enumerate(pool.map(process,tasks),1):
            outcome_map[(run,number)]={"run":run,"shot":number,
                                       "updated":fit is not None,"reason":error}
            report = reports[run]
            i = next(i for i, row in enumerate(report["shots"]) if row["number"]==number)
            if fit is not None:
                report["shots"][i] = {"number":number, **fit}
            else:
                report["shots"][i] = {"number":number,"status":"no_track",
                                      "fitFailureReason":error}
            if index % 25 == 0 or index == len(tasks):
                print(f"Processed {index}/{len(tasks)}", flush=True)
    for run, report in reports.items():
        write_json(output/run/"trajectories.json", report)
    write_json(output/"center-gated-outcomes.json",
               sorted(outcome_map.values(),key=lambda row:(row["run"],row["shot"])))


if __name__ == "__main__":
    main()
