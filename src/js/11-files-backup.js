  const SpeechRecognition=window.SpeechRecognition||window.webkitSpeechRecognition;
  if(SpeechRecognition){
    $("voiceInput").hidden=false;
    if("speechSynthesis" in window){
      $("voiceMode").hidden=false;
      $("voiceMode").addEventListener("click",()=>{
        if(busy)return;
        if(!voiceMode&&!confirm("تُرسل خدمة الإملاء الكلام إلى مزود التعرف على الصوت، ثم يُرسل النص تلقائيًا إلى النموذج وتُقرأ الإجابة بصوت مسموع. الوضع دوري؛ اضغط الميكروفون لكل سؤال. تفعيل؟"))return;
        voiceMode=!voiceMode;$("voiceMode").setAttribute("aria-pressed",String(voiceMode));
        if(!voiceMode)window.speechSynthesis.cancel();
      });
    }
    $("voiceInput").addEventListener("click",()=>{
      if(busy||!confirm("قد تُرسل خدمة التعرف على الكلام في المتصفح الصوت إلى مزودها. بدء الإملاء؟"))return;
      try{const rec=new SpeechRecognition();rec.lang="ar-SA";rec.interimResults=false;rec.onresult=e=>{if(busy)return;const p=$("prompt");p.value+=(p.value?" ":"")+e.results[0][0].transcript;p.dispatchEvent(new Event("input"));if(voiceMode&&!pendingImages.length&&!pendingDocument&&!webSearchEnabled)send()};rec.onerror=()=>setStatus("تعذر التعرف على الصوت.");rec.start()}catch{setStatus("الإملاء الصوتي غير متاح في هذه الجلسة.")}
    });
  }
  let personalMemory=localStorage.getItem("myai_personal_memory_v1")||"";
  $("personalMemory").value=personalMemory.slice(0,1200);
  $("saveMemoryNotes").addEventListener("click",()=>{
    personalMemory=$("personalMemory").value.trim().slice(0,1200);
    localStorage.setItem("myai_personal_memory_v1",personalMemory);alert("تم حفظ المعلومات على هذا الجهاز.");
  });
  $("clearMemoryNotes").addEventListener("click",()=>{
    personalMemory="";$("personalMemory").value="";localStorage.removeItem("myai_personal_memory_v1");alert("تم مسح الملاحظات الشخصية، دون حذف المحادثات السابقة.");
  });
  function showDocument(){
    const box=$("documentPreview");box.replaceChildren();box.hidden=!pendingDocument;
    if(!pendingDocument)return;
    const label=document.createElement("span");label.textContent=pendingDocument.name+" · "+pendingDocument.text.length+" حرف";
    const remove=document.createElement("button");remove.type="button";remove.textContent="إزالة";remove.addEventListener("click",()=>{pendingDocument=null;showDocument()});box.append(label,remove);
  }
  function parseOfficeDocument(file,ext){
    return new Promise(async(resolve,reject)=>{
      let frame=null,timer=null,listener=null,settled=false;
      function finish(error,result){
        if(settled)return;settled=true;clearTimeout(timer);if(listener)window.removeEventListener("message",listener);if(frame)frame.remove();
        if(error)reject(error);else resolve(result);
      }
      try{
        const buffer=await file.arrayBuffer(),id=crypto.randomUUID();
        frame=document.createElement("iframe");frame.hidden=true;frame.setAttribute("sandbox","allow-scripts");frame.setAttribute("title","قارئ المستند المحلي");frame.src="./document-parser.html";
        listener=e=>{
          if(e.source!==frame.contentWindow||e.origin!=="null")return;
          if(e.data?.type==="parser-ready"){frame.contentWindow.postMessage({type:"parse",id,buffer,ext},"*",[buffer]);return}
          if(e.data?.type!=="parsed"||e.data.id!==id)return;
          if(e.data.error)finish(new Error(e.data.error));
          else if(typeof e.data.text!=="string"||e.data.text.length>12000)finish(new Error("نتيجة استخراج غير صالحة."));
          else finish(null,{text:e.data.text,partial:e.data.partial===true});
        };
        window.addEventListener("message",listener);timer=setTimeout(()=>finish(new Error("انتهت مهلة قراءة المستند.")),45000);document.body.append(frame);
      }catch(e){finish(e)}
    });
  }
  $("documentAttach").addEventListener("click",()=>{if(!busy)$("documentInput").click()});
  $("documentInput").addEventListener("change",async()=>{
    const file=$("documentInput").files?.[0];$("documentInput").value="";
    if(!file||busy)return;
    try{
      const ext=file.name.split(".").pop().toLowerCase();
      let text,partial=false;
      if(["pdf","docx","xlsx","xls"].includes(ext)){
        if(file.size>8*1024*1024)throw new Error("الحد الأقصى للمستند 8 ميغابايت.");
        setStatus("يجري استخراج نص المستند على جهازك...");
        const result=await parseOfficeDocument(file,ext);text=result.text;partial=result.partial;
      }else if(["txt","md","csv","tsv","json","log"].includes(ext)){
        if(file.size>100000)throw new Error("الحد الأقصى للملف النصي 100 كيلوبايت.");
        text=await file.text();partial=text.length>12000;text=text.slice(0,12000);
      }else throw new Error("يدعم PDF وDOCX وXLSX وXLS والملفات النصية.");
      if(busy)return;
      if(!text.trim())throw new Error("الملف فارغ أو لا يتضمن نصًا قابلًا للاستخراج.");
      if(partial&&!confirm("المستند أكبر من حدود الاستخراج (12 ألف حرف أو حدود الصفحات والجداول). هل تريد إرفاق الجزء المستخرج فقط؟"))return;
      pendingDocument={name:file.name.slice(0,120),text:partial?("[جزء مستخرج فقط]\n"+text).slice(0,12000):text};showDocument();setStatus("الملف جاهز. يُرسل النص المستخرج إلى النموذج عند الإرسال، ويُحفظ الاسم فقط في سجل المحادثة.");
    }catch(e){setStatus(e.message||"تعذر قراءة الملف.")}
  });
  let probeController;
  $("probeModels").addEventListener("click",async()=>{
    if(probeController){probeController.abort();return}
    const button=$("probeModels"),report=$("probeReport");
    const list=catalogModels.filter(m=>["inferway","tokenharbor","nanogpt"].includes(m.provider));
    if(!list.length){report.textContent="حدّث قائمة النماذج أولاً.";return}
    if(!confirm("اختبار "+list.length+" نموذجًا من Inferway وToken Harbor وNanoGPT حسب المتاح؟ يُرسل طلب قصير لكل نموذج من حصتك، دون سجل أو ذاكرة. لا يشمل الصور أو الحوسبة أو Colab أو Kaggle."))return;
    const control=probeController=new AbortController();
    const lines=[];let passed=0;
    button.textContent="إيقاف الفحص";
    try{
      for(const m of list){
        if(control.signal.aborted)break;
        report.textContent="جارٍ الاختبار "+(lines.length+1)+" / "+list.length+" · "+m.id+"\n"+lines.join("\n");
        const timer=setTimeout(()=>control.abort(),100000);
        try{
          const res=await apiFetch(API_URL,{method:"POST",headers:{"Content-Type":"application/json"},signal:control.signal,body:JSON.stringify({model:m.id,messages:[{role:"user",content:"Reply with OK only."}],stream:false})});
          const data=await res.json().catch(()=>null);
          const ok=res.ok&&Boolean(data?.choices?.[0]?.message?.content?.trim?.());
          if(ok)passed++;
          lines.push(m.id+" · "+(ok?"نجح":res.ok?"رد فارغ":"HTTP "+res.status));
          if(res.status===401||res.status===403)break;
        }catch{lines.push(m.id+" · "+(control.signal.aborted?"توقف الاختبار":"تعذر الاتصال"))}
        finally{clearTimeout(timer)}
      }
    }finally{
      report.textContent="نجح "+passed+" من "+list.length+" · لم يُختبر "+(list.length-lines.length)+"\n"+lines.join("\n");
      button.textContent="اختبار نماذج النص المجانية";probeController=null;
    }
  });
  $("refreshModels").addEventListener("click",async()=>{const button=$("refreshModels");button.disabled=true;try{await loadModels()}finally{button.disabled=false}});
  $("exportChat").addEventListener("click",()=>{
    const c=current();if(!c||!c.messages.length){alert("لا توجد رسائل للتصدير.");return}
    const content=c.messages.map(m=>(m.role==="user"?"أنت":"MY AI")+":\n"+String(m.content??"")).join("\n\n");
    const url=URL.createObjectURL(new Blob([content],{type:"text/plain;charset=utf-8"}));
    const a=document.createElement("a");a.href=url;a.download="my-ai-chat.txt";document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  });
  $("renameChat").addEventListener("click",()=>{
    const c=current();if(!c||!c.messages.length){alert("افتح محادثة محفوظة أولًا.");return}
    const title=prompt("اسم المحادثة:",c.title||"محادثة جديدة");
    if(title===null||!title.trim())return;
    c.title=title.trim().slice(0,100);save();setStatus("تم تغيير اسم المحادثة.");
  });
  $("backupExport").addEventListener("click",()=>{
    const payload={format:"my-ai-chat-backup",version:1,exportedAt:new Date().toISOString(),chats:chats.filter(c=>Array.isArray(c.messages)&&c.messages.length).map(c=>({id:String(c.id),title:String(c.title||"محادثة"),project:typeof c.project==="string"?c.project:"",messages:c.messages.filter(m=>m.role==="user"||m.role==="assistant").map(m=>({role:m.role,content:String(m.content??"")}))}))};
    if(!payload.chats.length){$("backupStatus").textContent="لا توجد محادثات للتصدير.";return}
    if(!confirm("النسخة تحتوي على نصوص محادثاتك دون تشفير. هل تريد تنزيلها؟"))return;
    const url=URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)],{type:"application/json"}));
    const a=document.createElement("a");a.href=url;a.download="my-ai-backup-"+new Date().toISOString().slice(0,10)+".json";document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
    $("backupStatus").textContent="تم طلب تنزيل النسخة الاحتياطية.";
  });
  $("backupImport").addEventListener("click",()=>{if(busy){$("backupStatus").textContent="أنه الطلب الحالي قبل الاستيراد.";return}$("backupFile").click()});
  $("backupFile").addEventListener("change",async()=>{
    const file=$("backupFile").files?.[0];$("backupFile").value="";
    if(!file)return;
    const status=$("backupStatus");
    try{
      if(busy)throw new Error("أنه الطلب الحالي قبل الاستيراد.");
      if(file.size>4*1024*1024)throw new Error("الحد الأقصى للملف 4 ميغابايت.");
      const data=JSON.parse(await file.text());
      if(data?.format!=="my-ai-chat-backup"||data.version!==1||!Array.isArray(data.chats)||data.chats.length>2000)throw new Error("صيغة النسخة غير مدعومة.");
      const additions=[];const known=new Set(chats.map(c=>String(c.id)));
      for(const c of data.chats){
        if(!c||typeof c.id!=="string"||!c.id||c.id.length>200||typeof c.title!=="string"||!Array.isArray(c.messages)||c.messages.length>10000)throw new Error("بيانات محادثة غير صالحة.");
        const messages=c.messages.map(m=>{
          if(!m||!["user","assistant"].includes(m.role)||typeof m.content!=="string")throw new Error("رسالة غير صالحة.");
          return {role:m.role,content:m.content};
        });
        if(known.has(c.id)||!messages.length)continue;
        additions.push({id:c.id,title:c.title.slice(0,100)||"محادثة",project:typeof c.project==="string"?c.project.slice(0,60):"",messages});known.add(c.id);
      }
      if(!additions.length){status.textContent="لا توجد محادثات جديدة؛ تم تجاوز المعرّفات المكررة.";return}
      if(busy)throw new Error("أنه الطلب الحالي قبل الاستيراد.");
      if(!confirm("إضافة "+additions.length+" محادثة دون حذف المحادثات الحالية؟ "+(memoryKey?"ستُزامن أيضًا مع الذاكرة السحابية المفتوحة.":"")))return;
      const merged=[...chats,...additions];
      localStorage.setItem(CHATS_STORAGE,JSON.stringify(merged));
      chats=merged;save();render();
      status.textContent="تم استيراد "+additions.length+" محادثة. تم تجاوز المكررات.";
    }catch(err){status.textContent="تعذر الاستيراد: "+(err?.name==="QuotaExceededError"?"مساحة التخزين المحلية غير كافية.":err?.message||"ملف غير صالح.")}
  });
  $("webSearchToggle").addEventListener("click",()=>{
    if(busy)return;
    if(!webSearchEnabled&&!confirm(selectedModel===ou1214Id?"سيُرسل سؤال البحث وروابطه إلى Tavily، ثم يحلل DeepSeek النتائج. قد تُستهلك حصة البحث ورصيد النموذج. تفعيل البحث؟":"سيُرسل سؤال البحث النصي إلى Groq لتصفح الويب بدل النموذج المختار. يخضع لحصة المزود وقد تُطبق رسوم بحسب خطة الحساب. تفعيل البحث؟"))return;
    webSearchEnabled=!webSearchEnabled;
    $("webSearchToggle").setAttribute("aria-pressed",String(webSearchEnabled));
    $("searchNote").hidden=!webSearchEnabled;
    $("activeSearch").hidden=!webSearchEnabled;
  });
  $("stopRequest").addEventListener("click",()=>{if(activeRequest)activeRequest.abort()});
  $("retryRequest").addEventListener("click",()=>{if(!busy&&failedRequest)runRequest(failedRequest)});
  renderHistory();
  renderSettingsChats();
  startOwner();
