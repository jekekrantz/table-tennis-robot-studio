#!/usr/bin/env python3
"""Publish the complete run into the linked image/table/error trajectory inspector."""
import argparse,json,copy,shutil,csv,wave
from scipy.signal import butter,sosfilt
from pathlib import Path
import cv2,numpy as np
from tools.evaluate_ball_rendering_models import load_patch
from tools.build_trajectory_context_viewer import image_exposure_center
from tools.render_background_diagnostics import gray,signed_color
ROOT=Path(__file__).resolve().parent.parent


def build(root):
 d=json.loads((root/'results.json').read_text());resource=json.loads((root/'resource-control.json').read_text()) if (root/'resource-control.json').exists() else None;study=json.loads((Path(d['sourceStudy'])/'results.json').read_text());ref=json.loads((Path(study['reference'])/'results.json').read_text());models=json.loads((Path(ref['source'])/'results.json').read_text());entries={(e['dataset'],e['frame']):e for e in models['entries']};original=json.loads((Path(d['reference'])/'trajectory-context.json').read_text());rows={(r['dataset'],r['frame']):r for r in d['frames']};before={(r['dataset'],r['frame']):r for r in d['stages'][0]['records']};payload=copy.deepcopy(original);payload['appearanceStudy']=str(root.resolve());payload['combinedRun']=True;payload['runNotes']=d['notes'];csvrows=[]
 for ds in payload['datasets']:
  samples_file=Path(ds['sourceFit']).parent/'trajectory-samples.json'
  sampled=json.loads(samples_file.read_text()) if samples_file.exists() else {}
  states=dict(zip(sampled.get('frames',[]),sampled.get('samples',[])))
  capture_dir=Path(ds['sourceDataset']);association=capture_dir/'audio-association.json';audio_meta=[json.loads(path.read_text()) for path in capture_dir.glob('*-audio.json')];audio_meta=[meta for meta in audio_meta if 'wavSourceName' in meta]
  if association.exists() and audio_meta:
   meta=audio_meta[0];assoc=json.loads(association.read_text());wav=capture_dir/meta['wavSourceName'];zero=assoc.get('audioSampleZeroVideoSeconds')
   if wav.exists() and zero is not None:
    with wave.open(str(wav),'rb') as w:
     rate=w.getframerate();channels=w.getnchannels();sound=np.frombuffer(w.readframes(w.getnframes()),dtype='<i2').astype(float).reshape(-1,channels).mean(axis=1)/32768
    filtered=sosfilt(butter(2,1000,fs=rate,btype='highpass',output='sos'),sound);step=max(1,round(rate*.001));count=len(filtered)//step;rms=np.sqrt((filtered[:count*step].reshape(count,step)**2).mean(axis=1));times=zero+(np.arange(count)+.5)*step/rate
    lo=ds['frames'][0]['timeSeconds']-.08;hi=ds['frames'][-1]['timeSeconds']+.08;keep=(times>=lo)&(times<=hi)
    audio_name='audio-'+ds['name']+'.wav';target=root/audio_name
    if not target.exists():target.symlink_to(wav.resolve())
    ds['audioPlot']={'times':times[keep].tolist(),'rms':rms[keep].tolist(),'sampleZeroVideoSeconds':zero,'source':audio_name,'absoluteOffsetVerified':False}
  ds['finiteDiskModel']='Measured overhead + directional ambient + elliptical direct alignment';ds['model']='Previous finite-disk reference';ds['lampHeightRadiusHypothesesM']=[[1.52,.185]]
  for f in ds['frames']:
   f['sourceKinematics']=states.get(f['frame'])
   key=(ds['name'],f['frame']);row=rows[key];old=before[key];f.update(f.pop('finiteDisk'));folder=root/'final'/ds['name']/f"frame-{f['frame']:06d}";p=load_patch(entries[key]['path']);shape=[int(p['imageShape'][1]),int(p['imageShape'][0])];scan=ref['model'].split('-')[0]
   from tools.evaluate_ball_rendering_models import SCANS
   skew,axis=SCANS[scan];times=p['relativeTimes'];projected=p['projected'];offset=np.array(row['offsetPx']);center,mid=image_exposure_center(times,projected,offset,skew,axis,shape);nominal=np.array([np.interp(0,times,projected[:,j]) for j in range(2)])
   sweep=np.array([[np.interp(t,times,projected[:,j])+offset[j] for j in range(2)] for t in np.linspace(mid-float(p['exposureSeconds'])/2,mid+float(p['exposureSeconds'])/2,24)])
   with np.load(folder/'patches.npz') as z:
    imgs={'observed-patch.png':gray(z['observedY']),'predicted-before.png':gray(z['predictionBeforeY']),'predicted-after.png':gray(z['predictionY']),'foreground.png':signed_color(z['foregroundY'],limit=255),'expected-foreground-before.png':signed_color(z['predictionBeforeY']-z['backgroundY'],limit=255),'expected-foreground-after.png':signed_color(z['predictionY']-z['backgroundY'],limit=255),'coverage-after.png':gray(z['coverage']*255),'residual-before.png':signed_color(np.where(z['mask'],z['residualBeforeY'],0)),'residual-after.png':signed_color(np.where(z['mask'],z['residualY'],0))}
    for name,img in imgs.items():cv2.imwrite(str(folder/name),img)
    contours,_=cv2.findContours((z['coverage']>.5).astype('uint8'),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    origin=np.array(p['roi'][:2]);coverage_contours=[(cv2.approxPolyDP(c,.35,True)[:,0,:]+origin).tolist() for c in contours if cv2.contourArea(c)>1]
    pixels=int(z['mask'].sum())
   with np.load(Path(d['sourceStudy'])/ds['name']/f"frame-{f['frame']:06d}"/'disk-refined-patches.npz') as old_basis:cv2.imwrite(str(folder/'coverage-before.png'),gray(old_basis['basis'][...,0]*255))
   source=Path(d['reference'])/ds['name']/f"frame-{f['frame']:06d}"/'full-frame.png';target=folder/'full-frame.png'
   if not target.exists():target.symlink_to(source.resolve())
   f.update(path=str(folder.relative_to(root)),sumAbsY=old['sumAbsY'],beforeSumAbsY=old['sumAbsY'],noiseSumAbsY=old['noiseSumAbsY'],ratioToNoise=old['ratio'],excessSumAbsY=old['sumAbsY']-old['noiseSumAbsY'],maeY=old['sumAbsY']/pixels,maskPixels=pixels,predictedFile='predicted-before.png',residualBeforeFile='residual-before.png',residualAfterFile='residual-before.png',arraysFile='patches.npz',metadataFile='metrics.json',ellipticityPercent=0.,sizeCorrectionPercent=0.)
   eig,axes=np.linalg.eigh(np.array(row['shapeMatrix']));diameter=float(np.interp(mid,times,projected[:,2]));f['finiteDisk']={'sumAbsY':row['sumAbsY'],'beforeSumAbsY':old['sumAbsY'],'ratioToNoise':row['ratio'],'excessSumAbsY':row['sumAbsY']-row['noiseSumAbsY'],'maeY':row['sumAbsY']/pixels,'offsetPx':row['offsetPx'],'referenceCenterPx':(nominal+offset).tolist(),'displayCenterPx':center.tolist(),'exposureSweepPx':sweep.tolist(),'finalIncrementPx':(offset-np.array(row['sourceAnchor'])).tolist(),'predictedFile':'predicted-after.png','residualBeforeFile':'residual-before.png','residualAfterFile':'residual-after.png','arraysFile':'patches.npz','metadataFile':'metrics.json','ellipticityPercent':float((eig[-1]/eig[0]-1)*100),'sizeCorrectionPercent':float(abs(np.exp(row['shapeLog'][0])-1)*100),'coverageContours':coverage_contours,'shapeAxes':eig.tolist(),'shapeAngleRad':float(np.arctan2(axes[1,-1],axes[0,-1])),'shapeDiameterPx':diameter,'pyramidPrefix':f"round-{d['rounds']:02d}/{ds['name']}/frame-{f['frame']:06d}/ellipse"}
   cautions=[]
   if abs(f['timeSeconds']-(ds.get('modelBounceTimeSeconds') or -99))<.025:cautions.append('near impact: reflection unmodeled')
   if np.max(abs(offset-np.array(row['sourceAnchor'])))>2.99:cautions.append('center bound reached')
   if abs(row['shapeLog'][0])>.0952 or max(abs(x) for x in row['shapeLog'][1:])>.0599:cautions.append('shape bound reached')
   if cautions:f['finiteDisk']['status']=f['status']+' · '+' · '.join(cautions)
   f['finiteDisk']['fitCautions']=cautions
   f['finalIncrementPx']=[0,0]
   # Save directly viewable pyramid images, retaining their exact numeric arrays.
   for ri in range(1,d['rounds']+1):
    py=root/f'round-{ri:02d}'/ds['name']/f"frame-{f['frame']:06d}"/'ellipse'
    for level in ['half','full']:
     with np.load(py/(level+'-patches.npz')) as z:
      for name in ['Before','After']:cv2.imwrite(str(py/(level+'-residual-'+name.lower()+'.png')),signed_color(np.where(z['mask'],z['residual'+name+'Y'],0)))
   csvrows.append({'dataset':ds['name'],'frame':f['frame'],'timeSeconds':f['timeSeconds'],'xPx':float(nominal[0]+offset[0]),'yPx':float(nominal[1]+offset[1]),'axisMinor':float(eig[0]),'axisMajor':float(eig[1]),'angleRad':f['finiteDisk']['shapeAngleRad'],'sumAbsY':row['sumAbsY'],'noiseRatio':row['ratio'],'sourceValid':row['sourceValid']})
  ds['totalSumAbsY']=sum(f['sumAbsY'] for f in ds['frames'])
 for asset in ['trajectory_patch_viewer.js','trajectory_patch_viewer.css','trajectory_residual_controls.js','trajectory_residual_controls.css']:shutil.copy2(ROOT/'tools'/asset,root/asset)
 payload['sourceReferenceSha256']=d['referenceSha256'];(root/'trajectory-context.json').write_text(json.dumps(payload,indent=2)+'\n')
 with (root/'reference.csv').open('w') as file:w=csv.DictWriter(file,fieldnames=list(csvrows[0]));w.writeheader();w.writerows(csvrows)
 js=(ROOT/'tools/trajectory_context_viewer.js').read_text().replace('get("appearance") === "disk"','get("appearance") !== "baseline"').replace('f.path + "/" + file','f.path + "/" + (id === "foreground" ? "foreground.png" : file)')
 js=js.replace('"Shift from previous reference"','"Total center update"')
 js=js.replace('    const sweep = f.exposureSweepPx;', '''    if (f.coverageContours) {
      ctx.strokeStyle="#56f0d2";ctx.lineWidth=1;
      for(const contour of f.coverageContours){ctx.beginPath();contour.forEach((p,i)=>i?ctx.lineTo(...p):ctx.moveTo(...p));ctx.closePath();ctx.stroke();}
    }
    const sweep = f.exposureSweepPx;''')
 js=js.replace('function noiseValue(f) {','function noiseValue(f) { if (["ellipticityPercent","sizeCorrectionPercent"].includes(state.metric)) return 0;')
 js=js.replace('observed-minus-background.png','foreground.png')
 js=js.replace(' final direct alignment',' combined run')
 js=js.replace('sumAbsY: { label:', 'ellipticityPercent: {label: "Ellipticity",unit: "% axis-ratio excess"}, sizeCorrectionPercent: {label: "Absolute size correction",unit: "%"}, sumAbsY: { label:')
 js=js.replace('exposureMs: ds.exposureMs,','fitCautions: f.fitCautions || [], exposureMs: ds.exposureMs,')
 js=js.replace('    const links = [[', '''    if ($("expectedSignal")) {const suffix=state.appearance==="disk"?"after":"before";$("expectedSignal").src=f.path+"/expected-foreground-"+suffix+".png";$("coverage").src=f.path+"/coverage-"+suffix+".png";}
    if ($("kinematicInfo")) {const k=f.sourceKinematics;const norm=v=>Math.hypot(v.x,v.y,v.z);$("kinematicInfo").textContent=k ? `Source physical fit only: position [${Object.values(k.position).map(v=>v.toFixed(3)).join(", ")}]m · speed ${norm(k.velocity).toFixed(2)}m/s · spin ${(norm(k.omega)/(2*Math.PI)).toFixed(2)}rps · bounce ${((ds.modelBounceTimeSeconds-f.timeSeconds)*1000).toFixed(1)}ms relative to this frame` : "No source physical-state sample for this frame.";}
    if ($("shapeInfo")) $("shapeInfo").textContent=f.shapeAxes ? `Axis factors ${f.shapeAxes.map(x=>x.toFixed(3)).join(" / ")} · ratio ${(f.shapeAxes[1]/f.shapeAxes[0]).toFixed(3)} · source flag: ${f.status}` : "Previous spherical reference";
    if ($("halfPyramid")) { $("pyramidPanel").hidden=!f.pyramidPrefix; if(f.pyramidPrefix){for(const level of ["half","full"]){$(level+"Pyramid").src=f.pyramidPrefix+"/"+level+"-residual-after.png";$(level+"Arrays").href=f.pyramidPrefix+"/"+level+"-patches.npz";} $("pyramidMetrics").href=f.pyramidPrefix+"/metrics.json";} }
    const links = [[''')
 js=js.replace('function paint() { paintScene(); paintWorld(); paintTimeline(); }', r'''function paintAudio(){
    const c=$("audioTimeline"),ctx=c.getContext("2d"),a=shot().audioPlot;ctx.clearRect(0,0,c.width,c.height);if(!a||!a.times.length){$("audioStatus").textContent="Audio metadata unavailable for this clip";return;}
    const t0=a.times[0],t1=a.times.at(-1),x=t=>55+(t-t0)/(t1-t0)*920,max=Math.max(...a.rms,1e-9);
    ctx.beginPath();ctx.strokeStyle="#576982";a.rms.forEach((v,i)=>{const p=[x(a.times[i]),105-v/max*85];i?ctx.lineTo(...p):ctx.moveTo(...p)});ctx.stroke();
    for(const [t,color,label] of [[frame().timeSeconds,"#147d92","selected"],[shot().modelBounceTimeSeconds,"#d78217","model bounce"],[shot().audioImpactTimeSeconds,"#893bbc","audio estimate"]]){if(t!==null&&t>=t0&&t<=t1){line(ctx,[x(t),12],[x(t),110],color,1.5);ctx.fillStyle=color;ctx.font="11px sans-serif";ctx.fillText(label,x(t)+3,13+12*(label==="audio estimate"));}}
    $("audioStatus").textContent="High-pass RMS ·1ms windows · absolute audio/video offset unverified";
    const player=$("audioPlayer");if(player.getAttribute("src")!==a.source){player.pause();player.src=a.source;}
  }
  function paint() { paintScene(); paintWorld(); paintTimeline(); paintAudio(); }''')
 js=js.replace('bindTimeline();', r'''bindTimeline();
  $("audioTimeline").onclick=e=>{const a=shot().audioPlot;if(!a||!a.times.length)return;const r=e.target.getBoundingClientRect(),x=(e.clientX-r.left)/r.width*1000,t=a.times[0]+Math.max(0,Math.min(1,(x-55)/920))*(a.times.at(-1)-a.times[0]);let best=0;shot().frames.forEach((f,i)=>{if(Math.abs(f.timeSeconds-t)<Math.abs(shot().frames[best].timeSeconds-t))best=i});select(best)};
  $("playAudio").onclick=()=>{const a=shot().audioPlot;if(!a)return;const player=$("audioPlayer"),start=Math.max(0,frame().timeSeconds-a.sampleZeroVideoSeconds-.08),end=start+.25;player.currentTime=start;player.ontimeupdate=()=>{if(player.currentTime>=end){player.pause();player.ontimeupdate=null}};player.play().catch(()=>{});};''')
 # Exported arrays and metadata are shared files containing clearly named before/after data.
 js=js.replace('const initialFrame = Number(hash.split("frame-").at(-1));','const initialFrame = hash ? Number(hash.split("frame-").at(-1)) : 785;')
 js=js.replace('["Cost surface", f.path + "/cost-surface.png"], ','')
 (root/'trajectory_context_viewer.js').write_text(js)
 css=(ROOT/'tools/trajectory_context_viewer.css').read_text()+'''\nheader{padding:24px;border-radius:14px;background:linear-gradient(120deg,#112238,#1c4561);color:#fff;margin-bottom:18px}header p{color:#d4e4ed}h1{font-size:28px}.run-summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:14px 0}.run-card{padding:14px;border-radius:10px;background:#fff;border:1px solid #d7dbe0}.run-card strong{display:block;font-size:21px;color:#163a54}.run-card span{font-size:12px;color:#59616c}.panel{border-radius:10px}button,select{border-radius:7px}#shapeInfo{font-size:12px;color:#356057}#pyramidPanel img{max-width:100%;image-rendering:pixelated}.pyramid-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}.pyramid-grid img{display:block;width:100%;height:170px;object-fit:contain;image-rendering:pixelated}.pyramid-grid>div{font-size:12px}audio{display:block;max-width:100%;margin-top:8px}.run-caution{font-size:12px;color:#59616c;margin-bottom:16px}\n'''
 (root/'trajectory_context_viewer.css').write_text(css)
 template=(ROOT/'tools/trajectory_context_viewer.html').read_text().replace('Trajectory and residual inspector','Combined ball trajectory inspector').replace('Previous model','Before combined run').replace('Finite overhead disk (candidate)','Combined alignment').replace('After final direct alignment','After combined alignment').replace('Before final direct alignment','Before combined run')
 totals={ds:sum(r['sumAbsY'] for r in d['frames'] if r['dataset']==ds)/sum(r['noiseSumAbsY'] for r in d['frames'] if r['dataset']==ds) for ds in d['profiles']}
 baselines={ds:sum(r['sumAbsY'] for r in d['stages'][0]['records'] if r['dataset']==ds)/sum(r['noiseSumAbsY'] for r in d['stages'][0]['records'] if r['dataset']==ds) for ds in d['profiles']}
 cards='<div class="run-summary">'+''.join(f'<div class="run-card"><span>{ds}</span><strong>{value:.2f}× noise</strong><span>Before {baselines[ds]:.2f}× · {sum(r["dataset"]==ds for r in d["frames"])} frames</span></div>' for ds,value in totals.items())+'</div><p class="run-caution">441 frames · four clips · train-only shared lighting · bounded per-frame image fits. These are reconstruction scores, not independently verified3D accuracy. Reflections, distortion and absolute AV timing remain unresolved. Flagged frames stay visible.</p>'
 template=template.replace('<nav aria-label=',cards+'<nav aria-label=')
 template=template.replace('White ring: selected frame.','White ring: selected frame. Cyan outline:50% exposure coverage.')
 template=template.replace('</section><aside>', '<div class="panel"><h2>Audio around the shot</h2><canvas id="audioTimeline" width="1000" height="125" aria-label="Audio envelope; click to select frame"></canvas><p id="audioStatus" class="caption"></p><button id="playAudio">Play around selected frame</button><audio id="audioPlayer" controls preload="metadata"></audio></div></section><aside>')
 template=template.replace('<div id="numbers" class="numbers"></div>','<div id="numbers" class="numbers"></div><p id="shapeInfo"></p><p id="kinematicInfo" class="caption"></p>')
 template=template.replace('</select></label><label><input type="checkbox" id="logColors">','<option value="ellipticityPercent">Ellipticity</option><option value="sizeCorrectionPercent">Absolute size correction</option></select></label><label><input type="checkbox" id="logColors">')
 template=template.replace('colored by the per-frame image residual','colored by the selected image metric')
 template=template.replace('Observed − background</figcaption>','Observed − background (±255 Y)</figcaption>')
 template=template.replace('<div class="panel"><h2>Largest frame contributions', '<details class="panel"><summary>Ball signal and exposure coverage</summary><div class="patches"><figure><figcaption>Expected image − background (±255 Y)</figcaption><img id="expectedSignal"></figure><figure><figcaption>Fraction of exposure occluded</figcaption><img id="coverage"></figure></div></details><details id="pyramidPanel" class="panel"><summary>Direct-alignment pyramid diagnostics</summary><div class="pyramid-grid"><div>Half resolution<img id="halfPyramid"><a id="halfArrays">Exact half-scale arrays</a></div><div>Full resolution<img id="fullPyramid"><a id="fullArrays">Exact full-scale arrays</a></div></div><a id="pyramidMetrics">Costs and acceptance per level</a></details><div class="panel"><h2>Largest frame contributions')
 template=template.replace('<a href="patch-gallery.html">Original patch gallery</a>','<a href="results.json">Full run and stage costs</a>')
 if (root/'residual-margin-data.json').exists():template=template.replace('</head>','<link rel="stylesheet" href="trajectory_residual_controls.css"></head>').replace('</body>','<script src="trajectory_residual_controls.js"></script></body>')
 page=template.replace('__CONTEXT_DATA__',json.dumps(payload).replace('</','<\\/'));(root/'index.html').write_text(page);(root/'trajectory.html').write_text(page)
 lines=['# Combined four-clip ball analysis','',f'{len(d["frames"])} retained frames; {d["rounds"]} alternating rounds; runtime {d["seconds"]:.1f}s; up to{d["workers"]} workers.','', '## Per-clip pooled reconstruction scores','']
 for ds in d['profiles']:
  group=[r for r in d['frames'] if r['dataset']==ds];base=[r for r in d['stages'][0]['records'] if r['dataset']==ds];noise=sum(r['noiseSumAbsY'] for r in group);lines.append(f'- {ds}: {sum(r["sumAbsY"] for r in base)/noise:.4f}→{sum(r["sumAbsY"] for r in group)/noise:.4f}×noise; {len(group)}frames.')
 if resource:lines+=['',f"CPU use was capped at{resource['cpuAffinityLimit']} cores with nice{resource['nice']} during the second round; worker-process count is not the core limit."]
 lines+=['','## Included methods','']+['- '+n for n in d['notes']]+['','## Interpretation','', 'Per-frame corrected positions and shape parameters fit their own images; 3D table context remains the source image+audio physical trajectory. The corrected2D path is not a new independently validated3D trajectory. Shape corrections may absorb projection errors; they do not establish elastic ball deformation. Unmodeled reflection, lens distortion/rectification and uncertain AV timing remain visible limitations. Original references and captures are unchanged.','', 'The Before view is the previous finite-disk cache; the After view uses measured lamp dimensions, directional ambient and two alternating ellipse/center/light rounds. Reconstruction comparison includes flagged frames, with source flags retained rather than recalibrated confidence. Shared illumination uses only valid development frames. Full per-stage records and split costs are in results.json; every final frame has exact observed/background/foreground/predicted/residual arrays, covariance-free shape metadata, and directly linked half/full pyramid arrays.','', 'The16-point search quadrature is accepted only against48-point full-resolution SAD/robust objective, with fixed masks and safe footprint. No additional blur/sharpening or free exposure was used; the weak rough-material/extra-sharpening candidates were not promoted.','', '[Open the inspector](index.html?appearance=disk#fast4ms/frame-000785).']
 (root/'README.md').write_text('\n'.join(lines)+'\n');return totals
if __name__=='__main__':
 import argparse
 p=argparse.ArgumentParser();p.add_argument('root',type=Path);a=p.parse_args();print(json.dumps(build(a.root)))
