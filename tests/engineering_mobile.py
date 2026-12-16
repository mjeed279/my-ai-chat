from playwright.sync_api import sync_playwright
import json
with sync_playwright() as w:
 b=w.chromium.launch(args=['--no-sandbox'])
 p=b.new_page(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
 p.set_default_timeout(8000)
 errors=[]; req=[]
 p.on("pageerror",lambda e:errors.append(str(e)))
 def route(r):
  if r.request.url=='https://example.org/':return r.fulfill(path='index.html',content_type='text/html')
  if r.request.url.endswith('/chat'):
   req.append(r.request.post_data_json)
   return r.fulfill(json={'choices':[{'message':{'content':'```json\n{"ok":true}\n```'}}]})
  return r.fulfill(json={'models':[],'authenticated':True},headers={'access-control-allow-origin':'*','access-control-allow-headers':'*'})
 p.route('**/*',route);p.goto('https://example.org/');p.wait_for_timeout(400)
 if p.locator('#closeAccess').is_visible():p.locator('#closeAccess').click()
 print(errors,p.locator('#engOpen').bounding_box())
 click=lambda s:p.locator('#'+s).click()
 click('engOpen');assert p.locator('#engRepo option').count()==35
 assert p.evaluate('eng.scrollWidth-eng.clientWidth')<=1
 click('engOn');p.fill('#engSpec','mobile');p.locator('#eng summary').first.click()
 def attach(name):p.set_input_files('#engFiles',{'name':name,'mimeType':'text/plain','buffer':b'const privateSample=22;'})
 attach('.env');p.wait_for_function('engError.textContent.length>0')
 attach('x.js');p.wait_for_function('engPreview.textContent.includes("privateSample")')
 click('engSave')
 def send():
  p.fill('#prompt','hello');click('send');p.wait_for_timeout(700)
 send()
 print(errors,len(req),p.locator('#status').inner_text())
 assert 'privateSample' in req[-1]['messages'][-1]['content']
 click('engOpen');p.locator('#eng summary').last.click();click('engCheck');print(p.inner_text('#engReport'));assert 'صالح' in p.inner_text('#engReport')
 click('engClose');p.reload();p.wait_for_timeout(400);
 if p.locator('#closeAccess').is_visible():p.locator('#closeAccess').click()
 click('engOpen');assert p.is_checked('#engOn') and p.input_value('#engSpec')=='mobile';click('engClose')
 p.evaluate("document.querySelector('#newChat').click()")
 send();assert len(req)==2 and 'mobile' not in req[-1]['messages'][-1]['content']
 assert not errors,errors
 print('PASS')