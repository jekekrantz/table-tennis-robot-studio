"""Live power controls for previously computed boundary-region responses."""
import json
from pathlib import Path
import cv2
import numpy as np

KEYS = ('bright_region_response', 'gradient_region_response', 'dark_region_response')
CONTROLS = ('Bright power x100', 'Gradient power x100', 'Dark power x100',
            'Combined gamma x100', 'Gain log2 x20', 'Auto contrast',
            'Bright low x1000', 'Bright high x1000',
            'Gradient low x1000', 'Gradient high x1000',
            'Dark low x1000', 'Dark high x1000')
DEFAULTS = (100, 100, 100, 40, 100, 1, 0, 1000, 0, 1000, 0, 1000)


def clamp_limits(positions):
    limits=[]
    for i in (6,8,10):
        low=min(max(positions[i]/1000,0),.999)
        high=min(max(positions[i+1]/1000,low+.001),1)
        limits.append((low,high))
    return limits


def transform_regions(maps, powers, limits=None):
    if limits is None:limits=[(0,1)]*3
    factors = [np.power(np.clip((maps[k]-lo)/(hi-lo), 0, 1), p)
               for k,p,(lo,hi) in zip(KEYS,powers,limits)]
    combined = factors[0] * factors[1] * factors[2] * maps['valid']
    return factors, combined


def display_combined(combined, valid, gamma, gain, auto):
    positive = combined[(valid > 0) & (combined > 1e-12)]
    scale = 1.0
    if auto and len(positive):
        scale = max(float(np.percentile(positive, 99.5)), 1e-12)
    # Auto mode gain=32 is neutral. Fixed mode retains the CLI gain convention.
    values = combined / scale * (gain / 32 if auto else gain)
    return np.uint8(np.clip(values, 0, 1) ** gamma * 255)


def render(image, maps, positions):
    powers = [max(p,1)/100 for p in positions[:3]]
    gamma = max(positions[3],1)/100
    gain = 2 ** (positions[4]/20)
    limits=clamp_limits(positions)
    factors, combined = transform_regions(maps, powers, limits)
    view = display_combined(combined, maps['valid'], gamma, gain, positions[5])
    def label(panel, text):
        cv2.rectangle(panel,(0,0),(panel.shape[1],32),(0,0,0),-1)
        cv2.putText(panel,text,(8,22),cv2.FONT_HERSHEY_SIMPLEX,.5,(0,255,255),1)
        return panel
    gray_view = label(cv2.cvtColor(view,cv2.COLOR_GRAY2BGR),'Combined: gamma %.2f, gain %.1f%s'%(gamma,gain,' AUTO' if positions[5] else ''))
    heat = cv2.applyColorMap(view,cv2.COLORMAP_TURBO)
    alpha = (view.astype(np.float32)/255*.7)[...,None]
    overlay = np.uint8(image*(1-alpha)+heat*alpha)
    top = [label(image.copy(),'Source | N/Space: next, S: save, Q/Esc: stop viewing'),gray_view,label(overlay,'Combined response overlay')]
    bottom=[]
    for k,factor,power,(low,high) in zip(KEYS,factors,powers,limits):
        # Display the actual factor used by the product, without extra gain.
        component=np.uint8(np.clip(factor,0,1)*255)
        bottom.append(label(cv2.cvtColor(component,cv2.COLOR_GRAY2BGR),
                            k.replace('_region_response','')+' p=%.2f clamp %.3f..%.3f'%(power,low,high)))
    return np.vstack((np.hstack(top),np.hstack(bottom))), combined


class RegionResponseViewer:
    def __init__(self, display_gain=32):
        self.positions=list(DEFAULTS)
        self.positions[4]=int(np.clip(round(np.log2(display_gain)*20),0,240))
        self.title='Boundary region responses'
        self.controls='Boundary response controls'
        self.created=False

    def open(self):
        cv2.namedWindow(self.title,cv2.WINDOW_NORMAL)
        cv2.resizeWindow(self.title,1350,800)
        cv2.namedWindow(self.controls,cv2.WINDOW_NORMAL)
        cv2.resizeWindow(self.controls,650,650)
        for name,value,maximum in zip(CONTROLS,self.positions,(400,400,400,200,240,1,1000,1000,1000,1000,1000,1000)):
            cv2.createTrackbar(name,self.controls,value,maximum,lambda value: None)
        self.created=True

    def show(self, directory):
        directory=Path(directory)
        with np.load(directory/'responses.npz') as data:
            maps={k:data[k] for k in (*KEYS,'valid')}
        image=cv2.imread(str(directory/'grayscale.png'))
        # The untouched original keeps its filename in every result directory.
        params=json.loads((directory/'parameters.json').read_text())
        source=params.get('source_image')
        if source:
            original=cv2.imread(str(directory/Path(source).name))
            if original is not None:image=original
        h,w=maps['valid'].shape
        image=cv2.resize(image,(w,h),interpolation=cv2.INTER_AREA)
        if not self.created:self.open()
        previous=None
        while True:
            positions=[cv2.getTrackbarPos(name,self.controls) for name in CONTROLS]
            # Keep slider bounds consistent, with a minimum interval of .001.
            for i,(lo,hi) in zip((6,8,10),clamp_limits(positions)):
                for index,value in ((i,round(lo*1000)),(i+1,round(hi*1000))):
                    if positions[index]!=value:
                        cv2.setTrackbarPos(CONTROLS[index],self.controls,value)
                        positions[index]=value
            if positions!=previous:
                self.positions=positions
                preview,combined=render(image,maps,positions)
                cv2.imshow(self.title,preview)
                previous=positions[:]
            key=cv2.waitKeyEx(30)
            if (cv2.getWindowProperty(self.title,cv2.WND_PROP_VISIBLE)<1 or
                    cv2.getWindowProperty(self.controls,cv2.WND_PROP_VISIBLE)<1):
                return False
            if key in (27,ord('q'),ord('Q')):return False
            if key in (ord('s'),ord('S')):
                settings={'bright_power':max(positions[0],1)/100,'gradient_power':max(positions[1],1)/100,
                          'dark_power':max(positions[2],1)/100,'display_gamma':max(positions[3],1)/100,
                          'display_gain':2**(positions[4]/20),'auto_contrast':bool(positions[5]),
                          'auto_percentile':99.5,'source':params.get('source_image')}
                settings['region_clamps']={k:{'low':lo,'high':hi}
                                           for k,(lo,hi) in zip(KEYS,clamp_limits(positions))}
                settings['transform']='clip((raw-low)/(high-low),0,1) ** power; multiply factors'
                (directory/'power_settings.json').write_text(json.dumps(settings,indent=2)+'\n')
                np.save(directory/'powered_boundary_response.npy',combined)
                if not cv2.imwrite(str(directory/'tuned_preview.jpg'),preview):raise OSError('Cannot save preview')
                print(f'Saved tuning in {directory}',flush=True)
            elif key>=0:return True
