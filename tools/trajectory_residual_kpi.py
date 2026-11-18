"""Absolute unexplained image signal inside a fixed exposure-footprint mask."""
import numpy as np


def score(prediction,image,mask):
    prediction=np.asarray(prediction,float);image=np.asarray(image,float);mask=np.asarray(mask,bool)
    if prediction.ndim!=2 or image.shape!=prediction.shape or mask.shape!=prediction.shape:
        raise ValueError('Aligned 2D prediction, image and mask required')
    residual=(prediction-image)[mask]
    if not len(residual) or not np.isfinite(residual).all():raise ValueError('Finite nonempty masked residual required')
    absolute=np.abs(residual)
    return {'pixels':len(residual),'sumAbsY':float(absolute.sum()),'maeY':float(absolute.mean()),'rmseY':float(np.sqrt(np.mean(residual**2)))}


def compare(ball_score,empty_scores):
    if len(empty_scores)<2:raise ValueError('At least two matched empty controls required')
    if any(c['pixels']!=ball_score['pixels'] for c in empty_scores):raise ValueError('Matched controls must have identical mask area')
    values=np.array([c['sumAbsY'] for c in empty_scores]);mean=float(values.mean())
    return {'noiseControls':len(values),'noiseMeanSumAbsY':mean,'noiseP05SumAbsY':float(np.percentile(values,5)),
            'noiseP95SumAbsY':float(np.percentile(values,95)),'noiseStdSumAbsY':float(values.std(ddof=1)),
            'noiseMeanMaeY':mean/ball_score['pixels'],'excessSumAbsY':ball_score['sumAbsY']-mean,
            'excessMaeY':ball_score['maeY']-mean/ball_score['pixels'],
            'ratioToNoise':ball_score['sumAbsY']/mean if mean>1e-12 else None}
