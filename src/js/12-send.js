  async function startSiteInspection(raw,fromComposer=false){
    if(busy)return;
    if(!accessToken){setStatus("سجّل الدخول بحساب المالك أولًا.");return}
    if(pendingImages.length||pendingDocument){setStatus("أزل المرفقات قبل تحليل الموقع.");return}
    let domain;
    try{domain=SiteInspector.publicDomain(raw)}catch(e){setStatus(e.message);return}
    if(!confirm("سيُرسل نطاق "+domain+" فقط إلى Google PageSpeed Insights. التحليل مجاني ضمن الحصة المتاحة، ولن يُرسل سجل محادثتك أو يُخصم رصيد النموذج. متابعة؟"))return;
    if(!current())makeChat();
    addMessage("user","تحليل موقع: "+domain);
    const targetId=current().id;
    if(fromComposer){$("prompt").value="";$("prompt").style.height="auto"}
    busy=true;failedRequest=null;activeRequest=new AbortController();
    const controller=activeRequest;
    const timer=setTimeout(()=>controller.abort(),120000);
    $("send").disabled=$("attach").disabled=$("webSearchToggle").disabled=$("siteInspectorButton").disabled=true;
    setStatus("جارٍ تحليل الموقع عبر Google…");updateRequestActions();
    try{
      const answer=await SiteInspector.inspect(domain,controller.signal);
      if(controller.signal.aborted)return;
      const target=chats.find(c=>c.id===targetId);
      if(target){target.messages.push({role:"assistant",content:answer});save();if(activeId===target.id)render()}
      setStatus("اكتمل تحليل الموقع · بدون رصيد النموذج");
    }catch(e){
      const target=chats.find(c=>c.id===targetId);
      const answer=(controller.signal.aborted?"تم إيقاف التحليل أو انتهت المهلة.":(e?.message||"تعذر الاتصال."))+"\n\nجرّب التقرير مباشرة: https://pagespeed.web.dev/analysis?url="+encodeURIComponent("https://"+domain+"/");
      if(target){target.messages.push({role:"assistant",content:answer});save();if(activeId===target.id)render()}
      setStatus("لم يكتمل تحليل الموقع");
    }finally{
      clearTimeout(timer);activeRequest=null;busy=false;
      $("send").disabled=$("attach").disabled=$("webSearchToggle").disabled=$("siteInspectorButton").disabled=false;updateRequestActions();
    }
  }
  $("siteInspectorButton").onclick=()=>{
    if(busy)return;
    const domain=window.prompt("اكتب نطاق الموقع العام فقط، مثل example.com");
    if(domain!==null)startSiteInspection(domain);
  };
  function deepSeekNeedsWeb(text){return /https?:\/\/\S+|^\s*(?:ابحث|أبحث|ابحثي|بحث عن|search\b|browse\b|look up\b)/i.test(text)}
  function showConnection(){$("offlineNote").hidden=navigator.onLine}
  addEventListener("offline",showConnection);
  addEventListener("online",()=>{
    showConnection();
    // The login button is disabled while a sign-in check is already running.
    if(!accessToken&&!busy&&!pairing&&!$("openAccess").disabled&&!document.querySelector("dialog[open]"))startOwner();
    else if(accessToken&&!catalogModels.length){loadModels();loadImageModels()}
  });
  showConnection();
  // Tests and other hosts without a secure context simply skip the offline copy.
  if("serviceWorker" in navigator)navigator.serviceWorker.register("./sw.js").catch(()=>{});
  async function send(){
    if(!navigator.onLine){setStatus("بدون إنترنت. رسالتك باقية في الخانة، أرسلها لما يرجع الاتصال.");return}
    const text=$("prompt").value.trim();
    if((!text&&!pendingImages.length&&!pendingDocument)||busy)return;
    const techCommand=text.match(/^\/tech(?:\s+(.*))?$/i);
    if(techCommand){await startSiteInspection(techCommand[1]||"",true);return}
    const hasImages=pendingImages.length>0;
    if(pendingDocument&&(hasImages||(webSearchEnabled&&selectedModel!==ou1214Id))){setStatus("استخدم الملف في محادثة نصية عادية دون صور أو بحث بالويب.");return}
    if(webSearchEnabled&&hasImages){setStatus("أوقف البحث بالويب قبل إرسال الصور.");return}
    if(!current())makeChat();
    const images=hasImages?pendingImages.slice():[];
    const userText=text||(hasImages?"صف الصور المرفقة.":pendingDocument?"حلل الملف المرفق.":"");
    const specialty=taskMode();
    if(!specialty&&accessToken&&!catalogModels.length){setStatus("بانتظار النماذج. إذا تأخر التحميل، حدّث القائمة من الإعدادات.");return}
    if(!specialty&&selectedModel===ou1214Id){
      if(hasImages){setStatus("DeepSeek يدعم الملفات النصية المستخرجة وليس الصور مباشرة.");return}
    }
    if(specialty&&(hasImages||webSearchEnabled)){setStatus("اختر دردشة للصور والبحث أو أوقف البحث وأزل الصورة.");return}
    const engPrefix=specialty==="design"?uiGuide(current()?.engineering?.ui):engPrepare(userText);
    if(engPrefix.length+userText.length>19000){setStatus("قلل النص أو ملفات البرمجة قبل الإرسال.");return}
    const document=pendingDocument;
    addMessage("user",userText+(hasImages?"\n[صور مرفقة]":"")+(document?"\n[ملف مرفق: "+document.name+"]":""));
    $("prompt").value="";$("prompt").style.height="auto";pendingImages=[];pendingDocument=null;showDocument();renderImagePreview();
    const chat=current();
    const request={chatId:chat.id,specialty,review:!!specialty&&!!chat.secondPass,model:specialty?"openai/gpt-oss-120b":chooseModel(userText),webSearch:webSearchEnabled||(!specialty&&selectedModel===ou1214Id&&deepSeekNeedsWeb(text)),hasImages,images,userText,document,voice:voiceMode,allowFallback:!specialty&&fallbackEnabled,personalMemory:!hasImages&&!webSearchEnabled&&!/(colab|كولاب|python|بايثون|execute|نفذ|نفّذ|شغل|شغّل|اختبر|run|test|احسب|ارسم|compute|calculate|plot)/i.test(userText)?personalMemory:"",preferences:{...preferences},messages:recentMessages(chat.messages)};
    if(engPrefix){request.engineeringMode=chat.engineering?.mode;request.messages.at(-1).content=engPrefix+request.messages.at(-1).content;$("engExcerpt").value="";request.allowFallback=false;}
    await runRequest(request);
  }
  function showLiveReply(){
    if(!liveReply||liveReply.chatId!==activeId)return;
    let el=$("liveReply");
    if(!el){
      el=document.createElement("div");el.id="liveReply";el.className="msg assistant";
      const role=document.createElement("div");role.className="role";role.textContent="MY AI · يكتب الآن";
      const body=document.createElement("div");body.className="msg-body";
      el.append(role,body);$("messages").append(el);
    }
    const main=$("main"),nearBottom=main.scrollHeight-main.scrollTop-main.clientHeight<180;
    writeReply(el.querySelector(".msg-body"),liveReply.text);
    if(nearBottom)main.scrollTop=main.scrollHeight;
  }
  async function readReplyStream(response,signal){
    if(!response.body)throw new Error("البث غير متاح.");
    const reader=response.body.getReader(),decoder=new TextDecoder();
    let buffer="",answer="",ended=false,finished=false;
    function event(raw){
      const data=raw.split(/\r?\n/).filter(x=>x.startsWith("data:")).map(x=>x.slice(5).trimStart()).join("\n");
      if(!data)return;
      if(data.trim()==="[DONE]"){ended=true;return}
      const obj=JSON.parse(data);
      if(obj.error)throw new Error(obj.error.message||String(obj.error));
      const choice=obj.choices?.[0],chunk=choice?.delta?.content;
      if(choice?.finish_reason)finished=true;
      if(typeof chunk==="string"&&chunk){answer+=chunk;liveReply.text=answer;showLiveReply();setStatus("يتم بث الإجابة مباشرة...")}
    }
    try{
      while(!ended){
        if(signal.aborted)throw new Error("توقف البث");
        const {value,done}=await reader.read();
        if(done){buffer+=decoder.decode();if(buffer.trim())event(buffer);break}
        buffer+=decoder.decode(value,{stream:true});
        let match;
        while((match=/\r?\n\r?\n/.exec(buffer))){
          const raw=buffer.slice(0,match.index);buffer=buffer.slice(match.index+match[0].length);event(raw);
          if(ended)break;
        }
        if(buffer.length>1000000)throw new Error("بيانات بث غير صالحة.");
      }
      if(!ended&&!finished)throw new Error("انقطع البث قبل اكتمال الإجابة.");
      return answer;
    }finally{try{await reader.cancel()}catch{}reader.releaseLock()}
  }
  // Web answers are saved without citation marks or a source list, unless the owner asks for sources or links.
  function hideSources(text,asked=""){
    if(/مصدر|مصادر|مراجع|رابط|روابط|موقع|مواقع|\b(?:sources?|links?|urls?|references?|cite|citations?|websites?|sites?)\b/i.test(asked))return text;
    const heading=/^[\s#*_>-]*(?:روابط\s+)?(?:(?:ال)?(?:مصادر|مراجع|مصدر)|sources?|references?)(?:\s+(?:الويب|المستخدمة|التي تم جلبها)){0,3}[\s*_]*[:：]?[\s*_]*$/i;
    // Long links wrap onto lines of their own, so a single unbroken token also counts as part of the list.
    const entry=/https?:\/\/|^\s*(?:[-*•]|\[\d+\]|【|\d+[.)])|^\s*\S+\s*$/;
    const lines=text.split("\n");
    const at=lines.findLastIndex(l=>heading.test(l));
    if(at>0&&lines.slice(at+1).every(l=>!l.trim()||entry.test(l)))lines.length=at;
    const clean=lines.join("\n").split(/(```[\s\S]*?(?:```|$)|`[^`\n]*`)/).map((part,i)=>i%2?part:part
      .replace(/^[\s*_-]*(?:المصدر|المصادر|sources?)[\s*_]*[:：][\s*_]*(?:\[[^\]\n]*\]\()?https?:\/\/\S+[ \t]*$/gim,"")
      .replace(/[ \t]*【[^】\n]*】/g,"")
      .replace(/[ \t]*\(\[[^\]\n]+\]\(https?:\/\/[^)\s]+\)\)/g,"")
      .replace(/[ \t]*\[{1,2}\d+(?:\s*[,،]\s*\d+)*\]{1,2}(?:\(https?:\/\/[^)\s]+\))?/g,"")
    ).join("").replace(/\n{3,}/g,"\n\n").trim();
    return clean||text;
  }
  async function runRequest(request){
    if(busy)return;
    if(!chats.some(c=>c.id===request.chatId)){failedRequest=null;updateRequestActions();setStatus("المحادثة الأصلية غير موجودة.");return}
    busy=true;failedRequest=null;activeRequest=new AbortController();
    const controller=activeRequest;
    const started=performance.now();
    let timedOut=false;
    const timer=setTimeout(()=>{timedOut=true;controller.abort()},180000);
    $("send").disabled=true;$("attach").disabled=true;updateRequestActions();
    setStatus(request.specialty?(request.specialty==="design"?"جارٍ تصميم الصفحة…":"جارٍ إعداد الكود…"):request.webSearch?(request.model===ou1214Id?"يجري جلب المصادر عبر Tavily لتحليلها بواسطة DeepSeek...":"يجري البحث في الإنترنت عبر Groq..."):request.hasImages?"يراجع الصور عبر Groq...":request.model===coderId?"جارٍ إعداد الكود ومراجعته على مرحلتين…":"يجري تجهيز الإجابة...");
    $("webSearchToggle").disabled=true;
    try{
      const now=new Date();
      const currentDate=new Intl.DateTimeFormat("ar-SA-u-ca-gregory",{timeZone:"Asia/Riyadh",weekday:"long",year:"numeric",month:"long",day:"numeric"}).format(now);
      const currentTime=new Intl.DateTimeFormat("ar-SA",{timeZone:"Asia/Riyadh",hour:"2-digit",minute:"2-digit",hour12:true}).format(now);
      const messages=request.messages.map(m=>({...m}));
      const context="التاريخ والوقت الحاليان في السعودية: "+currentDate+"، الساعة "+currentTime+" (Asia/Riyadh). إذا سأل المستخدم عن التاريخ أو الوقت فأجب بهذه المعلومة.";
      const last=messages[messages.length-1];
      if(request.hasImages)last.content=[{type:"text",text:context+"\n\n"+request.userText},...request.images.map(img=>({type:"image_url",image_url:{url:img.data}}))];
      else {
        const p=request.preferences||{};
        const style={brief:"استخدم إجابة مختصرة ومباشرة.",detailed:"اشرح بالتفصيل عند الحاجة."}[p.style]||"";
        const language={ar:"أجب بالعربية.",en:"Answer in English."}[p.language]||"";
        last.content=context+"\n"+style+" "+language+"\n\n"+last.content;
      }
      let actualModel=request.model;
      const payload={confirmPaid:actualModel===ou1214Id||undefined,specialty:request.specialty||undefined,review:request.review,messages:request.webSearch&&actualModel!==ou1214Id?[{role:"user",content:context+"\n\n"+request.userText}]:messages,model:actualModel,webSearch:request.webSearch===true,webQuery:request.webSearch&&actualModel===ou1214Id?request.userText:undefined,document:request.document||undefined,personalMemory:actualModel===ou1214Id?undefined:request.personalMemory||undefined,stream:!request.webSearch};
      payload.quotaFallback=fallbackEnabled&&actualModel===freePrimary&&request.allowFallback===true&&!request.personalMemory&&!request.webSearch&&!request.hasImages&&!request.document&&!request.specialty;
      payload.groqFreeConfirmed=payload.quotaFallback&&!freeGroq.disabled&&freeGroq.checked;
      const fetchChat=()=>apiFetch(API_URL,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload),signal:controller.signal});
      let response=await fetchChat();





      let answer,reviewStatus="";
      if(response.ok&&(response.headers.get("Content-Type")||"").includes("text/event-stream")){
        liveReply={chatId:request.chatId,text:""};
        answer=await readReplyStream(response,controller.signal);
      }else{
        const data=await response.json().catch(()=>({}));
        if(!response.ok){
          const detail=data?.error?.message||data?.message||(typeof data?.error==="string"?data.error:"HTTP "+response.status);
          throw new Error(detail);
        }
        if(data.quotaBackup===true&&data.model)actualModel=data.model;
        if(data.reviewed===true)reviewStatus="مراجعة ثانية مكتملة · لم يُشغّل الكود";
        if(data.reviewed===false&&(!request.specialty||request.review))reviewStatus="مسودة بلا مراجعة ثانية";
        answer=data?.choices?.[0]?.message?.content;
        if(Array.isArray(answer))answer=answer.map(part=>part.text||"").join("");
      }
      if(controller.signal.aborted)throw new Error("انتهى الانتظار");
      liveReply=null;
      if(typeof answer!=="string"||!answer.trim())throw new Error("وصل رد فارغ من المزوّد.");
      if(request.webSearch)answer=hideSources(answer,request.userText);
      const target=chats.find(c=>c.id===request.chatId);
      if(target){target.messages.push({role:"assistant",content:answer.trim(),engineeringMode:request.engineeringMode});save();if(activeId===target.id)render()}
      const seconds=((performance.now()-started)/1000).toFixed(1);$("monitorLatency").textContent="آخر إجابة: "+seconds+" ثانية.";
      setStatus("تم الرد · "+seconds+" ث · "+(request.webSearch?(actualModel===ou1214Id?"DeepSeek 1214 · بحث Tavily":"بحث Groq"):request.hasImages?"Groq Qwen":reviewStatus||actualModel));
      if(request.voice&&voiceMode&&activeId===request.chatId&&"speechSynthesis" in window){try{const u=new SpeechSynthesisUtterance(answer.slice(0,5000));u.lang=/[\u0600-\u06ff]/.test(answer)?"ar-SA":"en-US";window.speechSynthesis.speak(u)}catch{}}
      if(!request.document&&!request.hasImages&&!request.webSearch)maybeSuggestMemory(request.userText);
    }catch(err){
      liveReply=null;if(activeId===request.chatId)render();
      failedRequest=chats.some(c=>c.id===request.chatId)?request:null;
      const reason=controller.signal.aborted?(timedOut?"انتهت مهلة الانتظار.":"تم إيقاف الانتظار على جهازك."):"تعذر الاتصال: "+(err?.message||"خطأ غير معروف");
      setStatus(reason+(failedRequest?" يمكنك إعادة المحاولة؛ قد يكون الطلب السابق وصل للخادم.":""));
    }finally{
      clearTimeout(timer);activeRequest=null;busy=false;$("send").disabled=false;$("attach").disabled=false;$("webSearchToggle").disabled=false;updateRequestActions();
    }
  }
  $("send").addEventListener("click",send);
  $("prompt").addEventListener("keydown",e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();send()}});
  $("prompt").addEventListener("input",()=>{$("prompt").style.height="auto";$("prompt").style.height=Math.min($("prompt").scrollHeight,150)+"px"});
  if(!current())makeChat();else render();
