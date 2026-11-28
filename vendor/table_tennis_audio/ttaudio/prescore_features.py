import numpy as np

def feature_vector(env,novel,t,old,novel_times):
    k=int(t);n=len(env['energy']);
    def v(name,offset=0):return float(env[name][min(n-1,max(0,k+offset))])
    def avg(name,a,b):
        x=env[name];l=max(0,min(n-1,k+a));r=max(l+1,min(n,k+b))
        return float(np.mean(x[l:max(l+1,r)]))
    f=[]
    for name in ('energy','low','mid','high'):
        e=v(name);pre=avg(name,-16,-6);post=avg(name,7,20)
        f.extend([np.log1p(e*1e5),np.log((e+1e-6)/(pre+1e-6)),np.log((post+1e-6)/(pre+1e-6))])
    f.extend([np.log1p(v('z_energy')),np.log1p(v('z_multi')),np.log1p(v('z_high')),
       np.log1p(v('raw')*1e5), np.log1p(v('flux')),
       np.log1p(max(novel[max(0,k-5):min(n,k+6)])/max(.005,float(np.median(novel)))),
       np.log1p(float(novel[k])/max(.005,float(np.median(novel)))),
       float(any(abs(k-u)<=7 for u in old)),
       float(any(abs(k-u)<=7 for u in novel_times)),
       float(min((abs(k-u) for u in old),default=100)/40),
       float(min((abs(k-u) for u in novel_times),default=100)/40),
      ])
    return f

