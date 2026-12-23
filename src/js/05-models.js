  const q30Id="huihui-qwen3-coder-30b-a3b-abliterated-colab";
  let q30Timer,q30Busy=false;
  async function checkQ30(start){
    if(q30Busy)return;
    clearTimeout(q30Timer);
    q30Busy=true;
    $("q30Start").disabled=$("q30Check").disabled=true;
    const el=$("q30State");
    el.textContent=start?"جارٍ طلب جلسة T4…":"جارٍ فحص الجلسة…";
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/colab/qwen30"),{method:start?"POST":"GET",signal:AbortSignal.timeout(125000)});
      const r=await response.json();
      if(!response.ok)throw Error(r.error||"تعذّر الاتصال.");
      el.textContent=r.state==="ready"?"جاهز · نجح اختبار توليد رد على Colab":r.state==="building"?"جارٍ التجهيز · "+(r.stage||"يرجى الانتظار"):r.error||"لم يبدأ التجهيز بعد.";
      if(r.state==="building"&&selectedModel===q30Id)q30Timer=setTimeout(()=>{if(selectedModel===q30Id&&!document.hidden)checkQ30(false)},30000);
    }catch(e){el.textContent=e.message||"تعذر فحص الجلسة."}
    finally{q30Busy=false;$("q30Start").disabled=$("q30Check").disabled=false}
  }
  $("q30Start").onclick=()=>checkQ30(true);
  $("q30Check").onclick=()=>checkQ30(false);
  async function loadModels(){
    const select=$("textModelSelect"),status=$("modelCatalogStatus");
    if(!select)return;
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/models"),{headers:{"Accept":"application/json"}});
      const data=await response.json();
      if(!response.ok||!Array.isArray(data.models)||!data.models.length)throw new Error(data.error||"لا توجد نماذج مجانية متاحة.");
      select.innerHTML="";
      const priority=id=>id===freePrimary?0:id==="inferway/qwen3.8-27b-uncensored"?1:id===ou1214Id?3:2;
      data.models.sort((a,b)=>priority(a.id)-priority(b.id));
      data.models.forEach(model=>{
        const option=document.createElement("option");
        option.value=model.id;
        option.textContent=model.id===ou1214Id?"DeepSeek 1214 · مدفوع":model.label||model.id;
        select.appendChild(option);
      });
      freeGroq.disabled=!data.groqBackupReady;
      $("ouStatus").textContent="١. Qwen4 35B أولًا، ٢. Qwen3.8 27B احتياطي، ٣. GPT-OSS 120B عبر Groq بعد تأكيد الخطة. لا تحويل تلقائي إلى DeepSeek المدفوع."+(data.groqBackupReady?"":" مفتاح Groq غير متاح.");
      catalogModels=data.models.slice();$("monitorModels").textContent="النماذج في القائمة: "+catalogModels.length+" (الحصص غير مؤكدة).";
      selectedModel=localStorage.getItem(selectionKey)||freePrimary;
      if(!data.models.some(m=>m.id===selectedModel))selectedModel=data.models.find(m=>m.id===freePrimary)?.id||data.models.find(m=>m.provider==="inferway")?.id||"";
      select.value=selectedModel;
      // Remember only an explicit change, never a temporary catalog fallback.
      select.disabled=false;
      updateModelShortcut();
      status.textContent="تم تحميل "+data.models.length+" نموذج؛ Inferway: "+(data.providerCounts?.inferway||0)+"، Token Harbor: "+(data.providerCounts?.tokenharbor||0)+"، Colab T4: "+(data.providerCounts?.colab||0)+". منها "+(data.uncensoredCount||0)+" مصنف Uncensored.";
      select.onchange=()=>{
        selectedModel=select.value;
        updateModelShortcut();
        localStorage.setItem(selectionKey,selectedModel);
        setStatus("تم اختيار النموذج النصي: "+selectedModel);
      };
    }catch(error){
      select.innerHTML='<option value="">تعذر تحميل القائمة</option>';
      select.disabled=true;
      status.textContent=error.message||"تعذر تحميل قائمة النماذج.";
    }
  }
