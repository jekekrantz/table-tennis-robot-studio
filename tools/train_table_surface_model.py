#!/usr/bin/env python3
"""Fit class-conditional Lab mixtures from manually annotated photo patches."""
import argparse, hashlib, json
from pathlib import Path
import cv2
import numpy as np
from table_surface_model import learned_color_scores
from table_edge_region_ground_truth import ranking_metrics


def features(image):
    lab=cv2.cvtColor(image.astype(np.float32)/255,cv2.COLOR_BGR2LAB)
    return lab/np.array([100,128,128],np.float32)


def fit(data, components):
    data=np.float64(data)
    _, labels, centers=cv2.kmeans(np.float32(data),components,None,
        (cv2.TERM_CRITERIA_COUNT|cv2.TERM_CRITERIA_EPS,50,1e-4),3,cv2.KMEANS_PP_CENTERS)
    means=centers.astype(float)
    weights=np.array([(labels.ravel()==k).mean() for k in range(components)])
    variances=np.array([np.maximum(data[labels.ravel()==k].var(axis=0),0.025**2) for k in range(components)])
    previous=-np.inf
    for _ in range(60):
        delta=data[:,None,:]-means
        logp=np.log(np.maximum(weights,1e-12))-.5*np.sum(delta**2/variances+np.log(2*np.pi*variances),axis=-1)
        maximum=logp.max(axis=1,keepdims=True)
        responsibility=np.exp(logp-maximum)
        total=responsibility.sum(axis=1,keepdims=True)
        likelihood=float(np.mean(maximum+np.log(total)))
        responsibility/=total
        counts=np.maximum(responsibility.sum(axis=0),1e-9)
        weights=counts/counts.sum()
        means=responsibility.T@data/counts[:,None]
        variances=np.maximum(responsibility.T@(data**2)/counts[:,None]-means**2,0.025**2)
        if abs(likelihood-previous)<1e-6:break
        previous=likelihood
    return dict(weights=weights.tolist(),means=means.tolist(),variances=variances.tolist())



def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset',type=Path,default=Path('artifacts/table-surface-training'))
    parser.add_argument('--output',type=Path,default=Path('models/table_surface_gmm.json'))
    parser.add_argument('--samples-per-class-per-image',type=int,default=3000)
    args=parser.parse_args()
    if args.samples_per_class_per_image<1:parser.error('Sample count must be positive')
    cv2.setNumThreads(1);cv2.setRNGSeed(4721);rng=np.random.default_rng(4721)
    annotations=json.loads((args.dataset/'annotations.json').read_text())
    sources={r['id']:r for r in json.loads((args.dataset/'sources.json').read_text()) if 'image' in r}
    train={1:[],2:[]};data=[];counts=[]
    for entry in annotations['images']:
        source=sources[entry['id']]
        im=cv2.imread(str(args.dataset/source['image']))
        h,w=im.shape[:2];scale=np.array([w,h])/annotations['coordinate_size']
        pos=np.zeros((h,w),np.uint8);neg=pos.copy()
        for polys,mask in [(entry['positive_polygons'],pos),(entry['negative_polygons'],neg)]:
            for polygon in polys:cv2.fillPoly(mask,[np.rint(np.array(polygon)*scale).astype(np.int32)],1)
        # Mark polygon conflicts as ignore, not silently selecting a class.
        overlap=(pos>0)&(neg>0);pos[overlap]=0;neg[overlap]=0
        labels=np.zeros((h,w),np.uint8);labels[pos>0]=1;labels[neg>0]=2
        directory=args.dataset/'annotated'/entry['id'];directory.mkdir(parents=True,exist_ok=True)
        cv2.imwrite(str(directory/'labels.png'),labels)
        overlay=im.copy()
        for value,color in [(1,(0,255,0)),(2,(0,0,255))]:
            selected=labels==value
            overlay[selected]=(overlay[selected]*.45+np.array(color)*.55).astype(np.uint8)
        cv2.imwrite(str(directory/'sampling_overlay.jpg'),overlay)
        f=features(im)
        for value in (1,2):
            pixels=f[labels==value]
            # Erode training supports to avoid antialiased polygon boundaries.
            interior=cv2.erode((labels==value).astype(np.uint8),np.ones((3,3),np.uint8))>0
            pool=f[interior]
            if len(pool)==0:raise ValueError(f'Empty class {value} in {entry["id"]}')
            if entry['split']=='train':
                idx=rng.choice(len(pool),size=min(len(pool),args.samples_per_class_per_image),replace=False)
                train[value].append(pool[idx])
        counts.append({'id':entry['id'],'split':entry['split'],'positivePixels':int((labels==1).sum()),'negativePixels':int((labels==2).sum())})
        data.append((entry,im,labels,directory))
    model={'type':'lab_gmm_likelihood_ratio','version':1,'feature':'OpenCV float Lab / [100,128,128]',
           'surface':fit(np.concatenate(train[1]),4),'background':fit(np.concatenate(train[2]),8),
           'prior':0.5,'smooth_scale':0.05,
           'training':{'seed':4721,'sourceManifest':str(args.dataset/'sources.json'),
                       'annotations':str(args.dataset/'annotations.json'),
                       'annotationsSha256':hashlib.sha256((args.dataset/'annotations.json').read_bytes()).hexdigest(),
                       'samplesPerClassPerImageCap':args.samples_per_class_per_image,
                       'trainImages':[r['id'] for r in annotations['images'] if r['split']=='train'],
                       'testImages':[r['id'] for r in annotations['images'] if r['split']=='test']}}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(model,indent=2)+'\n')
    for start in range(0,len(data),4):
        panels=[]
        for entry,im,labels,directory in data[start:start+4]:
            panel=cv2.resize(cv2.imread(str(directory/'sampling_overlay.jpg')),(600,400))
            cv2.putText(panel,entry['id']+' '+entry['split'],(10,25),0,.7,(255,255,255),2)
            panels.append(panel)
        while len(panels)<4:panels.append(np.zeros((400,600,3),np.uint8))
        cv2.imwrite(str(args.dataset/f'annotation-sheet-{start//4+1}.jpg'),np.vstack((np.hstack(panels[:2]),np.hstack(panels[2:]))))
    rows=[]
    for entry,im,labels,directory in data:
        score=learned_color_scores(im,model)['color_affinity']
        selected=labels>0;truth=labels[selected]==1
        metrics=ranking_metrics(score[selected],truth)
        pred=score[selected]>=.5
        metrics['truePositiveRateAtHalf']=float(pred[truth].mean())
        metrics['falsePositiveRateAtHalf']=float(pred[~truth].mean())
        rows.append({'id':entry['id'],'split':entry['split'],**metrics})
        view=np.uint8(np.clip(score*255,0,255));cv2.imwrite(str(directory/'learned_color_response.png'),view)
        cv2.imwrite(str(directory/'comparison.jpg'),np.hstack((im,cv2.imread(str(directory/'sampling_overlay.jpg')),cv2.cvtColor(view,cv2.COLOR_GRAY2BGR))))
    report={'model':str(args.output),'counts':counts,'rows':rows,
            'evaluation':'Color model only, held-out complete photos, sparse manually annotated patches. Sparse surface/background polygons; stripe boundaries are not densely labeled. No dense-mask IoU or global segmentation claim.',
            'limitations':'Small selected dataset; green/blue nets, barriers and vegetation can have the same color as tables. Indoor green and outdoor blue coverage is limited. Smoothness defaults are not learned.'}
    for split in ('train','test'):
        selected=[r for r in rows if r['split']==split]
        report[split+'MacroAveragePrecision']=float(np.mean([r['averagePrecision'] for r in selected]))
    (args.dataset/'fit_report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k not in ('counts','rows')},indent=2))


if __name__=='__main__':main()
