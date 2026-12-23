  async function ownerStore(action,value){
    const db=await new Promise((resolve,reject)=>{
      const req=indexedDB.open("my-ai-chat-owner-v1",1);
      req.onupgradeneeded=()=>req.result.createObjectStore("session");
      req.onsuccess=()=>resolve(req.result);
      req.onerror=req.onblocked=()=>reject(new Error("storage"));
    });
    try{
      return await new Promise((resolve,reject)=>{
        const tx=db.transaction("session",action==="read"?"readonly":"readwrite");
        const store=tx.objectStore("session");
        const req=action==="read"?store.get("owner"):action==="save"?store.put(value,"owner"):store.delete("owner");
        tx.oncomplete=()=>resolve(req.result);
        tx.onabort=()=>reject(tx.error);
      });
    }finally{db.close()}
  }
  async function rememberOwner(token){
    const key=await crypto.subtle.generateKey({name:"AES-GCM",length:256},false,["encrypt","decrypt"]);
    const iv=crypto.getRandomValues(new Uint8Array(12));
    const data=await crypto.subtle.encrypt({name:"AES-GCM",iv},key,new TextEncoder().encode(token));
    await ownerStore("save",{key,iv,data});
  }
  function parseTrustLink(value){
    try{
      const u=new URL(value);
      if(u.origin!==location.origin||u.username||u.password||!/^\/my-ai-chat\/(index\.html)?$/.test(u.pathname))return "";
      return u.hash.match(/^#trust=([0-9a-f]{64})$/)?.[1]||"";
    }catch{return ""}
  }
  function takeTrustLink(){
    const code=parseTrustLink(location.href);
    if(code)window.history.replaceState(null,"",location.pathname+location.search);
    return code;
  }
  let invite=takeTrustLink();
  window.addEventListener("hashchange",()=>{
    const code=takeTrustLink();
    if(!code||pairing)return;
    invite=code;
    $("accessDialog").close();
    $("accessPassword").value="";
    if(!$("pairDialog").open)startOwner();
  });
  const isBrowserToken=t=>/^browser1_[a-f0-9]{64}$/.test(t);
  async function readOwner(){
    const item=await ownerStore("read");
    return item?new TextDecoder().decode(await crypto.subtle.decrypt({name:"AES-GCM",iv:item.iv},item.key,item.data)):"";
  }
  async function startOwner(){
    $("openAccess").disabled=$("logoutAccess").disabled=true;
    try{
      if(invite){
        try{
          const saved=await readOwner();
          if(isBrowserToken(saved)){
            accessToken=saved;
            const state=await refreshAccess();
            if(state?.authenticated){
              invite="";setStatus("هذا المتصفح معتمد بالفعل. انسخ رابط الاعتماد الأصلي وافتحه في سفاري.");loadModels();loadImageModels();return
            }
            accessToken="";
          }
        }catch{accessToken=""}
        $("pairDialog").showModal();return
      }
      try{accessToken=await readOwner();if(accessToken&&!isBrowserToken(accessToken)){await ownerStore("clear");accessToken=""}}catch{
        accessToken="";setStatus("تعذر قراءة بيانات هذا المتصفح. أعد تحميل الصفحة أو ادخل من الإعدادات.");return
      }
      let state=await refreshAccess();
      if(!state){await new Promise(resolve=>setTimeout(resolve,900));state=await refreshAccess()}
      if(!state){accessToken="";setStatus("تعذر الاتصال. بيانات الدخول محفوظة، أعد تحميل الصفحة عند عودة الاتصال.");return}
      if(!state.authenticated){
        accessToken="";
        if(state.configured){
          $("textModelSelect").innerHTML='<option value="">سجّل دخولك لعرض النماذج</option>';
          $("modelCatalogStatus").textContent=$("ouStatus").textContent="سجّل دخولك من قسم الحساب لعرض النماذج.";
          if(!invite&&!$("pairDialog").open)openAccessDialog();
          return
        }
      }
      if(state.authenticated)weightLanding();
      loadModels();loadImageModels();
    }finally{$("openAccess").disabled=$("logoutAccess").disabled=false}
  }
  let pairing=false;
  $("pairDialog").oncancel=e=>{e.preventDefault();if(!pairing)$("pairCancel").click()};
  $("pairCancel").onclick=()=>{if(pairing)return;invite="";$("pairDialog").close();startOwner()};
  $("pairConfirm").onclick=async()=>{
    if(!invite||pairing)return;
    pairing=true;$("pairCancel").disabled=$("pairConfirm").disabled=true;
    $("pairInfo").textContent="جارٍ التحقق من حفظ الاعتماد…";
    let previous,device;
    try{
      previous=await ownerStore("read");
      device="browser1_"+Array.from(crypto.getRandomValues(new Uint8Array(32)),v=>v.toString(16).padStart(2,"0")).join("");
      await rememberOwner(device);
      if(await readOwner()!==device)throw Error();
    }catch{
      $("pairInfo").textContent="تعذر حفظ الاعتماد. افتح رابط الاعتماد في سفاري العادي مع السماح ببيانات الموقع.";
      pairing=false;$("pairCancel").disabled=$("pairConfirm").disabled=false;return
    }
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/access/pair"),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({invite,device}),signal:AbortSignal.timeout(15000)});
      if(!response.ok){
        if(previous)await ownerStore("save",previous);else await ownerStore("clear");
        $("pairInfo").textContent=response.status===403?"الرابط مستخدم أو منتهي. افتح الرابط العادي إذا سبق اعتمادك.":"تعذر الاعتماد. حاول مرة ثانية.";
        return
      }
      invite="";accessToken=device;$("pairDialog").close();
      setStatus("تم اعتماد هذا المتصفح للدخول التلقائي.");weightLanding();refreshAccess();loadModels();loadImageModels();
    }catch{
      $("pairInfo").textContent="انقطع الاتصال. افتح الموقع العادي للتحقق من الاعتماد قبل إعادة المحاولة.";
    }finally{pairing=false;$("pairCancel").disabled=$("pairConfirm").disabled=false}
  };
  function openAccessDialog(){
    if($("settingsDialog").open)$("settingsDialog").close();
    $("accessResult").textContent="";$("accessPassword").value="";
    if(!$("accessDialog").open)$("accessDialog").showModal();
  }
  $("openAccess").addEventListener("click",openAccessDialog);
  $("closeAccess").addEventListener("click",()=>{$("accessPassword").value="";$("accessDialog").close()});
  $("loginAccess").addEventListener("click",async()=>{
    const token=$("accessPassword").value.trim();$("accessPassword").value="";
    if(!token){$("accessResult").textContent="الصق رابط الاعتماد أو أدخل رمز الدخول.";return}
    const code=parseTrustLink(token);
    if(code){
      invite=code;
      $("accessDialog").close();
      await startOwner();
      return
    }
    if(/^(https?:|#trust=)/i.test(token)||token.includes("#trust=")){
      $("accessResult").textContent="الرابط غير مكتمل. انسخ رابط الاعتماد من الرسالة الأصلية كاملًا.";
      return
    }
    const b=$("loginAccess");b.disabled=true;accessToken=token;
    try{
      const data=await refreshAccess();
      if(!data){accessToken="";$("accessResult").textContent="تعذر الاتصال، حاول مرة أخرى.";return}
      if(!data.configured){accessToken="";$("accessResult").textContent="لم تُفعّل الحماية في Worker بعد. أضف MYAI_ACCESS_TOKEN أولًا.";return}
      if(!data.authenticated){accessToken="";$("accessResult").textContent="رمز الدخول غير صحيح.";return}
      $("accessDialog").close();setStatus("تم تسجيل دخول المالك.");weightLanding();await Promise.all([loadModels(),loadImageModels()]);
    }finally{b.disabled=false}
  });
  $("logoutAccess").addEventListener("click",async()=>{
    if(busy){alert("أنه الطلب الحالي أولًا.");return}
    if(accessToken){
      try{const r=await apiFetch(new URL("/api/live",API_URL),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action:"revoke"}),signal:AbortSignal.timeout(4000)});if(!r.ok)throw Error()}
      catch{alert("تعذر إلغاء جلسات المرشد. ستنتهي تلقائيًا خلال ٢٠ دقيقة.")}
    }
    if(isBrowserToken(accessToken)){
      try{const res=await apiFetch(API_URL.replace("/api/chat","/api/access/forget"),{method:"POST"});if(!res.ok)throw Error()}
      catch{alert("تعذر إلغاء الاعتماد على الخادم. سنحذف بيانات هذا المتصفح محليًا.")}
    }
    accessToken="";
    try{await ownerStore("clear")}catch{alert("تعذر نسيان الجهاز. امسح بيانات الموقع من المتصفح.")}
    memoryKey=null;clearTimeout(memorySyncTimer);$("memoryStatus").textContent="الذاكرة السحابية مقفلة.";refreshAccess();setStatus("تم تسجيل الخروج من API. المحادثات المحلية باقية على الجهاز.");
  });
  $("openPython").addEventListener("click",()=>{$("settingsDialog").close();$("pythonDialog").showModal()});
  $("closePython").addEventListener("click",()=>{$("pythonDialog").close()});
  $("runPython").addEventListener("click",async()=>{
    const out=$("pythonOutput"),code=$("pythonCode").value.trim();
    if(!code){out.textContent="اكتب كودًا أولًا.";return}
    if(!accessToken){out.textContent="سجّل الدخول بعد تفعيل حماية المالك أولًا.";return}
    if(!confirm("هل راجعت الكود وتريد تشغيله فعليًا في جلسة Colab الخاصة بك؟"))return;
    const b=$("runPython");b.disabled=true;out.textContent="يجري تنفيذ Python...";
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/python"),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({code,confirmed:true}),signal:AbortSignal.timeout(120000)});
      const data=await response.json();
      out.textContent=response.ok?(data.output||"اكتمل التنفيذ دون نص ظاهر."):String(data.error||"تعذر التنفيذ.");
    }catch(e){out.textContent="تعذر الاتصال بمختبر Python: "+String(e.message||"خطأ")}finally{b.disabled=false}
  });
  $("copyPythonOutput").addEventListener("click",async()=>{try{await navigator.clipboard.writeText($("pythonOutput").textContent||"")}catch{setStatus("تعذر النسخ.")}});
