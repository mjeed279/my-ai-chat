const {chromium}=require("playwright"), assert=require("node:assert/strict"),fs=require("node:fs");
module.exports=(async()=>{
 const browser=await chromium.launch({args:["--no-sandbox"]});
 try{
  for(const width of [320,390,768]){
   const page=await browser.newPage({viewport:{width,height:844},isMobile:true,hasTouch:true,serviceWorkers:"block"});
   let dialogs=true, requests=[], errors=[], active="original", fail=false;
   const tensor="model.language_model.layers.14.self_attn.q_proj.weight";
   const url="https://mjeed279.github.io/my-ai-chat/?weights=1";
   page.setDefaultTimeout(4400);
   page.on("dialog",d=>dialogs?d.accept():d.dismiss());
   page.on("pageerror",e=>errors.push(e.message));
   await page.route("**/*",async r=>{
    const u=new URL(r.request().url());
    if(u.href===url)return r.fulfill({contentType:"text/html",body:fs.readFileSync("index.html")});
    const file=/\/(app\.js|app\.css|site-inspector\.js)$/.exec(u.pathname)?.[1];if(file)return r.fulfill({contentType:file.endsWith("css")?"text/css":"application/javascript",body:fs.readFileSync(file)});
    let json={authenticated:true,configured:true,connected:true,models:[]}, status=200;
    if(u.pathname==="/api/weights"&&r.request().method()==="POST"){
     const b=r.request().postDataJSON();
     requests.push(b);
     if(b.action==="plan"){
      await new Promise(res=>setTimeout(res,40));
      if(fail){status=422;json={error:"اقتراح غير صالح"}}
      else json={model:b.model,tensor:b.tensor,base:active,command:{tool:"modify_weights",factor:.98}};
     }else if(b.action==="history"){
      json={state:"done",versions:[{id:active,tool:"modify_weights"}],total:1,source:{seed:1214}};
     }else if(b.action==="status"){
      json={state:"done",active,paidReady:true,tensors:[tensor],versions:active==="original"?[active]:["original",active],total:1,tool:"read_weights",result:{tensor,sample:[.1,.2]}};
     }else if(b.action==="prepare")json={state:"running"};
     else {active=b.id;json={state:"done"}}
    }
    return r.fulfill({json,status,headers:{"Access-Control-Allow-Origin":"*","Access-Control-Allow-Headers":"Content-Type, Authorization"}});
   });
   await page.goto(url);
   const q=k=>page.locator("#wt"+k);
   const fits=async()=>assert(await page.evaluate(()=>["settingsDialog","panel-weights"].every(id=>{
    let x=document.getElementById(id); return x.scrollWidth<=x.clientWidth+1
   })),"overflow at "+width);
   await q("Prepare").waitFor({state:"visible"});
   assert.equal(requests.length,0);
   await fits();
   await q("Prepare").click();
   await page.waitForFunction(()=>document.getElementById("wtRefresh").disabled===false);
   await q("Refresh").click();
   await q("Goal").waitFor({state:"visible"});
   await fits();
   await q("Goal").fill("انقص الطبقة ٢٪");
   dialogs=false;await q("Plan").click();
   assert(!requests.some(x=>x.action==="plan"));
   dialogs=true;
   await page.evaluate(()=>{document.querySelector("#wtPlan").click();document.querySelector("#wtPlan").click()});
   await q("Scale").waitFor({state:"visible"});
   assert.equal(await q("Scale").inputValue(),"0.98");
   assert.equal(requests.filter(x=>x.action==="plan").length,1);
   assert(!requests.some(x=>x.action==="run"));
   await fits();
   await q("Run").click();
   await page.waitForFunction(()=>document.querySelector("#wtActive").textContent.includes("2 نسخ"));
   assert.deepEqual(requests.find(x=>x.action==="run").command,{tool:"modify_weights",factor:.98});
   const [dl]=await Promise.all([page.waitForEvent("download"),q("Log").click()]);
   assert.equal(dl.suggestedFilename(),"MY-AI-demo-"+active+".json");
   fail=true;await q("Plan").click();
   await page.waitForFunction(()=>document.querySelector("#wtNote").textContent.includes("غير صالح"));
   assert.equal(requests.filter(x=>x.action==="run").length,1);
   await q("Model").selectOption("q4");
   assert.equal(await q("Tool").locator("option[value=merge_models]").count(),0);
   assert.equal(await q("Tool").locator("option[value=quantize_model]").count(),1);
   await q("Back").click();await q("Open").click();
   await fits();
   assert.deepEqual(errors,[]);
   await page.close();
   console.log("PASS weight lab",width,"px. Mocked API, consent, duplicate, failure, navigation and layout.");
  }
 }finally{await browser.close()}
})()
