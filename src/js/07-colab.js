  async function refreshColabStatus(){
    const el=$("colabConnectionStatus");
    if(!el)return;
    el.textContent="جارٍ التحقق من Google Colab...";
    try{
      const response=await fetch("https://my-ai-colab-status.m-j-d-22002233.workers.dev/connection/status",{headers:{"Accept":"application/json"},cache:"no-store"});
      const data=await response.json();
      if(!response.ok)throw new Error(data.error||("HTTP "+response.status));
      if(data.connected){
        const when=data.updated_at?new Date(data.updated_at).toLocaleString("ar-SA"):"";
        el.textContent="متصل · تم حفظ تفويض Google بنجاح"+(when?" · "+when:"");
      }else{
        el.textContent="غير متصل · اربط حساب Google Colab أولًا.";
      }
    }catch(error){el.textContent="تعذر التحقق من الحالة: "+(error.message||"خطأ اتصال");}
  }
  $("colabConnect").addEventListener("click",()=>window.open("https://my-ai-colab-bridge.m-j-d-22002233.workers.dev/auth/start","_blank","noopener"));
  $("colabRefresh").addEventListener("click",refreshColabStatus);
  $("colabTestTools").addEventListener("click",async()=>{
    const el=$("colabToolsStatus");el.textContent="جارٍ اختبار اتصال MCP وقراءة الجلسات...";
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/colab/test"),{headers:{"Accept":"application/json"},cache:"no-store"});
      const data=await response.json();
      if(!response.ok||!data.connected)throw new Error(data.error||("HTTP "+response.status));
      const names=(data.availableTools||[]).join("، ");
      const runtimes=(data.runtimes||[]).map(x=>x.name+" ("+(x.runtimeSpec?.accelerator||"CPU")+")").join("، ");
      const specsRoot=data.runtimeSpecs||{};
      const specs=Array.isArray(specsRoot)?specs:(specsRoot.runtimeSpecs||specsRoot.specs||specsRoot.runtimes||[]);
      const specLines=specs.map(s=>(s.runtimeType||s.variant||s.type||"نوع غير محدد")+" / "+(s.accelerator||s.acceleratorType||"غير محدد")+" / "+(s.shape||"شكل غير محدد")+" / "+(s.eligible===true?"متاح":s.eligible===false?"غير مؤهل":"الأهلية غير محددة"));
      const tier=data.subscription?.subscriptionTier||data.subscription?.tier||data.subscription?.subscription?.tier||"غير محدد";
      el.textContent="نجح اتصال MCP · الأدوات: "+names+" · الاشتراك: "+tier+(runtimes?" · Runtime: "+runtimes:" · لا يوجد Runtime نشط")+(specLines.length?" · مواصفات Colab: "+specLines.join("؛ "):" · تفاصيل المواصفات: "+JSON.stringify(data.runtimeSpecs||{}));
    }catch(error){el.textContent="فشل اختبار أدوات Colab: "+(error.message||"خطأ اتصال");}
  });

  let colabModelPoll=null;
  async function refreshColabModelStatus(){
    const el=$("colabModelSetupStatus");
    if(!el)return;
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/colab/model-status"),{headers:{"Accept":"application/json"},cache:"no-store"});
      const data=await response.json();
      if(!response.ok)throw new Error(data.error||("HTTP "+response.status));
      if(data.state==="ready"){
        if(colabModelPoll){clearInterval(colabModelPoll);colabModelPoll=null;}
        el.textContent="جاهز · محرك llama-cpp-python "+(data.engine_version||"")+" · أوزان Q4_K_M محمّلة. اختر Qwen3.5 9B من قائمة النماذج.";
      }else if(data.state==="failed"){
        if(colabModelPoll){clearInterval(colabModelPoll);colabModelPoll=null;}
        el.textContent="فشل التجهيز: "+(data.error||"راجع سجل البناء في Colab.");
      }else if(data.state==="building"){
        el.textContent="قيد التجهيز في الخلفية · "+(data.stage||"يرجى الانتظار")+" · اترك صفحة MY AI مفتوحة.";
      }else if(data.state==="not_started"){
        el.textContent="لم يبدأ تجهيز النموذج بعد. اضغط زر التجهيز.";
      }else{
        el.textContent="حالة التجهيز: "+(data.state||"غير معروفة")+" · "+(data.detail||data.error||"");
      }
    }catch(error){el.textContent="تعذر قراءة حالة النموذج: "+(error.message||"خطأ اتصال");}
  }
  $("colabModelSetup").addEventListener("click",async()=>{
    const button=$("colabModelSetup"),el=$("colabModelSetupStatus");
    button.disabled=true;el.textContent="يجري إنشاء جلسة GPU وربطها، ثم بدء تثبيت CUDA وتنزيل النموذج...";
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/colab/model-setup"),{method:"POST",headers:{"Accept":"application/json","Content-Type":"application/json"},body:"{}"});
      const data=await response.json().catch(()=>({}));
      if(!response.ok||!data.success)throw new Error(data.error||("HTTP "+response.status));
      el.textContent="بدأ التجهيز · "+(data.stage||data.state||"قيد التنفيذ")+" · Runtime T4: "+data.runtime.name;
      if(colabModelPoll)clearInterval(colabModelPoll);
      await refreshColabModelStatus();
      colabModelPoll=setInterval(refreshColabModelStatus,20000);
    }catch(error){el.textContent="تعذر بدء تجهيز النموذج: "+(error.message||"خطأ غير معروف");}
    finally{button.disabled=false;}
  });

  async function runColabCpuTest(){
    const response=await apiFetch(API_URL.replace("/api/chat","/api/colab/setup-test"),{
      method:"POST",
      headers:{"Content-Type":"application/json","Accept":"application/json"},
      body:JSON.stringify({task:"cpu-smoke-test"})
    });
    const data=await response.json().catch(()=>({}));
    if(!response.ok||!data.success)throw new Error(data.error||("HTTP "+response.status));
    return data;
  }
  $("colabSetupTest").addEventListener("click",async()=>{
    const el=$("colabSetupStatus"),button=$("colabSetupTest");
    button.disabled=true;el.textContent="يتحقق من Runtime CPU، وينشئه فقط إذا لم يكن موجودًا، ثم يشغّل print(1+1)...";
    try{
      const data=await runColabCpuTest();
      const output=data.output||"اكتمل الاختبار.";
      el.textContent="نجح اختبار Colab CPU · "+data.runtime.name+" · "+output;
      addMessage("assistant","**اختبار Google Colab CPU**\n- Runtime: "+data.runtime.name+"\n- الجلسة: "+data.session+"\n- الأمر: print(1+1)\n- النتيجة: "+output);
    }catch(error){el.textContent="تعذر اختبار Colab CPU: "+(error.message||"خطأ غير معروف");}
    finally{button.disabled=false}
  });
