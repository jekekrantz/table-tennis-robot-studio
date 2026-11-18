"""Export immutable reference feature maps and scoring fixtures, without reimplementing the cost."""
import sys,json,argparse
from pathlib import Path
import numpy as np
from scipy.optimize import minimize
from table_camera_calibration_prototype import load_feature_map,SAMPLES,score_projected_groups,project_camera_groups,gravity_basis
from pyramid_direct_autocalibration_experiment import pose_from_image_parameters
import pycolmap
parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('output',type=Path);parser.add_argument('--pyramid',action='store_true');args=parser.parse_args();root=args.output;root.mkdir(parents=True,exist_ok=False)
image=Path('artifacts/camera-pipeline/tracking-setup-20261117/tracking-reference-1794871029510588716-probe-01.jpg')
saved=json.loads(Path('artifacts/camera-pipeline/app-full-resolution-20261117/settings.json').read_text())['calibration'];k=saved['cameraIntrinsics'];camera=pycolmap.Camera(model='OPENCV',width=3840,height=2160,params=[k['fx'],k['fy'],k['cx'],k['cy'],0,0,0,0]);up=np.array(saved['ransac']['input']['up']);f=load_feature_map(image,408)
# Match the original optimized-profile interpolation through width816.
f.sampling_mode='linear'
fields=['gray','gradient_x','gradient_y','table_probability','surface_clear']
for name in fields:np.asarray(getattr(f,name),dtype='<f4').tofile(root/(name+'.f32'))
start=np.array(json.loads(Path('artifacts/camera-pipeline/prototype-surface-replay-20261117/report.json').read_text())['levels'][0]['parametersBefore'])
rows=[]
for delta in [[0,0,0,0],[.01,0,0,0],[0,.01,0,0],[0,0,.01,0],[0,0,0,.02],[-.03,.02,-.02,-.04]]:
 p=start+delta;pose=pose_from_image_parameters(p,up,camera,f);projected=project_camera_groups(pose['rotation'],pose['translation'],camera,f);score,parts=score_projected_groups(projected,f);rows.append({'parameters':p.tolist(),'score':score,'parts':parts})
bounds=list(zip(start-[.2,.2,.38,.28],start+[.2,.2,.38,.28]));bounds[0]=(max(.08,bounds[0][0]),min(.92,bounds[0][1]));bounds[1]=(max(.12,bounds[1][0]),min(.94,bounds[1][1]));bounds[2]=(max(.12,bounds[2][0]),min(2.6,bounds[2][1]));best=[1e6,None]
def objective(p):
 pose=pose_from_image_parameters(p,up,camera,f);cost=-score_projected_groups(project_camera_groups(pose['rotation'],pose['translation'],camera,f),f)[0]
 if cost<best[0]:best[:]=[cost,p.tolist()]
 return cost
minimize(objective,start,method='Powell',bounds=bounds,options={'maxiter':28,'xtol':2e-4,'ftol':2e-5})
data={'width':f.width,'height':f.height,'scale':f.scale,'sampling_mode':f.sampling_mode,'camera':{'width':3840,'height':2160,'fx':k['fx'],'fy':k['fy'],'cx':k['cx'],'cy':k['cy']},'up':up.tolist(),'samples':{n:v.tolist() for n,v in SAMPLES.items() if not n.startswith('net_')},'cases':rows,'optimizer':{'start':start.tolist(),'bounds':bounds,'expectedCost':best[0],'expectedParameters':best[1]}}
if args.pyramid:
 data['levels']=[]
 for width in [408,612,816,1088,1360,1632,camera.width]:
  frame=load_feature_map(image,width);directory=root/str(width);directory.mkdir()
  for name in fields:np.asarray(getattr(frame,name),dtype='<f4').tofile(directory/(name+'.f32'))
  data['levels'].append({'width':frame.width,'height':frame.height,'scale':frame.scale,'sampling_mode':'linear' if width<=816 else 'bilinear','directory':str(width)})
(root/'fixture.json').write_text(json.dumps(data,indent=2));print('Exported',len(rows),'poses and original Powell solution',best)
