# Table tennis audio impact detector

`AudioImpactSystem.score_audio_range` returns a CNN impact response along the
entire WAV-relative audio timeline. By default it returns one value every 4 ms,
matching the model's STFT hop. The values are sigmoid CNN outputs for
event-centered audio patches; they are ranking responses, not calibrated
probabilities.

```python
from ttaudio import AudioImpactSystem
from ttaudio.inference import read_audio

system = AudioImpactSystem(
    prescorer_path="artifacts/audio-detector-training/2026-11-24-25-vision-v1/trained-weights/prescorer.joblib",
    cnn_path="artifacts/audio-detector-training/2026-11-24-25-vision-v1/trained-weights/cnn.pt",
)
wav = read_audio("recording.wav")
response = system.score_audio_range(wav)
times_ms = response["times_ms"]
impact_scores = response["impact_scores"]
```

Use `step_ms` to choose a different output spacing and `batch_size` to control
memory use. Spacing below 4 ms repeats equivalent model windows and does not
provide finer model resolution. Scores use WAV-relative microphone arrival
time; converting them to camera impact time still requires an external clock
offset and propagation-delay correction.

`AudioImpactSystem.infer` remains the candidate-pruning API for RANSAC. The
dense response is intended for plotting or downstream analysis over the whole
recording.
