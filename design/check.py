from playwright.sync_api import sync_playwright
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
from threading import Thread
from functools import partial
s=ThreadingHTTPServer(('127.0.0.1',0),partial(SimpleHTTPRequestHandler,directory='storybook-static'))
Thread(target=s.serve_forever,daemon=True).start()
with sync_playwright() as w:
 b=w.chromium.launch()
 p=b.new_page(viewport={'width':390,'height':844})
 p.set_default_timeout(9000)
 p.on('console',lambda m:print(m.text[:300]) if m.type=='error' else None)
 p.on('pageerror',lambda e: print(e))
 for mode in ['default','active']:
  p.goto(f'http://127.0.0.1:{s.server_port}/iframe.html?id=studio--{mode}&viewMode=story')
  switch=p.get_by_role('switch')
  switch.wait_for()
  assert switch.is_checked()==(mode=='active')
  p.get_by_label('المساعدة').click()
  p.get_by_text('التفعيل للمحادثة الحالية فقط').wait_for()
  p.keyboard.press('Escape')
  if mode=='default':switch.click()
  try:
   assert switch.is_checked()
   p.get_by_text('أداة للتصميم والاختبار').wait_for()
  except Exception:
   print(p.locator('body').inner_text()[:700])
   raise
  p.get_by_role('button',name='حفظ المعاينة').click()
  p.get_by_text('تم حفظ المعاينة').wait_for()
  p.screenshot(path=mode+'.png')
 b.close()
s.shutdown()
