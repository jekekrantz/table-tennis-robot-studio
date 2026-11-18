(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  root.CameraExtrinsicCalibration = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const DEFAULT_NET_STRING_THICKNESS_M = .004;
  const TABLE_LINE_WIDTH_M = .02;
  const TABLE_CENTRE_LINE_WIDTH_M = .003;
  const MINIMUM_NEAR_FASCIA_DEPTH_M = .02;
  const NET_TOP_TAPE_HEIGHT_M = .015;

  function finite(value, fallback = 0) {
    const number = Number(value);
    return Number.isFinite(number) ? number : fallback;
  }

  function clamp(value, low, high) {
    return Math.max(low, Math.min(high, finite(value, low)));
  }

  function median(values) {
    if (!values.length) return 0;
    const sorted = values.slice().sort((a, b) => a - b);
    const middle = Math.floor(sorted.length / 2);
    return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
  }

  function trimmedMean(values, trimLow = .18, trimHigh = .04) {
    if (!values.length) return 0;
    const sorted = values.slice().sort((a, b) => a - b);
    const start = Math.min(sorted.length - 1, Math.floor(sorted.length * trimLow));
    const end = Math.max(start + 1, sorted.length - Math.floor(sorted.length * trimHigh));
    let total = 0;
    for (let index = start; index < end; index += 1) total += sorted[index];
    return total / Math.max(1, end - start);
  }

  function robustColour(samples) {
    if (!samples.length) return { mean:[0, 0, 0], scale:18, luminance:0, chroma:0 };
    const mean = [0, 1, 2].map(channel => median(samples.map(sample => sample[channel])));
    const distances = samples.map(sample => Math.hypot(sample[0] - mean[0], sample[1] - mean[1], sample[2] - mean[2]));
    const scale = Math.max(6, median(distances) * 1.4826);
    return {
      mean,
      scale,
      luminance:.2126 * mean[0] + .7152 * mean[1] + .0722 * mean[2],
      chroma:Math.max(...mean) - Math.min(...mean),
    };
  }

  function normalizePose(raw = {}, table = {}) {
    const length = finite(table.length, 2.74);
    const netHeight = finite(table.netHeight, .1525);
    return {
      alongM:clamp(raw.alongM, -2, 2),
      distanceM:clamp(raw.distanceM, .08, 6),
      heightAboveTableM:clamp(raw.heightAboveTableM, .08, 1.8),
      yawDeg:clamp(raw.yawDeg, -65, 65),
      downDeg:clamp(raw.downDeg, -25, 65),
      rollDeg:clamp(raw.rollDeg, -20, 20),
      fovScale:clamp(raw.fovScale, .72, 1.3),
      netStringThicknessM:clamp(raw.netStringThicknessM, .0002, .004),
      tableCentreXM:length / 2,
    };
  }

  function constrainedPose(raw, table, options = {}) {
    const pose = normalizePose(raw, table);
    const gravity = options.gravityOrientation;
    if (gravity && Number.isFinite(gravity.downDeg) && Number.isFinite(gravity.rollDeg)) {
      pose.downDeg = clamp(gravity.downDeg, -25, 65);
      pose.rollDeg = clamp(gravity.rollDeg, -20, 20);
    }
    if (options.fixedIntrinsics) pose.fovScale = 1;
    return pose;
  }

  function cameraBasis(pose, cameraSide) {
    const side = cameraSide === "right" ? 1 : -1;
    const heading = -side * Math.PI / 2 + pose.yawDeg * Math.PI / 180;
    const down = pose.downDeg * Math.PI / 180;
    const roll = pose.rollDeg * Math.PI / 180;
    const forward = {
      x:Math.cos(down) * Math.cos(heading),
      y:Math.cos(down) * Math.sin(heading),
      z:-Math.sin(down),
    };
    const baseRight = { x:Math.sin(heading), y:-Math.cos(heading), z:0 };
    const baseUp = {
      x:Math.sin(down) * Math.cos(heading),
      y:Math.sin(down) * Math.sin(heading),
      z:Math.cos(down),
    };
    return {
      side,
      forward,
      right:{
        x:baseRight.x * Math.cos(roll) + baseUp.x * Math.sin(roll),
        y:baseRight.y * Math.cos(roll) + baseUp.y * Math.sin(roll),
        z:baseRight.z * Math.cos(roll) + baseUp.z * Math.sin(roll),
      },
      up:{
        x:-baseRight.x * Math.sin(roll) + baseUp.x * Math.cos(roll),
        y:-baseRight.y * Math.sin(roll) + baseUp.y * Math.cos(roll),
        z:-baseRight.z * Math.sin(roll) + baseUp.z * Math.cos(roll),
      },
    };
  }

  function projector(rawPose, camera, table, cameraSide) {
    const pose = normalizePose(rawPose, table);
    const basis = cameraBasis(pose, cameraSide);
    const width = Math.max(1, Math.round(finite(camera.width, 640)));
    const height = Math.max(1, Math.round(finite(camera.height, 360)));
    const fovX = clamp(finite(camera.horizontalFovDeg, 78) * pose.fovScale, 25, 135) * Math.PI / 180;
    const fovY = 2 * Math.atan(Math.tan(fovX / 2) * height / width);
    const position = {
      x:finite(table.length, 2.74) / 2 + pose.alongM,
      y:basis.side * (finite(table.width, 1.525) / 2 + pose.distanceM),
      z:pose.heightAboveTableM,
    };
    const intrinsics=cameraIntrinsics(camera,width,height);
    const project = point => {
      const delta = { x:point.x-position.x, y:point.y-position.y, z:point.z-position.z };
      const depth = delta.x*basis.forward.x + delta.y*basis.forward.y + delta.z*basis.forward.z;
      if (depth <= .02) return null;
      let x=(delta.x*basis.right.x+delta.y*basis.right.y+delta.z*basis.right.z)/depth;
      let y=-(delta.x*basis.up.x+delta.y*basis.up.y+delta.z*basis.up.z)/depth;
      if(intrinsics){
        const [k1=0,k2=0,p1=0,p2=0,k3=0]=camera.distortion||[],r2=x*x+y*y,radial=1+k1*r2+k2*r2*r2+k3*r2*r2*r2;
        const xx=x*radial+2*p1*x*y+p2*(r2+2*x*x);y=y*radial+p1*(r2+2*y*y)+2*p2*x*y;x=xx;
        return {x:intrinsics.fx*x+intrinsics.cx,y:intrinsics.fy*y+intrinsics.cy,depth};
      }
      return {x:width*(.5+x/(2*Math.tan(fovX/2))),y:height*(.5+y/(2*Math.tan(fovY/2))),depth};
    };
    return { pose, width, height, position, basis, project, fovXDeg:fovX * 180 / Math.PI };
  }

  function cameraIntrinsics(camera,width,height){
    if(!(camera?.fx>0&&camera?.fy>0))return null;
    let rw=camera.referenceWidth||camera.width,rh=camera.referenceHeight||camera.height;
    if(!(rw>0&&rh>0))throw new Error('Calibrated camera needs reference image dimensions');
    let left=0,top=0,cw=rw,ch=rh;
    if(rw/rh>width/height){cw=rh*width/height;left=(rw-cw)/2;}else{ch=rw*height/width;top=(rh-ch)/2;}
    const sx=width/cw,sy=height/ch;
    return {fx:camera.fx*sx,fy:camera.fy*sy,cx:(camera.cx+.5-left)*sx-.5,cy:(camera.cy+.5-top)*sy-.5};
  }

  function modelGeometry(rawPose, camera, table = {}, cameraSide = "left") {
    const length = finite(table.length, 2.74);
    const widthM = finite(table.width, 1.525);
    const netHeight = finite(table.netHeight, .1525);
    const halfWidth = widthM / 2;
    const inset = TABLE_LINE_WIDTH_M;
    const darkInset = .05;
    const p = projector(rawPose, camera, { length, width:widthM, netHeight }, cameraSide);
    const point = (x, y, z = 0) => p.project({ x, y, z });
    const line = (a, b) => [point(...a), point(...b)];
    const innerEdges = [
      { edge:line([inset,-halfWidth+inset,0],[inset,halfWidth-inset,0]), white:line([inset/2,-halfWidth+inset,0],[inset/2,halfWidth-inset,0]), dark:line([inset+darkInset,-halfWidth+inset,0],[inset+darkInset,halfWidth-inset,0]) },
      { edge:line([length-inset,-halfWidth+inset,0],[length-inset,halfWidth-inset,0]), white:line([length-inset/2,-halfWidth+inset,0],[length-inset/2,halfWidth-inset,0]), dark:line([length-inset-darkInset,-halfWidth+inset,0],[length-inset-darkInset,halfWidth-inset,0]) },
      { edge:line([inset,halfWidth-inset,0],[length-inset,halfWidth-inset,0]), white:line([inset,halfWidth-inset/2,0],[length-inset,halfWidth-inset/2,0]), dark:line([inset,halfWidth-inset-darkInset,0],[length-inset,halfWidth-inset-darkInset,0]) },
      { edge:line([inset,-halfWidth+inset,0],[length-inset,-halfWidth+inset,0]), white:line([inset,-halfWidth+inset/2,0],[length-inset,-halfWidth+inset/2,0]), dark:line([inset,-halfWidth+inset+darkInset,0],[length-inset,-halfWidth+inset+darkInset,0]) },
    ];
    const outer = [
      line([0,-halfWidth,0],[0,halfWidth,0]),
      line([0,halfWidth,0],[length,halfWidth,0]),
      line([length,halfWidth,0],[length,-halfWidth,0]),
      line([length,-halfWidth,0],[0,-halfWidth,0]),
    ];
    const netTop = line([length/2,-halfWidth,netHeight],[length/2,halfWidth,netHeight]);
    const netUpper = netTop;
    const netLower = line([length/2,-halfWidth,netHeight-NET_TOP_TAPE_HEIGHT_M],[length/2,halfWidth,netHeight-NET_TOP_TAPE_HEIGHT_M]);
    const netTapeCentre = line([length/2,-halfWidth,netHeight-NET_TOP_TAPE_HEIGHT_M/2],[length/2,halfWidth,netHeight-NET_TOP_TAPE_HEIGHT_M/2]);
    const netOutsideUpper = line([length/2,-halfWidth,netHeight+NET_TOP_TAPE_HEIGHT_M*.35],[length/2,halfWidth,netHeight+NET_TOP_TAPE_HEIGHT_M*.35]);
    const netOutsideLower = line([length/2,-halfWidth,netHeight-NET_TOP_TAPE_HEIGHT_M*1.35],[length/2,halfWidth,netHeight-NET_TOP_TAPE_HEIGHT_M*1.35]);
    const netPosts = [
      line([length/2,-halfWidth,0],[length/2,-halfWidth,netHeight]),
      line([length/2,halfWidth,0],[length/2,halfWidth,netHeight]),
    ];
    const centre = line([0,0,0],[length,0,0]);
    const centreUpper = line([0,-TABLE_CENTRE_LINE_WIDTH_M/2,0],[length,-TABLE_CENTRE_LINE_WIDTH_M/2,0]);
    const centreLower = line([0,TABLE_CENTRE_LINE_WIDTH_M/2,0],[length,TABLE_CENTRE_LINE_WIDTH_M/2,0]);
    const middleSeam = line([length/2,-halfWidth,0],[length/2,halfWidth,0]);
    const nearSide = cameraSide === "right" ? 1 : -1;
    const nearY = nearSide * halfWidth;
    const nearFascia = {
      top:line([0,nearY,0],[length,nearY,0]),
      middle:line([0,nearY,-MINIMUM_NEAR_FASCIA_DEPTH_M/2],[length,nearY,-MINIMUM_NEAR_FASCIA_DEPTH_M/2]),
      bottom:line([0,nearY,-MINIMUM_NEAR_FASCIA_DEPTH_M],[length,nearY,-MINIMUM_NEAR_FASCIA_DEPTH_M]),
      white:line([0,nearY-nearSide*TABLE_LINE_WIDTH_M/2,0],[length,nearY-nearSide*TABLE_LINE_WIDTH_M/2,0]),
      surface:line([0,nearY-nearSide*.05,0],[length,nearY-nearSide*.05,0]),
    };
    const surfacePoints=[];
    for (const xRatio of [.08,.22,.36,.5,.64,.78,.92]) {
      for (const yRatio of [-.7,-.38,-.16,.16,.38,.7]) surfacePoints.push(point(length*xRatio,halfWidth*yRatio,0));
    }
    return {
      pose:p.pose,
      cameraPosition:p.position,
      fovXDeg:p.fovXDeg,
      outer,
      innerEdges,
      netTop,
      netUpper,
      netLower,
      netTapeCentre,
      netOutsideUpper,
      netOutsideLower,
      netPosts,
      centre,
      centreUpper,
      centreLower,
      middleSeam,
      nearFascia,
      surfacePoints,
      tableCentrePoint:point(length/2,0,0),
      corners:[point(0,-halfWidth), point(0,halfWidth), point(length,halfWidth), point(length,-halfWidth)],
      netTopPoints:[point(length/2,-halfWidth,netHeight), point(length/2,halfWidth,netHeight)],
    };
  }

  function rgbaFrame(image) {
    const width = Math.max(1, Math.round(image.width));
    const height = Math.max(1, Math.round(image.height));
    const pixels = width * height;
    const rgba = image.data;
    const gray = new Float32Array(pixels);
    for (let index = 0; index < pixels; index += 1) {
      const offset = index * 4;
      gray[index] = .2126 * rgba[offset] + .7152 * rgba[offset + 1] + .0722 * rgba[offset + 2];
    }
    return withGradients({ width, height, rgba, gray });
  }

  function withGradients(frame) {
    const count = frame.width * frame.height;
    const gx = new Float32Array(count), gy = new Float32Array(count);
    for (let y = 1; y < frame.height - 1; y += 1) for (let x = 1; x < frame.width - 1; x += 1) {
      const index = y * frame.width + x;
      gx[index] = (frame.gray[index + 1] - frame.gray[index - 1]) / 2;
      gy[index] = (frame.gray[index + frame.width] - frame.gray[index - frame.width]) / 2;
    }
    return { ...frame, gx, gy };
  }

  function downsample(frame) {
    const width = Math.max(1, Math.floor(frame.width / 2));
    const height = Math.max(1, Math.floor(frame.height / 2));
    const result = { width, height, rgba:new Uint8ClampedArray(width*height*4), gray:new Float32Array(width*height) };
    for (let y = 0; y < height; y += 1) for (let x = 0; x < width; x += 1) {
      const target = y * width + x;
      const sx = x * 2, sy = y * 2;
      const indices = [sy*frame.width+sx, sy*frame.width+Math.min(frame.width-1,sx+1), Math.min(frame.height-1,sy+1)*frame.width+sx, Math.min(frame.height-1,sy+1)*frame.width+Math.min(frame.width-1,sx+1)];
      for (let channel=0;channel<3;channel+=1) result.rgba[target*4+channel] = indices.reduce((sum,index) => sum + frame.rgba[index*4+channel], 0) / 4;
      result.rgba[target*4+3] = 255;
      result.gray[target] = indices.reduce((sum,index) => sum + frame.gray[index], 0) / 4;
    }
    return withGradients(result);
  }

  function imagePyramid(image, minimumWidth = 140, widths = null) {
    if(widths){
      return [...new Set(widths.map(w=>Math.min(image.width,Math.round(w))))].sort((a,b)=>a-b).map(width=>{
        let source=rgbaFrame(image);while(source.width>=width*2&&source.height>=4)source=downsample(source);
        const height=Math.max(2,Math.round(image.height*width/image.width)),rgba=new Uint8ClampedArray(width*height*4),gray=new Float32Array(width*height);
        for(let y=0;y<height;y++)for(let x=0;x<width;x++){
          const sx=Math.max(0,Math.min(source.width-1,(x+.5)*source.width/width-.5)),sy=Math.max(0,Math.min(source.height-1,(y+.5)*source.height/height-.5));
          const ix=Math.floor(sx),iy=Math.floor(sy),dx=sx-ix,dy=sy-iy,i=y*width+x;
          for(let c=0;c<3;c++){const at=(xx,yy)=>source.rgba[(Math.min(source.height-1,yy)*source.width+Math.min(source.width-1,xx))*4+c];rgba[i*4+c]=at(ix,iy)*(1-dx)*(1-dy)+at(ix+1,iy)*dx*(1-dy)+at(ix,iy+1)*(1-dx)*dy+at(ix+1,iy+1)*dx*dy;}
          rgba[i*4+3]=255;gray[i]=.2126*rgba[i*4]+.7152*rgba[i*4+1]+.0722*rgba[i*4+2];
        }return withGradients({width,height,rgba,gray});
      });
    }
    const levels = [rgbaFrame(image)];
    while (levels.at(-1).width >= minimumWidth * 2 && levels.at(-1).height >= 80 * 2) levels.push(downsample(levels.at(-1)));
    return levels.reverse();
  }

  function sample(array, frame, x, y) {
    if (!(x >= 0 && y >= 0 && x < frame.width - 1 && y < frame.height - 1)) return null;
    const x0 = Math.floor(x), y0 = Math.floor(y), dx = x - x0, dy = y - y0;
    const i = y0 * frame.width + x0;
    return array[i]*(1-dx)*(1-dy) + array[i+1]*dx*(1-dy) + array[i+frame.width]*(1-dx)*dy + array[i+frame.width+1]*dx*dy;
  }

  function sampleRgb(frame, point) {
    if (!(point.x >= 0 && point.y >= 0 && point.x < frame.width - 1 && point.y < frame.height - 1)) return null;
    const x0=Math.floor(point.x), y0=Math.floor(point.y), dx=point.x-x0, dy=point.y-y0;
    const index=y0*frame.width+x0;
    const channel = value => {
      const a=frame.rgba[index*4+value], b=frame.rgba[(index+1)*4+value];
      const c=frame.rgba[(index+frame.width)*4+value], d=frame.rgba[(index+frame.width+1)*4+value];
      return a*(1-dx)*(1-dy)+b*dx*(1-dy)+c*(1-dx)*dy+d*dx*dy;
    };
    return [channel(0),channel(1),channel(2)];
  }

  function interpolate(line, ratio) {
    if (!line?.[0] || !line?.[1]) return null;
    return { x:line[0].x + (line[1].x-line[0].x)*ratio, y:line[0].y + (line[1].y-line[0].y)*ratio };
  }

  function scorePose(frame, rawPose, options = {}) {
    const camera = { ...(options.camera || {}), width:frame.width, height:frame.height };
    const pose = constrainedPose(rawPose, options.table, options);
    const geometry = modelGeometry(pose, camera, options.table, options.cameraSide);
    const gradients = [], contrasts = [], whiteSamples = [], tableSamples = [], outerResponses = [];
    for (const feature of geometry.innerEdges) {
      const length = feature.edge?.[0] && feature.edge?.[1] ? Math.hypot(feature.edge[1].x-feature.edge[0].x, feature.edge[1].y-feature.edge[0].y) : 0;
      const count = Math.max(8, Math.min(48, Math.round(length / 7)));
      for (let index = 1; index < count; index += 1) {
        const ratio = index / count;
        const edge = interpolate(feature.edge, ratio), white = interpolate(feature.white, ratio), dark = interpolate(feature.dark, ratio);
        if (!edge || !white || !dark) continue;
        const nx0 = dark.x-white.x, ny0 = dark.y-white.y, norm = Math.hypot(nx0,ny0) || 1;
        const nx = nx0/norm, ny = ny0/norm, tx = -ny, ty = nx;
        const gx = sample(frame.gx, frame, edge.x, edge.y), gy = sample(frame.gy, frame, edge.x, edge.y);
        const whiteRgb = sampleRgb(frame, white), darkRgb = sampleRgb(frame, dark);
        if (gx == null || !whiteRgb || !darkRgb) continue;
        const normalGradient = Math.abs(gx*nx + gy*ny);
        const tangentGradient = Math.abs(gx*tx + gy*ty);
        gradients.push(normalGradient / (normalGradient + .45*tangentGradient + 8));
        const whiteL = .2126*whiteRgb[0]+.7152*whiteRgb[1]+.0722*whiteRgb[2];
        const darkL = .2126*darkRgb[0]+.7152*darkRgb[1]+.0722*darkRgb[2];
        contrasts.push(clamp((whiteL-darkL-2)/38, 0, 1));
        whiteSamples.push(whiteRgb); tableSamples.push(darkRgb);
      }
    }
    for (const line of geometry.outer) {
      const count = 16;
      if (!line?.[0] || !line?.[1]) continue;
      const dx = line[1].x-line[0].x, dy = line[1].y-line[0].y, norm = Math.hypot(dx,dy)||1;
      const nx = -dy/norm, ny = dx/norm;
      for (let index=1; index<count; index+=1) {
        const point=interpolate(line,index/count), gx=sample(frame.gx,frame,point.x,point.y), gy=sample(frame.gy,frame,point.x,point.y);
        if (gx != null) outerResponses.push(clamp(Math.abs(gx*nx+gy*ny)/32,0,1));
      }
    }
    const netResponses = [];
    if (geometry.netTapeCentre?.[0] && geometry.netTapeCentre?.[1]) {
      for (let index=1; index<28; index+=1) {
        const ratio=index/28;
        const point=interpolate(geometry.netTapeCentre,ratio);
        const upper=interpolate(geometry.netOutsideUpper,ratio), lower=interpolate(geometry.netOutsideLower,ratio);
        const centre=sample(frame.gray,frame,point.x,point.y);
        const a=upper&&sample(frame.gray,frame,upper.x,upper.y), b=lower&&sample(frame.gray,frame,lower.x,lower.y);
        const rgb=sampleRgb(frame,point);
        if (centre==null||a==null||b==null||!rgb) continue;
        netResponses.push(clamp((centre-(a+b)/2-2)/42,0,1));
        whiteSamples.push(rgb);
      }
    }
    const surfaceSamples = geometry.surfacePoints.map(point=>point&&sampleRgb(frame,point)).filter(Boolean);
    const surfaceColour = robustColour(surfaceSamples);
    const surfaceCoherence = clamp((66-surfaceColour.scale)/52,0,1);
    const surfaceDarkness = clamp((205-surfaceColour.luminance)/105,0,1);
    const surfaceCoverage = Math.min(1,surfaceSamples.length/14);
    const surfaceScore = surfaceCoverage * (.62*surfaceCoherence+.38*surfaceDarkness);

    const fasciaResponses=[];
    if(geometry.nearFascia?.middle?.[0]&&geometry.nearFascia?.middle?.[1]) {
      for(let index=1;index<36;index+=1) {
        const ratio=index/36;
        const fascia=sampleRgb(frame,interpolate(geometry.nearFascia.middle,ratio));
        const whiteRgb=sampleRgb(frame,interpolate(geometry.nearFascia.white,ratio));
        if(!fascia||!whiteRgb) continue;
        const fasciaL=.2126*fascia[0]+.7152*fascia[1]+.0722*fascia[2];
        const whiteL=.2126*whiteRgb[0]+.7152*whiteRgb[1]+.0722*whiteRgb[2];
        const nonWhite=clamp((200-fasciaL)/95,0,1);
        const stripeContrast=clamp((whiteL-fasciaL-3)/55,0,1);
        fasciaResponses.push(.45*nonWhite+.55*stripeContrast);
      }
    }
    const fasciaScore=trimmedMean(fasciaResponses,.22,.08);

    const centreResponses=[];
    if(geometry.centre?.[0]&&geometry.centre?.[1]) {
      for(let index=1;index<40;index+=1) {
        const ratio=index/40;
        const centrePoint=interpolate(geometry.centre,ratio);
        const upperPoint=interpolate(geometry.centreUpper,ratio);
        const lowerPoint=interpolate(geometry.centreLower,ratio);
        const centreL=centrePoint&&sample(frame.gray,frame,centrePoint.x,centrePoint.y);
        const upperL=upperPoint&&sample(frame.gray,frame,upperPoint.x,upperPoint.y);
        const lowerL=lowerPoint&&sample(frame.gray,frame,lowerPoint.x,lowerPoint.y);
        if(centreL==null||upperL==null||lowerL==null) continue;
        centreResponses.push(clamp((centreL-(upperL+lowerL)/2-1)/28,0,1));
      }
    }
    const centreScore=trimmedMean(centreResponses,.25,.08);

    const seamResponses=[];
    if(geometry.middleSeam?.[0]&&geometry.middleSeam?.[1]) {
      const dx=geometry.middleSeam[1].x-geometry.middleSeam[0].x;
      const dy=geometry.middleSeam[1].y-geometry.middleSeam[0].y;
      const norm=Math.hypot(dx,dy)||1,nx=-dy/norm,ny=dx/norm;
      for(let index=2;index<30;index+=1) {
        const point=interpolate(geometry.middleSeam,index/30);
        const gx=sample(frame.gx,frame,point.x,point.y),gy=sample(frame.gy,frame,point.x,point.y);
        if(gx!=null) seamResponses.push(clamp(Math.abs(gx*nx+gy*ny)/36,0,1));
      }
    }
    const seamScore=trimmedMean(seamResponses,.3,.08);
    const white = robustColour(whiteSamples), tableColour = robustColour(tableSamples);
    const separation = (white.luminance-tableColour.luminance)/Math.max(12,white.scale+tableColour.scale);
    const whitePrior = clamp((white.luminance-tableColour.luminance-4)/45,0,1) * clamp((90-white.chroma)/70,0,1);
    const compactness = clamp(1-(white.scale+tableColour.scale-18)/120,0,1);
    const colourScore = clamp(.5*clamp(separation/2.5,0,1)+.35*whitePrior+.15*compactness,0,1);
    const gradientScore = .72*trimmedMean(gradients)+.28*trimmedMean(outerResponses,.25,.05);
    const contrastScore = trimmedMean(contrasts,.2,.05);
    const netScore = trimmedMean(netResponses,.2,.05);
    const centrePoint=geometry.tableCentrePoint;
    const centreNx=centrePoint?centrePoint.x/frame.width:Infinity;
    const centreNy=centrePoint?centrePoint.y/frame.height:Infinity;
    const centreRadius=Math.hypot((centreNx-.5)/.5,(centreNy-.55)/.58);
    const centreVisibility=clamp(1-centreRadius,0,1);
    const centrePrior=.32+.68*centreVisibility;
    const lineCoverage=Math.min(1,(gradients.length+outerResponses.length*.4)/58);
    const auxiliaryCoverage=Math.min(1,(netResponses.length+fasciaResponses.length+centreResponses.length*.35)/28);
    const coverage=lineCoverage*(.72+.28*auxiliaryCoverage);
    const score = centrePrior*coverage*(.25*gradientScore+.13*contrastScore+.08*colourScore+.10*netScore+.15*surfaceScore+.12*fasciaScore+.04*centreScore+.13*seamScore);
    return { score, gradientScore, contrastScore, colourScore, netScore, surfaceScore, fasciaScore, centreScore, seamScore, centreVisibility, coverage, colourModel:{ white, table:tableColour, surface:surfaceColour }, geometry };
  }

  function poseKey(pose) {
    return [pose.alongM,pose.distanceM,pose.heightAboveTableM,pose.yawDeg,pose.downDeg,pose.rollDeg,pose.fovScale,pose.netStringThicknessM].map(value=>finite(value).toFixed(5)).join(":");
  }

  async function fitCalibration(images, options = {}) {
    if (!Array.isArray(images) || !images.length) throw new Error("Calibration needs at least one camera frame.");
    const pyramids = images.map(image => imagePyramid(image, finite(options.minimumPyramidWidth, 140),options.pyramidWidths));
    const levels = Math.min(...pyramids.map(pyramid => pyramid.length));
    const table = { length:finite(options.table?.length,2.74), width:finite(options.table?.width,1.525), netHeight:finite(options.table?.netHeight,.1525) };
    const initial = constrainedPose(options.initialPose, table, options);
    const progress = typeof options.onProgress === "function" ? options.onProgress : () => {};
    const yieldFn = typeof options.yieldFn === "function" ? options.yieldFn : () => Promise.resolve();
    const evaluate = (pose, level) => {
      const frameIndices = level === 0 && pyramids.length > 3
        ? [0,Math.floor((pyramids.length-1)/2),pyramids.length-1]
        : pyramids.map((_,index)=>index);
      const results = frameIndices.map(index => {
        const pyramid = pyramids[index];
        return scorePose(pyramid[pyramid.length-levels+level],pose,{ ...options,table });
      });
      const score = trimmedMean(results.map(result=>result.score),0,0);
      return { pose:constrainedPose(pose,table,options), score, results,consensus:options.poseConsensus?.(pose)??0 };
    };
    const seeds=(options.initialCandidates||[]).map(pose=>constrainedPose(pose,table,options));
    const coarseDistances = options.gravityOrientation ? [.18,.35,.6,.95,1.45,2.2,3.3,4.8,6] : [...new Set([
      initial.distanceM*.65, initial.distanceM, initial.distanceM*1.55,
      .45, .85, 1.35, 2.05,
    ].map(value=>Number(clamp(value,.08,6).toFixed(3))))];
    const coarseAlong=options.gravityOrientation?[-1.2,-.6,0,.6,1.2]:[-.42,0,.42].map(value=>initial.alongM+value);
    const coarseHeights=options.gravityOrientation?[table.netHeight+.025,.25,.42,.68,.98,1.32,1.7]:[-.14,0,.14].map(value=>initial.heightAboveTableM+value);
    const coarseYaw=options.gravityOrientation?[-52,-32,-16,0,16,32,52]:[-14,0,14].map(value=>initial.yawDeg+value);
    const coarseDown=options.gravityOrientation?[initial.downDeg]:[-7,0,7].map(value=>initial.downDeg+value);
    const coarseFov=options.fixedIntrinsics?[1]:[.85,1,1.18].map(value=>initial.fovScale*value);
    if(!options.initialCandidates) for (const alongM of coarseAlong) for (const distanceM of coarseDistances) for (const heightAboveTableM of coarseHeights) for (const yawDeg of coarseYaw) for (const downDeg of coarseDown) for (const fovScale of coarseFov) {
      seeds.push(constrainedPose({ ...initial, alongM,distanceM,heightAboveTableM,yawDeg,downDeg,fovScale },table,options));
    }
    if(!seeds.length)throw new Error('No supported RANSAC candidates are available for refinement');
    let ranked=[];
    for (let index=0; index<seeds.length; index+=1) {
      ranked.push(evaluate(seeds[index],0));
      if (index%24===0) { progress({ phase:"coarse", fraction:.06+.3*index/seeds.length, message:"Searching the full table pose…" }); await yieldFn(); }
    }
    const compare=(a,b)=>(b.consensus-a.consensus)||(b.score-a.score);
    ranked.sort(compare); ranked=ranked.slice(0,10);
    const diagnostics=[];
    const parameters=["alongM","distanceM","heightAboveTableM","yawDeg"];
    if(!options.gravityOrientation) parameters.push("downDeg","rollDeg");
    if(!options.fixedIntrinsics) parameters.push("fovScale");
    parameters.push("netStringThicknessM");
    const baseSteps={ alongM:.18,distanceM:.16,heightAboveTableM:.12,yawDeg:6,downDeg:4,rollDeg:3,fovScale:.055,netStringThicknessM:.002 };
    for (let level=0; level<levels; level+=1) {
      const scale=2**level;
      const next=[];
      for (let candidateIndex=0; candidateIndex<ranked.length; candidateIndex+=1) {
        let best=evaluate(ranked[candidateIndex].pose,level);
        const before={pose:{...best.pose},score:best.score,consensus:best.consensus};
        for (let pass=0; pass<2; pass+=1) for (const parameter of parameters) {
          const step=baseSteps[parameter]/scale/(pass+1);
          for (const direction of [-1,1]) {
            const trial=constrainedPose({ ...best.pose,[parameter]:best.pose[parameter]+step*direction },table,options);
            const scored=evaluate(trial,level);
            if (scored.consensus>=before.consensus-.15 && scored.score>best.score) best=scored;
          }
        }
        next.push(best);
        diagnostics.push({level,width:pyramids[0][level].width,candidate:candidateIndex,before,after:{pose:{...best.pose},score:best.score,consensus:best.consensus}});
        progress({ phase:"refine", fraction:.38+.54*(level+(candidateIndex+1)/ranked.length)/levels, message:`Refining image pyramid ${level+1} of ${levels}…` });
        await yieldFn();
      }
      const unique=new Map();
      next.sort(compare).forEach(item=>{ const key=poseKey(item.pose); if(!unique.has(key)) unique.set(key,item); });
      ranked=[...unique.values()].slice(0,Math.max(3,8-level*2));
    }
    ranked.sort(compare);
    const best=ranked[0], second=ranked[1]||{score:0};
    const finalResults=best.results;
    const quality={
      score:best.score,
      alternativeMargin:Math.max(0,best.score-second.score),
      gradientSupport:trimmedMean(finalResults.map(result=>result.gradientScore),0,0),
      colourSupport:trimmedMean(finalResults.map(result=>result.colourScore),0,0),
      netSupport:trimmedMean(finalResults.map(result=>result.netScore),0,0),
      surfaceSupport:trimmedMean(finalResults.map(result=>result.surfaceScore),0,0),
      fasciaSupport:trimmedMean(finalResults.map(result=>result.fasciaScore),0,0),
      seamSupport:trimmedMean(finalResults.map(result=>result.seamScore),0,0),
      frameCount:images.length,
      algorithm:options.initialCandidates?'line-ransac':'legacy-grid',consensus:best.consensus,refinementLevels:diagnostics,
    };
    quality.appearanceConfidence = quality.score>=.34 && quality.alternativeMargin>=.006 ? "high" : quality.score>=.23 ? "medium" : "low";
    // Appearance and consensus scores have not been calibrated as confidence
    // on physical phone captures. Keep RANSAC proposals inspectable as such.
    quality.confidence = options.initialCandidates ? "low" : quality.appearanceConfidence;
    quality.validated = false;
    progress({ phase:"done", fraction:1, message:"Calibration fit complete." });
    return { pose:best.pose, quality, colourModel:finalResults[0]?.colourModel || null, geometry:best.results[0]?.geometry || null };
  }

  async function refineCalibration(image, initialPose, options = {}) {
    if (!image?.data) throw new Error("Full-resolution refinement needs one decoded camera image.");
    const frame=rgbaFrame(image);
    const table={length:finite(options.table?.length,2.74),width:finite(options.table?.width,1.525),netHeight:finite(options.table?.netHeight,.1525)};
    const progress=typeof options.onProgress==="function"?options.onProgress:()=>{};
    const yieldFn=typeof options.yieldFn==="function"?options.yieldFn:()=>Promise.resolve();
    const parameters=["alongM","distanceM","heightAboveTableM","yawDeg"];
    if(!options.gravityOrientation) parameters.push("downDeg","rollDeg");
    if(!options.fixedIntrinsics) parameters.push("fovScale");
    parameters.push("netStringThicknessM");
    const steps={alongM:.04,distanceM:.045,heightAboveTableM:.03,yawDeg:1.2,downDeg:.9,rollDeg:.7,fovScale:.015,netStringThicknessM:.0015};
    let best={pose:constrainedPose(initialPose,table,options)};
    best.result=scorePose(frame,best.pose,{...options,table});
    const initialConsensus=options.poseConsensus?.(best.pose)??0;
    const refinementPasses=[];
    for(let pass=0;pass<8;pass+=1) {
      const before={pose:{...best.pose},score:best.result.score};
      for(let parameterIndex=0;parameterIndex<parameters.length;parameterIndex+=1) {
        const parameter=parameters[parameterIndex],step=steps[parameter]*2**(-pass);
        for(const direction of [-1,1]) {
          const pose=constrainedPose({...best.pose,[parameter]:best.pose[parameter]+step*direction},table,options);
          const result=scorePose(frame,pose,{...options,table});
          if((options.poseConsensus?.(pose)??0)>=initialConsensus-.15 && result.score>best.result.score) best={pose,result};
        }
        progress({fraction:(pass+(parameterIndex+1)/parameters.length)/8,message:"Refining full-resolution edge alignment…"});
      }
      await yieldFn();
      refinementPasses.push({pass,width:frame.width,height:frame.height,before,after:{pose:{...best.pose},score:best.result.score}});
      if(pass>=4&&best.result.score-before.score<1e-6)break;
    }
    return {pose:best.pose,score:best.result.score,colourModel:best.result.colourModel,geometry:best.result.geometry,imageSize:{width:frame.width,height:frame.height},refinementPasses};
  }

  function motionStability(samples, layout = []) {
    const typeIndex=Math.max(0,layout.indexOf("sensorType"));
    const valuesStart=Math.max(5,layout.indexOf("value0"));
    const gyros=[], linear=[], gravity=[];
    for (const sample of samples||[]) {
      const magnitude=Math.hypot(finite(sample[valuesStart]),finite(sample[valuesStart+1]),finite(sample[valuesStart+2]));
      if (sample[typeIndex]===4) gyros.push(magnitude);
      if (sample[typeIndex]===10) linear.push(magnitude);
      if (sample[typeIndex]===9) gravity.push(magnitude);
    }
    const gyroMedian=median(gyros), linearMedian=median(linear), gravityMedian=median(gravity);
    const stable=gyros.length>=4 && gyroMedian<.08 && (!linear.length||linearMedian<.45) && (!gravity.length||Math.abs(gravityMedian-9.80665)<1.4);
    return { stable, gyroMedianRadS:gyroMedian, linearAccelerationMedianMps2:linearMedian, gravityMedianMps2:gravityMedian, gyroSamples:gyros.length };
  }

  function gravityOrientation(samples, layout = [], screenAngleDeg = 0) {
    const typeIndex=Math.max(0,layout.indexOf("sensorType"));
    const valuesStart=Math.max(5,layout.indexOf("value0"));
    const gravity=(samples||[]).filter(sample=>sample[typeIndex]===9).map(sample=>[
      finite(sample[valuesStart]),finite(sample[valuesStart+1]),finite(sample[valuesStart+2]),
    ]);
    if(gravity.length<4) return null;
    const device=[0,1,2].map(axis=>median(gravity.map(value=>value[axis])));
    const angle=((Math.round(finite(screenAngleDeg)/90)*90)%360+360)%360;
    let camera;
    // Rotate the same base rear-camera gravity frame [gx,-gy,gz] at every
    // sensor angle. Flipping only the quarter-turn X signs mirrors IMU roll
    // while synthetic tests using that same wrong adapter can still pass.
    if(angle===90) camera=[device[1],device[0],device[2]];
    else if(angle===180) camera=[-device[0],device[1],device[2]];
    else if(angle===270) camera=[-device[1],-device[0],device[2]];
    else camera=[device[0],-device[1],device[2]];
    const magnitude=Math.hypot(...camera)||1;
    camera=camera.map(value=>value/magnitude);
    return {
      downDeg:Math.asin(clamp(camera[2],-1,1))*180/Math.PI,
      // Camera axes are right/down/forward. Positive roll rotates the right
      // basis toward world-up, so gravity measures the opposite signed angle.
      rollDeg:-Math.atan2(camera[0],camera[1])*180/Math.PI,
      cameraGravity:camera,
      deviceGravity:device,
      magnitudeMps2:magnitude,
      sampleCount:gravity.length,
      screenAngleDeg:angle,
    };
  }

  return Object.freeze({
    DEFAULT_NET_STRING_THICKNESS_M,
    TABLE_LINE_WIDTH_M,
    TABLE_CENTRE_LINE_WIDTH_M,
    MINIMUM_NEAR_FASCIA_DEPTH_M,
    NET_TOP_TAPE_HEIGHT_M,
    normalizePose,
    modelGeometry,
    imagePyramid,
    scorePose,
    fitCalibration,
    refineCalibration,
    motionStability,
    gravityOrientation,
    cameraIntrinsics,
  });
});
