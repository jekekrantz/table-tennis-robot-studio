(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;root.CameraLineRansac=api;})(globalThis,function(){
  'use strict';
  const dot=(a,b)=>a.reduce((s,v,i)=>s+v*b[i],0);
  const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
  const norm=a=>Math.hypot(...a);
  const unit=a=>{const n=norm(a);if(n<1e-12)throw Error('Degenerate line geometry');return a.map(v=>v/n);};
  const add=(a,b)=>a.map((v,i)=>v+b[i]);
  const mul=(a,s)=>a.map(v=>v*s);
  const median=a=>{a=a.slice().sort((x,y)=>x-y);return a[Math.floor(a.length/2)];};
  function solve(a,b){
    const n=b.length,m=a.map((row,i)=>[...row,b[i]]);
    for(let j=0;j<n;j++){
      let pivot=j;for(let i=j+1;i<n;i++)if(Math.abs(m[i][j])>Math.abs(m[pivot][j]))pivot=i;
      if(Math.abs(m[pivot][j])<1e-9)return null;
      [m[j],m[pivot]]=[m[pivot],m[j]];const divisor=m[j][j];for(let k=j;k<=n;k++)m[j][k]/=divisor;
      for(let i=0;i<n;i++)if(i!==j){const f=m[i][j];for(let k=j;k<=n;k++)m[i][k]-=f*m[j][k];}
    }return m.map(row=>row[n]);
  }
  function basis(up){let x=[1,0,0];x=add(x,mul(up,-dot(x,up)));if(norm(x)<.1)x=add([0,0,1],mul(up,-up[2]));x=unit(x);return [x,cross(up,x),up];}
  function rotation(p,b){const c=Math.cos(p[0]),s=Math.sin(p[0]);return [add(mul(b[0],c),mul(b[1],s)),add(mul(b[0],-s),mul(b[1],c)),b[2]];}
  function project(point,p,b,k){
    const r=rotation(p,b),v=add(add(mul(r[0],point[0]+p[2]),mul(r[1],point[1]+p[3])),mul(r[2],point[2]-p[1]));
    return v[2]>.02?[k.fx*v[0]/v[2]+k.cx,k.fy*v[1]/v[2]+k.cy]:null;
  }
  function modelLines(table={}){
    const length=table.length||2.74,width=table.width||1.525,height=table.netHeight||.1525,rows=[];
    for(const [axis,extent,along] of [[0,width/2,length/2],[1,length/2,width/2]])for(const sign of [-1,1])for(const inset of [0,.02])rows.push({axis,value:sign*(extent-inset),z:0,extent:along,group:`edge-${axis}-${sign}`});
    for(const y of [-.0015,.0015])rows.push({axis:0,value:y,z:0,extent:length/2-.02,group:'center'});
    rows.push({axis:1,value:0,z:0,extent:width/2-.02,group:'seam'});
    for(const z of [height-.015,height])rows.push({axis:1,value:0,z,extent:width/2,group:'net'});
    return rows;
  }
  function endpoints(m){const a=[0,0,m.z],b=a.slice();a[m.axis]=-m.extent;b[m.axis]=m.extent;a[1-m.axis]=b[1-m.axis]=m.value;return [a,b];}
  function line(ends){const v=cross([...ends[0],1],[...ends[1],1]),n=Math.hypot(v[0],v[1]);return n>1e-9?v.map(x=>x/n):null;}
  function observations(raw,k,up,width,height){
    const all=[];
    for(const row of raw){
      const ends=[[row[0],row[1]],[row[2],row[3]]],length=norm([row[2]-row[0],row[3]-row[1]]),l=line(ends);
      if(length<35||!l)continue;
      const plane=unit([k.fx*l[0],k.fy*l[1],k.cx*l[0]+k.cy*l[1]+l[2]]),direction=cross(up,plane);
      if(norm(direction)<1e-6)continue;
      all.push({ends,plane,direction:unit(direction),length,weight:Math.min(length,250)*Math.min(1,(row[4]??20)/20)});
    }
    all.sort((a,b)=>b.weight-a.weight);const tiles=new Map(),selected=[];
    for(const v of all){const key=`${Math.floor((v.ends[0][0]+v.ends[1][0])/2/width*4)},${Math.floor((v.ends[0][1]+v.ends[1][1])/2/height*3)}`;
      if((tiles.get(key)||0)>=12)continue;tiles.set(key,(tiles.get(key)||0)+1);selected.push(v);if(selected.length>=100)break;
    }return selected;
  }
  function visibleSegment(a,b,w,h){
    const d=[b[0]-a[0],b[1]-a[1]];let low=0,high=1;
    for(const [v,q] of [[-d[0],a[0]],[d[0],w-1-a[0]],[-d[1],a[1]],[d[1],h-1-a[1]]]){
      if(Math.abs(v)<1e-9){if(q<0)return false;continue;}
      const u=q/v;if(v<0)low=Math.max(low,u);else high=Math.min(high,u);if(low>high)return false;
    }return (high-low)*norm(d)>=12;
  }
  function consensus(p,context,threshold=3){
    const {b,k,models,obs,width,height,table}=context,center=project([0,0,0],p,b,k);
    if(!p.every(Number.isFinite)||p[1]<=.13||p[1]>=1.2||norm(p.slice(1))>6||!center||center[0]<0||center[0]>=width||center[1]<0||center[1]>=height)return {score:-1,matches:[],groups:[]};
    if(Math.abs(p[2])<=table.length/2&&Math.abs(p[3])<=table.width/2)return {score:-1,matches:[],groups:[]};
    const segments=[];
    models.forEach((m,index)=>{const ends=endpoints(m).map(q=>project(q,p,b,k));if(ends.every(Boolean)&&visibleSegment(...ends,width,height))segments.push({ends,index});});
    if(!segments.length)return {score:-1,matches:[],groups:[]};
    const support=new Map(),matches=[],axes=new Set();
    obs.forEach((o,oi)=>{
      let best=Infinity,mi=-1;
      for(const {ends:[a,z],index} of segments){
        const d=[z[0]-a[0],z[1]-a[1]],dd=dot(d,d),dist=[];
        for(const u of [.15,.325,.5,.675,.85]){const q=o.ends[0].map((v,j)=>v+u*(o.ends[1][j]-v));const t=Math.max(0,Math.min(1,dot(q.map((v,j)=>v-a[j]),d)/dd));dist.push(norm(q.map((v,j)=>v-a[j]-t*d[j])));}
        const error=median(dist);if(error<best){best=error;mi=index;}
      }
      if(best<threshold){const model=models[mi];support.set(model.group,(support.get(model.group)||0)+o.length*(1-(best/threshold)**2));matches.push([oi,mi,best]);if(model.group!=='net')axes.add(model.axis);}
    });
    let score=[...support.values()].reduce((s,v)=>s+Math.min(v/250,1),0);if(axes.size<2)score*=.5;
    const missing=new Set(segments.map(v=>models[v.index].group).filter(g=>g.startsWith('edge')&&!support.has(g)));score-=.25*missing.size;
    return {score,matches,groups:[...support.keys()]};
  }
  function hypotheses(a,z,c,context){
    const {up,b,k,models,width,height}=context;
    let d=unit(add(a.direction,mul(z.direction,dot(a.direction,z.direction)<0?-1:1)));const out=[];
    for(const axis of [0,1]){
      let x=axis===0?d:cross(d,up);if(dot(b[0],x)<0)x=mul(x,-1);const y=cross(up,x);
      const matrix=[a,z,c].map(o=>[dot(o.plane,x),dot(o.plane,y),-dot(o.plane,up)]);
      const inv=[0,1,2].map(i=>solve(matrix,[0,1,2].map(j=>+(i===j))));if(inv.some(v=>!v))continue;
      const yaw=Math.atan2(dot(b[1],x),dot(b[0],x));
      const parallel=models.map((m,i)=>[m,i]).filter(([m])=>m.axis===axis),orth=models.map((m,i)=>[m,i]).filter(([m])=>m.axis!==axis);
      for(const [m,i] of parallel)for(const [n,j] of parallel){if(i===j)continue;for(const [o,l] of orth){
        const assigned=[m,n,o],rhs=[a,z,c].map((obs,t)=>-dot(obs.plane,assigned[t].axis===0?y:x)*assigned[t].value-dot(obs.plane,up)*assigned[t].z);
        const [tx,ty,h]=[0,1,2].map(t=>inv.reduce((sum,col,index)=>sum+col[t]*rhs[index],0));
        if(h<=.13||h>=1.2||norm([tx,ty,h])>6)continue;
        const p=[yaw,h,tx,ty],uv=project([0,0,0],p,b,k);if(!uv||uv[0]<0||uv[0]>=width||uv[1]<0||uv[1]>=height)continue;
        out.push({p,assignment:[i,j,l]});
      }}
    }return out;
  }
  function localRefit(p,context){
    const {b,k,models,obs}=context;
    for(let round=0;round<3;round++){
      const matches=consensus(p,context,4).matches;if(matches.length<4)break;
      const residual=q=>matches.flatMap(([oi,mi])=>{const ends=endpoints(models[mi]).map(point=>project(point,q,b,k));if(!ends.every(Boolean))return [100,100];const l=line(ends);return obs[oi].ends.map(v=>dot([...v,1],l));});
      let q=p.slice();
      for(let iteration=0;iteration<10;iteration++){
        const base=residual(q),steps=[1e-5,1e-5,1e-5,1e-5],cols=steps.map((s,j)=>{const t=q.slice();t[j]+=s;return residual(t).map((v,i)=>(v-base[i])/s);});
        const h=Array.from({length:4},()=>Array(4).fill(0)),g=Array(4).fill(0);
        base.forEach((v,i)=>{const weight=1/Math.sqrt(1+(v/1.5)**2);for(let a=0;a<4;a++){g[a]-=cols[a][i]*v*weight;for(let z=0;z<4;z++)h[a][z]+=cols[a][i]*cols[z][i]*weight;}});
        for(let j=0;j<4;j++)h[j][j]+=1e-3;
        const delta=solve(h,g);if(!delta)break;
        const limits=[.05,.1,.2,.2];q=q.map((v,j)=>v+Math.max(-limits[j],Math.min(limits[j],delta[j])));
        if(norm(delta)<1e-6)break;
      }
      if(consensus(q,context).score>=consensus(p,context).score)p=q;
    }return p;
  }
  async function fit(input,options={}){
    const {width,height}=input,k=input.camera,up=unit(input.up),b=basis(up);
    if(!(k?.fx>0&&k?.fy>0&&width>0&&height>0))throw Error('RANSAC requires calibrated intrinsics and image dimensions');
    const table={length:options.table?.length||2.74,width:options.table?.width||1.525,netHeight:options.table?.netHeight||.1525};
    const models=modelLines(table),obs=observations(input.lines,k,up,width,height),context={b,k,up,width,height,models,obs,table};
    const pairs=[];for(let i=0;i<obs.length;i++)for(let j=i+1;j<obs.length;j++)if(Math.abs(dot(obs[i].direction,obs[j].direction))>Math.cos(2.5*Math.PI/180)){
      const orth=obs.map((o,t)=>[o,t]).filter(([o])=>Math.abs(dot(o.direction,obs[i].direction))<Math.sin(3*Math.PI/180)).map(([,t])=>t);
      if(orth.length)pairs.push({i,j,orth,weight:Math.max(.001,Math.sqrt(obs[i].weight*obs[j].weight))});
    }
    if(!pairs.length)throw Error('No compatible parallel and perpendicular table lines found');
    const total=pairs.reduce((s,p)=>s+p.weight,0);let state=(options.seed??42)>>>0;
    const random=()=>{state=(state+0x6D2B79F5)>>>0;let t=state;t=Math.imul(t^(t>>>15),t|1);t^=t+Math.imul(t^(t>>>7),t|61);return ((t^(t>>>14))>>>0)/4294967296;};
    const seen=new Set();let pool=[],generated=0;const trials=options.trials??300;
    for(let iteration=0;iteration<trials;iteration++){
      if(options.signal?.aborted)throw Error('Calibration canceled');
      let target=random()*total,pair=pairs.at(-1);for(const item of pairs){target-=item.weight;if(target<=0){pair=item;break;}}
      const third=pair.orth[Math.floor(random()*pair.orth.length)];
      for(const candidate of hypotheses(obs[pair.i],obs[pair.j],obs[third],context)){
        const key=candidate.p.map((v,j)=>Math.round(v/[.01,.01,.03,.03][j])).join(':');if(seen.has(key))continue;seen.add(key);generated++;
        const evidence=consensus(candidate.p,context);if(evidence.matches.length>=4)pool.push({...candidate,...evidence,sampledLines:[pair.i,pair.j,third]});
      }
      if(pool.length>300)pool.sort((a,z)=>z.score-a.score).splice(100);
      if(iteration%4===0){options.onProgress?.({fraction:iteration/trials,message:`Matching table lines (${iteration+1}/${trials})…`});await (options.yieldFn?.()||Promise.resolve());}
    }
    pool.sort((a,z)=>z.score-a.score);const selected=[];
    for(const candidate of pool){if(selected.some(c=>norm(candidate.p.map((v,j)=>(v-c.p[j])/[.04,.05,.1,.1][j]))<1))continue;selected.push(candidate);if(selected.length>=16)break;}
    const candidates=selected.map(c=>{const p=localRefit(c.p,context),evidence=consensus(p,context);return {...c,...evidence,initialParameters:c.p,parameters:p,rotation:rotation(p,b),cameraCenter:[-p[2],-p[3],p[1]]};}).sort((a,z)=>z.score-a.score);
    if(!candidates.length)throw Error('No valid table pose is supported by the detected lines');
    return {method:'line-ransac',trials,seed:options.seed??42,featureCount:obs.length,hypothesisCount:generated,candidates,observedLines:obs.map(o=>o.ends),modelLines:models};
  }
  function toPose(candidate,cameraSide='left',table={}){
    let cols=candidate.rotation.map(v=>v.slice()),c=candidate.cameraCenter.slice();const side=cameraSide==='right'?1:-1;
    if(c[1]*side<0){cols[0]=mul(cols[0],-1);cols[1]=mul(cols[1],-1);c[0]*=-1;c[1]*=-1;}
    const heading=Math.atan2(cols[1][2],cols[0][2]);let yaw=heading+side*Math.PI/2;while(yaw>Math.PI)yaw-=2*Math.PI;while(yaw<-Math.PI)yaw+=2*Math.PI;
    return {alongM:c[0],distanceM:Math.abs(c[1])-(table.width||1.525)/2,heightAboveTableM:c[2],yawDeg:yaw*180/Math.PI,downDeg:Math.asin(-cols[2][2])*180/Math.PI,rollDeg:Math.atan2(cols[2][0],-cols[2][1])*180/Math.PI,fovScale:1,netStringThicknessM:.004};
  }
  function poseEvaluator(input,sideName='left',rawTable={}){
    const up=unit(input.up),b=basis(up),k=input.camera,table={length:rawTable.length||2.74,width:rawTable.width||1.525,netHeight:rawTable.netHeight||.1525};
    const context={up,b,k,table,width:input.width,height:input.height,models:modelLines(table),obs:observations(input.lines,k,up,input.width,input.height)};
    return pose=>{
      const side=sideName==='right'?1:-1,heading=-side*Math.PI/2+pose.yawDeg*Math.PI/180,down=pose.downDeg*Math.PI/180,roll=pose.rollDeg*Math.PI/180;
      const x=[Math.sin(heading)*Math.cos(roll)+Math.sin(down)*Math.cos(heading)*Math.sin(roll),
        Math.sin(heading)*Math.sin(roll)-Math.sin(down)*Math.cos(heading)*Math.cos(roll),Math.cos(down)*Math.cos(heading)];
      const p=[Math.atan2(dot(b[1],x),dot(b[0],x)),pose.heightAboveTableM,-pose.alongM,-side*(table.width/2+pose.distanceM)];
      return consensus(p,context);
    };
  }
  return Object.freeze({fit,toPose,poseEvaluator,modelLines,project,solve});
});
