#!/usr/bin/env python3
"""Associate a strong PCM impact with an image-estimated table bounce.

Visual-guided association is not independent timing ground truth. The encoder
offset is unverified, so the resulting audio constraint retains20ms uncertainty.
"""
import argparse,json,wave
from pathlib import Path
import numpy as np
from scipy.signal import butter,sosfilt,find_peaks
if __package__:
    from .inspect_tracking_timing import audio_clock
    from .fit_physics_ball_trajectory import Projector
else:
    from inspect_tracking_timing import audio_clock
    from fit_physics_ball_trajectory import Projector


def select_impact(pcm,rate,offset,target):
    filtered=sosfilt(butter(3,1000,fs=rate,btype='highpass',output='sos'),pcm)
    width=max(1,round(rate*.001));energy=np.sqrt(np.convolve(filtered**2,np.ones(width)/width,'same'))
    lo=max(0,round((target-.08-offset)*rate));hi=min(len(energy),round((target+.08-offset)*rate))
    nl=max(0,round((target-.25-offset)*rate));nh=max(nl,round((target-.10-offset)*rate))
    noise=energy[nl:nh]
    if hi<=lo or len(noise)<width*10:return None
    baseline=float(np.median(noise));sigma=max(1e-6,1.4826*float(np.median(abs(noise-baseline))))
    peaks,properties=find_peaks(energy[lo:hi],height=baseline+6*sigma,prominence=max(4*sigma,baseline*2),distance=max(1,round(rate*.008)))
    if not len(peaks):return None
    chosen=int(peaks[np.argmax(properties['peak_heights'])]+lo)
    return {'sampleFrame':chosen,'arrivalVideoTimeSeconds':chosen/rate+offset,
            'envelopeRms':float(energy[chosen]),'noiseMedian':baseline,'noiseSigma':sigma,
            'snrSigma':float((energy[chosen]-baseline)/sigma),'timestampKind':'1ms high-pass RMS peak',
            'candidateCount':len(peaks)}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('dataset',type=Path);parser.add_argument('--fit-dir',default='physics-fit-over-table');args=parser.parse_args();r=args.dataset
    config=json.loads((r/'physics-config.json').read_text());fit=json.loads((r/args.fit_dir/'physics-fit.json').read_text())
    parameters=fit['directFit']['parameters']
    if fit['directFit']['after']['centreRmsSigma']>3 or abs(parameters['aimDeg'])>=24.5 or not(-14.5<parameters['elevationDeg']<31.5) or abs(parameters['spinRps'])>=59:
        result={'association':None,'rejected':True,'reason':'Image physical fit is inconsistent or at a search bound; do not relabel another collision as a table bounce'}
        (r/'audio-association.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result));return
    m=json.loads((r/'manifest.json').read_text());prefix=m['requestedCapture']['captureId'];a=json.loads((r/(prefix+'-audio.json')).read_text());side=json.loads((r/(prefix+'.json')).read_text());clock=audio_clock(a)
    batch=side['frameMetadata'];zero=batch['frames'][0][batch['layout'].index('sensorTimestampNs')];offset=(clock['sampleZeroHardwareTimeNs']-zero)/1e9
    with wave.open(str(r/a['wavSourceName'])) as wav:
        if wav.getsampwidth()!=2 or wav.getnchannels()!=1:raise ValueError('Expected mono16 PCM')
        pcm=np.frombuffer(wav.readframes(wav.getnframes()),'<i2').astype(float)/32768
    if not fit['modelBounces']:raise ValueError('No supported visual bounce to associate')
    bounce=fit['modelBounces'][0];event=select_impact(pcm,clock['hardwareRateHz'],offset,bounce['t'])
    result={'visualBounceTimeSeconds':bounce['t'],'absoluteAvOffsetVerified':False,'audioSampleZeroVideoSeconds':offset,
            'method':'strongest high-frequency PCM peak within80ms of image-predicted impact; no fitted clock offset',
            'association':event,'timingSigmaSeconds':.020}
    if event:
        camera=Projector(config['camera'],1);position=np.array([bounce['position'][k] for k in 'xyz']);distance=float(np.linalg.norm(position-camera.position));delay=distance/343
        result.update(assumedSoundSpeedMps=343,estimatedPropagationSeconds=delay,
                      estimatedImpactVideoTimeSeconds=event['arrivalVideoTimeSeconds']-delay)
        config['capture']['bounceAudioTimeSec']=result['estimatedImpactVideoTimeSeconds']
        config['capture']['bounceAudioSigmaSec']=.020
        config['capture']['audioAssociation']=result
        with (r/'physics-config-audio.json').open('x') as out:json.dump(config,out,indent=2);out.write('\n')
    (r/'audio-association.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))


if __name__=='__main__':main()
