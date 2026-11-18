"""Fixed-light material probes, integrated before exposure/PSF compositing.

Simplified Oren-Nayar eq30 (Oren/Nayar SIGGRAPH1994), plus an explicitly
empirical broad Blinn half-vector highlight (fixed exponent16).
"""
import numpy as np


def rough_geometry(nl,nv,lv):
    # cos(phi)*sin(alpha)*tan(beta) simplifies to this stable expression.
    return np.maximum(lv-nl*nv,0)/np.maximum(np.maximum(nl,nv),1e-8)


def rough_coefficients(sigma_squared):
    s=sigma_squared
    return 1-.5*s/(s+.33),.45*s/(s+.09)


def rough_coefficient_derivatives(sigma_squared):
    s=sigma_squared
    return -.165/(s+.33)**2,.0405/(s+.09)**2


class MaterialProbe:
    def __init__(self,ambient_mean,ambient_vector,environment_samples=96):
        self.mean=ambient_mean;self.vector=np.asarray(ambient_vector);self.samples=environment_samples
        if self.mean<1.5*np.linalg.norm(self.vector)-1e-6:raise ValueError('First-order ambient radiance reconstruction is negative')

    def prepare(self,nx,ny,nz,vx,vy,vz,alpha,camera):
        self.n=(nx,ny,nz);self.v=(vx,vy,vz);self.alpha=alpha
        self.nv=np.maximum(nx*vx+ny*vy+nz*vz,0)
        self.direct_rough=np.zeros_like(alpha);self.specular=np.zeros_like(alpha);env=np.zeros_like(alpha)
        # Integrate actual directional environment for the material correction;
        # keep its Lambertian term analytic to preserve the baseline exactly.
        for k in range(self.samples):
            z=1-2*(k+.5)/self.samples;a=k*2.399963229728653;rr=np.sqrt(1-z*z);direction=np.array([rr*np.cos(a),rr*np.sin(a),z])
            l=[direction@camera[axis] for axis in ['right','up','forward']]
            nl=np.maximum(nx*l[0]+ny*l[1]+nz*l[2],0);lv=vx*l[0]+vy*l[1]+vz*l[2]
            radiance=self.mean/np.pi+3/(2*np.pi)*(self.vector@direction)
            env+=radiance*(4*np.pi/self.samples)*nl*rough_geometry(nl,self.nv,lv)
        self.env_rough=(alpha*env).mean(axis=2)

    def point(self,lx,ly,lz,irradiance):
        nx,ny,nz=self.n;vx,vy,vz=self.v
        nl=np.maximum(nx*lx+ny*ly+nz*lz,0);lv=vx*lx+vy*ly+vz*lz
        self.direct_rough+=irradiance*nl*rough_geometry(nl,self.nv,lv)
        hx=lx+vx;hy=ly+vy;hz=lz+vz;length=np.maximum(np.sqrt(hx*hx+hy*hy+hz*hz),1e-8)
        nh=np.maximum((nx*hx+ny*hy+nz*hz)/length,0)
        self.specular+=irradiance*nl*nh**16

    def finish_disk(self,normalization):
        self.direct_rough=(self.alpha*self.direct_rough/normalization).mean(axis=2)
        self.specular=(self.alpha*self.specular/normalization).mean(axis=2)

    def values(self):return [self.direct_rough,self.env_rough,self.specular]


def predict_material(base,diffuse,rough,specular,parameters):
    s,amplitude=parameters;a,b=rough_coefficients(s)
    return base+(a-1)*diffuse+b*rough+amplitude*specular


def jacobian_material(diffuse,rough,specular,parameters):
    da,db=rough_coefficient_derivatives(parameters[0])
    return np.stack([da*diffuse+db*rough,specular],axis=-1)
