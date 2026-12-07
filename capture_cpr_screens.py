"""Capture the CPR trainer in TEST_MODE at a 1521 x 730 browser viewport.
Run while main.py is running locally. Does not modify main.py.
"""
from pathlib import Path
from datetime import datetime
import json
import re
import shutil
import time
from playwright.sync_api import sync_playwright

URL = 'http://localhost:8080'
WIDTH, HEIGHT = 1521, 730


def main():
    output = Path.cwd() / ('cpr_layout_capture_' + datetime.now().strftime('%Y%m%d_%H%M%S'))
    output.mkdir()
    report = []
    seen = set()
    errors = []
    with sync_playwright() as p:
        browser = None
        for options in ({'channel': 'msedge'}, {'channel': 'chrome'}, {}):
            try:
                browser = p.chromium.launch(headless=True, **options)
                break
            except Exception:
                continue
        if browser is None:
            raise RuntimeError('No supported browser found. Run: python -m playwright install chromium')
        page = browser.new_page(viewport={'width': WIDTH, 'height': HEIGHT}, device_scale_factor=1)
        page.on('pageerror', lambda error: errors.append(str(error)))
        def save(tag=''):
            data = page.evaluate('''() => {
                const card = document.querySelector('.screen-card');
                if (!card) return null;
                const text = s => (card.querySelector(s)?.innerText || '').trim();
                const rect = e => {const r=e.getBoundingClientRect(); return {x:Math.round(r.x),y:Math.round(r.y),width:Math.round(r.width),height:Math.round(r.height),bottom:Math.round(r.bottom)};};
                return {screen: [...card.classList].filter(c => c.startsWith('screen-') || c.startsWith('training-step-')).join(' '), heading:text('.pulse-error-heading, .heading, .summary-heading'), correction:text('.subhead'), review:text('.review-counter'), aed_status:text('.aed-pad-status'), viewport:[innerWidth,innerHeight], document:[document.documentElement.scrollWidth,document.documentElement.scrollHeight], card:rect(card), media:[...card.querySelectorAll('.training-video,.training-image,.review-media,.aed-video,.video-placeholder')].map(rect), controls:[...card.querySelectorAll('button')].filter(e=>e.getBoundingClientRect().height>0).map(e=>({label:e.innerText, ...rect(e)}))};
            }''')
            if not data:
                return
            key = (data['screen'], data['heading'], data['review'], data['aed_status'], tag)
            if key in seen:
                return
            seen.add(key)
            name = re.sub(r'[^a-zA-Z0-9]+', '_', '_'.join(filter(None,[data['heading'],data['review'],data['aed_status'],tag]))).strip('_')[:110] or 'screen'
            stem = f'{len(report)+1:02d}_{name}'
            page.screenshot(path=output / (stem+'.png'), timeout=6000)
            if data['document'][1] > HEIGHT+2 or data['document'][0] > WIDTH+2:
                page.screenshot(path=output / (stem+'_full.png'), full_page=True, timeout=6000)
            report.append(dict(data, screenshot=stem+'.png', tag=tag))
            print('Captured:', stem, 'document:', data['document'], flush=True)
        def button(name):
            return page.get_by_role('button', name=name, exact=False).first
        try:
            page.goto(URL, wait_until='domcontentloaded', timeout=15000)
            page.get_by_text('Ready to Start', exact=True).wait_for(timeout=20000)
            if not page.get_by_text('TEST MODE', exact=True).first.is_visible():
                raise RuntimeError('Enable TEST_MODE = True in main.py before running this script.')
            page.wait_for_timeout(700)
            save()
            page.locator('.torso-select .q-field__control').click()
            page.get_by_text('Small torso (without foam)', exact=True).last.click()
            button('Start training').click(timeout=10000)
            page.get_by_text('Check for Responsiveness', exact=True).wait_for(timeout=10000)
            page.wait_for_timeout(800)
            save()
            diag = page.get_by_text('Sensor diagnostics (live)', exact=True).first
            if diag.is_visible():
                diag.click()
                page.wait_for_timeout(500)
                save('diagnostics_open')
                diag.click()
                page.wait_for_timeout(400)
            page.keyboard.press('Escape')
            page.get_by_text('Paused', exact=True).wait_for(timeout=5000)
            page.wait_for_timeout(400)
            save()
            button('Resume training').click()
            deadline = time.monotonic() + 300
            reviewed = 0
            while time.monotonic() < deadline:
                page.wait_for_timeout(400)
                save()
                if button('Pads placed — Continue').is_visible() and button('Pads placed — Continue').is_enabled():
                    button('Pads placed — Continue').click()
                elif button('AED Advises a Shock').is_visible():
                    button('AED Advises a Shock').click()
                elif button('Shock Delivered — Begin CPR').is_visible():
                    button('Shock Delivered — Begin CPR').click()
                elif page.locator('.screen-review').count():
                    reviewed += 1
                    next_button = button('Next Mistake')
                    if not next_button.is_visible():
                        next_button = button('Return to Summary')
                    if next_button.is_visible():
                        if reviewed % 2:
                            page.keyboard.press('Enter')
                        else:
                            next_button.click()
                elif page.locator('.screen-summary').count():
                    if reviewed:
                        print('Returned to summary after review.')
                        break
                    if button('Mistake Review').is_enabled():
                        button('Mistake Review').click()
                    else:
                        break
            else:
                errors.append('Capture time limit reached before completing review.')
        except Exception as error:
            errors.append(str(error))
            print('Capture stopped:', error)
            try:
                page.screenshot(path=output/'last_screen.png', timeout=3000)
            except Exception:
                pass
        finally:
            (output/'layout_report.json').write_text(json.dumps({'screens':report,'errors':errors},indent=2),encoding='utf-8')
            browser.close()
    archive = shutil.make_archive(str(output), 'zip', root_dir=output)
    print('\nUpload this ZIP to ChatGPT:', archive)


if __name__ == '__main__':
    main()
