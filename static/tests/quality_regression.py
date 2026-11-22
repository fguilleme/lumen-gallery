"""Read-only Chromium quality review regression against a real gallery.

Run after an explicit completed quality analysis:
    uv run --no-project --with playwright python static/tests/quality_regression.py

LUMEN_BASE_URL may target an isolated loopback fixture deployment instead.
This script does not start analysis, change ratings or schedule trash.
Screenshots and reports remain in ignored qa/results/quality.
"""
import json
import os
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

PROJECT=Path(__file__).resolve().parents[2]
BASE=os.environ.get('LUMEN_BASE_URL','https://arcturus.tail38ed6c.ts.net:9443').rstrip('/')
OUT=PROJECT/'qa/results/quality'
OUT.mkdir(parents=True,exist_ok=True)

def api(params):
    with urlopen(BASE+'/api/photos?'+urlencode(params),timeout=60) as response:
        return json.load(response)

def members(group,sensitivity='high'):
    result=[]
    while True:
        page=api({'similarity':'quality','quality_sensitivity':sensitivity,'similarity_group':group,'offset':len(result),'limit':200})
        result+=page['items']
        if len(result)>=page['total']:
            assert len(result)==page['total']
            return result
        assert page['items'],'Incomplete group pagination'

with urlopen(BASE+'/api/quality/status') as response:
    status=json.load(response)
assert not status['running'] and status['analyzed']>0,status
stacks=api({'similarity':'quality','quality_sensitivity':'high','similarity_view':'stacks','limit':200})
assert stacks['items'],stacks
sets={entry['similarity_group']:{row['id'] for row in members(entry['similarity_group'])} for entry in stacks['items']}
assert stacks['media_total']==len(set().union(*sets.values()))
assert all(len(sets[entry['similarity_group']])==entry['similarity_size'] for entry in stacks['items'])
assert all(row['media_type']=='photo' and row.get('quality_flags') for token in sets for row in members(token))
report=[]
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    for width in (320,390,1440):
        context=browser.new_context(viewport={'width':width,'height':1000},has_touch=width<500,is_mobile=width<500)
        page=context.new_page()
        errors=[]
        writes=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('request',lambda request:writes.append((request.method,request.url)) if request.method in ('POST','PATCH','DELETE') else None)
        page.goto(BASE+'/?similarity=quality&quality_sensitivity=high')
        page.wait_for_selector('#app-view:not([hidden])')
        page.wait_for_selector('.stack-card')
        assert page.input_value('#similarity-select')=='quality'
        assert page.input_value('#quality-sensitivity')=='high'
        assert page.locator('#quality-notice').is_visible()
        assert page.locator('.stack-card').count()==stacks['total']
        for entry in stacks['items']:
            token=entry['similarity_group']
            stack=page.locator(f'.stack-card[data-similarity-group="{token}"]')
            assert stack.get_attribute('data-stack-size')==str(entry['similarity_size'])
            stack.locator('.stack-card__open').click(position={'x':18,'y':18})
            page.wait_for_selector('#group-navigation:not([hidden])')
            page.wait_for_function('(count)=>document.querySelectorAll(".photo-card:not(.stack-card)").length===count',arg=len(sets[token]),timeout=60000)
            actual=page.locator('.photo-card:not(.stack-card)').evaluate_all('cards=>cards.map(card=>Number(card.dataset.photoId))')
            assert set(actual)==sets[token],(token,len(actual),len(sets[token]))
            page.wait_for_function('''()=>{const image=document.querySelector('.photo-card__image');const card=document.querySelector('.photo-card');return image && image.naturalWidth>0 && Number(getComputedStyle(card).opacity)>.99}''',timeout=60000)
            page.locator('.photo-card__open').first.click(position={'x':18,'y':18})
            page.wait_for_function('''()=>{const image=document.querySelector('#lightbox-image');return !document.querySelector('#lightbox').hidden && image.naturalWidth>0 && !image.hidden}''',timeout=60000)
            page.keyboard.press('Escape')
            page.locator('#group-back').click()
            page.wait_for_selector('.stack-card')
            assert page.locator('.stack-card').count()==stacks['total']
        with page.expect_response(lambda response:'/api/photos?' in response.url and 'similarity=quality' in response.url and 'quality_sensitivity=low' in response.url and 'similarity_view=stacks' in response.url):
            page.select_option('#quality-sensitivity','low')
        low=api({'similarity':'quality','quality_sensitivity':'low','similarity_view':'stacks','limit':200})
        page.wait_for_function('(count)=>{const grid=document.querySelector("#gallery-grid");return !grid.hidden && !grid.hasAttribute("aria-busy") && grid.querySelectorAll(".stack-card").length===count}',arg=low['total'])
        with page.expect_response(lambda response:'/api/photos?' in response.url and 'similarity=quality' in response.url and 'quality_sensitivity=high' in response.url and 'similarity_view=stacks' in response.url):
            page.select_option('#quality-sensitivity','high')
        page.wait_for_function('(expected)=>{const grid=document.querySelector("#gallery-grid");return !grid.hidden && !grid.hasAttribute("aria-busy") && grid.querySelectorAll(".stack-card").length===expected.length && expected.every(item=>grid.querySelector(`[data-similarity-group="${item.token}"]`)?.dataset.stackSize===String(item.size))}',arg=[{'token':entry['similarity_group'],'size':entry['similarity_size']} for entry in stacks['items']])
        page.wait_for_function('''()=>[...document.querySelectorAll('.stack-card img')].every(image=>image.complete && image.naturalWidth>0) && [...document.querySelectorAll('.stack-card')].every(card=>Number(getComputedStyle(card).opacity)>.99)''',timeout=60000)
        overflow=page.evaluate('({width:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth})')
        assert overflow['width']==overflow['scroll'],overflow
        assert not errors,errors
        assert not writes,('Read-only navigation must not launch analysis or change notes',writes)
        page.screenshot(path=str(OUT/f'quality-{width}.png'),animations='disabled')
        report.append({'width':width,'stacks':stacks['total'],'unique_candidates':stacks['media_total'],'group_members_verified':{key:len(value) for key,value in sets.items()},'overflow':overflow,'errors':errors,'writes':writes})
        context.close()
    browser.close()
(OUT/'browser-report.json').write_text(json.dumps(report,indent=2))
print(json.dumps(report,indent=2))
