"""Review-event hypotheses; collision detection never treats fit end as contact."""
import math
import numpy as np


def table_exit(times,samples,table):
    entered=False;previous=None
    for time,state in zip(times,samples):
        if state is None:continue
        p=state['position'];inside=0<=p['x']<=table['length'] and abs(p['y'])<=table['width']/2
        if entered and not inside and previous:
            t,a=previous;fractions=[]
            for axis,boundary,violated in [('x',0,p['x']<0),('x',table['length'],p['x']>table['length']),('y',-table['width']/2,p['y']<-table['width']/2),('y',table['width']/2,p['y']>table['width']/2)]:
                if violated and p[axis]!=a[axis]:
                    f=(boundary-a[axis])/(p[axis]-a[axis])
                    if 0<=f<=1:fractions.append(f)
            return float(t+min(fractions,default=1)*(time-t))
        if inside:entered=True
        previous=(float(time),p)
    return None


def first_visible(times,samples,projector,width,height):
    def edge_distance(p):
        return math.hypot(max(0,-p[0],p[0]-(width-1)),max(0,-p[1],p[1]-(height-1)))-p[2]/2
    previous=None
    for time,state in zip(times,samples):
        p=projector.project(state['position']) if state else None
        if p is None:previous=None;continue
        distance=edge_distance(p)
        if distance<=0:
            if previous and previous[1]>0:
                t,d,a=previous;lo,hi=0.,1.
                for _ in range(24):
                    mid=(lo+hi)/2;q=[a[j]+mid*(p[j]-a[j]) for j in range(3)]
                    if edge_distance(q)>0:lo=mid
                    else:hi=mid
                return float(t+hi*(time-t))
            return float(time)
        previous=(float(time),distance,p)
    return None


def kinematic_loss(times,observations,samples,projector,bounces,accepted):
    indices=sorted(observations);scores=[];window=8
    def velocity(group,model=False):
        ts=np.array([times[i] for i in group]);xy=[]
        for i in group:
            if model:
                s=samples[i];p=projector.project(s['position']) if s else None
                if p is None:return None
                xy.append(p[:2])
            else:xy.append([observations[i].x,observations[i].y])
        ts=ts-ts.mean();design=np.column_stack([ts,np.ones(len(ts))]);xy=np.array(xy)
        beta=np.linalg.lstsq(design,xy,rcond=None)[0]
        residual=xy-design@beta;sigma=max(.75,1.4826*float(np.median(abs(residual))))
        return beta[0],sigma/math.sqrt(float(ts@ts))
    for j in range(2*window,len(indices)-window):
        index=indices[j];t=times[index]
        if accepted and any(abs(t-b['t'])<.04 for b in bounces):continue
        left=indices[j-window:j];right=indices[j+1:j+window+1]
        if max(np.diff(left+right))>3:continue
        a=velocity(left);b=velocity(right);ma=velocity(left,True);mb=velocity(right,True)
        if ma is None or mb is None:continue
        jump=b[0]-a[0];unexpected=jump-(mb[0]-ma[0])
        score=float(np.linalg.norm(unexpected)/math.hypot(a[1],b[1]))
        if score>=4.5 and np.linalg.norm(jump)>=max(120,.2*np.linalg.norm(a[0])):
            scores.append({'frame':index,'timeSeconds':float(t),'scoreSigma':score,'method':'unexpected image-velocity change (candidate external contact)','timeUncertaintySeconds':float(times[right[-1]]-times[left[0]])/2})
    if not scores:return None
    # Earliest contiguous cluster, localized at its strongest change point.
    cluster=[scores[0]]
    for event in scores[1:]:
        if event['frame']-cluster[-1]['frame']>3:break
        cluster.append(event)
    return max(cluster,key=lambda event:event['scoreSigma'])


def review_events(times,estimated,observations,projector,table,width,height,robot_fire,fit_end,accepted):
    visible=first_visible(times,estimated['samples'],projector,width,height)
    exit_time=table_exit(times,estimated['samples'],table)
    loss=kinematic_loss(times,observations,estimated['samples'],projector,estimated['bounces'],accepted)
    events=[{'kind':'robot_fire','label':'Robot fire event (received)','timeSeconds':float(robot_fire),'color':'tab:purple','source':'recorded robot notification; provisional encoder clock'},
            {'kind':'visible','label':'Visible (estimated)','timeSeconds':visible,'color':'green','source':'projected40mm ball intersects image'},
            {'kind':'table_exit','label':'Table exit (predicted)','timeSeconds':exit_time,'color':'saddlebrown','source':'first XY footprint exit; may extrapolate beyond fitted interval','extrapolated':bool(exit_time is not None and exit_time>fit_end)},
            {'kind':'physics_loss','label':'Physics loss (contact candidate)','timeSeconds':loss['timeSeconds'] if loss else None,'color':'red','source':loss or 'No sharp unexplained image-velocity change detected; fit end is not a collision'}]
    for i,bounce in enumerate(estimated['bounces']):
        if (exit_time is None or bounce['t']<=exit_time) and (loss is None or bounce['t']<=loss['timeSeconds']):
            events.append({'kind':'table_impact','label':'Table impact (image/audio estimate)' if accepted else 'Rejected-model impact candidate',
                           'timeSeconds':float(bounce['t']),'color':'darkorange','source':'joint model' if accepted else 'rejected fit; not accepted as a table contact'})
    return {'events':events,'fittedIntervalEndSeconds':fit_end,'physicalTrackabilityLoss':loss,
            'limitation':'Event timing and poses are provisional. Physics-loss marker is an image-kinematic hypothesis, not confirmed object contact.'}
