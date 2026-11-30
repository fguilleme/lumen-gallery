"""Read-only acceptance: touching the day field opens a picker, not navigation."""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import sync_playwright

BASE=os.environ.get('LUMEN_BASE_URL','https://arcturus.tail38ed6c.ts.net:9443').rstrip('/')
OUT=Path(__file__).resolve().parents[2]/'qa/results/date-picker'
OUT.mkdir(parents=True,exist_ok=True)
reports=[]
with sync_playwright() as p:
    browser=p.chromium.launch()
    for width in (320,390):
        page=browser.new_page(viewport={'width':width,'height':844},is_mobile=True,has_touch=True)
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.goto(BASE)
        field=page.locator('#day-current')
        field.wait_for(state='visible')
        assert field.evaluate('element=>element.tagName==="INPUT" && element.type==="date"'),'Day control must be a native date picker'
        page.wait_for_function('document.querySelector("#day-current").value && !document.querySelector("#day-current").disabled')
        previous=page.locator('#day-previous').get_attribute('data-day')
        assert previous
        requests=[]
        page.on('request',lambda request:requests.append(request.url) if '/api/photos?' in request.url or request.is_navigation_request() else None)
        original_url=page.url
        field.click()
        page.keyboard.press('Escape')
        page.wait_for_timeout(250)
        assert not requests,('Touching the date must not reload archive or document',requests)
        assert page.url==original_url
        with page.expect_response(lambda response:'/api/photos?' in response.url and ('capture_day='+previous) in response.url) as selected:
            field.fill(previous)
        payload=selected.value.json()
        assert payload['items'] and all(row['date'][:10]==previous for row in payload['items'])
        page.wait_for_function('(day)=>document.querySelector("#day-current").value===day',arg=previous)
        assert parse_qs(urlsplit(page.url).query).get('capture_day')==[previous]
        dimensions=page.evaluate('({width:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth})')
        assert dimensions['width']==dimensions['scroll'],dimensions
        assert not errors,errors
        reports.append({'width':width,'date':previous,'touch_reload_requests':0,'selection_requests':len(requests),'overflow':dimensions,'errors':errors})
        page.screenshot(path=str(OUT/f'date-picker-{width}.png'))
        page.close()
    browser.close()
(OUT/'report.json').write_text(json.dumps(reports,indent=2))
print(json.dumps(reports,indent=2))
