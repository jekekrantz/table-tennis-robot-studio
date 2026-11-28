"""Score signed ball proposals and export color-coded numbered frames."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path

import cv2
import numpy as np

from tools.temporal_background import LinearBackground


def score(proposal, gray, background, variance, valid, focal, shaded=False):
    x, y = proposal['x'], proposal['y']
    radius = min(50, max(15, int(max(proposal['width'],proposal['height'])/2+9)))
    y0,y1=max(0,int(y)-radius),min(gray.shape[0],int(y)+radius+1)
    x0,x1=max(0,int(x)-radius),min(gray.shape[1],int(x)+radius+1)
    roi=np.s_[y0:y1,x0:x1]
    yy,xx=np.mgrid[y0:y1,x0:x1]
    good=valid[roi]
    if np.count_nonzero(good)<16:
        return dict(score=0.,x=x,y=y,diameter=0.,blur=0.,angle=0.)
    u,v=xx[good]-x,yy[good]-y
    bg=background[roi][good]
    measured=gray[roi][good].astype(float)
    sigma=np.sqrt(np.maximum(variance[roi][good],4))
    residual=measured-bg
    weight=np.maximum(0,proposal['polarity']*residual-5)*((abs(u)<=proposal['width']/2+2)&(abs(v)<=proposal['height']/2+2))
    moments=np.array([[np.dot(weight,u*u),np.dot(weight,u*v)],[np.dot(weight,u*v),np.dot(weight,v*v)]])
    _,axes=np.linalg.eigh(moments)
    major=axes[:,1]
    minor=axes[:,0]
    long=u*major[0]+v*major[1]
    short=u*minor[0]+v*minor[1]
    near,far=proposal['rangeM']
    diameter_guess=np.clip(min(proposal['width'],proposal['height']),.04*focal/far,.04*focal/near)
    if weight.sum()>0:
        extent=np.sqrt(12*max(0,float(np.dot(weight,long**2-short**2)/weight.sum())))
    else:
        extent=0.
    extent=min(extent,35.)
    null=np.minimum((residual/sigma)**2,64)
    inv_var=1/sigma**2
    best=dict(score=0.,x=x,y=y,diameter=float(diameter_guess),blur=0.,angle=float(np.arctan2(major[1],major[0])))
    for diameter in np.unique(np.clip(diameter_guess*np.array([.8,1.,1.22]),.04*focal/far,.04*focal/near)):
        for blur in np.unique([0.,extent]):
            for dx,dy in [(0,0),(-2,0),(2,0),(0,-2),(0,2)]:
                ll=long-dx*major[0]-dy*major[1]
                ss=short-dx*minor[0]-dy*minor[1]
                coverage=np.zeros_like(ll)
                vertical=np.zeros_like(ll)
                shifts=np.linspace(-blur/2,blur/2,5) if blur else [0.]
                for shift in shifts:
                    opacity=np.clip(diameter/2+.65-np.hypot(ll-shift,ss),0,1)
                    coverage+=opacity
                    if shaded:
                        vertical+=opacity*np.clip((v-dy-shift*major[1])/(diameter/2),-1,1)
                coverage/=len(shifts)
                vertical/=len(shifts)
                norm=np.dot(coverage**2,inv_var)
                if norm<1e-7:continue
                target = residual+coverage*bg
                brightness=np.clip(np.dot(coverage*inv_var,target)/norm,65,255)
                gradient=0.
                if shaded:
                    # Signed shading basis travels with the ball during exposure.
                    # Regularize shading toward uniform brightness.
                    coupling=np.dot(coverage*inv_var,vertical)
                    curvature=np.dot(vertical*inv_var,vertical)+.08*norm
                    rhs=np.dot(vertical*inv_var,target)
                    denominator=max(1e-8,curvature-coupling**2/norm)
                    gradient=float(np.clip((rhs-coupling*np.dot(coverage*inv_var,target)/norm)/denominator,-75,75))
                    brightness=np.clip(np.dot(coverage*inv_var,target-gradient*vertical)/norm,
                                       max(45,abs(gradient)),255-abs(gradient))
                difference=residual-coverage*(brightness-bg)-gradient*vertical
                # Robust deviance reduction in the same pixels under both
                # hypotheses. Low contrast naturally adds little evidence.
                value=.5*np.sum(null-np.minimum((difference/sigma)**2,64)) - (gradient/35)**2
                if value>best['score']:
                    best=dict(score=float(value),x=x+dx,y=y+dy,diameter=float(diameter),
                              blur=float(blur),angle=float(np.arctan2(major[1],major[0])),
                              shadeGradient=float(gradient))
    return best


def improve_local_proposals(proposals, gray, background, variance, valid, focal, shaded=False):
    """Try new seeds between nearby scored proposals and off their connecting line."""
    added = []
    for i, a in enumerate(proposals):
        if a['score'] < 20:
            continue
        for b in proposals[i+1:]:
            if b['score'] < 20:
                continue
            start, end = np.array([a['x'],a['y']]), np.array([b['x'],b['y']])
            delta = end-start
            separation = np.linalg.norm(delta)
            limit = min(48., 1.5*max(a['diameter'], b['diameter'])+max(a['blur'],b['blur']))
            if not 2. <= separation <= limit:
                continue
            anchor = max((a,b),key=lambda item:item['score'])
            perpendicular = np.array([-delta[1],delta[0]])/separation
            midpoint = (start+end)/2
            seeds = [start+t*delta for t in (.25,.5,.75)]
            seeds.extend(midpoint+amount*perpendicular for amount in (-3.,3.))
            best = None
            for x,y in seeds:
                seed = {**anchor,'x':float(x),'y':float(y),
                        'width':max(a['width'],b['width']),
                        'height':max(a['height'],b['height']),
                        'rangeM':[min(a['rangeM'][0],b['rangeM'][0]),
                                  max(a['rangeM'][1],b['rangeM'][1])]}
                trial = score(seed,gray,background,variance,valid,focal,shaded)
                if best is None or trial['score'] > best['score']:
                    best = {**seed,**trial}
            if best['score'] <= anchor['score']+max(20., .03*anchor['score']):
                continue
            best.update(sampledLocal=True, parentScores=[a['score'],b['score']],
                        improvement=best['score']-anchor['score'])
            added.append(best)
    # Overlapping pairs can converge to the same solution.
    distinct = []
    for candidate in sorted(added,key=lambda item:item['score'],reverse=True):
        if all(np.hypot(candidate['x']-other['x'],candidate['y']-other['y'])>=2
               for other in distinct):
            distinct.append(candidate)
    return distinct


def group_fragments(proposals, predicted=None):
    """Keep overlapping explanations as alternatives to the strongest one."""
    representatives=[]
    def rank(item):
        if predicted is None:
            return item['score']
        error = np.hypot(item['x']-predicted[0],item['y']-predicted[1])
        return item['score']-12*min(error**2,225)

    for group_id,p in enumerate(sorted(proposals,key=rank,reverse=True)):
        p.pop('alternativeTo',None)
        p.pop('groupId',None)
        for leader in representatives:
            dx,dy = p['x']-leader['x'],p['y']-leader['y']
            cos,sin = np.cos(leader['angle']),np.sin(leader['angle'])
            along,across = cos*dx+sin*dy,-sin*dx+cos*dy
            width = max(5., (p['diameter']+leader['diameter'])/2)
            if predicted is not None and np.hypot(leader['x']-predicted[0],leader['y']-predicted[1])<6:
                width *= 1.35
            length = width+leader['blur']/2
            if (along/length)**2 + (across/width)**2 <= 1.:
                p['alternativeTo'] = leader['groupId']
                break
        else:
            p['groupId']=group_id
            representatives.append(p)


def group_shot(frames):
    anchors = []
    for frame in frames:
        # Prefer bright proposals independently of the grouping result.
        positive = [p for p in frame['candidates'] if p['polarity']>0 and not p.get('sampledLocal')]
        anchor = max(positive,key=lambda p:p['score'],default=None)
        anchors.append(None if anchor is None else np.array([anchor['x'],anchor['y']]))
    for i,frame in enumerate(frames):
        predicted=None
        if 0<i<len(frames)-1 and anchors[i-1] is not None and anchors[i+1] is not None:
            a,b=anchors[i-1],anchors[i+1]
            if 3<=np.linalg.norm(b-a)<=65:
                frac=(frame['seconds']-frames[i-1]['seconds'])/(frames[i+1]['seconds']-frames[i-1]['seconds'])
                predicted=a+frac*(b-a)
        group_fragments(frame['candidates'],predicted)


def render_proposals(image, frame, filename):
    for p in frame['candidates']:
        if 'alternativeTo' in p:
            continue
        k=int(np.clip(p['score']/8000*255,0,255))
        color=tuple(map(int,cv2.applyColorMap(np.uint8([[k]]),cv2.COLORMAP_TURBO)[0,0]))
        center=round(p['x']),round(p['y'])
        axes=max(4,round((p['diameter']+p['blur'])/2)),max(4,round(p['diameter']/2))
        cv2.ellipse(image,center,axes,np.degrees(p['angle']),0,360,color,2,cv2.LINE_AA)
        if p.get('sampledLocal'):
            cv2.drawMarker(image,center,(255,255,255),cv2.MARKER_CROSS,7,1,cv2.LINE_AA)
    if not cv2.imwrite(str(filename),image,[cv2.IMWRITE_JPEG_QUALITY,89]):
        raise OSError(filename)


def run(shot, tracking, output, sample_local=False, shaded=False):
    name=shot['shot']
    folder=output/name
    folder.mkdir(exist_ok=True)
    source=tracking/name
    fit=json.loads((source/'physics-fit-audio/physics-fit.json').read_text())
    camera=json.loads(Path(fit['configurationSource']).read_text())['camera']
    focal=np.sqrt(camera['fx']*camera['fy'])
    model=LinearBackground.load(source/'background-analysis/background.npz')
    cap=cv2.VideoCapture(str(next(source.glob('*.mp4'))))
    cap.set(cv2.CAP_PROP_POS_FRAMES,shot['frames'][0]['frame'])
    try:
        for frame in shot['frames']:
            ok,image=cap.read()
            if not ok:raise RuntimeError(f'{name}: frame {frame["frame"]}')
            gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
            bg,var,valid=model.predict(frame['seconds'])
            proposals=[{**p,**score(p,gray,bg,var,valid,focal,shaded)} for p in frame['candidates']]
            if sample_local:
                proposals.extend(improve_local_proposals(proposals,gray,bg,var,valid,focal,shaded))
            frame['candidates']=sorted((p for p in proposals if p['score']>=20),
                                       key=lambda p:p['score'])
            if not shaded:
                render_proposals(image,frame,folder/f'{frame["frame"]}.jpg')
        if shaded:
            group_shot(shot['frames'])
            cap.set(cv2.CAP_PROP_POS_FRAMES,shot['frames'][0]['frame'])
            for frame in shot['frames']:
                ok,image=cap.read()
                if not ok:
                    raise RuntimeError(f'{name}: frame {frame["frame"]}')
                render_proposals(image,frame,folder/f'{frame["frame"]}.jpg')
    finally:
        cap.release()
    (folder/'candidates.json').write_text(json.dumps(shot))
    return shot


def write_viewer(output, results, sample_local):
    template_name = 'local_ball_proposals_viewer.html' if sample_local else 'full_frame_ball_candidates.html'
    template = Path(__file__).with_name(template_name).read_text()
    if sample_local:
        palette = cv2.applyColorMap(np.arange(256,dtype=np.uint8),cv2.COLORMAP_TURBO).reshape(-1,3)
        colors = [f'#{r:02x}{g:02x}{b:02x}' for b,g,r in palette]
        template = template.replace('__COLORS__',json.dumps(colors))
    else:
        template = template.replace('Yellow outlines mark raw detections from the saved background model.',
            'Outlines show proposals scoring at least 20. Blue is weaker and red is stronger.')
        template = template.replace('<label><input type="checkbox" id="show" checked> Show candidates</label>','')
        start = template.index('  get("marks").innerHTML=')
        end = template.index('  location.hash',start)
        template = template[:start]+template[end:]
        template = template.replace('slider.oninput=get("show").onchange=draw;','slider.oninput=draw;')
    (output/'index.html').write_text(template.replace('__DATA__',json.dumps(results)))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidates',type=Path)
    parser.add_argument('tracking',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--sample-local',action='store_true')
    parser.add_argument('--shaded',action='store_true')
    args=parser.parse_args()
    cv2.setNumThreads(1)
    os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]))
    args.output.mkdir(parents=True,exist_ok=True)
    data=json.loads(args.candidates.read_text())
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda shot:run(shot,args.tracking,args.output,args.sample_local,args.shaded),data))
    write_viewer(args.output, results, args.sample_local)
    (args.output/'candidates.json').write_text(json.dumps(results))
    print(len(results),sum(len(f['candidates']) for s in results for f in s['frames']),flush=True)


if __name__=='__main__':
    main()
