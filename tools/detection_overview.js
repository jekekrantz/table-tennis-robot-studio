// Shared mean-background viewer. All controls and rendering are scoped to its host.
export function mountOverview(host, {baseUrl, data, colors, integrated = false, defaultFit = null, query = new URLSearchParams(location.search)}) {
 const root = host.attachShadow({mode:"open"});
 root.innerHTML = overviewMarkup;
 const $=id=>root.getElementById(id);
 const url=path=>new URL(path,baseUrl).href;
const shot=$("shot"), colorBy=$("colorBy"), trajectory=$("trajectory"), iteration=$("iteration");
const modes={
 time:{value:(p,f,s)=>(f.seconds-s.fire)*1000, minimum:0, maximum:(s)=>1000*(s.frames.at(-1).seconds-s.fire), format:n=>n.toFixed(0)+" ms"},
 quality:{value:p=>p.score, minimum:0, maximum:()=>20000, format:n=>n.toFixed(0)},
 minor:{value:p=>p.diameter, minimum:0, maximum:()=>40, format:n=>n.toFixed(1)+" px"},
 audio:{point:"impactAudioDb",minimum:0, maximum:()=>24, format:n=>n.toFixed(0)+" dB"},
 clearance:{point:"clearanceMm",minimum:0,maximum:()=>300,format:n=>n<10?n.toFixed(1)+" mm":n.toFixed(0)+" mm",
            transform:n=>Math.sign(n)*Math.log1p(Math.abs(n)/2),
            inverse:n=>Math.sign(n)*2*Math.expm1(Math.abs(n))},
 rebound:{value:(p,f,s,error,weight,reboundError)=>reboundError, minimum:0, maximum:()=>30, format:n=>n.toFixed(1)+" px"},
 robust:{value:(p,f,s,error,weight)=>weight, minimum:0, maximum:()=>1, format:n=>n.toFixed(2)},
 fit:{value:(p,f,s,error)=>error, minimum:0, maximum:()=>12, format:n=>n.toFixed(1)+" px"},
 directResidual:{point:"directResidualSignedAfter",minimum:s=>-(s.trajectories?.find(f=>f.photometric)?.photometric.residualColorMax??24),maximum:s=>s.trajectories?.find(f=>f.photometric)?.photometric.residualColorMax??24,format:n=>(n>0?"+":"")+n.toFixed(1)+" Y",diverging:true},
 ratio:{value:p=>p.diameter>0?(p.diameter+p.blur)/p.diameter:null, minimum:1, maximum:()=>4, format:n=>n.toFixed(2)+"×"}
};
const preference="table-tennis-overview-color-by";
const saved=localStorage.getItem(preference);
const requestedColor=query.get("color");
if(Object.hasOwn(modes,requestedColor))colorBy.value=requestedColor;
else if(Object.hasOwn(modes,saved))colorBy.value=saved;
data.forEach((s,i)=>shot.add(new Option(s.shot,i)));
const color=t=>colors[Math.round(255*Math.max(0,Math.min(1,t)))];
const scene=$("scene");
let zoom=1, origin=[0,0], drag=null, hoverPaths=[];
let detectionHovers=[];
let previewGeneration=0;
let previewVideo;
function clearDetection(){
 previewGeneration++;
 $("detectionCrop").setAttribute("hidden","");
 $("detectionReadout").textContent="Hover over a detection or focus it with the keyboard.";
}
function showObserved(s,f,p){
 const generation=++previewGeneration;
 const image=$("observed");
 if(!s.video||!Number.isFinite(f.mediaSeconds)){
   image.setAttribute("href",url(p.observed??`../${s.shot}/${f.frame}-observed.jpg`));
   return;
 }
 image.removeAttribute("href");
 previewVideo??=document.createElement("video");
 const source=url(s.video);
 const video=previewVideo;
 const seek=()=>{
   if(generation!==previewGeneration)return;
   const drawFrame=()=>{
     if(generation!==previewGeneration)return;
     const bitmap=document.createElement("canvas");
     bitmap.width=video.videoWidth;bitmap.height=video.videoHeight;
     bitmap.getContext("2d").drawImage(video,0,0);
     image.setAttribute("href",bitmap.toDataURL("image/jpeg",.92));
   };
   if(video.readyState>=2&&Math.abs(video.currentTime-f.mediaSeconds)<.0001)drawFrame();
   else{video.onseeked=drawFrame;video.currentTime=f.mediaSeconds;}
 };
 video.onerror=()=>{
   if(generation===previewGeneration)$("detectionReadout").textContent="The source video could not be decoded.";
 };
 if(video.src!==source){video.onloadedmetadata=seek;video.src=source;}
 else if(video.readyState>=1)seek();
 else video.onloadedmetadata=seek;
}
function pointAtTime(paths,time){
 for(const path of paths){
   if(!path?.length)continue;
   for(let i=1;i<path.length;i++){
     const a=path[i-1], b=path[i];
     if(!Number.isFinite(a.seconds)||!Number.isFinite(b.seconds)||time<a.seconds||time>b.seconds)continue;
     const t=b.seconds>a.seconds?(time-a.seconds)/(b.seconds-a.seconds):0;
     return {x:a.x+(b.x-a.x)*t,y:a.y+(b.y-a.y)*t};
   }
 }
 return null;
}
function previewDetection(index){
 const {s,f,p,chosen,predicted:matchedPoint}=detectionHovers[index];
 const diameter=p.diameter??0, length=diameter+(p.blur??0);
 const paths=[chosen?.path,chosen?.rebound?.path].filter(path=>path?.length);
 const predicted=matchedPoint??pointAtTime(paths,f.seconds);
 const distance=predicted?Math.hypot(p.x-predicted.x,p.y-predicted.y):null;
 const width=Math.max(38,Math.min(100,length*2.7),Math.min(140,(distance??0)*2+24));
 const crop=$("detectionCrop");
 crop.setAttribute("viewBox",`${p.x-width/2} ${p.y-width/2} ${width} ${width}`);
 showObserved(s,f,p);
 crop.removeAttribute("hidden");
 $("detectionReadout").textContent=`Frame ${f.frame} · ${diameter?diameter.toFixed(1)+" × "+length.toFixed(1)+" px":"no fitted ellipse"} · ${distance===null?"outside fitted frames":distance.toFixed(1)+" px from trajectory"}`;
 const line=paths.map(path=>`<polyline points="${path.map(q=>`${q.x},${q.y}`).join(" ")}" fill="none"
   stroke="#ffb357" stroke-width="1.5" vector-effect="non-scaling-stroke"/>`).join("");
 const ellipse=p.box?`<rect x="${p.x-p.box[0]/2}" y="${p.y-p.box[1]/2}" width="${p.box[0]}" height="${p.box[1]}"
   fill="none" stroke="#68e9ff" stroke-width="1.2" vector-effect="non-scaling-stroke"/>`:diameter>0?`<ellipse cx="${p.x}" cy="${p.y}" rx="${length/2}" ry="${diameter/2}"
   transform="rotate(${(p.angle??0)*180/Math.PI} ${p.x} ${p.y})" fill="none" stroke="#68e9ff" stroke-width="1.2" vector-effect="non-scaling-stroke"/>`:"";
 const cross=(q,r,color)=>`<path d="M ${q.x-r},${q.y} h ${2*r} M ${q.x},${q.y-r} v ${2*r}"
   stroke="${color}" stroke-width="1.4" vector-effect="non-scaling-stroke"/>`;
 $("cropOverlay").innerHTML=line+ellipse+(predicted?cross(predicted,1.3,"#ffb357"):"")+cross(p,.8,"#68e9ff");
}
function hoverDetection(event){
 const dot=event.target.closest("[data-detection]");
 if(dot)previewDetection(+dot.dataset.detection);
}
scene.addEventListener("pointerover",hoverDetection);
scene.addEventListener("focusin",hoverDetection);
scene.addEventListener("pointerout",event=>{
 if(event.target.closest("[data-detection]")&&!event.relatedTarget?.closest?.("[data-detection]"))clearDetection();
});
scene.addEventListener("focusout",event=>{
 if(!event.relatedTarget?.closest?.("[data-detection]"))clearDetection();
});
$("observed").addEventListener("error",()=>{
 $("detectionCrop").setAttribute("hidden","");
 $("detectionReadout").textContent="The observed image for this frame is unavailable.";
});
function inspectPath(event){
 const mouse=new DOMPoint(event.clientX,event.clientY).matrixTransform(scene.getScreenCTM().inverse());
 const limit=9/scene.getScreenCTM().a;
 let nearest=null, distance=limit;
 for(const {name,path} of hoverPaths){
   for(let i=1;i<path.length;i++){
     const a=path[i-1], b=path[i], dx=b.x-a.x, dy=b.y-a.y;
     const fraction=Math.max(0,Math.min(1,((mouse.x-a.x)*dx+(mouse.y-a.y)*dy)/(dx*dx+dy*dy||1)));
     const d=Math.hypot(mouse.x-a.x-fraction*dx,mouse.y-a.y-fraction*dy);
     if(d<distance){distance=d;nearest={name,p:fraction<.5?a:b};}
   }
 }
 const readout=$("trajectoryHover");
 if(!nearest){readout.textContent="Hover over a trajectory for sample details.";return;}
 const {name,p}=nearest;
 const field=(label,value,unit,digits)=>Number.isFinite(value)?`${label} ${value.toFixed(digits)} ${unit}`:null;
 const vec=(values,digits)=>values?.map(v=>v.toFixed(digits)).join(", ");
 readout.textContent=[name,p.frame==null?null:"frame "+p.frame,field("video",p.seconds,"s",4),
   field("clearance",p.clearanceMm,"mm",1),field("audio",p.impactAudioDb,"dB above noise",1),
   field("sound travel",p.soundTravelMs,"ms",2),
   p.velocityMps?`velocity [${vec(p.velocityMps,2)}] m/s · speed ${Math.hypot(...p.velocityMps).toFixed(2)} m/s`:null,
   p.spinRps?`${name==="Predicted rebound"?"predicted":"estimated"} spin [${vec(p.spinRps,1)}] rev/s`:"spin not estimated"
 ].filter(Boolean).join(" · ");
}
scene.onpointerleave=()=>{$("trajectoryHover").textContent="Hover over a trajectory for sample details.";};
function updateZoom(){
 const w=1280/zoom,h=720/zoom;
 origin=[Math.max(0,Math.min(1280-w,origin[0])),Math.max(0,Math.min(720-h,origin[1]))];
 scene.setAttribute("viewBox",`${origin[0]} ${origin[1]} ${w} ${h}`);
}
function zoomAt(factor,point){
 const next=Math.max(1,Math.min(20,zoom*factor));
 origin=point.map((v,i)=>v-(v-origin[i])*zoom/next);
 zoom=next;updateZoom();
}
if(!integrated)scene.addEventListener("wheel",event=>{
 event.preventDefault();
 const point=new DOMPoint(event.clientX,event.clientY).matrixTransform(scene.getScreenCTM().inverse());
 zoomAt(Math.exp(-event.deltaY*.002),[point.x,point.y]);
},{passive:false});
scene.onpointerdown=event=>{
 if(zoom===1||event.target.closest("a"))return;
 drag=[event.clientX,event.clientY,...origin];
 scene.setPointerCapture(event.pointerId);
};
scene.onpointermove=event=>{
 if(!drag){inspectPath(event);return;}
 const scale=scene.getScreenCTM().a;
 origin=[drag[2]-(event.clientX-drag[0])/scale,drag[3]-(event.clientY-drag[1])/scale];
 updateZoom();
};
scene.onpointerup=scene.onpointercancel=()=>drag=null;
$("zoomIn").onclick=()=>zoomAt(1.5,[origin[0]+640/zoom,origin[1]+360/zoom]);
$("zoomOut").onclick=()=>zoomAt(1/1.5,[origin[0]+640/zoom,origin[1]+360/zoom]);
$("resetZoom").onclick=()=>{zoom=1;origin=[0,0];updateZoom();};
function draw(){
 hoverPaths=[];
 detectionHovers=[];
 clearDetection();
 const s=data[+shot.value], mode=modes[colorBy.value], fits=s.trajectories ?? [];
 if(!s.frames)return;
 const bounds=scaleBounds(s), low=(mode.diverging?-Math.max(Math.abs(bounds[0]),Math.abs(bounds[1])):bounds[0]), high=(mode.diverging?Math.max(Math.abs(bounds[0]),Math.abs(bounds[1])):bounds[1]);
 const transform=mode.transform??(x=>x), inverse=mode.inverse??(x=>x);
 const start=transform(low), span=transform(high)-start;
 const colorAt=t=>{
   if(!mode.diverging)return color(t);
   const offset=Math.max(-1,Math.min(1,2*t-1));
   const endpoint=offset<0?[35,100,255]:[230,45,45];
   return "rgb("+endpoint.map(c=>Math.round(245+(c-245)*Math.abs(offset))).join(",")+")";
 };
 const shadeFor=value=>Number.isFinite(value)?colorAt((transform(value)-start)/span):"#a7b0b8";
 function coloredPath(path,width,dash="",audioSamples=null){
   if(!mode.point)return "";
   if(colorBy.value==="audio"&&audioSamples?.length){
     return audioSamples.slice(1).map(([x,y,level],i)=>{
       const [px,py]=audioSamples[i];
       return `<line x1="${px}" y1="${py}" x2="${x}" y2="${y}" stroke="${shadeFor(level)}" stroke-width="${width}" vector-effect="non-scaling-stroke"/>`;
     }).join("");
   }
   return path.slice(1).map((point,i)=>{
     const previous=path[i];
     const value=Number.isFinite(point[mode.point])?point[mode.point]:previous[mode.point];
     return `<line x1="${previous.x}" y1="${previous.y}" x2="${point.x}" y2="${point.y}" stroke="${shadeFor(value)}" stroke-width="${width}" stroke-linecap="round" stroke-dasharray="${dash}" vector-effect="non-scaling-stroke"/>`;
   }).join("");
 }
 const atPass=fit=>fit?.sigmaPx!=null&&+iteration.value<+iteration.max ? fit?.iterations?.[+iteration.value] ?? fit?.iterations?.at(-1) ?? fit : fit;
 const primaryValue=String(trajectory.value);
 const primaryStageIndex=primaryValue.startsWith("stage-")?Number(primaryValue.slice(6)):-1;
 const selectedFit=primaryStageIndex>=0?fits.find(f=>f.kind==="Direct image alignment"):fits[Number(primaryValue)];
 const selectedStage=primaryStageIndex>=0?selectedFit?.iterations?.[primaryStageIndex]:null;
 const chosen=selectedStage?.trajectory??atPass(selectedFit);
 const predictions=new Map(chosen?.path.map(point=>[point.frame,point])??[]);
 const rebound=chosen?.rebound?.path??[];
 const reboundPredictions=new Map(rebound.filter(point=>point.frame!=null).map(point=>[point.frame,point]));
 const comparison=chosen?.rebound, referenceImpact=comparison?.comparisonImpact;
 $("reboundControl").hidden=!rebound.length;
 $("reboundNote").hidden=!comparison;
 $("impactControl").hidden=!referenceImpact;
 $("reboundSummary").textContent=comparison?.unsupported
   ? "No supported post-impact segment for this shot."
   : (comparison?.jointlyFitted ? "Dashed orange shows the jointly fitted rebound." : comparison?.fittedTableBounce ? "Dashed orange shows the rebound using the shared table fit." : "Dashed orange shows the predicted rebound.")
   + (comparison?.comparisonFrames ? ` Median error over ${comparison.comparisonFrames} linked post-impact detections: ${comparison.baselineMedianErrorPx?.toFixed(1) ?? "—"} → ${comparison.comparisonMedianErrorPx.toFixed(1)} px.`:"")
   + (referenceImpact ? ` Incoming-only contact is ${referenceImpact.differencePx.toFixed(1)} px from full-track contact.`:"");

 $("iterationLabel").textContent=chosen?.sigmaPx!=null
   ? `${chosen.iteration==null?"Ranked result":"i = "+chosen.iteration} · σ ${chosen.sigmaPx.toFixed(2)} px · 3σ ${chosen.inlierGatePx.toFixed(2)} px`
   : "Ranked result";
 const selectedIndices=[primaryValue];
 const secondaryIndex=$("secondaryTrajectory").value;
 const samePath=secondaryIndex===primaryValue;
 if(secondaryIndex!=="-1"&&!samePath)selectedIndices.push(secondaryIndex);
 const pathEntries=selectedIndices.map((value,slot)=>{
   const stageIndex=String(value).startsWith("stage-")?Number(String(value).slice(6)):-1;
   const isStage=stageIndex>=0;
   const fit=isStage?fits.find(f=>f.kind==="Direct image alignment"):fits[Number(value)];
   const view=isStage?fit?.iterations?.[stageIndex]?.trajectory:atPass(fit);
   return fit&&view?{fit,index:isStage?stageIndex:Number(value),slot,view,isStage}:null;
 }).filter(Boolean);
 const otherColors=["#f5f7fa","#38e1ff","#f6bd68","#e79ac8"];
 $("paths").innerHTML=pathEntries.map(({fit,index,slot,view,isStage})=>{
   const active=slot===0;
   if(active?!$("showPath").checked:!$("showOtherPaths").checked)return "";
   const pathName=isStage?"Direct refinement · 1/"+fit.iterations[index].downsample:fit.kind??"Trajectory #"+(index+1);
   const lineColor=otherColors[slot%otherColors.length];
   hoverPaths.push({name:pathName,path:view.path,color:lineColor});
   const points=view.path.map(p=>p.x+","+p.y).join(" ");
   const gate=active&&view.inlierGatePx!=null&&$("showGate").checked
     ? `<polyline points="${points}" fill="none" stroke="#56d4ff" stroke-opacity=".26" stroke-width="${2*(view.inlierGatePx??6)}" stroke-linecap="round" stroke-linejoin="round"/>`:"";
   const stroke=active?lineColor:lineColor;
   const dash=active?"":"5 4";
   const connectors=$("connectDetections").checked?view.path.filter(p=>p.frame!=null).map(p=>{
     const candidates=s.frames.find(f=>f.frame===p.frame)?.candidates.filter(c=>!c.cause)??[];
     if(!candidates.length)return "";
     const c=candidates.reduce((best,q)=>Math.hypot(q.x-p.x,q.y-p.y)<Math.hypot(best.x-p.x,best.y-p.y)?q:best);
     return `<line x1="${c.x}" y1="${c.y}" x2="${p.x}" y2="${p.y}" stroke="${lineColor}" stroke-opacity=".68" stroke-width=".8" vector-effect="non-scaling-stroke"/>`;
   }).join(""):"";
   return `<g aria-label="${pathName}"><title>${pathName}</title>${connectors}${gate}<polyline points="${points}" fill="none" stroke="#101214" stroke-width="${active?4.5:3}" stroke-dasharray="${dash}" vector-effect="non-scaling-stroke"/><polyline points="${points}" fill="none" stroke="${mode.point?"none":lineColor}" stroke-width="${active?2:1.3}" stroke-dasharray="${dash}" vector-effect="non-scaling-stroke"/>${mode.point?coloredPath(view.path,active?2.5:1.8,dash,view.audioColorPaths?.incoming):""}</g>`;
 }).join("");
 const launch=chosen?.launchExtrapolation;
 if($("showPath").checked&&launch?.length>1){
   const points=launch.map(p=>p.x+","+p.y).join(" ");
   hoverPaths.push({name:"Extrapolated launch",path:launch});
   $("paths").insertAdjacentHTML("beforeend",
     '<polyline aria-label="Extrapolated launch" points="'+points+'" fill="none" stroke="#b6a5ee" stroke-width="2" stroke-dasharray="1 4" stroke-linecap="round" vector-effect="non-scaling-stroke"/>');
 }
 if(comparison){
   const extension=(comparison.incomingExtension ?? []).map(p=>p.x+","+p.y).join(" ");
   if($("showPath").checked&&extension){
     hoverPaths.push({name:"Incoming extrapolation",path:comparison.incomingExtension});
     $("paths").insertAdjacentHTML("beforeend",`<polyline points="${extension}" fill="none" stroke="#f4f7fa" stroke-width="2" stroke-dasharray="2 4" vector-effect="non-scaling-stroke" aria-label="Incoming extrapolation to contact"/>${coloredPath(comparison.incomingExtension,2,"2 4",chosen.audioColorPaths?.extension)}`);
   }
 }
 if($("showRebound").checked&&rebound.length){
   hoverPaths.push({name:"Predicted rebound",path:rebound});
   const points=rebound.map(p=>p.x+","+p.y).join(" ");
   $("paths").insertAdjacentHTML("beforeend",
     `<g aria-label="Rebound from the estimated incoming state"><polyline points="${points}" fill="none" stroke="#151719" stroke-width="4" stroke-dasharray="6 4" vector-effect="non-scaling-stroke"/><polyline points="${points}" fill="none" stroke="${mode.point&&colorBy.value!=="directResidual"?"none":"#ffb14e"}" stroke-width="2" stroke-dasharray="6 4" vector-effect="non-scaling-stroke"/>${colorBy.value==="directResidual"?"":coloredPath(rebound,2,"4 2",chosen.audioColorPaths?.rebound)}</g>`);
 }
 const second=pathEntries.find(entry=>entry.slot===1);
 const secondRebound=second?.view.rebound?.path;
 if($("showOtherPaths").checked&&secondRebound?.length)$("reboundControl").hidden=false;
 if($("showRebound").checked&&$("showOtherPaths").checked&&secondRebound?.length){
   hoverPaths.push({name:(second.view.kind??second.fit.kind)+" rebound",path:secondRebound});
   const points=secondRebound.map(p=>p.x+","+p.y).join(" ");
   $("paths").insertAdjacentHTML("beforeend",
     '<polyline aria-label="Second trajectory rebound" points="'+points+'" fill="none" stroke="#38e1ff" stroke-width="2" stroke-dasharray="3 4" vector-effect="non-scaling-stroke"/>');
 }
 if($("showImpactReference").checked&&referenceImpact){
   const {x,y}=referenceImpact;
   $("paths").insertAdjacentHTML("beforeend",`<circle cx="${x}" cy="${y}" r="5" fill="none" stroke="#8bf7cc" stroke-width="2" vector-effect="non-scaling-stroke" aria-label="Full-track contact, comparison only"/>`);
 }
 const direct=chosen?.photometric;
 $("directReview").hidden=!direct;
 if(direct)$("directReview").href=url(direct.reviewUrl);
 const footprint=direct?.footprint;
 const joint=chosen?.jointFit;
 $("fitSummary").textContent=joint
   ? "Held-out RMS · incoming "+joint.heldOutRmsAfterPx[0].toFixed(2)+" px · rebound "+joint.heldOutRmsAfterPx[1].toFixed(2)+" px"
     +(Number.isFinite(joint.contactShiftPx)&&Number.isFinite(joint.contactShiftMs)
       ?" · contact moved "+joint.contactShiftPx.toFixed(1)+" px and "+joint.contactShiftMs.toFixed(1)+" ms":"")
     +(Number.isFinite(joint.planeErrorMm)?" · table plane residual "+joint.planeErrorMm.toFixed(1)+" mm":"")
   :direct
   ? `${direct.frames} incoming frames · image cost ${direct.pixelCost.map(n=>n.toFixed(0)).join(" → ")}`
     + (footprint?.pixels ? ` · ball + 2 px mean absolute residual ${footprint.sadY.map(n=>(n/footprint.pixels).toFixed(2)).join(" → ")} Y` : "")
     + (direct.accepted?"":" · kept initializer")
   :chosen?.kind && chosen.inlierGatePx==null
   ? `${chosen.inliers} equally weighted detections · ${chosen.rmsPx.toFixed(2)} px RMS · robust fit on same detections ${chosen.robustAllDetectionRmsPx.toFixed(2)} px RMS${chosen.audioTiming?` · audio offset ${chosen.audioTiming.residualMs.toFixed(1)} ms`:""}`
   :chosen?`${chosen.inliers} inlier frames · ${chosen.rmsPx?.toFixed(2) ?? "—"} px RMS · gate ${(chosen.inlierGatePx ?? 6).toFixed(2)} px · frames ${chosen.path[0]?.frame ?? "—"}–${chosen.path.at(-1)?.frame ?? "—"} · score ${chosen.score?.toFixed(1) ?? "—"}`:"No accepted trajectory";
 $("qualityNote").hidden=colorBy.value!=="quality";
 $("propertyNote").textContent=({directResidual:"Signed mean observed minus predicted luminance inside the ball footprint plus 2 px after direct image alignment. Red indicates positive residual, blue negative. This shows bias direction, not residual magnitude.",audio:"High-frequency 1 ms audio level above noise, evaluated every 0.5 ms along the trajectory at predicted sound arrival. Peaks can have other causes.",clearance:"Ball clearance above the horizontal plane through the observed impact. The scale expands the first millimeters."})[colorBy.value]??"";
 $("background").setAttribute("href",url(s.background??s.shot+".png"));
 $("scale").innerHTML=Array.from({length:256},(_,i)=>`<rect x="${5+i*290/256}" y="2" width="1.25" height="10" fill="${colorAt(i/255)}"/>`).join("")+
  [0,.25,.5,.75,1].map((t,i)=>`<text x="${5+290*t}" y="27" fill="currentColor" font-size="11" text-anchor="${i===0?"start":i===4?"end":"middle"}">${mode.format(inverse(start+t*span))}${i===4 && !["time","robust"].includes(colorBy.value)?"+":""}</text>`).join("");
 let count=0;
 $("dots").innerHTML=s.frames.flatMap(f=>f.candidates.filter(p=>$(p.cause ?? "retained").checked).map(p=>{
  const predicted=predictions.get(f.frame);
  const error=predicted?Math.hypot(p.x-predicted.x,p.y-predicted.y):null;
  const comparingRebound=$("showRebound").checked&&reboundPredictions.has(f.frame);
  if(!comparingRebound&&chosen?.inlierGatePx!=null && $("hideUnexplained").checked && (error===null || error>=chosen.inlierGatePx))return "";
  count++;
  const reason={shadow:"Rejected shadow",overlap:"Overlapping alternative",replaced:"Replaced by joint fit",duplicate:"Converged duplicate"};
  const robust=error===null||chosen?.sigmaPx==null?null:
    error>=chosen.inlierGatePx?0:Math.exp(-Math.SQRT2*Math.max(0,error/chosen.sigmaPx-(chosen.fullWeightSigmas??0))/(chosen.laplaceTailScale??1));
  const reboundPoint=reboundPredictions.get(f.frame);
  const reboundError=reboundPoint?Math.hypot(p.x-reboundPoint.x,p.y-reboundPoint.y):null;
  const value=mode.point?(colorBy.value==="directResidual"?predicted:predicted??reboundPoint)?.[mode.point]:mode.value(p,f,s,error,robust,reboundError);
  const shade=shadeFor(value);
  const name=`Frame ${f.frame} · ${((f.seconds-s.fire)*1000).toFixed(1)} ms · ${reason[p.cause] ?? "Retained"} · ${colorBy.selectedOptions[0].text}: ${Number.isFinite(value)?mode.format(value):"unavailable"}`;
  const zoom=Math.max(64,Math.min(160,(p.diameter+p.blur)*4));
  const review=s.reviewUrl?new URL(s.reviewUrl,baseUrl):null;
  if(review)review.searchParams.set("frame",f.frame);
  const href=review?.href??url(`../#${s.shot}/${f.frame}/${p.x.toFixed(2)}/${p.y.toFixed(2)}/${zoom.toFixed(1)}${p.cause?"/"+p.cause:""}`);
  const hover=detectionHovers.push({s,f,p,chosen,predicted:predicted??reboundPoint})-1;
  return `<a class="dot" data-detection="${hover}" href="${href}" aria-label="${name}">
    <circle cx="${p.x}" cy="${p.y}" r="5" fill="transparent"/>
    <circle class="ring" cx="${p.x}" cy="${p.y}" r="${p.cause?2:3}" fill="none" stroke="${colorBy.value==="directResidual"||selectedIndices.length>1?"#d5d9dc":shade}" stroke-width="1.5" opacity="${p.cause?.75:1}" pointer-events="none"/>
  </a>`;
 })).join("");
 const recovery=s.detectionRecovery??[];
 $("session3d").hidden=integrated||!s.session3d;
 if(s.session3d)$("session3d").href=url(s.session3d);
 $("recoveryControls").hidden=!s.recoveryReview;
 if(s.recoveryReview)$("recoveryReview").href=url(s.recoveryReview);
 $("recoveryMarkers").innerHTML=recovery.map(row=>{
   const accepted=row.status==="recovered";
   if(!$(accepted?"showRecovered":"showFailedRecovery").checked)return "";
   const [x,y]=accepted?[row.candidate.x,row.candidate.y]:row.seed;
   const label=(accepted?"Recovered":"Failed recovery")+" · frame "+row.frame+" · "+(row.reason??row.trigger);
   const stroke=accepted?"#54f2ac":"#ff9d52";
   const marker=accepted?"M 0 -5 L 5 0 L 0 5 L -5 0 Z":"M -4 -4 L 4 4 M -4 4 L 4 -4";
   const p={...(accepted?row.candidate:{x,y}),observed:row.observed};
   const hover=detectionHovers.push({s,f:row,p,chosen,predicted:predictions.get(row.frame)??reboundPredictions.get(row.frame)})-1;
   return `<a class="dot" data-detection="${hover}" href="${url(s.recoveryReview+"/"+row.frame)}" aria-label="${label}"><g transform="translate(${x} ${y})"><circle r="6" fill="transparent"/><path d="${marker}" fill="none" stroke="${stroke}" stroke-width="1.5" vector-effect="non-scaling-stroke" pointer-events="none"/></g></a>`;
 }).join("");
 const recovered=recovery.filter(row=>row.status==="recovered").length;
 $("count").textContent=`${count} original detections`+(s.recoveryReview?` · ${recovered} recovered · ${recovery.length-recovered} failed`:"");
 if(!integrated)history.replaceState(null,"","#"+s.shot);
}
const trajectoryKinds={even:"even-weight diagnostic",pre:"Pre-impact diagnostic",audio:"Pre-impact + audio diagnostic",anchor:"Audio-anchored contact diagnostic",incoming:"Image + audio anchored fit","incoming-even":"Incoming-only batch fit",direct:"Direct image alignment",joint:"Joint incoming + rebound fit","robot-table":"Joint robot and table fit",recovery:"Detection fit after recovery","recovery-direct":"Direct alignment after recovery"};
let sessionFit=query.get("sessionFit")??defaultFit;
let selectedKind=sessionFit?"Selected 3D fit":trajectoryKinds[query.get("trajectory")];
const rawShots=new Map();
const selectedFits=new Map();
let shotRequest=0;
let renderedSelection;
async function selectShot(){
 const index=+shot.value;
 const request=++shotRequest;
 const name=data[index].shot;
 const fit=sessionFit;
 const key=fit+"/"+name;
 let raw=rawShots.get(name);
 $("background").setAttribute("href",url(data[index].background??name+".png"));
 if(!raw || (fit&&!selectedFits.has(key))){
   detectionHovers=[];clearDetection();
   $("paths").innerHTML=$("dots").innerHTML=$("recoveryMarkers").innerHTML="";
   $("trajectoryControls").style.display="none";
   $("iterationControls").style.display="none";
   $("count").textContent="Loading shot…";
   try {
     if(!raw){
       const response=await fetch(url(name+".json"),{cache:"no-cache"});
       if(!response.ok)throw new Error("HTTP "+response.status);
       raw=await response.json();
       rawShots.set(name,raw);
     }
     if(fit && /^[a-z0-9-]+$/.test(fit)&&!selectedFits.has(key)){
       const selected=await fetch(url((raw.selectedFitBase??"../../joint-trajectories-3d/")+fit+"/"+name+".json"),{cache:"no-store"});
       if(!selected.ok)throw new Error("Could not load the selected trajectory");
       selectedFits.set(key,await selected.json());
     }
   } catch(error) {
     if(request===shotRequest)$("count").textContent="Could not load "+name+" ("+error.message+")";
     return;
   }
 }
 if(request!==shotRequest)return;
 const selected=selectedFits.get(key);
 const s=selected?{...raw,trajectories:[selected,...(raw.trajectories??[])]}:raw;
 data[index]=s;
 renderedSelection=key;
 const fits=s.trajectories ?? [];
 $("trajectoryControls").style.display=s.trajectories===null?"none":"flex";
 $("otherPathsControl").hidden=fits.length<2;
 const hasHistory=fits.some(f=>f.iterations?.length);
 $("iterationControls").style.display=hasHistory?"flex":"none";
 colorBy.querySelector('[value="robust"]').disabled=!hasHistory;
 if(colorBy.value==="robust"&&!hasHistory)colorBy.value="time";
 const fitOption=colorBy.querySelector('[value="fit"]');fitOption.disabled=!fits.length;
 colorBy.querySelector('[value="directResidual"]').disabled=!fits.some(f=>f.photometric);
 if(colorBy.value==="directResidual"&&!fits.some(f=>f.photometric))colorBy.value="time";
 if(colorBy.value==="fit" && !fits.length)colorBy.value="time";
 const direct=fits.find(f=>f.kind==="Direct image alignment");
 const stages=(direct?.iterations??[]).map((stage,index)=>new Option(`Direct refinement · 1/${stage.downsample} resolution`, `stage-${index}`));
 trajectory.replaceChildren(...fits.map((f,i)=>new Option(f.photometric ? `${f.kind} · ${f.photometric.frames} frames` : f.inliers==null ? f.kind : `${f.kind} · ${f.inliers} detections · ${f.rmsPx?.toFixed(2)??"—"} px RMS`,i)), ...stages);
 trajectory.disabled=!fits.length;
 if(fits.length>1)$("otherPathsControl").hidden=false;
 const secondary=$("secondaryTrajectory");
 secondary.replaceChildren(new Option("None","-1"),...fits.map((f,i)=>new Option(f.kind??"Trajectory "+(i+1),i)),...stages.map(option=>option.cloneNode(true)));
 const preferred=fits.findIndex(f=>f.kind===selectedKind);
 if(preferred>=0)trajectory.value=preferred;
 const savedStage=integrated?null:new URLSearchParams(location.search).get("stage");
 const stageAt=direct?.iterations?.findIndex(stage=>String(stage.downsample)===savedStage)??-1;
 if(stageAt>=0)trajectory.value="stage-"+stageAt;
 setScaleFields();
 resetPass();
}
function resetPass(){
 const isStage=String(trajectory.value).startsWith("stage-");
 const stageFit=data[+shot.value].trajectories?.find(f=>f.kind==="Direct image alignment");
 const fit=isStage?stageFit:data[+shot.value].trajectories?.[+trajectory.value];
 iteration.max=fit?.sigmaPx!=null ? fit.iterations?.length ?? 0 : 0;
 $("iterationControls").style.display=+iteration.max?"flex":"none";
 $("showGate").disabled=$("hideUnexplained").disabled=fit?.inlierGatePx==null;
 colorBy.querySelector('[value="robust"]').disabled=fit?.sigmaPx==null;
 colorBy.querySelector('[value="rebound"]').disabled=!fit?.rebound?.path.length;
 if(colorBy.value==="rebound"&&!fit?.rebound?.path.length)colorBy.value="fit";
 if(colorBy.value==="robust"&&fit?.sigmaPx==null)colorBy.value="fit";
 iteration.value=iteration.max;
 draw();
}
function step(n){shot.value=Math.max(0,Math.min(data.length-1,+shot.value+n));selectShot()}
shot.onchange=selectShot;
$("secondaryTrajectory").onchange=draw;
$("connectDetections").onchange=draw;
trajectory.onchange=()=>{
 if(String(trajectory.value).startsWith("stage-")){
   const fit=data[+shot.value].trajectories?.find(f=>f.kind==="Direct image alignment");
   const stage=fit?.iterations?.[Number(String(trajectory.value).slice(6))];
   selectedKind="Direct image alignment";
   if(integrated){resetPass();return;}
   const url=new URL(location.href);url.searchParams.set("trajectory","direct");if(stage)url.searchParams.set("stage",String(stage.downsample));history.replaceState(null,"",url);selectShot();return;
 }
 selectedKind=data[+shot.value].trajectories?.[+trajectory.value]?.kind;
 const url=new URL(location.href);
 url.searchParams.delete("stage");
 const mode=Object.keys(trajectoryKinds).find(key=>trajectoryKinds[key]===selectedKind);
 if(mode)url.searchParams.set("trajectory",mode);
 else url.searchParams.delete("trajectory");
 if(!integrated)history.replaceState(null,"",url);
 resetPass();
};
iteration.oninput=draw;
$("finalIteration").onclick=()=>{iteration.value=iteration.max;draw();};
for(const id of ["showPath","showOtherPaths","connectDetections","hideUnexplained","showGate","showRebound","showImpactReference"])$(id).onchange=draw;
const customScales={};
function scaleBounds(s){
 const mode=modes[colorBy.value];
 const minimum=typeof mode.minimum==="function"?mode.minimum(s):mode.minimum;
 return customScales[colorBy.value]??[minimum,mode.maximum(s)];
}
function setScaleFields(){
 if(!data[+shot.value].frames)return;
 const selected=data[+shot.value].trajectories?.[+trajectory.value];
 const [low,high]=colorBy.value==="directResidual"
   ? [-(selected?.photometric?.residualColorMax??24),selected?.photometric?.residualColorMax??24]
   : scaleBounds(data[+shot.value]);
 $("scaleMin").value=+low.toFixed(4);
 $("scaleMax").value=+high.toFixed(4);
}
function changeScale(){
 const low=$("scaleMin").valueAsNumber,high=$("scaleMax").valueAsNumber;
 if(Number.isFinite(low)&&Number.isFinite(high)&&high>low){
   customScales[colorBy.value]=[low,high];draw();
 }else setScaleFields();
}
$("scaleMin").onchange=$("scaleMax").onchange=changeScale;
$("resetScale").onclick=()=>{delete customScales[colorBy.value];setScaleFields();draw();};
colorBy.onchange=()=>{localStorage.setItem(preference,colorBy.value);setScaleFields();draw();};
if(query.get("recovery")==="all")$("showFailedRecovery").checked=true;
for(const id of ["retained","shadow","overlap","replaced","duplicate","showRecovered","showFailedRecovery"])$(id).onchange=draw;
$("prev").onclick=()=>step(-1);$("next").onclick=()=>step(1);
if(!integrated)document.addEventListener("keydown",e=>{
 if(["SELECT","INPUT","BUTTON","A"].includes(e.composedPath()[0]?.tagName?.toUpperCase()))return;
 if(e.key==="ArrowLeft")step(-1);
 if(e.key==="ArrowRight")step(1);
});
function selectShotFromHash(){
 const index=data.findIndex(s=>s.shot===location.hash.slice(1));
 shot.value=Math.max(0,index);
 selectShot();
}
function setSelection(name,fit){
 const index=data.findIndex(s=>s.shot===name);
 if(index<0)return;
 if(shot.value===String(index)&&sessionFit===fit&&renderedSelection===fit+"/"+name)return;
 shot.value=index;
 sessionFit=fit;
 selectedKind=fit?"Selected 3D fit":undefined;
 return selectShot();
}
if(integrated){
 for(const control of root.querySelectorAll(".local-navigation"))control.hidden=true;
 scene.style.touchAction="pan-y";
}else{
 $("interactionHint").textContent+=" Scroll over the overview to zoom.";
 window.addEventListener("hashchange",selectShotFromHash);
 selectShotFromHash();
}
return {setSelection};

}
