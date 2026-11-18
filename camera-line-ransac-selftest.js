'use strict';
const assert=require('assert'),R=require('./camera-line-ransac.js'),C=require('./camera-extrinsic-calibration.js'),Analysis=require('./developer-shot-analysis.js');
const dot=(a,b)=>a.reduce((s,v,i)=>s+v*b[i],0),cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]],unit=a=>a.map(v=>v/Math.hypot(...a));
const table={length:2.74,width:1.525,netHeight:.15};
async function check(center,roll){
  const forward=unit(center.map(v=>-v)),r0=unit(cross(forward,[0,0,1])),d0=cross(forward,r0),angle=roll*Math.PI/180;
  const right=r0.map((v,i)=>v*Math.cos(angle)-d0[i]*Math.sin(angle)),down=d0.map((v,i)=>v*Math.cos(angle)+r0[i]*Math.sin(angle));
  const rows=[right,down,forward],cols=[0,1,2].map(i=>rows.map(row=>row[i]));
  const camera={fx:700,fy:710,cx:480,cy:360,referenceWidth:960,referenceHeight:720};
  const project=p=>{const q=p.map((v,i)=>v-center[i]),z=dot(forward,q);return [camera.fx*dot(right,q)/z+camera.cx,camera.fy*dot(down,q)/z+camera.cy];};
  const lines=R.modelLines(table).map(m=>{const a=[0,0,m.z],b=a.slice();a[m.axis]=-m.extent;b[m.axis]=m.extent;a[1-m.axis]=b[1-m.axis]=m.value;return [...project(a),...project(b),40];});
  lines.push([5,20,200,57,20],[840,40,930,200,30]);
  const input={width:960,height:720,camera,up:cols[2],lines};
  const result=await R.fit(input,{table,trials:100});assert(result.candidates.length);
  const best=result.candidates[0];assert(best.score>=4,'expected independent marking consensus');
  assert(Math.hypot(...best.cameraCenter.map((v,i)=>Math.abs(v)-Math.abs(center[i])))<.02,'recover metric scale without pose input');
  for(const side of ['left','right']){
    const p=R.toPose(best,side,table);assert(Math.abs(R.poseEvaluator(input,side,table)(p).score-best.score)<1e-6,'canonical pose preserves consensus');
    const geometry=C.modelGeometry(p,{...camera,width:960,height:720},table,side);
    const flipped=best.cameraCenter[1]*(side==='right'?1:-1)<0;
    [[-1.37,-.7625,0],[-1.37,.7625,0],[1.37,.7625,0],[1.37,-.7625,0]].forEach((world,i)=>{
      const w=world.map((v,j)=>j<2&&flipped?-v:v),delta=w.map((v,j)=>v-best.cameraCenter[j]);
      const q=[0,1,2].map(row=>dot(best.rotation.map(col=>col[row]),delta));
      const expected=[camera.fx*q[0]/q[2]+camera.cx,camera.fy*q[1]/q[2]+camera.cy];
      assert(Math.hypot(geometry.corners[i].x-expected[0],geometry.corners[i].y-expected[1])<1e-6,'RANSAC and app projections must share a right-handed frame');
    });
  }
}
(async()=>{
  await check([.4,-2.8,.9],0);await check([-.3,2.4,.7],7);
  await assert.rejects(R.fit({width:640,height:480,camera:{fx:500,fy:500,cx:320,cy:240},up:[0,-1,0],lines:[]}),/compatible/);
  const model={fx:1000,fy:1000,cx:1000,cy:750,referenceWidth:2000,referenceHeight:1500};
  const scaled=C.cameraIntrinsics(model,1000,562.5);assert.strictEqual(scaled.fx,500);assert(Math.abs(scaled.cy-281)<1e-8);
  const saved=Analysis.normalizeCalibration({method:'projected-model',landmarks:[{x:-.2,y:.3},{x:.2,y:-.1},{x:1.3,y:.6},{x:.8,y:1.2}],cameraIntrinsics:model,ransac:{method:'line-ransac'}});
  assert.strictEqual(saved.landmarks[0].x,-.2);assert.strictEqual(saved.cameraIntrinsics.fx,1000);assert.strictEqual(saved.ransac.method,'line-ransac');
  console.log('camera line RANSAC self-test: PASS');
})().catch(error=>{console.error(error);process.exitCode=1;});
