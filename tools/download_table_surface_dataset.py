#!/usr/bin/env python3
"""Re-download the exact annotated photo set from its saved source manifest."""
import argparse,hashlib,json
from pathlib import Path
from urllib.request import Request,urlopen
import cv2
import numpy as np


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dataset',type=Path,default=Path('artifacts/table-surface-training'))
    args=p.parse_args()
    for row in json.loads((args.dataset/'sources.json').read_text()):
        if 'image' not in row:continue
        original=args.dataset/row['original']
        if original.exists() and hashlib.sha256(original.read_bytes()).hexdigest()==row['sha256']:
            content=original.read_bytes()
        else:
            with urlopen(Request(row['image_url'],headers={'User-Agent':'Mozilla/5.0'}),timeout=60) as r:
                content=r.read()
            if hashlib.sha256(content).hexdigest()!=row['sha256']:
                raise ValueError(f'Source changed for {row["id"]}; annotations require review')
            original.parent.mkdir(parents=True,exist_ok=True);original.write_bytes(content)
        image=cv2.imdecode(np.frombuffer(content,np.uint8),cv2.IMREAD_COLOR)
        if image is None:raise ValueError(f'Invalid image: {row["id"]}')
        if not cv2.imwrite(str(args.dataset/row['image']),image):raise OSError('Cannot write image')
        print(row['id'])


if __name__=='__main__':main()
