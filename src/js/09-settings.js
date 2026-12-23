  const priorOpenSettings = null;
  function openSettings(tab="general"){showSettingsTab(typeof tab==="string"?tab:"general");$("settingsDialog").showModal();refreshColabStatus()}

  $("memoryUnlock").addEventListener("click",unlockMemory);
  $("memoryCopyCode").addEventListener("click",async()=>{
    if(!memoryVaultId){$("memoryStatus").textContent="افتح الذاكرة أولًا لإنشاء رمز الاستعادة.";return}
    try{await navigator.clipboard.writeText(memoryVaultId);$("memoryStatus").textContent="تم نسخ رمز الاستعادة. احتفظ به في مكان آمن."}
    catch{$("memoryStatus").textContent="رمز الاستعادة: "+memoryVaultId}
  });
  $("memoryLock").addEventListener("click",()=>{memoryKey=null;$("memoryStatus").textContent="تم قفل الذاكرة. لن تتم مزامنة تغييرات جديدة حتى تفتحها مجددًا."});
  $("settings").addEventListener("click",openSettings);
  $("sideSettings").addEventListener("click",()=>{closeSidebar();openSettings()});
  $("closeSettings").addEventListener("click",()=>$("settingsDialog").close());
  $("sideClose").addEventListener("click",closeSidebar);
  $("sidebarToggle").addEventListener("click",openSidebar);
  $("sideBackdrop").addEventListener("click",closeSidebar);
  $("sideNewChat").addEventListener("click",()=>{makeChat();closeSidebar();setStatus("")});
  document.querySelectorAll("[data-tab]").forEach(b=>b.addEventListener("click",()=>showSettingsTab(b.dataset.tab)));
  $("settingsNewChat").addEventListener("click",()=>{makeChat();$("settingsDialog").close();setStatus("بدأت محادثة جديدة.")});
  $("clearHistory").addEventListener("click",()=>{
    if(!confirm("سيتم حذف جميع المحادثات المحفوظة على هذا الجهاز. هل تريد المتابعة؟"))return;
    chats=[];activeId="";makeChat();setStatus("تم حذف سجل المحادثات من هذا الجهاز.");$("settingsDialog").close();
  });
  $("newChat").addEventListener("click",()=>{makeChat();setStatus("")});
  function updateModelShortcut(){
    const select=$("textModelSelect"),b=$("modelShortcut");
    const full=select.selectedOptions[0]?.textContent||"النموذج";
    let short=full;
    $("q30Box").hidden=select.value!==q30Id;
    if(select.value===ou1214Id)short="DeepSeek 1214";
    else if(select.value===q30Id)short="Qwen3-Coder 30B";
    else if(/kaggle/i.test(full))short="Kaggle · Qwen 9B";
    else if(/deepseek/i.test(full))short="DeepSeek";
    else if(/qwen/i.test(full))short="Qwen";
    else if(/glm/i.test(full))short="GLM";
    else if(/kimi/i.test(full))short="Kimi";
    else if(/gemma/i.test(full))short="Gemma";
    $("modelLabel").textContent=short;
    $("modelCost").textContent=select.value===ou1214Id?"مدفوع · بحث وملفات":"";
    $("searchNote").textContent=select.value===ou1214Id?"DeepSeek · بلا حد يومي من المشروع، حسب حصة Tavily":"Groq · 20 محاولة يوميًا للموقع";
    $("returnDefault").hidden=select.value===freePrimary||!catalogModels.some(m=>m.id===freePrimary);
    b.setAttribute("aria-label","النموذج الحالي: "+full+"، اضغط للتغيير");
    b.title=select.selectedOptions[0]?.textContent||"اختيار النموذج";
  }
  $("returnDefault").onclick=()=>{
    $("textModelSelect").value=freePrimary;
    $("textModelSelect").dispatchEvent(new Event("change"));
  };
  $("viewChat").onclick=()=>$("prompt").focus();
  $("modelShortcut").addEventListener("click",()=>openSettings("models"));
  $("historySearch").addEventListener("input",renderHistory);
  $("messages").addEventListener("click",e=>{
    const card=e.target.closest("[data-starter]");
    if(!card||busy)return;
    if(card.dataset.starter==="image"){$("imageStudioOpen").click();return}
    $("workModes").querySelector(card.dataset.starter==="code"?'[data-task="code"]':'[data-task=""]').click();
    const templates={write:"ساعدني في كتابة ",learn:"اشرح لي ",code:"ساعدني في برمجة "};
    const p=$("prompt");if(!p.value.trim())p.value=templates[card.dataset.starter]||"";
    p.dispatchEvent(new Event("input"));p.focus();p.setSelectionRange(p.value.length,p.value.length);
  });
  function applyTheme(theme){
    document.documentElement.dataset.theme=theme;
    $("themeToggle").textContent=theme==="light"?"تفعيل الوضع الداكن":"تفعيل الوضع الفاتح";
    document.querySelector('meta[name="theme-color"]').content=theme==="light"?"#e4e7d8":"#262a1b";
  }
  applyTheme(localStorage.getItem("myai_theme_v1")==="dark"?"dark":"light");
  $("themeToggle").addEventListener("click",()=>{
    const theme=document.documentElement.dataset.theme==="light"?"dark":"light";
    applyTheme(theme);localStorage.setItem("myai_theme_v1",theme);
  });
  function refreshProjects(){
    const select=$("projectFilter");if(!select)return;
    const names=[...new Set(chats.map(c=>c.project).filter(x=>typeof x==="string"&&x))].sort();
    if(projectFilter&&!names.includes(projectFilter))projectFilter="";
    select.replaceChildren(new Option("جميع المشاريع",""));
    names.forEach(n=>select.add(new Option(n,n)));select.value=projectFilter;
  }
  $("projectFilter").addEventListener("change",()=>{projectFilter=$("projectFilter").value;renderHistory()});
  $("assignProject").addEventListener("click",()=>{
    const c=current();if(!c)return;
    const value=prompt("اسم المشروع (اتركه فارغًا لإزالة التصنيف):",c.project||"");
    if(value===null)return;
    c.project=value.trim().slice(0,60);save();$("projectStatus").textContent=c.project?"المشروع: "+c.project:"أزيل التصنيف.";
  });
  $("answerStyle").value=["balanced","brief","detailed"].includes(preferences.style)?preferences.style:"balanced";
  $("answerLanguage").value=["auto","ar","en"].includes(preferences.language)?preferences.language:"auto";
  $("autoModel").checked=preferences.autoModel===true;
  function storePreferences(){
    preferences={style:$("answerStyle").value,language:$("answerLanguage").value,autoModel:$("autoModel").checked};
    localStorage.setItem("myai_preferences_v1",JSON.stringify(preferences));
  }
  $("savePreferences").addEventListener("click",()=>{storePreferences();alert("تم حفظ التفضيلات على هذا الجهاز.")});
  $("autoModel").addEventListener("change",()=>{preferences.autoModel=$("autoModel").checked;localStorage.setItem("myai_preferences_v1",JSON.stringify(preferences))});
  $("refreshMonitor").addEventListener("click",async()=>{
    const b=$("refreshMonitor");b.disabled=true;
    try{await loadModels();const response=await apiFetch(API_URL.replace("/api/chat","/api/kaggle/status"),{cache:"no-store",signal:AbortSignal.timeout(10000)});const data=await response.json();$("monitorKaggle").textContent=response.ok?(data.connected?"Kaggle: متصل بالجسر":"Kaggle: غير متصل بالجسر"):"Kaggle: تعذر التحقق."}catch{$("monitorKaggle").textContent="Kaggle: تعذر التحقق."}finally{b.disabled=false}
  });
  const coderId="@cf/qwen/qwen2.5-coder-32b-instruct";
  function chooseModel(text){
    if(selectedModel===ou1214Id||selectedModel===coderId||selectedModel===q30Id)return selectedModel;
    if(!preferences.autoModel||webSearchEnabled||pendingImages.length)return selectedModel;
    if(/(colab|كولاب|python|بايثون|execute|نفذ|نفّذ|شغل|شغّل)/i.test(text))return selectedModel;
    const available=catalogModels.filter(m=>m.provider==="inferway"&&typeof m.id==="string");
    return available.find(m=>m.id===selectedModel)?.id||available.find(m=>m.provider==="inferway")?.id||available[0]?.id||selectedModel;
  }
  $("autoFallback").checked=fallbackEnabled;
  $("autoFallback").addEventListener("change",()=>{
    if($("autoFallback").checked&&!confirm("السماح بالتحويل إلى Qwen3.8 ثم Groq إن فُعّل عند بلوغ حد Inferway؟ يشمل النص والسجل والتفضيلات.")){$("autoFallback").checked=false;return}
    fallbackEnabled=$("autoFallback").checked;localStorage.setItem("myai_quota_order_v1",fallbackEnabled?"1":"0");
  });
  $("autoMemory").checked=autoMemoryEnabled;
  $("autoMemory").addEventListener("change",()=>{autoMemoryEnabled=$("autoMemory").checked;localStorage.setItem("myai_auto_memory_v1",autoMemoryEnabled?"1":"0")});
  function maybeSuggestMemory(text){
    if(!autoMemoryEnabled||typeof text!=="string"||text.length>220)return;
    const match=text.trim().match(/^(?:أنا أفضّل|أنا أفضل|أفضّل|أفضل أن|تذكّر أنني أفضّل|تذكر أنني أفضل|تذكر أني أفضل|I prefer)\s+(.+)$/i);
    if(!match||/[\n\r]/.test(match[1])||/(كلمة مرور|رمز|سر|مفتاح|بطاقة|حساب|رقم|عنوان|مرض|دين|سياس|password|token|secret|key|address|credit|medical|religion|politic)/i.test(match[1]))return;
    const note=text.trim();
    if(personalMemory.includes(note)||personalMemory.length+note.length+1>1200)return;
    if(confirm("إضافة هذا التفضيل إلى ذاكرتك الشخصية على الجهاز؟\n\n"+note)){
      personalMemory=(personalMemory?personalMemory+"\n":"")+note;$("personalMemory").value=personalMemory;localStorage.setItem("myai_personal_memory_v1",personalMemory);
    }
  }
