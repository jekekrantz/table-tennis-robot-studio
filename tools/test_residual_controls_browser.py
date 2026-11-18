"""Visual aspect-ratio and cached residual/KPI controls integration checks."""
import argparse,json,os
from pathlib import Path
from playwright.sync_api import sync_playwright

def main():
 p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True);errors=[];checks=[]
 with sync_playwright() as runner:
  b=runner.chromium.launch(executable_path='/usr/bin/google-chrome',headless=True,args=['--no-sandbox']);page=b.new_page(viewport={'width':1500,'height':1000});page.on('pageerror',lambda e:errors.append(str(e)));page.goto('http://127.0.0.1:8889/combined-ball-analysis-20261118/#fast4ms/frame-000797',wait_until='networkidle');page.wait_for_function("residualInspector.getState().loadedFrame==='fast4ms:797'")
  def state():return page.evaluate('residualInspector.getState()')
  original=state()['score']['after']['sumAbsY'];page.locator('#frameRangeHome').click();assert state()['rangeMode']=='frame';assert state()['score']['after']['sumAbsY']==original;page.locator('#allRangeHome').click();shared=state()['range'];assert state()['rangeMode']=='all';page.locator('#next').click();page.wait_for_load_state('networkidle');page.wait_for_function("residualInspector.getState().loadedFrame==='fast4ms:798'");assert state()['range']==shared;checks.append('contrast independent of numeric KPI; global auto range stable across frames')
  page.locator('#marginHome').select_option('0');assert state()['margin']==0;small=state()['score']['pixels'];page.locator('#marginHome').select_option('24');assert state()['score']['pixels']>small;assert 'margin 24px' in page.locator('#residualHomeScore').inner_text();checks.append('margin updates pixels, main scores and explicit KPI label')
  page.locator('.residual-controls details summary').click();page.locator('#residualCohort').select_option('completeCommon');page.locator('#marginPlotMetric').select_option('sumAbsY');page.locator('#residualCohort').select_option('all');checks.append('cohort and margin-plot metric controls')
  page.locator('#expandPatches').click();assert 'margin 24px' in page.locator('#residualModalScore').inner_text();page.locator('#marginModal').select_option('4');assert page.locator('#marginHome').input_value()=='4';page.locator('#resetRangeModal').click();assert state()['range']==60;page.screenshot(path=str(a.output/'controls-fullscreen.png'));checks.append('fullscreen margin/range/KPI synchronized')
  page.locator('#closePatches').click();page.wait_for_function('!patchInspector.getState().open');page.locator('#outlineHome').uncheck()
  # Inject a known circular target only into the test browser's observed image.
  # Measure rendered green pixels, not just the canvas backing aspect ratio.
  page.evaluate('''() => {const s=trajectoryInspector.getState(),d=JSON.parse(document.getElementById('context-data').textContent).datasets.find(d=>d.name===s.dataset),raw=d.frames.find(f=>f.frame===s.frame),f=s.appearance==='disk'?{...raw,...raw.finiteDisk}:raw,c=document.createElement('canvas');c.width=f.roi[2]-f.roi[0];c.height=f.roi[3]-f.roi[1];const ctx=c.getContext('2d');ctx.fillStyle='black';ctx.fillRect(0,0,c.width,c.height);ctx.fillStyle='#00ff00';ctx.beginPath();ctx.arc(Math.round(f.displayCenterPx[0]-f.roi[0]),Math.round(f.displayCenterPx[1]-f.roi[1]),5,0,Math.PI*2);ctx.fill();document.getElementById('observed').src=c.toDataURL()+'#'+s.path;}''');page.wait_for_function("document.getElementById('observed').complete");page.wait_for_timeout(50)
  aspect=[]
  def measure():
   return page.evaluate('''() => {const c=document.querySelector('canvas[data-patch=observed]'),r=c.getBoundingClientRect(),d=c.getContext('2d').getImageData(0,0,c.width,c.height).data;let x0=Infinity,y0=Infinity,x1=-1,y1=-1;for(let y=0;y<c.height;y++)for(let x=0;x<c.width;x++){let j=4*(y*c.width+x);if(d[j]<30&&d[j+1]>220&&d[j+2]<30){x0=Math.min(x0,x);x1=Math.max(x1,x);y0=Math.min(y0,y);y1=Math.max(y1,y)}}return ((x1-x0+1)*r.width/c.width)/((y1-y0+1)*r.height/c.height);}''')
  for modal in [False,True]:
   if modal:page.locator('#expandPatches').click()
   for zoom in [1,1.5,3,5]:
    page.evaluate(f'patchInspector.setZoom({zoom})');page.wait_for_timeout(60);ratio=measure();assert abs(ratio-1)<.09,(modal,zoom,ratio);aspect.append({'modal':modal,'zoom':zoom,'renderedCircleRatio':ratio})
  checks.append('synthetic circle stays round at zoom1/1.5/3/5 inline and fullscreen')
  page.locator('#patchView').select_option('wipe');page.locator('#closePatches').click();page.wait_for_function("!patchInspector.getState().open&&!document.getElementById('patchGrid').hidden");checks.append('closing wipe restores inline images')
  page.set_viewport_size({'width':390,'height':844});page.locator('#expandPatches').click();page.wait_for_timeout(100);assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1');assert page.locator('#patchModalBody').bounding_box()['height']>180;page.screenshot(path=str(a.output/'controls-mobile.png'));checks.append('mobile modal has visible images and no overflow');assert not errors,errors;b.close()
 (a.output/'checks.json').write_text(json.dumps({'passed':True,'checks':checks,'aspectChecks':aspect,'pageErrors':errors},indent=2)+'\n');print(json.dumps(checks))
if __name__=='__main__':os.nice(10);os.sched_setaffinity(0,set(sorted(os.sched_getaffinity(0))[:8]));main()
