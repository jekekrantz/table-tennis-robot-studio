# Packaged deployment checkpoints

- `prescorer.joblib`: trained 23-feature logistic prescorer from the latest 38-shot release.
- `cnn.pt`: trained small CNN checkpoint, 257-bin STFT input, 16 signed learned frequency combinations, 24 temporal channels.

These exact weights match the previously verified candidate-pruning bundle on the provided shot-01 WAV. They were trained on 38 old shots, **excluding 13 and 29**. Their validity is limited to the synthetic stress conditions previously used. Checkpoints are trusted local files created in this investigation; do not `torch.load` or `joblib.load` untrusted downloads. The CNN check is a PyTorch pickle-based `.pt` model state dict.

Do not replace these until your newly trained model has independently evaluated better on multiple physical recordings/sessions. When you do, point `AudioImpactSystem(prescorer_path=...,cnn_path=...)` at the new checkpoint pair first to validate, rather than blindly overwriting these files.
