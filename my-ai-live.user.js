// ==UserScript==
// @name         MY AI Live • مرشد Safari
// @namespace    my-ai-studio
// @version      1.1.0
// @description  مرشد اختياري لموقع واحد أو كل مواقع HTTPS
// @match        https://*/*
// @noframes
// @run-at       document-end
// @inject-into  content
// @grant        GM.getValue
// @grant        GM.setValue
// @grant        GM.xmlHttpRequest
// @connect      my-ai-secure.m-j-d-22002233.workers.dev
// ==/UserScript==
(async()=>{
"use strict";
if(window.top!==window.self||typeof GM==="undefined")return;
const key="my_ai_live_scope_v1";
if(location.origin==="https://mjeed279.github.io"&&/^\/my-ai-chat\/(index\.html)?$/.test(location.pathname)){
 document.addEventListener("click",async e=>{
  if(!e.isTrusted||e.target.id!=="liveBind")return;
  const box=e.target,secret=box.dataset.key,host=box.dataset.host,expires=Number(box.dataset.expires);
  if(!/^live1_[a-f0-9]{64}$/.test(secret)||!host||!(expires>Date.now()))return;
  try{await GM.setValue(key,JSON.stringify({secret,host,expires}));box.textContent=host==="*"?"تم الاقتران · افتح أي موقع HTTPS أو حدّثه":"تم الاقتران · افتح "+host+" وحدّث الصفحة";box.disabled=true;delete box.dataset.key}
  catch{box.textContent="تعذر الحفظ في Userscripts"}
 },true);
 return;
}
let session;
try{session=JSON.parse(await GM.getValue(key,"null"))}catch{return}
if(!session||(session.host!=="*"&&session.host!==location.hostname)||!(session.expires>Date.now()))return;
const root=document.createElement("div");
root.style.cssText="position:fixed!important;bottom:max(14px,env(safe-area-inset-bottom))!important;left:10px!important;z-index:2147483646!important;direction:rtl!important";
const tree=root.attachShadow({mode:"closed"});
tree.innerHTML=`<style>
section{background:#10252b;color:#fff;font:15px/1.6 system-ui;max-height:68vh;overflow:auto;width:min(325px,88vw);padding:12px;box-sizing:border-box;border:1px solid #4e7574;border-radius:18px;box-shadow:0 5px 25px #0004}
button,textarea{background:#1e3c41;color:white;font:inherit;padding:9px;border:1px solid #45696c;border-radius:12px;margin:3px 0;max-width:100%}
button{min-height:43px}#open,#ask{background:#88f2cf;color:#09231e;font:bold 15px system-ui;padding:10px 16px}
textarea{width:100%;font-size:16px;box-sizing:border-box}small,p{display:block;margin:6px 0;overflow-wrap:anywhere}#list{max-height:85px;overflow:auto;color:#c2e7df}
</style><button id="open">✦ مرشدي</button><section hidden dir="rtl">
<b>MY AI Live</b> <button id="hide">تصغير</button> <button id="stop">إنهاء</button>
<textarea rows="2" maxlength="500" id="goal" placeholder="وش تبي تسوي؟ استخدم إملاء لوحة المفاتيح"></textarea>
<small>راجع أسماء الأزرار قبل إرسالها إلى Groq. لا تُرسل قيم الحقول.</small>
<button id="scan">تحديث العناصر</button> <button id="ask">أرشدني</button>
<small id="list"></small><label><input type="checkbox" id="auto"> تابع بعد نقراتي لمدة ٥ خطوات وأرسل أسماء الأزرار الجديدة</label>
<p id="result" role="status"></p><button id="hear">استماع</button> <button id="mark">أبرز الزر</button>
</section>`;
document.body.append(root);
const el=id=>tree.getElementById(id),panel=tree.querySelector("section"),result=t=>el("result").textContent=t;
let labels=[],previous="",busy=false,left=0,timer=0,ended=false,epoch=0;
function speak(t){if(!t||!window.speechSynthesis)return;const u=new SpeechSynthesisUtterance(t);u.lang="ar-SA";speechSynthesis.cancel();speechSynthesis.speak(u)}
function confidential(){
 return /(?:checkout|payment|password|login|sign-in|signin|2fa|billing|otp|banking|oauth)/i.test(location.pathname)||Array.from(document.querySelectorAll('input[type=password],input[autocomplete^="cc-"],input[autocomplete=one-time-code]')).some(n=>n.getClientRects().length);
}
function scan(){
 labels=[];
 if(confidential()){pause();el("list").textContent="تم إيقاف القراءة في صفحة حساسة.";return}
 for(const n of document.querySelectorAll('button,a[href],[role=button],[role=tab],[role=menuitem],summary')){
  const r=n.getBoundingClientRect();
  if(!r.width||!r.height||r.bottom<0||r.top>innerHeight||r.right<0||r.left>innerWidth||n.closest('[aria-hidden=true],[contenteditable],form[autocomplete=off]')||getComputedStyle(n).visibility!=="visible")continue;
  const name=(n.getAttribute("aria-label")||n.innerText||n.title||"").replace(/\s+/g," ").trim();
  if(!name||name.length>58||/@|\d{4,}|[a-z0-9_-]{24,}|[?&]token|password|رمز الدخول/i.test(name))continue;
  labels.push({n,name});if(labels.length>=40)break;
 }
 el("list").textContent=labels.map(x=>x.name).join(" · ")||"لا توجد أزرار واضحة في الجزء الظاهر.";
}
function pause(){clearTimeout(timer);left=0;el("auto").checked=false}
function stop(){ended=true;epoch++;pause();window.speechSynthesis?.cancel();root.remove();document.removeEventListener("click",follow,true)}
el("open").onclick=e=>{if(!e.isTrusted)return;panel.hidden=false;el("open").hidden=true;scan()};
el("hide").onclick=()=>{epoch++;pause();panel.hidden=true;el("open").hidden=false};
el("scan").onclick=scan;
el("auto").onchange=e=>{if(!e.isTrusted)return pause();if(el("auto").checked){left=5;result("ستُرسل أسماء الأزرار بعد كل نقرة. التصغير يوقف المتابعة.")}else pause()};
el("stop").onclick=async()=>{stop();await GM.setValue(key,"null")};
el("hear").onclick=()=>speak(previous);
el("mark").onclick=()=>{
 const item=labels.filter(x=>x.name.length>1&&previous.includes(x.name)&&x.n.isConnected).sort((a,b)=>b.name.length-a.name.length)[0];
 if(!item)return result("لم أجد اسم الزر حرفيًا. حدّث العناصر.");
 item.n.scrollIntoView({block:"center",behavior:"instant"});
 const old=item.n.style.outline;item.n.style.outline="4px solid #11b692";setTimeout(()=>item.n.style.outline=old,4000);
};
function request(payload){
 return new Promise((resolve,reject)=>{
 const finish=r=>{try{const d=JSON.parse(r.responseText);if(d.answer)resolve(d.answer);else reject(Error(d.error||"تعذر الرد."))}catch{reject(Error("رد غير صالح."))}};
 const fail=()=>reject(Error("تحقق من اتصال Userscripts وصلاحية الجلسة."));
 const x=GM.xmlHttpRequest({method:"POST",url:"https://my-ai-secure.m-j-d-22002233.workers.dev/api/live/page",headers:{"Content-Type":"application/json",Authorization:"Bearer "+session.secret},data:JSON.stringify(payload),timeout:30000,onload:finish,onerror:fail,ontimeout:fail});
 if(x?.then)x.then(r=>{if(r?.responseText)finish(r)},fail)
 })
}
async function ask(){
 if(ended||busy||document.hidden||panel.hidden)return;
 if(Date.now()>session.expires)return stop();
 if(confidential()){scan();return}
 const goal=el("goal").value.trim();if(!goal||!labels.length)return result("اكتب هدفك وحدّث العناصر.");
 const ticket=epoch;busy=true;result("أراجع الخطوة…");
 try{
  const active=JSON.parse(await GM.getValue(key,"null"));
  if(!active||active.secret!==session.secret||Date.now()>=session.expires)return stop();
  if(ended||document.hidden||epoch!==ticket||panel.hidden||confidential())return;
  const answer=await request({goal,previous,labels:labels.map(x=>x.name).join(" · "),host:session.host});
  if(ended||document.hidden||epoch!==ticket||panel.hidden)return;
  previous=answer;result(answer);speak(answer);
 }catch(err){pause();result(err.message)}finally{busy=false}
}
el("ask").onclick=e=>{if(e.isTrusted)ask()};
function follow(e){
 if(!e.isTrusted||ended||!left||busy||e.target===root||panel.hidden||!e.target.closest?.("button,a,[role=button],[role=tab],summary"))return;
 clearTimeout(timer);timer=setTimeout(()=>{if(!left||document.hidden)return;scan();if(!left)return;if(!--left)pause();ask()},1300)
}
document.addEventListener("click",follow,true);
document.addEventListener("visibilitychange",()=>{if(document.hidden){epoch++;pause()}});
setTimeout(stop,Math.max(0,session.expires-Date.now()));
})();
