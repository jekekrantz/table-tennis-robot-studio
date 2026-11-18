#!/usr/bin/env python3
"""Before/after trajectory projections on unchanged source frames."""
import argparse,json,os
from pathlib import Path
import cv2,numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from tools.fit_physics_ball_trajectory import Projector,ModelBridge,over_table,first_table_interval
from tools.render_background_diagnostics import write_image


def simulate(bridge,config,parameters,times):
    return bridge.request(dict(type='simulateRobotShot',calibration=config['calibration'],robotPose=config['robotPose'],launchTimeSec=parameters['launchTimeSec'],shot=parameters,times=list(map(float,times)),maxBounces=3))


def draw_lines(image,lines,color):
    for points in lines:
        for a,b in zip(points,points[1:]):
            if a and b:cv2.line(image,tuple(np.rint(np.clip(a[:2],-100000,100000)).astype(int)),tuple(np.rint(np.clip(b[:2],-100000,100000)).astype(int)),color,1,cv2.LINE_AA)


def main():
    p=argparse.ArgumentParser();p.add_argument('directory',type=Path);a=p.parse_args();root=a.directory;data=json.loads((root/'results.json').read_text());oldroot=Path(data['sourceRun']);context=json.loads((oldroot/'trajectory-context.json').read_text());bridge=ModelBridge(Path.cwd());datasets=[]
    try:
        for summary in data['datasets']:
            name=summary['dataset'];folder=root/name;frames=next(d['frames'] for d in context['datasets'] if d['name']==name);oldfit=json.loads(Path(summary['sourceFit']).read_text());oldconfig=json.loads(Path(oldfit['configurationSource']).read_text());config=json.loads((folder/'physics-config-audio.json').read_text());fit=json.loads((folder/'physics-fit-refit/physics-fit.json').read_text());new=Projector(config['camera'],1);old=Projector(oldconfig['camera'],1);measurements={m['frame']:m for m in json.loads((folder/'measurements.json').read_text())};support=set(fit['supportSelection']['usedFrames']);table=config['calibration']['table']
            old_release=folder/'physics-config-old-release.json'
            if old_release.exists():oldconfig=json.loads(old_release.read_text())
            rowtimes=[measurements[f['frame']]['rowTimeSeconds'] for f in frames];nominal=[f['timeSeconds'] for f in frames];exposure=config['capture']['exposureTimeSec']
            oldsim=simulate(bridge,oldconfig,summary['matchedOldParameters'],rowtimes);newsim=simulate(bridge,config,summary['parameters'],rowtimes)
            robot=simulate(bridge,{**config,'robotPose':config.get('commandRobotPose',config['robotPose'])},{**config['command'],'launchTimeSec':config['capture']['launchAudioTimeSec']},rowtimes)
            from types import SimpleNamespace
            robot_support,_=first_table_interval([SimpleNamespace(frame=i,time=t) for i,t in enumerate(rowtimes)],robot['samples'],table)
            robot_indices={o.frame for o in robot_support}
            edges=[rowtime+dt for rowtime in rowtimes for dt in [-exposure/2,exposure/2]];newedges=simulate(bridge,config,summary['parameters'],edges)['samples']
            markers=[];source_dir=folder/'projection-frames';source_dir.mkdir(exist_ok=True)
            oldlines=[points for _,points in old.table_polylines(table,image_size=(1280,720))];newlines=[points for _,points in new.table_polylines(table,image_size=(1280,720))]
            for i,f in enumerate(frames):
                frame=f['frame'];m=measurements[frame];source=(oldroot/'final'/name/f'frame-{frame:06d}'/'full-frame.png').resolve();target=source_dir/f'source-{frame:06d}.png'
                if not target.exists():target.symlink_to(source)
                states={};projections={};residuals={};supported=min(support)<=frame<=max(support)
                for key,simulation,proj in [('old',oldsim,old),('new',newsim,new),('robot',robot,new)]:
                    state=simulation['samples'][i];valid=state is not None and over_table(state['position'],table)
                    if key=='robot':valid=valid and i in robot_indices
                    if key!='robot':valid=valid and supported
                    states[key]=state if valid else None;projections[key]=list(proj.project(state['position'])) if valid else None
                    residuals[key]=float(np.linalg.norm(np.array(projections[key][:2])-[m['xPx'],m['yPx']])) if valid and m['validSource'] else None
                sweep=[new.project(s['position']) if s is not None and supported else None for s in newedges[i*2:i*2+2]]
                r=dict(frame=frame,timeSeconds=f['timeSeconds'],rowTimeSeconds=rowtimes[i],supported=supported,usedForFit=frame in support,measurement=[m['xPx'],m['yPx']],measurementValid=m['validSource'],states=states,projected=projections,residuals=residuals,exposureEndpoints=sweep,source=f'{name}/projection-frames/source-{frame:06d}.png',overlay=f'{name}/projection-frames/frame-{frame:06d}.jpg')
                markers.append(r)
            # Numbered full-source projection comparisons. The browser renders
            # its vector overlays independently over the unmodified source.
            for r in markers:
                image=cv2.imread(str(root/r['source']));draw_lines(image,newlines,(60,190,60))
                for key,color in [('old',(150,150,150)),('new',(255,210,0)),('robot',(220,80,220))]:
                    path=[m['projected'][key] for m in markers];draw_lines(image,[path],color);v=r['projected'][key]
                    if v:cv2.circle(image,tuple(np.rint(v[:2]).astype(int)),max(2,round(v[2]/2)),color,1,cv2.LINE_AA)
                if r['measurementValid']:cv2.drawMarker(image,tuple(np.rint(r['measurement']).astype(int)),(0,230,255),cv2.MARKER_CROSS,7,1)
                cv2.putText(image,f"{name} frame {r['frame']} | new cyan / old gray / robot purple / table green",(10,24),cv2.FONT_HERSHEY_SIMPLEX,.5,(255,255,255),1,cv2.LINE_AA);write_image(root/r['overlay'],image)
            ds=dict(name=name,frames=markers,oldTable=oldlines,newTable=newlines,metrics=summary['metrics'],parameters=summary['parameters'],oldParameters=summary['matchedOldParameters'],newBounces=summary['newBounces'],oldBounces=summary['oldBounces'],review=f'{name}/review/review.mp4' if (folder/'review/review.mp4').exists() or not old_release.exists() else None,extrinsics=json.loads((folder/'extrinsics.json').read_text()))
            datasets.append(ds)
            # Actual refit comparison, with identical image measurements.
            fig,axes=plt.subplots(3,1,figsize=(11,8),sharex=True,layout='constrained')
            for key,color in [('old','gray'),('new','tab:blue')]:
                for row,quantity in [(0,'velocity'),(1,'omega')]:
                    y=[np.linalg.norm(list(m['states'][key][quantity].values()))/(2*np.pi if quantity=='omega' else 1) if m['states'][key] else np.nan for m in markers];axes[row].plot(nominal,y,color=color,label=key)
                y=[m['residuals'][key] if m['residuals'][key] is not None else np.nan for m in markers];axes[2].plot(nominal,y,'.-',markersize=2,lw=.7,color=color,label=key)
            for ax,label in zip(axes,['Speed (m/s)','Spin magnitude (rev/s)','Center residual (pixels)']):
                ax.set_ylabel(label);ax.grid(alpha=.2);ax.legend()
                if summary['newBounces']:ax.axvline(summary['newBounces'][0]['t'],color='tab:orange',ls='--',lw=1)
            axes[2].set_xlabel('Video PTS (seconds)');fig.suptitle(name+' — matched old-camera refit vs new calibration; conditional estimates');fig.savefig(folder/'comparison.png',dpi=130);plt.close(fig)
    finally:bridge.close()
    payload={'datasets':datasets,'notes':data['notes']};(root/'projection-data.json').write_text(json.dumps(payload,indent=2)+'\n')
    page='''<!doctype html><meta charset="utf-8"><title>Recalibrated trajectories</title><style>body{font:15px system-ui;margin:16px;background:#eee;color:#222}button,select{padding:8px}canvas,img,video{max-width:100%}canvas{width:100%;background:#111;touch-action:none}input[type=range]{width:100%}.controls{display:flex;flex-wrap:wrap;gap:10px;margin:10px 0}pre{white-space:pre-wrap}#details{font-size:13px}a{color:#135a91}</style><h1>Recalibrated table and trajectories</h1><p>Saved RANSAC assignments + new still/240fps intrinsics and distortion. Existing shared physics model refit to direct-image measurements and audio. Focus mismatch and robot extrinsics remain provisional.</p><div class="controls"><select id="shot"></select><button id="prev">Previous</button><button id="next">Next</button><label><input id="old" type="checkbox" checked>Old fit</label><label><input id="new" type="checkbox" checked>New fit</label><label><input id="robot" type="checkbox">Robot</label><label><input id="table" type="checkbox" checked>New table</label><label><input id="oldtable" type="checkbox">Old table</label><label><input id="errors" type="checkbox" checked>Color trajectories by center error</label><button id="reset">Reset zoom</button></div><p id="fitSummary"></p><input id="scrub" type="range" min="0"><p id="status"></p><canvas id="scene" width="1280" height="720"></canvas><pre id="details"></pre><p id="links"></p><img id="plot"><section id="fullReview"><h2>Full review video and numbered frames</h2><p>The review retains source timestamps, audio, state readouts, exposure ticks and tracking colors. Both views use center-row exposure timing with the existing provisional rolling-shutter scan; absolute audio/video offset remains unverified.</p><video id="video" controls preload="metadata"></video><label>Playback <select id="rate"><option value="1">1×</option><option value="0.25">¼×</option><option value="0.1">¹⁄₁₀×</option></select></label></section><script>const D=DATA;const $=id=>document.getElementById(id),c=$('scene'),ctx=c.getContext('2d');let si=0,fi=0,zoom=1,pan=[0,0],image=new Image(),token=0;D.datasets.forEach((d,i)=>$('shot').add(new Option(d.name,i)));function ds(){return D.datasets[si]}function fr(){return ds().frames[fi]}function line(points,color,width=1){ctx.strokeStyle=color;ctx.lineWidth=width/zoom;ctx.beginPath();let start=true;for(const p of points){if(!p){start=true;continue}start?ctx.moveTo(p[0],p[1]):ctx.lineTo(p[0],p[1]);start=false}ctx.stroke()}function color(e,key){if(!$('errors').checked)return key==='old'?'#888':key==='new'?'#1cbbda':'#c658c9';return e==null?'#aaa':`hsl(${Math.max(0,120-20*e)} 80% 43%)`}function draw(){ctx.save();ctx.setTransform(1,0,0,1,0,0);ctx.clearRect(0,0,1280,720);ctx.translate(640+pan[0],360+pan[1]);ctx.scale(zoom,zoom);ctx.translate(-640,-360);ctx.beginPath();ctx.rect(0,0,1280,720);ctx.clip();ctx.drawImage(image,0,0);if($('oldtable').checked)ds().oldTable.forEach(p=>line(p,'#999'));if($('table').checked)ds().newTable.forEach(p=>line(p,'#3ac04e'));for(const key of ['old','new','robot'])if($(key).checked){const f=fr(),v=f.projected[key];for(let i=1;i<ds().frames.length;i++){let a=ds().frames[i-1],b=ds().frames[i];line([a.projected[key],b.projected[key]],color(b.residuals[key],key))}if(v){ctx.beginPath();ctx.arc(v[0],v[1],Math.max(2,v[2]/2),0,2*Math.PI);ctx.strokeStyle=color(f.residuals[key],key);ctx.lineWidth=1/zoom;ctx.stroke()}}if(fr().measurementValid){let [x,y]=fr().measurement;line([[x-3,y],[x+3,y]],'#e0b900');line([[x,y-3],[x,y+3]],'#e0b900')}if($('new').checked){const p=fr().exposureEndpoints;if(p.every(Boolean)){let dx=p[1][0]-p[0][0],dy=p[1][1]-p[0][1],n=Math.hypot(dx,dy)||1;for(const v of p)line([[v[0]-dy/n*3,v[1]+dx/n*3],[v[0]+dy/n*3,v[1]-dx/n*3]],'#16abc1')}}ctx.restore()}function show(){const f=fr();$('scrub').max=ds().frames.length-1;$('scrub').value=fi;$('status').textContent=`${ds().name} · frame ${f.frame} · PTS ${f.timeSeconds.toFixed(6)}s · ${f.supported?'supported table flight':'outside accepted support'} · residual old ${f.residuals.old?.toFixed(2)??'—'} / new ${f.residuals.new?.toFixed(2)??'—'} px`;const norm=v=>Math.hypot(v.x,v.y,v.z);const state=key=>{const s=f.states[key];return s?{positionM:s.position,velocityMps:s.velocity,spinRps:Object.fromEntries(Object.entries(s.omega).map(([k,v])=>[k,v/(2*Math.PI)])),speedMps:norm(s.velocity),spinMagnitudeRps:norm(s.omega)/(2*Math.PI)}:null};$('details').textContent=JSON.stringify({old:state('old'),new:state('new'),robot:state('robot'),rowTimeSeconds:f.rowTimeSeconds},null,2);$('links').innerHTML=`<a href="${f.overlay}">Numbered comparison image</a> · <a href="${ds().name}/extrinsics.json">Extrinsic fit / line residuals</a> · <a href="${ds().name}/physics-fit-refit/physics-fit.json">Trajectory fit</a>${ds().review?` · <a href="${ds().name}/review/frames/frame-${String(f.frame).padStart(6,'0')}.jpg">Full review frame</a> · <a href="${ds().name}/review/validation.json">Video validation</a>`:''}`;const t=++token;image=new Image();image.onload=()=>{if(t===token)draw()};image.src=f.source;location.hash=ds().name+'/'+f.frame}function shot(){si=+$('shot').value;$('fitSummary').textContent=`Matched old-camera median center residual ${ds().metrics.matchedOldMedianCenterResidualPx.toFixed(2)} → new ${ds().metrics.newMedianCenterResidualPx.toFixed(2)} px. New launch speed ${ds().parameters.speedMps.toFixed(3)} m/s; spin ${ds().parameters.spinRps.toFixed(2)} rev/s. Old fit uses the same direct-image measurements. Estimates remain conditional.`;fi=0;zoom=1;pan=[0,0];$('plot').src=ds().name+'/comparison.png';$('fullReview').hidden=!ds().review;if(ds().review)$('video').src=ds().review;show()}function move(n){fi=Math.max(0,Math.min(ds().frames.length-1,fi+n));show()}$('prev').onclick=()=>move(-1);$('next').onclick=()=>move(1);$('shot').onchange=shot;$('scrub').oninput=()=>{fi=+$('scrub').value;show()};for(const id of ['old','new','robot','table','oldtable','errors'])$(id).onchange=draw;$('rate').onchange=()=>{$('video').playbackRate=+$('rate').value};$('reset').onclick=()=>{zoom=1;pan=[0,0];draw()};document.onkeydown=e=>{if(['SELECT','INPUT'].includes(e.target.tagName))return;if(e.key==='ArrowRight')move(1);if(e.key==='ArrowLeft')move(-1)};c.onwheel=e=>{e.preventDefault();zoom=Math.max(1,Math.min(8,zoom*Math.exp(-e.deltaY*.001)));draw()};let drag=null;c.onpointerdown=e=>{drag=[e.clientX,e.clientY,...pan];c.setPointerCapture(e.pointerId)};c.onpointermove=e=>{if(drag){const s=1280/c.getBoundingClientRect().width;pan=[drag[2]+(e.clientX-drag[0])*s,drag[3]+(e.clientY-drag[1])*s];draw()}};c.onpointerup=()=>drag=null;const h=location.hash.slice(1).split('/'),i=D.datasets.findIndex(d=>d.name===h[0]);$('shot').value=i<0?0:i;shot();const j=ds().frames.findIndex(f=>f.frame===+h[1]);if(j>=0){fi=j;show()}</script>'''
    (root/'index.html').write_text(page.replace('DATA',json.dumps(payload).replace('</','<\\/')))
    print('Built',sum(len(d['frames']) for d in datasets),'numbered comparison overlays',flush=True)


if __name__=='__main__':
    os.nice(10);os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:12]));cv2.setNumThreads(1);main()
