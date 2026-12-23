  // Weight lab uses only the owner's existing API session. Never attach chat history.
  (()=>{
    const el=k=>$("wt"+k), panel=$("panel-weights");
    const labels={train_lora:"تدريب LoRA تجريبي",read_weights:"قراءة عيّنة من الأوزان",analyze_layers:"تحليل الطبقة",modify_weights:"تعديل الأوزان",compare_weights:"مقارنة طبقة بنسخة أخرى",merge_models:"دمج نموذجين",quantize_model:"تحويل صيغة GGUF",test_model:"اختبار النسخة",save_model:"حفظ نسخة مستقلة",rollback_model:"استرجاع نسخة"};
    const help={train_lora:"يدرّب مصفوفتين منخفضتي الرتبة لكل طبقة Q/V باستخدام PyTorch. مجموعة أمثلة مدمجة صغيرة، واختبار loss منفصل. يحفظ نسخة فقط إذا تحسنت النتيجة التجريبية، ولا يغيّر أوزان الدردشة.",read_weights:"يعرض أول ثماني قيم مع نوعها وأبعاد المصفوفة.",analyze_layers:"يحسب المدى والمتوسط والجذر التربيعي لمتوسط المربعات لكل قيم الطبقة.",modify_weights:"يضرب كل أوزان الطبقة في المعامل المحدد ويحفظ الناتج كنسخة جديدة. جرّب تغييرًا صغيرًا ثم قارن النتائج.",compare_weights:"يعرض مقدار الفرق بين أوزان الطبقة الحالية والنسخة المرجعية.",merge_models:"ينشئ نسخة بالمتوسط الموزون بعد التحقق من توافق البنية. قد يتطلب تنزيل نموذج إضافي.",quantize_model:"يستخدم llama.cpp. تحويل الملف المكمّم إلى F16 لا يعيد الدقة المفقودة وقد يحتاج مساحة أكبر بكثير.",test_model:"يفحص أبعاد المصفوفات والقيم غير الصالحة. يشغّل أيضًا تمريرًا تجريبيًا للنموذج المصغّر ونسخة 0.5B. لا يقيس الذكاء.",save_model:"ينسخ الملفات داخل جلسة Colab ويتحقق من البصمة. تبقى النسخة متاحة حتى تنتهي الجلسة.",rollback_model:"يبدّل النسخة النشطة في المختبر فقط، ويحتفظ ببقية النسخ."};
    const sources={demo:"تجربة بأوزان صغيرة مولّدة محليًا للاختبار. لا تحتاج تنزيل نموذج كبير.",q4:"نسخة Heretic المكمّمة، نحو 5.5 GB قبل النسخ. تدعم تعديل معاملات التكميم للطبقات المتوافقة.",nine:"نسخة Heretic عالية الدقة، نحو 18.8 GB قبل النسخ. تتطلب مساحة إضافية مماثلة عند التعديل.",mini:"نسخة Instruct بحجم 1 GB تقريبًا. تقدر تدمجها مع نسخة Base المتوافقة.",coder:"نسخة Huihui المكمّمة، نحو 13.3 GB قبل النسخ. يتطلب التعديل مساحة لنسخة ثانية."};
    const errors={no_gain:"لم يتحسن اختبار loss؛ بقيت النسخة السابقة دون تغيير.",disk:"مساحة Colab غير كافية لنسخة جديدة.",checksum:"تعذر التحقق من بصمة الأوزان.",stale:"تغيّرت النسخة النشطة. حدّث الحالة.",missing:"ملفات الجلسة غير متاحة. أعد التجهيز.",different:"البنية أو المفردات غير متوافقة.",dtype:"صيغة هذه الطبقة لا تدعم التعديل. اختر طبقة أخرى.",unchanged:"لم تتغير القيم بالدقة المتاحة. لم ننشئ نسخة.",nonfinite:"فشل فحص القيم الرقمية.",limit:"بلغت حد نسخ الجلسة.",interrupted:"توقفت المهمة. تحقق من جلسة Colab.",busy:"هناك عملية أخرى في المختبر. انتظر ثم حدّث الحالة.",tensor:"اسم الطبقة غير متاح.",version:"النسخة غير متاحة.",runtime:"تعذّر إكمال العملية في Colab. تحقق من المساحة والاتصال والحزم.",format:"ملف الأوزان أو أبعاده غير مدعومة."};
    const model=()=>el("Model").value, tool=()=>el("Tool").value;
    const uid=()=>crypto.randomUUID().replaceAll("-","").slice(0,12);
    const usesTensor=t=>["read_weights","analyze_layers","modify_weights","compare_weights"].includes(t);
    const visible=()=>panel.classList.contains("active")&&$("settingsDialog").open&&!document.hidden;
    let active="",offset=0,search="",total=0,pending=false,running=false,paid=false,timer,until=0;
    function status(msg,bad=false){el("Status").textContent=msg;el("Status").dataset.error=String(bad)}
    function note(msg,bad=false){el("Note").textContent=msg;el("Note").dataset.error=String(bad)}
    function lock(){
      for(const item of panel.querySelectorAll("input,textarea,select,button"))item.disabled=pending;
      el("Back").disabled=el("Link").disabled=false;
      el("Prev").disabled=pending||offset<10;
      el("Next").disabled=pending||offset+10>=total;
      el("Run").disabled=pending||running||!active||(usesTensor(tool())&&!el("Tensor").value);
      el("Prepare").disabled=pending||running;
      el("Log").hidden=!active||running;
      el("Plan").disabled=pending||running||!paid||!el("Tensor").value;
    }
    function fields(manual=true){
      const t=tool();
      el("ScaleField").hidden=t!=="modify_weights";
      el("MergeField").hidden=t!=="merge_models";
      el("FormatField").hidden=t!=="quantize_model";
      el("VersionField").hidden=!["rollback_model","compare_weights"].includes(t);
      el("Help").textContent=help[t]||"";
      el("Peer").textContent=model()==="demo"?"حصة النسخة المصغّرة الثانية من 0 إلى 1":"حصة Qwen2.5 Base من 0 إلى 1";
      el("Name").textContent=el("Tensor").value;
      el("Heading").textContent=manual?"تنفيذ يدوي دون رصيد DeepSeek":"اقتراح DeepSeek جاهز للمراجعة";
      if(manual)note("");
      lock();
    }
    function reset(){
      clearTimeout(timer);
      active=search="";offset=total=0;running=paid=false;until=0;
      for(const k of ["Active","Controls","Report"])el(k).hidden=true;
      el("Source").textContent=sources[model()];
      el("Goal").value=el("Search").value=el("Output").textContent="";
      el("Tensor").replaceChildren();el("Version").replaceChildren();
      const opts=Object.keys(labels).filter(k=>["merge_models","train_lora"].includes(k)?["mini","demo"].includes(model()):k==="quantize_model"?["q4","coder"].includes(model()):true);
      el("Tool").replaceChildren(...opts.map(k=>new Option(labels[k],k)));
      el("Tool").value="analyze_layers";
      el("Prepare").textContent="تجهيز النسخة";
      status("جهّز نسخة أو حدّث الحالة للرجوع إلى جلسة سابقة.");
      fields();
    }
    function output(r){
      el("Report").hidden=!r;
      if(!r)return;
      const names={lossBefore:"Loss قبل التدريب",lossAfter:"Loss بعد التدريب",trainSteps:"خطوات التدريب",loraRank:"رتبة LoRA",trainable:"الأوزان القابلة للتدريب",baseSha256:"بصمة النسخة الأصلية",tensor:"الطبقة",count:"عدد القيم",mean:"المتوسط",rms:"RMS",rmsChange:"فرق RMS",low:"أدنى قيمة",high:"أعلى قيمة",dtype:"الدقة",shape:"الأبعاد",sample:"عيّنة",size:"حجم ملف الأوزان",previous:"النسخة السابقة",active:"النسخة النشطة",path:"مسار النسخة داخل Colab",sha256:"بصمة SHA-256",tensors:"عدد المصفوفات",finite:"القيم سليمة",forward:"تمرير تجريبي",top:"رقم الرمز الأعلى"};
      const fmt=(v,k)=>v===true?"نعم":v===false?"لم يُنفّذ":k==="size"?(v/1e6).toFixed(2)+" MB":Array.isArray(v)?v.map(x=>fmt(x)).join("  "):typeof v==="number"?String(Number(v.toPrecision(7))):String(v);
      el("Output").textContent=Object.entries(r).filter(([k,v])=>Object.hasOwn(names,k)&&v!=null).map(([k,v])=>names[k]+"  "+fmt(v,k)).join("\n");
      el("Report").open=true;
    }
    async function api(body){
      const r=await apiFetch(new URL("/api/weights",API_URL),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({model:model(),...body}),signal:AbortSignal.timeout(125000)});
      const data=await r.json();
      if(!r.ok||data.state==="blocked")throw Error(data.error||errors[data.reason]||"تعذّر تنفيذ الطلب.");
      return data;
    }
    function paint(d){
      running=d.state==="running"||!!d.busy;paid=!!d.paidReady;
      active=d.active||"";total=d.total||0;
      el("Controls").hidden=el("Active").hidden=!active;
      el("Active").textContent="النسخة النشطة · "+(active==="original"?"الأصل":active)+"  /  "+(d.versions||[]).length+" نسخ";
      el("Prepare").textContent=active?"إعادة الاتصال":"تجهيز النسخة";
      const prev=el("Tensor").value;
      el("Tensor").replaceChildren(...(d.tensors||[]).map(t=>new Option(t,t)));
      if(d.tensors?.includes(prev))el("Tensor").value=prev;
      el("Page").textContent=total?(offset+1)+"–"+Math.min(offset+10,total)+" / "+total:"0";
      el("Version").replaceChildren(...(d.versions||[]).map(v=>new Option(v==="original"?"النسخة الأصلية":v,v)));
      fields();
      if(!paid&&active)note("خدمة DeepSeek غير متاحة حاليًا. تقدر تستخدم الأدوات اليدوية.");
      if(!total&&active)el("Name").textContent="ما لقينا طبقة مطابقة.";
      if(d.state==="failed")status((errors[d.reason]||"توقفت العملية.")+(d.detail?" ("+d.detail+")":""),true);
      else if(running)status(({install:"جارٍ تثبيت حزم المعالجة للمرة الأولى…",llama:"جارٍ بناء محرك llama.cpp…",prepare:"جارٍ تجهيز نسخة الأوزان…"})[d.stage]||"المختبر مشغول، نحدّث الحالة تلقائيًا…");
      else if(!active)status("ما فيه نسخة جاهزة لهذه الجلسة.");
      else status(d.tool==="prepare"?"جاهز للاستخدام.":"اكتملت عملية «"+(labels[d.tool]||"الأوزان")+"».");
      output(d.result);
    }
    async function waitFor(task,forPlan=false){
      if(pending)return;
      pending=true;lock();clearTimeout(timer);
      try{await task()}catch(e){
        const msg=e instanceof TypeError||e.name==="TimeoutError"?"انقطع الاتصال. حدّث الحالة قبل إعادة المحاولة.":e.message;
        if(forPlan)note(msg,true);else status(msg,true);
        running=false;
      }finally{
        pending=false;lock();
        if(running&&visible()&&Date.now()<until)timer=setTimeout(()=>refresh(false),8000);
        else if(running&&visible())status("توقّف التحديث التلقائي. اضغط تحديث الحالة لمتابعة المهمة.");
      }
    }
    const read=async()=>paint(await api({action:"status",search,offset}));
    function refresh(start=true){
      if(start)until=Date.now()+3600000;
      return waitFor(read);
    }
    const goTop=()=>{if(visible())$("settingsDialog").scrollTop=0};
    function dispatch(body){
      until=Date.now()+3600000;
      return waitFor(async()=>{
        status("جارٍ إرسال العملية إلى Colab…");goTop();
        el("Report").hidden=true;
        const d=await api({...body,id:uid()});
        running=d.state==="running";
        if(running)status("بدأت المهمة في Colab. تقدر ترجع لها من تحديث الحالة.");
        else await read();
      });
    }
    el("Prepare").onclick=()=>{
      if(confirm(sources[model()]+"\nتجهيز نسخة مستقلة في Colab CPU قد يستهلك من حصة الجلسة ويتطلب تثبيت حزم. ما فيه استدعاء مدفوع لـ DeepSeek. متابعة؟"))dispatch({action:"prepare",confirmCpu:true});
    };
    el("Log").onclick=()=>waitFor(async()=>{
      const entries=[];
      let page;
      do{
        page=await api({action:"history",base:active,offset:entries.length});
        if(!page.versions?.length||page.total>40)throw Error("تعذّر قراءة السجل.");
        entries.push(...page.versions);
      }while(entries.length<page.total);
      const record={model:model(),active,source:page.source,versions:entries};
      const a=document.createElement("a");
      a.href=URL.createObjectURL(new Blob([JSON.stringify(record,null,2)],{type:"application/json"}));
      a.download="MY-AI-"+model()+"-"+active+".json";
      document.body.append(a);a.click();a.remove();
      setTimeout(()=>URL.revokeObjectURL(a.href),30000);
      status("جهّزنا سجل المعاملات والنسخ. ملفات الأوزان تبقى داخل جلسة Colab.");
    });
    el("Refresh").onclick=()=>refresh();
    el("Model").onchange=reset;
    el("Find").onclick=()=>{search=el("Search").value.trim();offset=0;refresh()};
    el("Search").onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();el("Find").click()}};
    el("Prev").onclick=()=>{offset=Math.max(0,offset-10);refresh()};
    el("Next").onclick=()=>{offset+=10;refresh()};
    for(const k of ["Tool","Version","Tensor","Format","Merge","Scale","Goal"])el(k).oninput=()=>fields();
    el("Plan").onclick=()=>{
      const goal=el("Goal").value.trim();
      if(!goal)return note("اكتب طلبك أولًا.",true);
      if(!confirm("إرسال طلب مدفوع واحد إلى DeepSeek 1214 لاختيار عملية؟ راجع اقتراحه قبل التنفيذ."))return;
      waitFor(async()=>{
        note("جارٍ مراجعة الطلب مع DeepSeek…");
        const d=await api({action:"plan",confirmPaid:true,base:active,tensor:el("Tensor").value,id:uid(),goal});
        if(d.base!==active||d.model!==model()||d.tensor!==el("Tensor").value)throw Error("تغيّر الهدف. راجع النسخة.");
        const c=d.command;
        el("Tool").value=c.tool;
        if(c.factor!=null)el("Scale").value=c.factor;
        if(c.weight!=null)el("Merge").value=c.weight;
        if(c.version)el("Version").value=c.version;
        if(c.format)el("Format").value=c.format;
        fields(false);
        note("اقترح النموذج «"+labels[c.tool]+"». راجع التفاصيل تحت ثم اضغط تنفيذ العملية.");
        el("Editor").scrollIntoView({block:"nearest"});
      },true);
    };
    el("Run").onclick=()=>{
      const t=tool(),c={tool:t},tensor=el("Tensor").value;
      if(t==="modify_weights"){
        c.factor=Number(el("Scale").value);
        if(!(c.factor>=.5&&c.factor<=1.5&&c.factor!==1))return alert("اختر معاملًا من 0.5 إلى 1.5 يختلف عن 1.");
      }
      if(t==="merge_models"){
        c.weight=Number(el("Merge").value);
        if(!(c.weight>0&&c.weight<1))return alert("اختر حصة أكبر من صفر وأقل من 1.");
      }
      if(t==="quantize_model")c.format=el("Format").value;
      if(["rollback_model","compare_weights"].includes(t))c.version=el("Version").value;
      const params=[labels[t],el("Model").selectedOptions[0].textContent,"النسخة "+active,usesTensor(t)?tensor:"",c.factor?"× "+c.factor:"",c.weight?"حصة الدمج "+c.weight:"",c.format,c.version,help[t],"متابعة؟"].filter(Boolean);
      if(confirm(params.join("\n")))dispatch({action:"run",base:active,tensor,command:c,confirmRun:true});
    };
    el("Back").onclick=()=>showSettingsTab("tools");
    el("Link").onclick=()=>showSettingsTab("colab");
    el("Open").onclick=()=>{showSettingsTab("weights");if(running)refresh()};
    $("settingsDialog").addEventListener("close",()=>clearTimeout(timer));
    document.addEventListener("visibilitychange",()=>{if(visible()&&running&&!pending)refresh()});
    $("logoutAccess").addEventListener("click",reset);
    reset();
  })();
  let wantsWeights=new URLSearchParams(location.search).get("weights")==="1";
  function weightLanding(){
    if(!wantsWeights)return;
    wantsWeights=false;
    if(!$("settingsDialog").open)openSettings("weights");else showSettingsTab("weights");
  }
