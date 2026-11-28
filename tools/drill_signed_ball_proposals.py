"""Generate lobe and paired sphere seeds before temporal track selection."""
import cv2
import numpy as np


def signed_proposal_maps(observed, background, before, after):
    # Local instability is evidence against either polarity. The temporal
    # comparison uses the nearer extreme so a moving dark or bright patch
    # can still be found when a neighboring exposure clips the silhouette.
    noise = 4.0 + .25 * cv2.GaussianBlur(cv2.absdiff(before, after),(7,7),1.4)
    residual = observed.astype(np.float32) - background
    bright = cv2.subtract(observed,cv2.min(before,after))
    dark = cv2.subtract(cv2.max(before,after),observed)
    z = residual / noise
    positive = (z > 1.9) & (bright > 6) & (background < 249)
    negative = (z < -1.9) & (dark > 6) & (background > 42)
    return z, positive, negative


def signed_candidates(observed, background, before, after, top):
    z, positive, negative = signed_proposal_maps(observed,background,before,after)
    lobes = []
    for sign,mask in ((1,positive),(-1,negative)):
        contours,_ = cv2.findContours(mask.astype(np.uint8),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        candidates = []
        for contour in contours:
            x,y,w,h = cv2.boundingRect(contour)
            if not (2 <= w <= 100 and 2 <= h <= 74 and max(w/h,h/w) <= 6):
                continue
            if cv2.contourArea(contour) < 4:
                continue
            region = np.s_[y:y+h,x:x+w]
            shape = np.zeros((h,w),np.uint8)
            cv2.drawContours(shape,[contour-[x,y]],-1,1,cv2.FILLED)
            iy,ix = np.where(mask[region] & (shape>0))
            if len(ix)<7:
                continue
            # Use silhouette support to locate the seed. A single saturated
            # highlight should not drag the estimated center into one lobe.
            evidence = np.minimum(abs(z[y+iy,x+ix]),8.)
            weight = np.maximum(evidence-1.,.2)
            cx,cy = np.average(ix,weights=weight)+x, np.average(iy,weights=weight)+y
            value = float(np.mean(evidence)*12)
            candidates.append((np.array([cx,cy]),np.array([w,h]),len(ix),value))
        lobes.append(sorted(candidates,key=lambda item:-item[-1])[:35])

    pairs, used = [], [set(),set()]
    options = []
    if all(lobes):
        a,aw,aa,sa = map(np.asarray,zip(*lobes[0]))
        b,bw,ba,sb = map(np.asarray,zip(*lobes[1]))
        distances = np.linalg.norm(a[:,None]-b,axis=2)
        size = np.minimum(aw.max(axis=1)[:,None],bw.max(axis=1))
        eligible = ((distances>=2) & (distances<=np.clip(1.25*size,6.,24.))
                    & (np.minimum(aa[:,None],ba)>=.16*np.maximum(aa[:,None],ba)))
        merits = np.minimum(sa[:,None],sb)/(1+.04*distances)
        options = [(merits[i,j],i,j) for i,j in zip(*np.where(eligible))]
    for merit,i,j in sorted(options,reverse=True):
        if i in used[0] or j in used[1]:
            continue
        a,aw,aa,sa = lobes[0][i]
        b,bw,ba,sb = lobes[1][j]
        lo,hi = np.minimum(a-aw/2,b-bw/2),np.maximum(a+aw/2,b+bw/2)
        width,height = hi-lo
        if min(width,height)<4 or max(width,height)>76 or max(width/height,height/width)>5:
            continue
        used[0].add(i)
        used[1].add(j)
        pairs.append(((a+b)/2,np.array([width,height]),aa+ba,max(sa,sb)+.25*min(sa,sb)))
    seeds = pairs + [c for pol,group in enumerate(lobes) for i,c in enumerate(group)
                     if i not in used[pol] and min(c[1])>=3 and c[2]>=10]
    return [[round(float(c[0]),2),round(float(c[1]+top),2),float(w),float(h),area,round(value,1)]
            for c,(w,h),area,value in sorted(seeds,key=lambda item:-item[-1])[:35]]
