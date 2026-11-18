"""Ray/sphere visibility, finite horizontal disk lights, and luma transfer tests.

Transfer on Y' is an approximation to linear RGB, not calibrated ISP radiometry.
Existing cached circle/encoded-Y renderer remains unchanged as a baseline.
"""
import numpy as np
import cv2

DISKS=[(.75,.25),(1.25,.40),(1.75,.55)]


def to_linear_y(y):
    v=(np.asarray(y)-16)/219
    return 255*np.where(v<.081,v/4.5,np.maximum((v+.099)/1.099,0)**(1/.45))


def from_linear_y(linear,derivative=False):
    l=np.asarray(linear)/255
    v=np.where(l<.018,4.5*l,1.099*np.maximum(l,0)**.45-.099)
    if derivative:return 219/255*np.where(l<.018,4.5,1.099*.45*np.maximum(l,1e-10)**(-.55))
    return 16+219*v


def compose(background,basis,coefficients,transfer):
    channels=basis.shape[-1];c=np.asarray(coefficients)
    b=to_linear_y(background) if transfer=='linear709' else background
    out=b*(1-basis[...,0])+basis@c
    return from_linear_y(out) if transfer=='linear709' else out


def camera_geometry(projector):
    return {'fx':projector.fx,'fy':projector.fy,'cx':projector.cx,'cy':projector.cy,'position':projector.position,
            'right':projector.right,'up':projector.up,'forward':projector.forward,'radius':projector.ball_diameter/2}


def render_ray_bases(p,offset,camera,lamp_xy,skew,axis,samples=32,psf=.65,disk_indices=None,disk_hypotheses=None,light_samples=12,light_xy_gradients=False,ambient_normals=False,material=None,image_shape_matrix=None):
    """Channels: coverage, toward-view diffuse, world-up, three disk hypotheses."""
    times=p['relativeTimes'];trajectory=p['projected'];x0,y0,x1,y1=p['roi'];height,width=p['imageShape'];exposure=float(p['exposureSeconds'])
    disks=DISKS if disk_hypotheses is None else disk_hypotheses
    out=np.zeros((y1-y0,x1-x0,3+len(disks)+(3 if ambient_normals else 0)+(3 if material is not None else 0)),np.float64 if light_xy_gradients else np.float32);radius=camera['radius']
    tangent=np.sqrt(1+((trajectory[:,0]+offset[0]-camera['cx'])/camera['fx'])**2+((trajectory[:,1]+offset[1]-camera['cy'])/camera['fy'])**2)
    stretch=1. if image_shape_matrix is None else float(np.linalg.svd(image_shape_matrix,compute_uv=False).max())
    bound=trajectory[:,2]/2*tangent*1.03*max(1.,stretch)
    ax=max(x0,int(np.floor(np.min(trajectory[:,0]+offset[0]-bound)))-4);bx=min(x1,int(np.ceil(np.max(trajectory[:,0]+offset[0]+bound)))+5)
    ay=max(y0,int(np.floor(np.min(trajectory[:,1]+offset[1]-bound)))-4);by=min(y1,int(np.ceil(np.max(trajectory[:,1]+offset[1]+bound)))+5)
    gx=np.zeros_like(out);gy=np.zeros_like(out)
    if bx<=ax or by<=ay:return (out,gx,gy) if light_xy_gradients else out
    xx=np.arange(ax,bx)[None,:,None];yy=np.arange(ay,by)[:,None,None]
    coordinate=(np.arange(ay,by)+.5)/height-.5 if axis=='y' else (np.arange(ax,bx)+.5)/width-.5
    query=coordinate[:,None]*skew+exposure*((np.arange(samples)+.5)/samples-.5)[None,:]
    projected=np.stack([np.interp(query,times,trajectory[:,j]) for j in range(4)],axis=-1)
    if axis=='y':px=projected[:,None,:,0]+offset[0];py=projected[:,None,:,1]+offset[1];depth=projected[:,None,:,3]
    else:px=projected[None,:,:,0]+offset[0];py=projected[None,:,:,1]+offset[1];depth=projected[None,:,:,3]
    cx=depth*(px-camera['cx'])/camera['fx'];cy=depth*(camera['cy']-py)/camera['fy'];cz=depth
    if image_shape_matrix is None:
        ray_x=xx;ray_y=yy
    else:
        # Inverse warp each instantaneous sphere about its own center. Actual
        # sensor row exposure times and trajectory centers remain unchanged.
        inverse=np.linalg.inv(image_shape_matrix);dx=xx-px;dy=yy-py
        ray_x=px+inverse[0,0]*dx+inverse[0,1]*dy
        ray_y=py+inverse[1,0]*dx+inverse[1,1]*dy
    rx=(ray_x-camera['cx'])/camera['fx'];ry=(camera['cy']-ray_y)/camera['fy'];rz=np.ones((1,1,1));norm=np.sqrt(rx*rx+ry*ry+1)
    rx=rx/norm;ry=ry/norm;rz=rz/norm
    dot=rx*cx+ry*cy+rz*cz;perp2=np.maximum(0,cx*cx+cy*cy+cz*cz-dot*dot)
    alpha=np.clip(.5+(radius-np.sqrt(perp2))*camera['fx']/depth,0,1)
    travel=dot-np.sqrt(np.maximum(0,radius*radius-perp2))
    nx=rx*travel-cx;ny=ry*travel-cy;nz=rz*travel-cz;length=np.maximum(1e-9,np.sqrt(nx*nx+ny*ny+nz*nz))
    nx/=length;ny/=length;nz/=length
    if material is not None:
        if len(disks)!=1:raise ValueError('Material probe requires one disk')
        material.prepare(nx,ny,nz,-rx,-ry,-rz,alpha,camera)
    view=np.maximum(0,-(nx*cx+ny*cy+nz*cz)/np.sqrt(cx*cx+cy*cy+cz*cz))
    vertical=np.maximum(0,nx*camera['right'][2]+ny*camera['up'][2]+nz*camera['forward'][2])
    values=[alpha.mean(axis=2),(alpha*view).mean(axis=2),(alpha*vertical).mean(axis=2)]
    dx_values=[np.zeros_like(values[0]) for _ in range(3)];dy_values=[np.zeros_like(values[0]) for _ in range(3)]
    for disk_index,(lamp_height,lamp_radius) in enumerate(disks):
        if disk_indices is not None and disk_index not in disk_indices:
            values.append(np.zeros_like(values[0]));dx_values.append(np.zeros_like(values[0]));dy_values.append(np.zeros_like(values[0]));continue
        direct=np.zeros_like(alpha);direct_x=np.zeros_like(alpha);direct_y=np.zeros_like(alpha);reference_normalization=0.
        for k in range(light_samples):
            r=lamp_radius*np.sqrt((k+.5)/light_samples);angle=k*2.399963229728653
            light=np.array([lamp_xy[0]+r*np.cos(angle),lamp_xy[1]+r*np.sin(angle),lamp_height]);relative=light-camera['position']
            lx=relative@camera['right']-cx;ly=relative@camera['up']-cy;lz=relative@camera['forward']-cz
            dist2=lx*lx+ly*ly+lz*lz;dist=np.sqrt(dist2)
            emitter=np.maximum(0,(lx*camera['right'][2]+ly*camera['up'][2]+lz*camera['forward'][2])/dist)
            direct+=np.maximum(0,(nx*lx+ny*ly+nz*lz)/dist)*emitter/np.maximum(dist2,.01)
            if material is not None:material.point(lx/dist,ly/dist,lz/dist,emitter/np.maximum(dist2,.01))
            if light_xy_gradients:
                a=nx*lx+ny*ly+nz*lz
                b=lx*camera['right'][2]+ly*camera['up'][2]+lz*camera['forward'][2]
                active=(a>0)&(b>0)&(dist2>.01)
                for j,derivative in [(0,direct_x),(1,direct_y)]:
                    normal=nx*camera['right'][j]+ny*camera['up'][j]+nz*camera['forward'][j]
                    delta=lx*camera['right'][j]+ly*camera['up'][j]+lz*camera['forward'][j]
                    derivative+=np.where(active,normal*b/np.maximum(dist2,.01)**2-4*a*b*delta/np.maximum(dist2,.01)**3,0)
            ref_delta=light-np.array([lamp_xy[0],lamp_xy[1],.2]);ref_d2=ref_delta@ref_delta
            reference_normalization+=(ref_delta[2]**2)/(ref_d2*ref_d2)
        if material is not None:material.finish_disk(max(reference_normalization,1e-9))
        values.append((alpha*direct/max(reference_normalization,1e-9)).mean(axis=2))
        dx_values.append((alpha*direct_x/max(reference_normalization,1e-9)).mean(axis=2))
        dy_values.append((alpha*direct_y/max(reference_normalization,1e-9)).mean(axis=2))
    if ambient_normals:
        for j in range(3):
            world_normal=nx*camera['right'][j]+ny*camera['up'][j]+nz*camera['forward'][j]
            values.append((alpha*world_normal).mean(axis=2))
            dx_values.append(np.zeros_like(values[0]));dy_values.append(np.zeros_like(values[0]))
    if material is not None:
        values.extend(material.values())
        dx_values.extend([np.zeros_like(values[0]) for _ in range(3)]);dy_values.extend([np.zeros_like(values[0]) for _ in range(3)])
    out[ay-y0:by-y0,ax-x0:bx-x0]=np.stack(values,axis=-1)
    if psf>0:out=cv2.GaussianBlur(out,(0,0),psf,borderType=cv2.BORDER_CONSTANT)
    if light_xy_gradients:
        gx[ay-y0:by-y0,ax-x0:bx-x0]=np.stack(dx_values,axis=-1)
        gy[ay-y0:by-y0,ax-x0:bx-x0]=np.stack(dy_values,axis=-1)
        if psf>0:
            gx=cv2.GaussianBlur(gx,(0,0),psf,borderType=cv2.BORDER_CONSTANT)
            gy=cv2.GaussianBlur(gy,(0,0),psf,borderType=cv2.BORDER_CONSTANT)
        return out,gx,gy
    return out
