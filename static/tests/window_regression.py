"""Read-only long-scroll and calendar navigation regression on real media."""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs,urlsplit,urlencode
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[2]
BASE=os.environ.get('LUMEN_BASE_URL','https://arcturus.tail38ed6c.ts.net:9443').rstrip('/')
OUT=ROOT/'qa/results/windowing'
OUT.mkdir(parents=True,exist_ok=True)

def api(path):
    with urlopen(BASE+path,timeout=60) as response:
        return json.load(response)

def wait_window(page):
    page.wait_for_function('''()=>{
        const grid=document.querySelector('#gallery-grid');
        if(!grid || grid.hidden || grid.hasAttribute('aria-busy'))return false;
        const visible=[...grid.querySelectorAll('.photo-card')].filter(card=>{
            const r=card.getBoundingClientRect();return r.top<innerHeight && r.bottom>0;
        });
        return visible.length>0 && visible.every(card=>card.dataset.hydrated==='true') &&
            visible.every(card=>[...card.querySelectorAll('img')].every(image=>image.complete && image.naturalWidth>0));
    }''',timeout=60000)
    page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')

def stats(page):
    return page.evaluate('''()=>{
        const grid=document.querySelector('#gallery-grid');
        const cards=[...grid.querySelectorAll('.photo-card')];
        return {shells:cards.length,hydrated:cards.filter(card=>card.dataset.hydrated==='true').length,
            images:grid.querySelectorAll('img[src]').length,windowStart:grid.dataset.windowStart,windowEnd:grid.dataset.windowEnd,
            decoded:[...grid.querySelectorAll('img')].filter(image=>image.complete && image.naturalWidth>0).length,
            scrollY,documentHeight:document.documentElement.scrollHeight,
            visible:cards.filter(card=>{const r=card.getBoundingClientRect();return r.bottom>0 && r.top<innerHeight}).map(card=>card.dataset.photoId || card.dataset.similarityGroup)};
    }''')

summary=[]
writes=[]
with sync_playwright() as p:
    browser=p.chromium.launch()
    for width in (390,1440):
        context=browser.new_context(viewport={'width':width,'height':1000},is_mobile=width<500,has_touch=width<500)
        page=context.new_page()
        print('Viewport',width,flush=True)
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('request',lambda request:writes.append((request.method,request.url)) if request.method in ('POST','PATCH','DELETE') else None)
        page.goto(BASE+'/?similarity=quality&quality_sensitivity=high')
        stack=page.locator('.stack-card[data-similarity-group="quality:blur"] .stack-card__open')
        stack.wait_for()
        stack.click(position={'x':20,'y':20})
        page.wait_for_selector('#group-navigation:not([hidden])')
        total=api('/api/photos?similarity=quality&quality_sensitivity=high&similarity_group=quality%3Ablur&limit=1')['total']
        page.wait_for_function('(total)=>document.querySelectorAll("#gallery-grid .photo-card").length===total',arg=total,timeout=60000)
        wait_window(page)
        old_image=page.locator('#gallery-grid img[src]').first.element_handle()
        initial=stats(page)
        client=context.new_cdp_session(page)
        client.send('Performance.enable')
        samples=[]
        for fraction in (0,.15,.3,.45,.6,.75,.9,.45,.05):
            print("Scroll",fraction,flush=True)
            page.evaluate('(fraction)=>scrollTo(0,(document.documentElement.scrollHeight-innerHeight)*fraction)',fraction)
            wait_window(page)
            sample=stats(page)
            if fraction>0:
                nav=page.locator('#day-navigation').bounding_box()
                assert nav and nav['y']>=-1 and nav['y']+nav['height']<=1001,('Day navigation must remain reachable while scrolling',nav)
            sample['fraction']=fraction
            assert sample['hydrated']<=96,sample
            assert sample['images']<=96,sample
            assert sample['shells']==total,sample
            metrics={entry['name']:entry['value'] for entry in client.send('Performance.getMetrics')['metrics']}
            sample.update({key:metrics.get(key) for key in ('Nodes','JSHeapUsedSize','LayoutCount')})
            samples.append(sample)
            if fraction==.9:
                assert old_image.evaluate('image=>!image.hasAttribute("src") && !image.hasAttribute("srcset")'),'Evicted image retains its source'
        # Same footprint when an offscreen placeholder is hydrated again.
        heights=[sample['documentHeight'] for sample in samples]
        assert max(heights)-min(heights)<max(1000,initial['documentHeight']*.025),heights
        page.evaluate('scrollTo(0,0)')
        page.locator('#group-back').click()
        page.wait_for_selector('.stack-card')
        page.select_option('#similarity-select','')
        page.wait_for_selector('#gallery-grid .photo-card:not(.stack-card)')
        wait_window(page)
        print("Day navigation",flush=True)
        days=api('/api/photo-days')['days']
        assert len(days)>2
        # Navigation from the current real visible capture day, with other filters unchanged.
        page.evaluate('scrollTo(0,document.documentElement.scrollHeight-innerHeight-150)')
        wait_window(page)
        with page.expect_response(lambda response:'/api/photos?' in response.url and 'capture_day=' in response.url) as next_response:
            page.locator('#day-previous').click()
        next_url=next_response.value.url
        parsed=parse_qs(urlsplit(next_url).query)
        selected_day=parsed['capture_day'][0]
        filtered=next_response.value.json()
        assert filtered['items'] and all(row['date'][:10]==selected_day for row in filtered['items'])
        wait_window(page)
        with page.expect_response(lambda response:'/api/photos?' in response.url and 'capture_day=' in response.url) as following_response:
            page.locator('#day-next').click()
        following=parse_qs(urlsplit(following_response.value.url).query)['capture_day'][0]
        assert following>selected_day,(selected_day,following)
        wait_window(page)
        with page.expect_response(lambda response:'/api/photos?' in response.url and 'capture_day=' not in response.url and 'offset=0' in response.url):
            page.locator('#day-clear').click()
        wait_window(page)
        # Existing load-more stays usable without accumulating every heavy card.
        for _ in range(5):
            print("Append",_,flush=True)
            previous_count=page.locator('#gallery-grid .photo-card').count()
            with page.expect_response(lambda response:'/api/photos?' in response.url and 'offset=' in response.url and 'offset=0&' not in response.url):
                page.locator('#load-more').click()
            page.wait_for_function('(previous)=>document.querySelectorAll("#gallery-grid .photo-card").length>previous',arg=previous_count)
        wait_window(page)
        count=stats(page)
        assert count['shells']>=120,count
        assert count['hydrated']<=96 and count['images']<=96,count
        overflow=page.evaluate('({width:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth})')
        assert overflow['width']==overflow['scroll'],overflow
        assert not errors,errors
        page.screenshot(path=str(OUT/f'windowing-{width}.png'),animations='disabled')
        summary.append({'width':width,'group_total':total,'samples':samples,'day_previous':selected_day,'day_next':following,'after_append':count,'overflow':overflow,'errors':errors})
        context.close()
    browser.close()
assert not writes,writes
(OUT/'after-windowing.json').write_text(json.dumps({'browsers':summary,'writes':writes},indent=2))
print(json.dumps({'browsers':summary,'writes':writes},indent=2))
