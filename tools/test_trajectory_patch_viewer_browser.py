"""Headless interaction checks for the zoomable/fullscreen patch inspector."""
import argparse,json,os
from pathlib import Path
from playwright.sync_api import sync_playwright

def main():
 p=argparse.ArgumentParser();p.add_argument('--url',default='http://127.0.0.1:8889/combined-ball-analysis-20261118/#fast4ms/frame-000797');p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True);errors=[];checks=[]
 with sync_playwright() as runner:
  browser=runner.chromium.launch(executable_path='/usr/bin/google-chrome',headless=True,args=['--no-sandbox']);page=browser.new_page(viewport={'width':1500,'height':1000});page.on('pageerror',lambda e:errors.append(str(e)));page.goto(a.url,wait_until='networkidle')
  def ready():page.wait_for_function("window.patchInspector&&document.getElementById('predicted').complete&&document.getElementById('predicted').naturalWidth>0")
  def state():return page.evaluate('patchInspector.getState()')
  ready();assert state()['zoom']==3;page.locator('canvas[data-patch=observed]').click();page.wait_for_function('patchInspector.getState().open');checks.append('default ball zoom and click to expand')
  page.locator('#patchNext').click();page.wait_for_load_state('networkidle');ready();assert state()['frame']==798;page.locator('#modalZoom').fill('4');page.locator('#modalZoom').dispatch_event('input');assert state()['zoom']==4;checks.append('next frame and synchronized zoom');page.screenshot(path=str(a.output/'fullscreen-grid.png'))
  page.locator('#patchView').select_option('wipe');page.wait_for_timeout(50);assert page.locator('#patchWipe').is_visible();page.locator('#wipeSlider').fill('30');page.locator('#wipeSlider').dispatch_event('input');page.screenshot(path=str(a.output/'comparison-slider.png'));checks.append('observed/model full-view wipe slider')
  page.locator('#closePatches').click();page.wait_for_function("!patchInspector.getState().open&&!document.getElementById('patchGrid').hidden");assert page.locator('canvas[data-patch=observed]').is_visible();checks.append('closing comparison restores inline panel')
  page.locator('#expandPatches').click();page.locator('#patchView').select_option('residual');assert page.locator('canvas[data-patch=residual]').is_visible();assert not page.locator('canvas[data-patch=observed]').is_visible();page.locator('canvas[data-patch=residual]').click();page.keyboard.press('ArrowLeft');page.wait_for_load_state('networkidle');assert state()['frame']==797;checks.append('single residual view and keyboard frame navigation')
  page.keyboard.press('Escape');page.wait_for_function('!patchInspector.getState().open');assert page.locator('canvas[data-patch=observed]').is_visible();page.locator('#expandPatches').click();page.locator('#patchFrameSlider').fill('30');page.locator('#patchFrameSlider').dispatch_event('input');page.wait_for_load_state('networkidle');assert state()['frame']==812;checks.append('Escape and full-width frame slider')
  page.locator('#modalAppearance').select_option('baseline');page.wait_for_load_state('networkidle');assert page.evaluate('trajectoryInspector.getState().appearance')=='baseline';page.locator('#modalDataset').select_option('1');page.wait_for_load_state('networkidle');assert page.evaluate('trajectoryInspector.getState().dataset')=='slow1ms';checks.append('fullscreen shot/model selection')
  # Aspect preservation: destination pixel scale must be equal on both axes.
  assert page.evaluate("(()=>{const c=document.querySelector('canvas[data-patch=observed]'),p=patchInspector.getState().crop;return Math.abs(c.width/c.height-p.w/p.h)<.02})()")
  page.set_viewport_size({'width':390,'height':844});page.wait_for_timeout(100);assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1');page.screenshot(path=str(a.output/'mobile.png'));checks.append('aspect-preserving crops and mobile viewport');assert not errors,errors;browser.close()
 (a.output/'checks.json').write_text(json.dumps({'passed':True,'checks':checks,'pageErrors':errors},indent=2)+'\n');print(json.dumps(checks))
if __name__=='__main__':main()
