const assert = require("assert");
const Calibration = require("./camera-extrinsic-calibration.js");

const width = 320, height = 180;
const data = new Uint8ClampedArray(width * height * 4);
for (let index = 0; index < width * height; index += 1) {
  data[index*4] = 32; data[index*4+1] = 35; data[index*4+2] = 39; data[index*4+3] = 255;
}

const table = { length:2.74, width:1.525, netHeight:.1525 };
const camera = { width, height, horizontalFovDeg:72 };
const pose = { alongM:.05, distanceM:.82, heightAboveTableM:.58, yawDeg:3, downDeg:25, rollDeg:1, fovScale:1, netStringThicknessM:.005 };
const geometry = Calibration.modelGeometry(pose, camera, table, "left");

function setPixel(x, y, colour) {
  x = Math.round(x); y = Math.round(y);
  if (x < 0 || y < 0 || x >= width || y >= height) return;
  const offset = (y*width+x)*4;
  data[offset]=colour[0]; data[offset+1]=colour[1]; data[offset+2]=colour[2];
}

function pointInPolygon(x, y, points) {
  let inside=false;
  for (let i=0,j=points.length-1;i<points.length;j=i++) {
    const a=points[i], b=points[j];
    if (((a.y>y)!==(b.y>y)) && x<(b.x-a.x)*(y-a.y)/(b.y-a.y)+a.x) inside=!inside;
  }
  return inside;
}

const polygon = geometry.corners.filter(Boolean);
for (let y=0;y<height;y+=1) for (let x=0;x<width;x+=1) if (pointInPolygon(x+.5,y+.5,polygon)) setPixel(x,y,[29,75,91]);

function drawLine(line, colour, thickness=2) {
  if (!line?.[0]||!line?.[1]) return;
  const dx=line[1].x-line[0].x, dy=line[1].y-line[0].y;
  const steps=Math.max(1,Math.ceil(Math.hypot(dx,dy)*2));
  for(let i=0;i<=steps;i+=1) {
    const x=line[0].x+dx*i/steps, y=line[0].y+dy*i/steps;
    for(let oy=-thickness;oy<=thickness;oy+=1) for(let ox=-thickness;ox<=thickness;ox+=1) if(ox*ox+oy*oy<=thickness*thickness) setPixel(x+ox,y+oy,colour);
  }
}

geometry.outer.forEach(line=>drawLine(line,[238,240,232],2));
geometry.netTop && drawLine(geometry.netTop,[249,249,242],1);
drawLine([{x:42,y:8},{x:45,y:170}],[230,230,230],2); // distracting background edge
for(let y=70;y<105;y+=1) for(let x=150;x<205;x+=1) setPixel(x,y,[61,55,49]); // partial occlusion

const frame = Calibration.imagePyramid({width,height,data},120).at(-1);
const truth = Calibration.scorePose(frame,pose,{camera,table,cameraSide:"left"});
const wrong = Calibration.scorePose(frame,{...pose,yawDeg:20,distanceM:1.3,downDeg:38},{camera,table,cameraSide:"left"});
assert(truth.score > wrong.score + .03, `expected true pose to score higher (${truth.score} vs ${wrong.score})`);
assert(truth.colourModel.white.luminance > truth.colourModel.table.luminance);

const netTape = Calibration.modelGeometry(pose,camera,table,"left");
assert(Math.abs(netTape.netUpper[0].y-netTape.netLower[0].y) > 0,"net top tape should have a projected vertical extent");

const layout=["sensorType","sensorTimestampNs","receivedElapsedRealtimeNs","receivedEpochMs","accuracy","value0","value1","value2"];
const stable=Calibration.motionStability([
  [4,1,1,1,3,.01,.015,.005], [4,2,2,2,3,.02,.01,.005], [4,3,3,3,3,.015,.01,.01], [4,4,4,4,3,.02,.02,.01],
  [10,5,5,5,3,.05,.04,.03], [9,6,6,6,3,0,0,9.81],
],layout);
assert.strictEqual(stable.stable,true);
assert.strictEqual(Calibration.motionStability([[4,1,1,1,3,1,0,0],[4,2,2,2,3,1,0,0],[4,3,3,3,3,1,0,0],[4,4,4,4,3,1,0,0]],layout).stable,false);

const gravitySamples=Array.from({length:6},(_,index)=>[9,index,index,index,3,9.6226,.106,1.888]);
const gravityPose=Calibration.gravityOrientation(gravitySamples,layout,90);
assert(gravityPose,"gravity orientation should be available");
assert(Math.abs(gravityPose.downDeg-11.1)<.2,`expected downward optical pitch from gravity, got ${gravityPose.downDeg}`);
assert(Math.abs(gravityPose.rollDeg+.62)<.2,`expected small negative roll from the rear sensor mapping, got ${gravityPose.rollDeg}`);
for(const angle of [0,90,180,270]){
  const samples=Array.from({length:6},(_,i)=>[9,i,i,i,3,1,2,3]);
  const g=Calibration.gravityOrientation(samples,layout,angle).cameraGravity;
  const a=angle*Math.PI/180,expected=[Math.cos(a)+2*Math.sin(a),Math.sin(a)-2*Math.cos(a),3];
  const n=Math.hypot(...expected);
  g.forEach((v,i)=>assert(Math.abs(v-expected[i]/n)<1e-12,'sensor remapping must rotate one common camera frame'));
}
// Independent recorded long-edge vanishing ray from the failed live frame.
// This catches a physically mirrored adapter even if projector tests agree
// with the same mistaken convention. It is a frame regression, not metrology.
const recordedGravity=Calibration.gravityOrientation(Array.from({length:6},(_,i)=>[9,i,i,i,3,9.4804435,.85508438,2.3583358]),layout,90).cameraGravity;
const a=[8,377.2,1],b=[553.2,428.7,1],c=[895.6,246.4,1],d=[1278.1,241.5,1];
const cross3=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
const v=cross3(cross3(a,b),cross3(c,d));
const ray=[(v[0]/v[2]-639.5)/930,(v[1]/v[2]-359.5)/930,1];
assert(Math.abs(ray.reduce((sum,x,i)=>sum+x*recordedGravity[i],0))/Math.hypot(...ray)<.02,'recorded horizontal vanishing ray must be perpendicular to measured gravity');

(async()=>{
  const poseConsensus=p=>Math.abs(p.alongM-pose.alongM)<1e-8&&Math.abs(p.distanceM-pose.distanceM)<1e-8&&Math.abs(p.heightAboveTableM-pose.heightAboveTableM)<1e-8&&Math.abs(p.yawDeg-pose.yawDeg)<1e-8?3:0;
  const fitted=await Calibration.fitCalibration([{width,height,data}],{
    camera,table,cameraSide:"left",initialCandidates:[pose,{...pose,yawDeg:20}],
    gravityOrientation:{downDeg:pose.downDeg,rollDeg:pose.rollDeg},fixedIntrinsics:true,
    pyramidWidths:[80,120,160,220,280,320],poseConsensus,
  });
  assert.strictEqual(fitted.quality.algorithm,'line-ransac');
  assert.strictEqual(fitted.quality.confidence,'low','prototype scores must not masquerade as validated confidence');
  assert.strictEqual(poseConsensus(fitted.pose),3,'direct fit must preserve line evidence');
  assert.strictEqual(new Set(fitted.quality.refinementLevels.map(level=>level.width)).size,6);
  for(const level of fitted.quality.refinementLevels)assert(level.after.consensus>=level.before.consensus-.15);
  await assert.rejects(Calibration.fitCalibration([{width,height,data}],{initialCandidates:[]}),/No supported RANSAC/);
  const refined=await Calibration.refineCalibration({width,height,data},pose,{camera,table,cameraSide:"left"});
  assert(refined.score>=truth.score-.02,"full-resolution refinement should preserve a good initial fit");
  assert.deepStrictEqual(refined.imageSize,{width,height});
  console.log("camera extrinsic calibration self-test: PASS");
})().catch(error=>{console.error(error);process.exitCode=1;});
