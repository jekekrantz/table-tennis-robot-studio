#!/usr/bin/env python3
"""Headless interaction smoke test; optional dependency: pip install playwright."""
import argparse,json
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    p=argparse.ArgumentParser();p.add_argument('--url',default='http://127.0.0.1:8885/#fast4ms/frame-000832');p.add_argument('--browser',default='/usr/bin/google-chrome');p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    errors=[];checks=[]
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(executable_path=a.browser,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        page=browser.new_page(viewport={'width':1500,'height':1050},device_scale_factor=1)
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.goto(a.url,wait_until='networkidle')
        def state():return page.evaluate('window.trajectoryInspector.getState()')
        def ready():
            page.wait_for_function('''() => {const s=window.trajectoryInspector.getState();return s.backgroundFrame===s.dataset+':'+s.frame && ['observed','predicted','foreground','residual'].every(id=>{let e=document.getElementById(id);return e.complete&&e.naturalWidth>0&&e.src.includes(s.path)})}''')
        ready();assert state()['frame']==832;checks.append('source-image/patch/residual synchronized at URL frame')
        old=state()['index'];page.locator('#next').click();ready();assert state()['index']==old+1;checks.append('Next updates all panels')
        page.keyboard.press('ArrowLeft');ready();assert state()['index']==old;checks.append('arrow-key navigation')
        def canvas_point(canvas,method,index):
            point=page.evaluate(f'window.trajectoryInspector.{method}({index})');box=page.locator('#'+canvas).bounding_box()
            size=page.locator('#'+canvas).evaluate('(e)=>[e.width,e.height]')
            return box['x']+point[0]/size[0]*box['width'],box['y']+point[1]/size[1]*box['height']
        x,y=canvas_point('scene','scenePoint',20);page.mouse.click(x,y);ready();assert abs(state()['index']-20)<=1;checks.append('click image trajectory selects frame')
        x,y=canvas_point('scene','scenePoint',20);page.mouse.move(x,y);page.mouse.down()
        for i in range(21,41):
            x,y=canvas_point('scene','scenePoint',i);page.mouse.move(x,y);page.wait_for_timeout(18)
        page.mouse.up();ready();assert abs(state()['index']-40)<=1;checks.append('drag image trajectory scrubs linked patches')
        page.locator('#world').scroll_into_view_if_needed();x,y=canvas_point('world','worldPoint',30);page.mouse.click(x,y);ready();assert abs(state()['index']-30)<=1;checks.append('click table-relative trajectory')
        x,y=canvas_point('world','worldPoint',30);page.mouse.move(x,y);page.mouse.down()
        for i in range(31,46):
            x,y=canvas_point('world','worldPoint',i);page.mouse.move(x,y);page.wait_for_timeout(18)
        page.mouse.up();ready();assert abs(state()['index']-45)<=1;checks.append('drag table-relative trajectory')
        page.locator('#timeline').scroll_into_view_if_needed();box=page.locator('#timeline').bounding_box();page.mouse.click(box['x']+box['width']*.75,box['y']+box['height']*.5);ready();assert state()['index']>40;checks.append('timeline scrubbing')
        page.locator('#metric').select_option('ratioToNoise');assert state()['metric']=='ratioToNoise';page.locator('#worst').click();ready()
        expected=page.evaluate('''() => {let d=JSON.parse(document.getElementById('context-data').textContent).datasets.find(d=>d.name===window.trajectoryInspector.getState().dataset);return d.frames.reduce((a,b)=>a.ratioToNoise>b.ratioToNoise?a:b).frame}''')
        assert state()['frame']==expected;checks.append('worst-frame ranking follows selected metric')
        page.locator('#residualStage').select_option('before');ready();assert 'residual-before.png' in page.locator('#residual').get_attribute('src');checks.append('before/after residual switching')
        option=page.locator('#dataset option').evaluate_all('(options)=>options.find(o=>o.textContent.startsWith("slow1ms")).value')
        page.locator('#dataset').select_option(option);ready();assert state()['dataset']=='slow1ms';checks.append('shot switching preserves source context')
        page.locator('#scrubber').evaluate('(e)=>{e.value=45;e.dispatchEvent(new Event("input",{bubbles:true}))}');ready();assert state()['index']==45;checks.append('frame slider')
        page.evaluate('window.trajectoryInspector.selectDataset(0);window.trajectoryInspector.selectFrame(50)');ready();page.locator('#residualStage').select_option('after');page.locator('#metric').select_option('sumAbsY');ready()
        if page.locator('#appearance option[value="disk"]').is_enabled():
            before=state();source=page.locator('#observed').get_attribute('src')
            candidate=page.evaluate('''() => {let s=window.trajectoryInspector.getState();return JSON.parse(document.getElementById('context-data').textContent).datasets.find(d=>d.name===s.dataset).frames.find(f=>f.frame===s.frame).finiteDisk}''')
            page.locator('#appearance').select_option('disk');ready()
            assert state()['appearance']=='disk' and state()['frame']==before['frame']
            assert page.locator('#observed').get_attribute('src')==source
            assert candidate['predictedFile'] in page.locator('#predicted').get_attribute('src')
            assert candidate['residualAfterFile'] in page.locator('#residual').get_attribute('src')
            page.locator('#residualStage').select_option('before');ready()
            assert candidate['residualBeforeFile'] in page.locator('#residual').get_attribute('src')
            page.locator('#residualStage').select_option('after');ready()
            checks.append('appearance candidate preserves source/frame and switches predictions/residuals')
        if page.locator('#pyramidPanel').count():
            page.locator('#pyramidPanel summary').click()
            page.wait_for_function("['halfPyramid','fullPyramid'].every(id=>{let i=document.getElementById(id);return i.complete&&i.naturalWidth>0})")
            checks.append('both direct-alignment pyramid panels load')
            assert page.locator('#shapeInfo').inner_text().startswith('Axis factors')
            checks.append('fitted shape metadata shown')
        page.screenshot(path=str(a.output/'desktop.png'),full_page=True)
        page.set_viewport_size({'width':390,'height':844});page.wait_for_timeout(100)
        assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1');checks.append('mobile layout without horizontal overflow')
        page.screenshot(path=str(a.output/'mobile.png'),full_page=True)
        assert not errors,errors
        browser.close()
    result={'checks':checks,'pageErrors':errors,'passed':True};(a.output/'browser-validation.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))


if __name__=='__main__':main()
