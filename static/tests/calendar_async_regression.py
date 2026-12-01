"""Read-only calendar and progressive rendering checks using real delayed responses."""
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from playwright.async_api import async_playwright

BASE=os.environ.get('LUMEN_BASE_URL','https://arcturus.tail38ed6c.ts.net:9443').rstrip('/')
STAGED=os.environ.get('LUMEN_CALENDAR_STAGE')
OUT=Path(__file__).resolve().parents[2]/'qa/results/calendar-async'
OUT.mkdir(parents=True,exist_ok=True)

async def assets(page):
    if not STAGED:return
    stage_dir=Path(STAGED)
    async def serve(route):
        name=urlsplit(route.request.url).path.split('/')[-1]
        source=stage_dir/name
        if source.is_file():
            await route.fulfill(path=source,content_type='text/html' if name.endswith('.html') else 'text/css' if name.endswith('.css') else 'text/javascript')
        else:await route.continue_()
    await page.route('**/static/*',serve)
    async def index(route):
        await route.fulfill(path=stage_dir/'index.html',content_type='text/html')
    await page.route(BASE+'/',index)
    await page.route(BASE+'/?*',index)

async def calendar_case(browser,width):
    page=await browser.new_page(viewport={'width':width,'height':844},is_mobile=True,has_touch=True)
    await assets(page)
    errors=[]
    page.on('pageerror',lambda error:errors.append(str(error)))
    await page.goto(BASE)
    trigger=page.locator('#day-current')
    await trigger.wait_for(state='visible')
    assert await trigger.evaluate('element=>element.tagName==="BUTTON"'),'Date must open the LUMEN calendar, not a native input'
    await page.wait_for_function('!document.querySelector("#day-current").disabled')
    requests=[]
    page.on('request',lambda request:requests.append(request.url) if '/api/photos?' in request.url or request.is_navigation_request() else None)
    await trigger.click()
    calendar=page.locator('#capture-calendar')
    await calendar.wait_for(state='visible')
    candidates=calendar.locator('button[data-day]:not([disabled])')
    assert await candidates.count()>0
    target=candidates.last
    selected=await target.get_attribute('data-day')
    assert selected
    assert await target.evaluate('element=>Number(getComputedStyle(element).fontWeight)>=700'),'Photo days must be bold'
    await target.click()
    assert await target.get_attribute('aria-pressed')=='true'
    assert not requests,('Draft selection must not reload the catalogue',requests)
    async with page.expect_response(lambda response:'/api/photos?' in response.url and ('capture_day='+selected) in response.url) as received:
        await page.locator('#capture-calendar-apply').click()
    payload=await (await received.value).json()
    assert payload['items'] and all(row['date'][:10]==selected for row in payload['items'])
    await calendar.wait_for(state='hidden')
    assert parse_qs(urlsplit(page.url).query).get('capture_day')==[selected]
    # Cancelling a newly chosen date must leave the applied day unchanged.
    count=len(requests)
    await trigger.click()
    await calendar.wait_for(state='visible')
    await page.locator('#capture-calendar-cancel').click()
    assert len(requests)==count
    bounds=await page.evaluate('({width:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth})')
    assert bounds['width']==bounds['scroll'],bounds
    assert not errors,errors
    await trigger.click()
    await calendar.wait_for(state='visible')
    await page.screenshot(path=str(OUT/f'calendar-{width}.png'))
    await page.close()
    return {'width':width,'selected':selected,'draft_requests':0,'ok_requests':count,'overflow':bounds,'errors':errors}

async def progressive_case(browser):
    page=await browser.new_page(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
    await assets(page)
    blocked=asyncio.Event()
    release=asyncio.Event()
    async def hold_later_pages(route):
        query=parse_qs(urlsplit(route.request.url).query)
        if query.get('similarity_group')==['quality:blur'] and int(query.get('offset',['0'])[0])>0:
            blocked.set()
            await release.wait()
        await route.continue_()
    await page.route('**/api/photos?*',hold_later_pages)
    await page.goto(BASE+'/?similarity=quality&quality_sensitivity=high')
    first_response=await page.request.get(BASE+'/api/photos?similarity=quality&quality_sensitivity=high&similarity_group=quality%3Ablur&sort=date_desc&limit=4')
    first_payload=await first_response.json()
    expected_total=first_payload['total']
    # The first three group entries may already be decoded as pile covers.
    first_item=first_payload['items'][-1]
    image_pending=asyncio.Event()
    image_release=asyncio.Event()
    async def hold_first_image(route):
        image_pending.set()
        await image_release.wait()
        await route.continue_()
    await page.route(BASE+urlsplit(first_item['thumb_url']).path+'*',hold_first_image)
    await page.locator('.stack-card[data-similarity-group="quality:blur"] .stack-card__open').click(position={'x':20,'y':20})
    await asyncio.wait_for(blocked.wait(),timeout=60)
    try:
        # The second real page remains withheld, so waiting for it is a deadlock.
        await page.wait_for_function('document.querySelectorAll("#gallery-grid .photo-card").length>0 && !document.querySelector("#gallery-grid").hidden',timeout=10000)
        count=await page.locator('#gallery-grid .photo-card').count()
        assert 0<count<expected_total,count
        await page.locator('#day-current').click()
        await page.locator('#capture-calendar').wait_for(state='visible',timeout=10000)
        await page.locator('#capture-calendar-cancel').click()
        await asyncio.wait_for(image_pending.wait(),timeout=30)
        await page.wait_for_function('[...document.querySelectorAll("#gallery-grid img")].some(image=>image.complete && image.naturalWidth>0)',timeout=30000)
        assert not image_release.is_set(), 'Other images and controls must work while one thumbnail is withheld'
        await page.locator('#gallery-grid .photo-card__open').first.click(position={'x':20,'y':20})
        await page.locator('#lightbox').wait_for(state='visible')
        viewer_title=await page.locator('#lightbox-title').inner_text()
    finally:
        image_release.set()
        release.set()
    await page.wait_for_function('(total)=>document.querySelectorAll("#gallery-grid .photo-card").length===total',arg=expected_total,timeout=120000)
    await page.wait_for_function('(total)=>document.querySelector("#lightbox-position").textContent.endsWith(" / "+total)',arg=expected_total,timeout=5000)
    assert await page.locator('#lightbox-title').inner_text()==viewer_title
    await page.locator('#lightbox-close').click()
    assigned=await page.locator('#gallery-grid img[src]').count()
    assert assigned<=96,assigned
    await page.close()
    return {'first_page_cards_before_remaining_metadata':count,'interactive_while_remaining_pages_pending':True,'other_images_visible_while_one_thumbnail_pending':True,'final_group_members':expected_total,'active_images':assigned}

async def main():
    async with async_playwright() as p:
        browser=await p.chromium.launch()
        calendar=[await calendar_case(browser,width) for width in (320,390)]
        progressive=await progressive_case(browser)
        await browser.close()
    result={'calendar':calendar,'progressive':progressive}
    (OUT/'report.json').write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2))

if __name__=='__main__':asyncio.run(main())
