from playwright.sync_api import sync_playwright
import json,os
def static(r):
 name=r.request.url.split('?')[0].rsplit('/',1)[-1]
 if name not in ('app.js','app.css','site-inspector.js'):return False
 r.fulfill(path=name,content_type='text/css' if name.endswith('css') else 'application/javascript');return True
with sync_playwright() as w:
 engine=os.environ.get('ENGINE','chromium')
 b=getattr(w,engine).launch()
 p=b.new_page(viewport={'width':320 if engine=='webkit' else 390,'height':844},is_mobile=True,has_touch=True,service_workers='block')
 p.set_default_timeout(8000)
 errors=[]; req=[]
 p.on("pageerror",lambda e:errors.append(str(e)))
 def route(r):
  if static(r):return
  if r.request.url=='https://example.org/':return r.fulfill(path='index.html',content_type='text/html')
  if r.request.url.endswith('/chat'):
   req.append(r.request.post_data_json)
   return r.fulfill(json={'choices':[{'message':{'content':'```json\n{"ok":true}\n```'}}]})
  return r.fulfill(json={'models':[],'authenticated':True},headers={'access-control-allow-origin':'*','access-control-allow-headers':'*'})
 p.route('**/*',route);p.goto('https://example.org/');p.wait_for_timeout(400)
 if p.locator('#closeAccess').is_visible():p.locator('#closeAccess').click()
 print(errors,p.locator('#engOpen').bounding_box())
 click=lambda s:p.locator('#'+s).click()
 click('engOpen');assert p.locator('#engRepo option').count()==50
 assert p.evaluate('eng.scrollWidth-eng.clientWidth')<=1
 click('engOn');p.fill('#engSpec','mobile');p.locator('#eng summary').first.click()
 def attach(name):p.set_input_files('#engFiles',{'name':name,'mimeType':'text/plain','buffer':b'const privateSample=22;'})
 attach('.env');p.wait_for_function('engError.textContent.length>0')
 attach('x.js');p.wait_for_function('engPreview.textContent.includes("privateSample")')
 p.locator('#uiPanel summary').click()
 click('uiOn')
 assert p.locator('#uiTools input:checked').count()==15
 click('uiNone');assert p.locator('#uiTools input:checked').count()==0
 click('uiAll');p.select_option('#uiTone',index=1)
 assert p.evaluate('eng.scrollWidth-eng.clientWidth')<=1
 with p.expect_download() as dl:click('uiExport')
 assert dl.value.suggested_filename.endswith('.svg')
 import xml.etree.ElementTree as ET
 assert ET.parse(dl.value.path()).getroot().attrib['width']=='390'
 click('engSave')
 def send():
  p.fill('#prompt','hello');click('send');p.wait_for_timeout(1000)
 send()
 print(errors,len(req),p.locator('#status').inner_text())
 assert all(x in req[-1]['messages'][-1]['content'] for x in ['#88c5ff','Playwright','Floating UI','Impeccable'])
 assert 'privateSample' in req[-1]['messages'][-1]['content']
 click('engOpen');p.locator('#eng summary').last.click();click('engCheck');print(p.inner_text('#engReport'));assert 'صالح' in p.inner_text('#engReport')
 click('engClose');p.reload();p.wait_for_timeout(400);
 if p.locator('#closeAccess').is_visible():p.locator('#closeAccess').click()
 click('engOpen');assert p.is_checked('#uiOn') and p.is_checked('#engOn') and p.input_value('#engSpec')=='mobile';click('engClose')
 p.evaluate("document.querySelector('#newChat').click()")
 send();assert len(req)==2 and 'Impeccable' not in req[-1]['messages'][-1]['content'] and 'mobile' not in req[-1]['messages'][-1]['content']
 assert not errors,errors

 # Verify 30B setup and selection with a synthetic Colab and no network traffic.
 qid='huihui-qwen3-coder-30b-a3b-abliterated-colab'
 calls=[]
 def qr(r):
  calls.append(r.request.method)
  return r.fulfill(json={'state':'building' if r.request.method=='POST' else 'ready'},headers={'access-control-allow-origin':'*'})
 p.route('**/api/colab/qwen30',qr)
 p.route('**/api/models',lambda r:r.fulfill(json={'models':[{'id':qid,'provider':'colab','label':'Qwen3-Coder 30B'}],'defaultModel':qid},headers={'access-control-allow-origin':'*'}))
 p.evaluate("document.querySelector('#modelShortcut').click()")
 click('refreshModels')
 p.select_option('#textModelSelect',qid)  # Colab models require explicit selection
 p.wait_for_selector('#q30Start')
 click('q30Start')
 p.wait_for_function("document.getElementById('q30State').textContent.includes('جارٍ التجهيز')")
 click('q30Check')
 p.wait_for_function("document.getElementById('q30State').textContent.includes('جاهز')")
 assert calls==['POST','GET'],calls
 p.locator('.settings-tabs [data-tab=tools]').click();click('wtOpen')
 p.wait_for_selector('#wtPrepare')
 assert p.locator('#wtModel').input_value()=='demo'
 assert p.evaluate("document.querySelector('#settingsDialog').scrollWidth-document.querySelector('#settingsDialog').clientWidth")<=1
 p.select_option('#wtModel','q4')
 assert p.locator('#wtTool option[value=quantize_model]').count()==1
 click('wtBack')
 print('PASS weight controls',engine)
 click('closeSettings')
 send()
 assert req[-1]['model']==qid and not errors,errors
 print('PASS Qwen3-Coder routing',engine)
 print('PASS') # Separate browser profiles and a one-use synthetic enrollment, never live secrets
 enrolled={'token':None,'used':False,'offline':False}
 def profile():
  ctx=b.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True,service_workers='block')
  def mock(r):
   url=r.request.url
   headers={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'Authorization,Content-Type','Access-Control-Allow-Methods':'GET,POST,OPTIONS'}
   if static(r):return
   if url.startswith('https://example.org/'):return r.fulfill(path='index.html',content_type='text/html')
   if r.request.method=='OPTIONS':return r.fulfill(status=204,headers=headers)
   auth=enrolled['token'] and r.request.headers.get('authorization')=='Bearer '+enrolled['token']
   if url.endswith('/pair'):
    body=r.request.post_data_json
    if enrolled['used'] or body['invite']!='a'*64:return r.fulfill(status=403,json={},headers=headers)
    enrolled.update(token=body['device'],used=True)
    return r.fulfill(json={'paired':True},headers=headers)
   if url.endswith('/forget') and auth:enrolled['token']=None
   if url.endswith('/access/status') and enrolled['offline']:return r.fulfill(status=503,json={},headers=headers)
   return r.fulfill(json={'configured':True,'authenticated':bool(auth),'models':[]},headers=headers)
  ctx.route('**/*',mock)
  return ctx
 def visit(ctx,pair=False):
  page=ctx.new_page()
  page.on('pageerror',lambda e:errors.append(str(e)))
  page.set_default_timeout(7000)
  page.goto('https://example.org/my-ai-chat/'+('#trust='+'a'*64 if pair else ''))
  return page
 ctx=profile()
 a=visit(ctx,True)
 a.click('#pairConfirm')
 a.wait_for_function("document.querySelector('#accessState').textContent.includes('تم تسجيل')")
 assert '#' not in a.url
 a.close()
 a=visit(ctx)
 a.wait_for_function("document.querySelector('#accessState').textContent.includes('تم تسجيل')")
 assert not a.locator('#accessDialog').is_visible()
 z=visit(profile())
 z.wait_for_selector('#accessDialog')
 z.close()
 z=visit(profile(),True)
 z.click('#pairConfirm')
 z.wait_for_function("document.querySelector('#pairInfo').textContent.includes('مستخدم')")
 z.close()
 enrolled['offline']=True
 a.reload()
 a.wait_for_function("document.querySelector('#status').textContent.includes('تعذر الاتصال')")
 assert not a.locator('#accessDialog').is_visible()
 enrolled['offline']=False
 a.reload()
 a.wait_for_function("document.querySelector('#accessState').textContent.includes('تم تسجيل')")
 a.evaluate("document.querySelector('#logoutAccess').click()")
 a.wait_for_function("document.querySelector('#accessState').textContent.includes('سجّل')")
 a.reload()
 a.wait_for_selector('#accessDialog')
 assert enrolled['token'] is None and not errors,errors
 print('PASS device pairing',engine)
