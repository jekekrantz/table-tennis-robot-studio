#!/usr/bin/env python3
"""Audit 240fps/PCM clocks; never silently treat recorder PTS as sensor time."""
import argparse,json,wave
from pathlib import Path
import numpy as np
try:
    from .video_timing import inspect_video
except ImportError:
    from video_timing import inspect_video


def audio_clock(metadata):
    a=metadata;count=a['lastAudioFramePosition']-a['firstAudioFramePosition'];duration=a['lastAudioFrameMonotonicNs']-a['firstAudioFrameMonotonicNs']
    if count<=0 or duration<=0:raise ValueError('Audio hardware timestamp span unavailable')
    rate=count*1e9/duration;origin=a['firstAudioFrameMonotonicNs']-a['firstAudioFramePosition']*1e9/rate
    return {'hardwareRateHz':rate,'nominalRateHz':a['sampleRateHz'],'rateErrorPpm':(rate/a['sampleRateHz']-1)*1e6,
            'sampleZeroHardwareTimeNs':round(origin),'timebase':a['audioTimestampTimebase'],'anchorSpanSeconds':duration/1e9}


def inspect_case(root,prefix):
    side=json.loads((root/(prefix+'.json')).read_text());video=inspect_video(root/(prefix+'.mp4'));frames=video['frames'];pts=np.array([f['pts_ns'] for f in frames],np.int64);dt=np.diff(pts)
    batch=side['frameMetadata'];layout=batch['layout'];rows=batch['frames'];sensor=np.array([r[layout.index('sensorTimestampNs')] for r in rows],np.int64);numbers=np.array([r[layout.index('frameNumber')] for r in rows],np.int64)
    if len(sensor)<4:raise ValueError('Too few sensor timestamps')
    stride=batch.get('captureResultSamplingStride',4 if side['requested'].get('highSpeed') else 1)
    keep=np.array([r[layout.index('frameDurationNs')]<10_000_000 for r in rows]) if side['requested'].get('highSpeed') else np.ones(len(rows),bool)
    transition_rows=int((~keep).sum());sensor=sensor[keep];numbers=numbers[keep]
    # Samsung high-speed batches repeat frameNumber within each batch. Use
    # retained callback order and the explicit sampling stride, not that field.
    index=np.arange(len(sensor))*stride
    slope,intercept=np.polyfit(index,(sensor-sensor[0]).astype(float),1)
    sensor_period=float(slope);encoded_period=float(np.polyfit(np.arange(len(pts)),(pts-pts[0]).astype(float),1)[0]);scale=sensor_period/encoded_period
    modeled=intercept+index*sensor_period;residual=((sensor-sensor[0])-modeled)/1e6
    report={'captureId':prefix,'video':video['summary'],'encodedMedianPeriodMs':encoded_period/1e6,
            'sensorPeriodMs':sensor_period/1e6,'recorderPtsToSensorRateScale':scale,'sensorTimestampFitP95Ms':float(np.percentile(abs(residual),95)),
            'metadataRows':len(rows),'transitionRowsExcluded':transition_rows,'samplingStride':stride,'repeatedFrameNumbers':int(np.count_nonzero(np.diff(numbers)==0)),'sampledFrameNumberStrideMedian':float(np.median(np.diff(numbers))),'maxEncodedGapMs':float(dt.max()/1e6),
            'cameraTimestampSource':next(c['timestampSource'] for c in side['cameraMetadata']['cameras'] if str(c['cameraId'])==str(side['requested']['cameraId'])),
            'absoluteVideoSensorOffsetVerified':False,'timingLimit':'MediaRecorder rebases encoder PTS. Rate is measured; absolute first-frame sensor association is still provisional.'}
    audio_files=list(root.glob(prefix+'*audio*.json'))
    if audio_files:
        metadata=json.loads(audio_files[0].read_text());clock=audio_clock(metadata)
        with wave.open(str(root/metadata['wavSourceName']),'rb') as wav:
            report['audio']={'decodedSampleFrames':wav.getnframes(),'channels':wav.getnchannels(),'sampleRateHz':wav.getframerate(),'durationSeconds':wav.getnframes()/wav.getframerate(),**clock}
            if wav.getnframes()!=metadata['sampleFrames']:raise ValueError('WAV sample count disagrees with audio metadata')
        report['audioCameraComparableTimebase']=clock['timebase']=='boottime' and report['cameraTimestampSource']=='realtime'
    else:report['audio']=None
    (root/(prefix+'-timing.json')).write_text(json.dumps(report,indent=2)+'\n');return report


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('dataset',type=Path);args=parser.parse_args();manifest=json.loads((args.dataset/'manifest.json').read_text());reports=[]
    for case in manifest['cases']:
        r=inspect_case(args.dataset,case['requested']['captureId']);reports.append(r);print(json.dumps(r),flush=True)
    (args.dataset/'timing-report.json').write_text(json.dumps({'cases':reports},indent=2)+'\n')


if __name__=='__main__':main()
