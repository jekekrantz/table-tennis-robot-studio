"""Train candidate-ranking checkpoints from a prepared audio detector dataset."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import types
from pathlib import Path

import joblib
import numpy as np
import sklearn
import torch
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (average_precision_score, f1_score, precision_recall_curve,
                             precision_score, recall_score, roc_auc_score)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler


ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "artifacts/audio-detector-training/2026-11-24-25-vision-v1"
DEPLOYED_MODELS = ROOT / "vendor/table_tennis_audio/models"
OUTPUT = DATASET / "trained-weights"

# Import the library modules without its package initializer, which also imports
# the audio-file inference stack. Training operates directly on prepared tensors.
_ttaudio_dir = ROOT / "vendor/table_tennis_audio/ttaudio"
_ttaudio_pkg = types.ModuleType("vendor.table_tennis_audio.ttaudio")
_ttaudio_pkg.__path__ = [str(_ttaudio_dir)]
sys.modules.setdefault("vendor.table_tennis_audio.ttaudio", _ttaudio_pkg)
from vendor.table_tennis_audio.ttaudio.network import LearnedFilterbank


def metrics(y, scores):
    y = np.asarray(y, dtype=np.int8)
    scores = np.asarray(scores, dtype=np.float64)
    if len(np.unique(y)) < 2:
        return {"count": int(len(y)), "positive": int(y.sum()), "averagePrecision": None,
                "rocAuc": None, "threshold": None, "precision": None, "recall": None, "f1": None}
    precision, recall, thresholds = precision_recall_curve(y, scores)
    f = 2 * precision * recall / np.maximum(precision + recall, 1e-12)
    ix = int(np.argmax(f[:-1])) if len(thresholds) else 0
    threshold = float(thresholds[ix]) if len(thresholds) else .5
    pred = scores >= threshold
    return {"count": int(len(y)), "positive": int(y.sum()),
            "averagePrecision": float(average_precision_score(y, scores)),
            "rocAuc": float(roc_auc_score(y, scores)), "threshold": threshold,
            "precision": float(precision_score(y, pred, zero_division=0)),
            "recall": float(recall_score(y, pred, zero_division=0)),
            "f1": float(f1_score(y, pred, zero_division=0))}


def selected_threshold(validation_y, validation_scores):
    p, r, thresholds = precision_recall_curve(validation_y, validation_scores)
    if not len(thresholds):
        return .5
    f = 2 * p[:-1] * r[:-1] / np.maximum(p[:-1] + r[:-1], 1e-12)
    return float(thresholds[int(np.argmax(f))])


def threshold_metrics(y, scores, threshold):
    pred = np.asarray(scores) >= float(threshold)
    return {"threshold": float(threshold), "precision": float(precision_score(y, pred, zero_division=0)),
            "recall": float(recall_score(y, pred, zero_division=0)),
            "f1": float(f1_score(y, pred, zero_division=0))}


def ranking_metrics(y, scores, event_ids, split):
    y, scores = np.asarray(y), np.asarray(scores)
    groups = {}
    for i, (event, split_name) in enumerate(zip(event_ids, split)):
        if split_name == "train" or not event:
            continue
        groups.setdefault(event, []).append(i)
    groups = [indices for indices in groups.values() if np.any(y[indices] == 1)]
    result = {"eventsWithPositive": len(groups)}
    for k in (1, 3, 5, 12):
        hits = 0
        for indices in groups:
            ranked = sorted(indices, key=lambda i: -scores[i])[:k]
            hits += int(np.any(y[ranked] == 1))
        result[f"hitAt{k}"] = hits / max(1, len(groups))
    return result


def predict_cnn(model, patches, batch_size=512):
    model.eval()
    outputs = []
    with torch.inference_mode():
        for start in range(0, len(patches), batch_size):
            batch = torch.from_numpy(patches[start:start + batch_size]).to(dtype=torch.float32)
            outputs.append(model(batch).cpu().numpy())
    return np.concatenate(outputs) if outputs else np.empty(0, dtype=np.float32)


def train_cnn(x, y, weights, validation_x, validation_y, validation_weights, *, seed=20261126,
              max_epochs=28, patience=5, batch_size=256, learning_rate=7e-4, threads=4):
    torch.set_num_threads(threads)
    torch.manual_seed(seed)
    np.random.seed(seed)
    model = LearnedFilterbank(16, 24)
    optimizer = torch.optim.AdamW(model.parameters(), lr=learning_rate, weight_decay=1e-4)
    x_t = torch.from_numpy(x)
    y_t = torch.from_numpy(y.astype(np.float32))
    w_t = torch.from_numpy(weights.astype(np.float32))
    val_x_t = torch.from_numpy(validation_x)
    val_y_t = torch.from_numpy(validation_y.astype(np.float32))
    val_w_t = torch.from_numpy(validation_weights.astype(np.float32))
    positive_weight = float(np.sum(y == 0) / max(1, np.sum(y == 1)))
    pos_weight = torch.tensor(positive_weight, dtype=torch.float32)
    best_ap = -1.0
    best_epoch = 0
    best_state = None
    stale = 0
    history = []
    for epoch in range(1, max_epochs + 1):
        model.train()
        order = torch.randperm(len(y_t))
        running = 0.0
        for start in range(0, len(order), batch_size):
            ids = order[start:start + batch_size]
            optimizer.zero_grad(set_to_none=True)
            logits = model(x_t[ids])
            loss_rows = torch.nn.functional.binary_cross_entropy_with_logits(
                logits, y_t[ids], pos_weight=pos_weight, reduction="none")
            loss = torch.mean(loss_rows * w_t[ids])
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            optimizer.step()
            running += float(loss.detach()) * len(ids)
        val_logits = predict_cnn(model, validation_x)
        val_prob = 1.0 / (1.0 + np.exp(-np.clip(val_logits, -60, 60)))
        val_metrics = metrics(validation_y, val_prob)
        # Weak label weights affect fitting; standard PR-AUC measures unweighted heldout ranking.
        history.append({"epoch": epoch, "trainLoss": running / max(1, len(y_t)),
                        "validationAveragePrecision": val_metrics["averagePrecision"],
                        "validationRocAuc": val_metrics["rocAuc"]})
        ap = float(val_metrics["averagePrecision"] or 0.0)
        if ap > best_ap + 1e-5:
            best_ap, best_epoch, stale = ap, epoch, 0
            best_state = {key: value.detach().cpu().clone() for key, value in model.state_dict().items()}
        else:
            stale += 1
            if stale >= patience:
                break
    if best_state is None:
        raise RuntimeError("CNN training did not produce a checkpoint")
    model.load_state_dict(best_state)
    return model, {"bestEpoch": best_epoch, "bestValidationAveragePrecision": best_ap,
                   "positiveClassWeight": positive_weight, "history": history}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--max-epochs", type=int, default=28)
    parser.add_argument("--patience", type=int, default=5)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    with np.load(args.dataset / "training-data.npz") as data:
        x = data["prescore_features"]
        patches = data["cnn_patches"]
        y = data["labels"]
        sample_weights = data["sample_weights"]
        split = data["split"].astype(str)
        event_ids = data["event_ids"].astype(str)
    train_mask, validation_mask, test_mask = (split == "train", split == "validation", split == "test")
    if not np.any(train_mask) or not np.any(validation_mask) or not np.any(test_mask):
        raise ValueError("Dataset must contain train, validation, and test samples")
    X_train, y_train, w_train = x[train_mask], y[train_mask], sample_weights[train_mask]
    X_val, y_val = x[validation_mask], y[validation_mask]
    X_test, y_test = x[test_mask], y[test_mask]

    # Match the deployed prescorer's standardization, class weighting, and C.
    prescorer = Pipeline([
        ("standardscaler", StandardScaler()),
        ("logisticregression", LogisticRegression(C=.25, class_weight="balanced",
                                                    max_iter=1000, solver="lbfgs")),
    ])
    prescorer.fit(X_train, y_train,
                  logisticregression__sample_weight=w_train)
    joblib.dump(prescorer, args.output / "prescorer.joblib", compress=3)

    old_prescorer = joblib.load(DEPLOYED_MODELS / "prescorer.joblib")
    old_prescore = old_prescorer.predict_proba(x)[:, 1]
    new_prescore = prescorer.predict_proba(x)[:, 1]

    old_checkpoint = torch.load(DEPLOYED_MODELS / "cnn.pt", map_location="cpu", weights_only=False)
    old_cnn = LearnedFilterbank(int(old_checkpoint["filters"]), int(old_checkpoint["width"]))
    old_cnn.load_state_dict(old_checkpoint["state_dict"])
    old_logits = predict_cnn(old_cnn, patches)
    old_cnn_scores = 1.0 / (1.0 + np.exp(-np.clip(old_logits, -60, 60)))

    cnn, training = train_cnn(
        patches[train_mask], y_train, w_train, patches[validation_mask], y_val,
        sample_weights[validation_mask], max_epochs=args.max_epochs, patience=args.patience,
        batch_size=args.batch_size, threads=args.threads)
    new_logits = predict_cnn(cnn, patches)
    new_cnn_scores = 1.0 / (1.0 + np.exp(-np.clip(new_logits, -60, 60)))
    new_cnn_checkpoint = {"filters": 16, "width": 24, "state_dict": cnn.state_dict(),
                          "training": {"seed": 20261126, "bestEpoch": training["bestEpoch"],
                                       "validationAveragePrecision": training["bestValidationAveragePrecision"]}}
    torch.save(new_cnn_checkpoint, args.output / "cnn.pt")

    validation_thresholds = {
        "deployedPrescorer": selected_threshold(y_val, old_prescore[validation_mask]),
        "newPrescorer": selected_threshold(y_val, new_prescore[validation_mask]),
        "deployedCnn": selected_threshold(y_val, old_cnn_scores[validation_mask]),
        "newCnn": selected_threshold(y_val, new_cnn_scores[validation_mask]),
    }
    all_scores = {"deployedPrescorer": old_prescore, "newPrescorer": new_prescore,
                  "deployedCnn": old_cnn_scores, "newCnn": new_cnn_scores}
    report = {
        "schema": "table-tennis-audio-ransac-training-results/v1",
        "dataset": str(args.dataset.resolve()),
        "library": "vendor/table_tennis_audio",
        "versions": {"torch": torch.__version__, "scikitLearn": sklearn.__version__,
                     "numpy": np.__version__},
        "training": {**training, "samples": int(train_mask.sum()),
                     "positive": int(y_train.sum()), "negative": int((y_train == 0).sum()),
                     "prescorerC": .25, "prescorerClassWeight": "balanced",
                     "prescorerUsesWeakSampleWeights": True},
        "evaluation": {},
        "thresholdsSelectedOnValidation": validation_thresholds,
        "notes": [
            "All scores are candidate-level metrics on the vision-labeled dataset, not independent physical timing accuracy.",
            "Validation and test each hold out one complete Nov 24 WAV recording; the two heldout files are from the same date and setup.",
            "Nov 25 contributes training samples only because it is one recording.",
            "The camera/audio offset remains provisional. No packaged model file was overwritten.",
        ],
    }
    for split_name, mask in (("validation", validation_mask), ("test", test_mask)):
        report["evaluation"][split_name] = {}
        for model_name, scores in all_scores.items():
            report["evaluation"][split_name][model_name] = {
                "ranking": metrics(y[mask], scores[mask]),
                "thresholdMetrics": threshold_metrics(y[mask], scores[mask],
                                                       validation_thresholds[model_name]),
                "eventRanking": ranking_metrics(y[mask], scores[mask], event_ids[mask], split[mask]),
            }
    hashes = {}
    for name in ("prescorer.joblib", "cnn.pt"):
        raw = (args.output / name).read_bytes()
        hashes[name] = hashlib.sha256(raw).hexdigest()
    report["sha256"] = hashes
    report["output"] = str(args.output.resolve())
    (args.output / "training-report.json").write_text(json.dumps(report, indent=2) + "\n")
    (args.output / "training-history.json").write_text(json.dumps(training["history"], indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
