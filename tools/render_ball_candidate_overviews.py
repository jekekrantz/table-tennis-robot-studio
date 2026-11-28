"""Plot each shot's raw detections over its mean predicted background."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from tools.temporal_background import LinearBackground


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidates', type=Path)
    parser.add_argument('backgrounds', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    shots = json.loads(args.candidates.read_text())
    args.output.mkdir(parents=True, exist_ok=True)
    colors = cv2.applyColorMap(np.arange(256, dtype=np.uint8), cv2.COLORMAP_TURBO).reshape(256, 3)
    for shot in shots:
        name, frames = shot['shot'], shot['frames']
        model = LinearBackground.load(args.backgrounds/name/'background.npz')
        # The prediction is linear in time, so its mean is the prediction
        # at the mean of the analyzed frame timestamps.
        background, _, _ = model.predict(np.mean([f['seconds'] for f in frames]))
        image = cv2.cvtColor(np.rint(np.clip(background, 0, 255)).astype(np.uint8), cv2.COLOR_GRAY2BGR)
        first, last = frames[0]['seconds'], frames[-1]['seconds']
        for frame in frames:
            k = round(255*(frame['seconds']-first)/max(last-first, 1e-9))
            color = tuple(map(int, colors[k]))
            for blob in frame['candidates']:
                center = (round(blob['x']), round(blob['y']))
                cv2.circle(image, center, 5, (20, 20, 20), 2, cv2.LINE_AA)
                cv2.circle(image, center, 4, color, 1, cv2.LINE_AA)
        count = sum(len(f['candidates']) for f in frames)
        footer = np.full((64, image.shape[1], 3), 26, np.uint8)
        cv2.putText(footer, f'{name}   |   {count} detections across {len(frames)} frames',
                    (18, 38), cv2.FONT_HERSHEY_SIMPLEX, .63, (245,245,245), 1, cv2.LINE_AA)
        labels = [round((t-shot['fire'])*1000) for t in (first,last)]
        footer[14:26, -278:-22] = colors[None,:,:]
        for x, label in [(-278, labels[0]), (-93, labels[1])]:
            cv2.putText(footer, f'{label} ms', (image.shape[1]+x, 49),
                        cv2.FONT_HERSHEY_SIMPLEX, .5, (245,245,245), 1, cv2.LINE_AA)
        if not cv2.imwrite(str(args.output/f'{name}.png'), np.vstack([image, footer])):
            raise OSError(f'Could not write {name}')
    print(f'Wrote {len(shots)} overview images')


if __name__ == '__main__':
    main()
