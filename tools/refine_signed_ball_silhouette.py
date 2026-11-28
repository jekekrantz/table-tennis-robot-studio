"""Refine one swept sphere with a freely oriented shading gradient."""
import numpy as np
from scipy.optimize import least_squares
from scipy.special import expit


def exposure_components(u, v, bg, diameter, blur, angle, brightness, gx, gy, row_phase=0,
                        normal_light=None):
    offsets = (np.linspace(-.5, .5, 7)[:, None] + row_phase) * blur
    xx = u - np.cos(angle) * offsets
    yy = v - np.sin(angle) * offsets
    opacity = expit((diameter / 2 - np.hypot(xx, yy)) / .55)
    radius = diameter / 2
    light = (gx * xx + gy * yy) / radius
    if normal_light is not None:
        front_normal = np.sqrt(np.maximum(0.,1-(xx**2+yy**2)/radius**2))
        light = np.maximum(0.,light + normal_light*front_normal)
    foreground = np.clip(brightness + light, 35 if normal_light is not None else 50, 255)
    return np.mean(opacity * (foreground - bg), axis=0), np.mean(opacity,axis=0)


def exposure_delta(*args, **kwargs):
    return exposure_components(*args, **kwargs)[0]


def refine(gray, background, variance, valid, seed, diameter_bounds, motion, baseline=None,
           fast=False, paired_seed=None, readout_ratio=0, sparse=False, curved_light=False,
           motion_sigma_px=None, diameter_prior=None, light_up=None):
    x,y = seed
    radius = 25 if fast else 32
    x0,y0 = max(0, round(x)-radius),max(0, round(y)-radius)
    x1,y1 = min(gray.shape[1], round(x)+radius+1), min(gray.shape[0],round(y)+radius+1)
    roi = np.s_[y0:y1,x0:x1]
    v,u = np.mgrid[y0:y1,x0:x1]
    mask = valid[roi].copy()
    if sparse:
        # Keep the near region dense. The outer pixels still discourage an
        # oversized silhouette, but a checkerboard is enough there.
        dense = np.hypot(u-x,v-y) <= .5*diameter_bounds[0]+4
        mask &= dense | ((u+v)%2==0)
    u,v = u[mask]-x,v[mask]-y
    if len(u) < 24:
        return None
    bg = background[roi][mask]
    observed = gray[roi][mask]-bg
    noise = np.sqrt(np.maximum(variance[roi][mask],4))
    angle = np.arctan2(motion[1],motion[0])
    travel = np.linalg.norm(motion)
    if light_up is not None:
        up = np.asarray(light_up,dtype=float)
        up /= np.linalg.norm(up)
        lateral = np.array([-up[1],up[0]])

    def shading(a,b):
        return (a*lateral+b*up) if light_up is not None else (a,b)

    def predict(p):
        dx,dy,d,blur,theta,brightness,gx,gy = p[:8]
        phase = (v-dy) * readout_ratio
        return exposure_delta(u-dx, v-dy, bg, d, blur, theta, brightness, *shading(gx,gy), phase,
                              p[8] if len(p)>8 else None)

    def error(p):
        prior = []
        if motion_sigma_px is not None:
            # The displacement constrains the blur, even when only the
            # high contrast lobe defines the apparent extent of the blob.
            prior = [2*(p[3]-travel)/motion_sigma_px,
                     3*max(0.,p[3]-travel)/motion_sigma_px]
        if diameter_prior is not None:
            nominal, sigma = diameter_prior
            prior.append((p[2]-nominal)/sigma)
        return np.r_[(predict(p)-observed)/noise,p[6:8]/35,*prior,
                     (p[3]-travel)/4,(p[4]-angle)/.35]

    lo,hi = diameter_bounds
    limit=max(10.,travel*2+4)
    if motion_sigma_px is not None:
        # Trust the exposure displacement to set the scale of the search.
        # Faster tracks still permit longer swept silhouettes.
        limit=min(limit,travel+max(2.5,2*motion_sigma_px))
    lower_up = 0. if light_up is not None else -85.
    light_seed = 25. if light_up is not None else -35.
    bounds=([-10,-10,lo,0,angle-.8,65,-85,lower_up],
            [10,10,hi,limit,angle+.8,245,85,85])
    fits=[]
    starts = ((0,0),) if fast else ((0,0),(-4,4),(4,-4))
    if baseline is not None:
        start_x = np.clip(baseline['x']-x,-9,9)
        start_y = np.clip(baseline['y']-y,-9,9)
        starts = ((start_x,start_y),)
    starts = [(dx,dy,(lo+hi)/2) for dx,dy in starts]
    if paired_seed is not None:
        px,py,size = paired_seed
        extra = (np.clip(px-x,-9,9),np.clip(py-y,-9,9),np.clip(size,lo,hi))
        if not sparse or np.linalg.norm(np.subtract(extra,starts[0]))>=1.:
            starts.append(extra)
    for dx,dy,initial_size in starts:
        fits.append(least_squares(error,[dx,dy,initial_size,travel,angle,135,0,light_seed],
                                  bounds=bounds,loss='soft_l1',f_scale=3,max_nfev=24 if sparse else 36 if fast else 90))
    fit=min(fits,key=lambda f:f.cost)
    if curved_light:
        lower,upper=([*bounds[0][:5],35,-180,0. if light_up is not None else -180,-180],
                     [*bounds[1][:5],245,180,180,180])
        initial=fit.x.copy()
        # Preserve motion and center. Seed an upward-lit sphere at its
        # diffuse level, with a front-facing light component.
        initial[5]=min(220.,max(40.,initial[5]-.65*abs(initial[7])))
        initial[7]=np.clip(abs(initial[7]) if light_up is not None else -max(25.,abs(initial[7])),lower[7],upper[7])
        curved=least_squares(error,np.r_[initial,35.],bounds=(lower,upper),
                             loss='soft_l1',f_scale=3,max_nfev=28)
        if curved.cost < .98*fit.cost:
            fit=curved
    dx,dy,d,blur,theta,brightness,gx,gy=map(float,fit.x[:8])
    gx,gy=map(float,shading(gx,gy))
    loss=lambda r: 9*(np.sqrt(1+(r/3)**2)-1)
    baseline_cost = None
    if baseline is not None:
        theta0=baseline['angle']
        theta0=angle+((theta0-angle+np.pi/2)%np.pi-np.pi/2)
        fixed=[baseline['x']-x,baseline['y']-y,baseline['diameter'],baseline['blur'],theta0]
        reference=least_squares(lambda appearance:error(np.r_[fixed,appearance]),
                                [135,0,light_seed],bounds=([65,-85,lower_up],[245,85,85]),
                                loss='soft_l1', f_scale=3,max_nfev=16)
        baseline_cost=float(reference.cost)
    return dict(x=x+dx,y=y+dy,diameter=d,blur=blur,angle=theta,
                score=float(np.sum(loss(observed/noise))-fit.cost),
                shading=[gx,gy],brightness=brightness,
                seedSource='joint signed silhouette',fitCost=float(fit.cost),baselineCost=baseline_cost,
                **({'normalLight':float(fit.x[8])} if len(fit.x)>8 else {}))
