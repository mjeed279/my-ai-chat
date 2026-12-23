// Image studio opens as a full-height chat: thread, composer, result bubble with download and reuse.
const {chromium}=require('playwright'),assert=require('node:assert/strict'),fs=require('fs');
const png='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';
(async()=>{
 const browser=await chromium.launch({args:['--no-sandbox']});
 try{
  const p=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,serviceWorkers:'block'});
  p.setDefaultTimeout(5000);
  let posted=[];
  p.on('dialog',d=>d.accept());
  await p.route('**/*',async r=>{
   const u=r.request().url(),h={'Access-Control-Allow-Origin':'*','Access-Control-Allow-Headers':'*'};
   const file=/\/(app\.js|app\.css|site-inspector\.js)\?v=/.exec(u)?.[1];if(file)return r.fulfill({contentType:file.endsWith('css')?'text/css':'text/javascript',body:fs.readFileSync(file)});
   if(u.endsWith('/my-ai-chat/'))return r.fulfill({contentType:'text/html',body:fs.readFileSync('index.html')});
   if(u.endsWith('/api/access/status'))return r.fulfill({json:{configured:true,authenticated:true},headers:h});
   if(u.endsWith('/api/models'))return r.fulfill({json:{models:[]},headers:h});
   if(u.endsWith('/api/image/models'))return r.fulfill({json:{defaultModel:'flux-klein-4b',models:[{id:'flux-klein-4b',label:'FLUX.2 Klein 4B',enabled:true},{id:'lucid-origin',label:'Lucid Origin',enabled:true}]},headers:h});
   if(u.endsWith('/api/image')&&r.request().method()==='POST'){posted.push(r.request().postDataJSON());return r.fulfill({json:{imageData:png},headers:h})}
   return r.fulfill({status:200,json:{},headers:h});
  });
  await p.goto('https://mjeed279.github.io/my-ai-chat/');
  await p.waitForSelector('#imageStudioOpen',{state:'attached'});
  await p.evaluate(()=>document.getElementById('imageStudioDialog').showModal());
  await p.waitForFunction(()=>!document.getElementById('imageModelSelect').disabled);
  const box=await p.locator('#imageStudioDialog').boundingBox();
  assert.ok(box.width>=385 && box.height>=800,JSON.stringify(box));
  await p.screenshot({path:'/tmp/studio-empty.png'});
  await p.fill('#imagePrompt','صورة لقطة جبلية عند الغروب');
  await p.click('#generateImage');
  await p.waitForSelector('.imgmsg.bot .imgmsg-image');
  assert.equal(await p.locator('.imgmsg.user').count(),1);
  assert.equal(await p.locator('.imgmsg.pending').count(),0);
  assert.equal(posted.at(-1).prompt,'صورة لقطة جبلية عند الغروب');
  assert.equal(await p.inputValue('#imagePrompt'),'');
  assert.equal(await p.getByRole('button',{name:'تنزيل'}).count(),1);
  await p.screenshot({path:'/tmp/studio-result.png'});
  await p.click('#clearThread');
  assert.equal(await p.locator('.imgmsg').count(),0);
  console.log('PASS image studio chat layout, send, result bubble, clear');
 }finally{await browser.close()}
})().catch(e=>{console.error('FAIL',e.message);process.exit(1)});
