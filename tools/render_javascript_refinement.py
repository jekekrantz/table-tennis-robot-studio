"""Render saved JS stage projections; image pixels never enter the optimizer here."""
import json
from pathlib import Path
import sys
from PIL import Image,ImageDraw

root=Path(sys.argv[1]);source=Image.open(sys.argv[2]).convert('RGB')
for stage in json.loads((root/'render-stages.json').read_text()):
    directory=root/f"level-{stage['level']:02d}-{stage['width']}";directory.mkdir(exist_ok=True)
    (directory/'metrics.json').write_text(json.dumps(stage['metrics'],indent=2)+'\n')
    for phase in ['before','after']:
        image=source.resize((stage['width'],stage['height']),Image.Resampling.LANCZOS);draw=ImageDraw.Draw(image);g=stage[phase]
        for line in g['outer']+[v['edge'] for v in g['innerEdges']]+[g['centre'],g['middleSeam']]:
            if all(line):draw.line([(v['x'],v['y']) for v in line],fill='red',width=max(1,stage['width']//1280))
        for line in [g['netUpper'],g['netLower']]:
            if all(line):draw.line([(v['x'],v['y']) for v in line],fill='cyan',width=max(1,stage['width']//1280))
        image.save(directory/(phase+'.jpg'))
print('Rendered all before/after pyramid stages')
