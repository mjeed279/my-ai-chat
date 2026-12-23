  const API_URL = "https://my-ai-secure.m-j-d-22002233.workers.dev/api/chat";
  const CHATS_STORAGE = "myai_unlid_chats_v1";
  const ACTIVE_STORAGE = "myai_unlid_active_v1";
  const $ = id => document.getElementById(id);
  let chats = load(CHATS_STORAGE, []);
  let activeId = localStorage.getItem(ACTIVE_STORAGE) || "";
  let busy = false;
  let activeRequest = null;
  let failedRequest = null;
  let webSearchEnabled = false;
  let liveReply = null;
  let pendingImages = [];
  let pendingDocument = null;
  let accessToken = "";
  let accessConfigured = null;
  let voiceMode = false;
  const freePrimary="qwen/qwen4-35b-a3b-uncensored";
  let fallbackEnabled=localStorage.getItem("myai_quota_order_v1")!=="0";
  const freeGroq=$("groqPlanFree");
  freeGroq.checked=localStorage.getItem("myai_groq_free_confirmed")==="1";
  freeGroq.onchange=()=>localStorage.setItem("myai_groq_free_confirmed",freeGroq.checked?"1":"0");
  let autoMemoryEnabled = localStorage.getItem("myai_auto_memory_v1")==="1";
  let projectFilter = "";
  const ou1214Id="deepseek-v4.1-flash-1214-uncensored";
  let catalogModels = [];
  let preferences = load("myai_preferences_v1",{style:"balanced",language:"auto",autoModel:false});
  const selectionKey="myai_selected_text_model_v4";
  const savedLocalModel=localStorage.getItem(selectionKey);
  if(/^deepseek-v4-pro-qwen35-4b-uncensored-(colab|kaggle)$/.test(savedLocalModel))localStorage.setItem(selectionKey,"qwen35-9b-ultra-heretic-q4km-"+savedLocalModel.split("-").pop());
  let selectedModel=localStorage.getItem(selectionKey)||freePrimary;
  let memoryKey = null;
  let memoryVaultId = localStorage.getItem("myai_memory_vault_id_v1") || "";
  let memorySyncTimer = null;

  async function apiFetch(url,options={}){
    const target=new URL(url,location.href);
    const worker=new URL(API_URL);
    if(target.origin!==worker.origin)throw new Error("وجهة API غير مسموحة.");
    const headers=new Headers(options.headers||{});
    if(accessToken)headers.set("Authorization","Bearer "+accessToken);
    return fetch(target.href,{...options,headers,cache:options.cache||"no-store"});
  }
  async function refreshAccess(){
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/access/status"),{signal:AbortSignal.timeout(10000)});
      const data=await response.json();
      if(!response.ok||typeof data.configured!=="boolean")throw new Error("تعذر فحص الحماية.");
      accessConfigured=data.configured;
      $("accessState").textContent=!data.configured?"الحماية غير مفعّلة. أضف Secret باسم MYAI_ACCESS_TOKEN في Cloudflare.":data.authenticated?"تم تسجيل الدخول؛ طلبات Worker محمية.":"الحماية مفعّلة؛ سجّل الدخول.";
      return data;
    }catch{ $("accessState").textContent="تعذر فحص حالة الحماية.";return null}
  }
  function load(key, fallback){try{return JSON.parse(localStorage.getItem(key)) ?? fallback}catch{return fallback}}
  function save(){localStorage.setItem(CHATS_STORAGE,JSON.stringify(chats));localStorage.setItem(ACTIVE_STORAGE,activeId);renderHistory();renderSettingsChats();if(memoryKey){clearTimeout(memorySyncTimer);memorySyncTimer=setTimeout(()=>syncMemoryToCloud(),900)}}
  function bytesToBase64(bytes){let binary="";for(let i=0;i<bytes.length;i++)binary+=String.fromCharCode(bytes[i]);return btoa(binary)}
  function base64ToBytes(value){const binary=atob(value);const bytes=new Uint8Array(binary.length);for(let i=0;i<binary.length;i++)bytes[i]=binary.charCodeAt(i);return bytes}
  async function deriveMemoryKey(passphrase,vaultId){
    const material=await crypto.subtle.importKey("raw",new TextEncoder().encode(passphrase),"PBKDF2",false,["deriveKey"]);
    return crypto.subtle.deriveKey({name:"PBKDF2",salt:base64ToBytes(bytesToBase64(hexToBytes(vaultId))),iterations:310000,hash:"SHA-256"},material,{name:"AES-GCM",length:256},false,["encrypt","decrypt"]);
  }
  function hexToBytes(hex){const out=new Uint8Array(hex.length/2);for(let i=0;i<out.length;i++)out[i]=parseInt(hex.slice(i*2,i*2+2),16);return out}
  function newVaultId(){const bytes=crypto.getRandomValues(new Uint8Array(32));return Array.from(bytes,b=>b.toString(16).padStart(2,"0")).join("")}
  async function encryptMemory(value){
    const iv=crypto.getRandomValues(new Uint8Array(12));
    const encrypted=await crypto.subtle.encrypt({name:"AES-GCM",iv},memoryKey,new TextEncoder().encode(JSON.stringify(value)));
    const combined=new Uint8Array(iv.length+encrypted.byteLength);combined.set(iv);combined.set(new Uint8Array(encrypted),iv.length);
    return bytesToBase64(combined);
  }
  async function decryptMemory(value){
    const bytes=base64ToBytes(value);const iv=bytes.slice(0,12);const data=bytes.slice(12);
    const plain=await crypto.subtle.decrypt({name:"AES-GCM",iv},memoryKey,data);
    return JSON.parse(new TextDecoder().decode(plain));
  }
  async function syncMemoryToCloud(){
    if(!memoryKey||!memoryVaultId)return;
    try{
      const ciphertext=await encryptMemory({chats,activeId,version:1});
      const response=await apiFetch(API_URL.replace("/api/chat","/api/memory"),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({vaultId:memoryVaultId,ciphertext})});
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.error||("HTTP "+response.status));
      const status=$("memoryStatus");if(status)status.textContent="تمت مزامنة الذاكرة المشفّرة مع السحابة.";
    }catch(error){const status=$("memoryStatus");if(status)status.textContent="تعذرت المزامنة: "+(error.message||"خطأ اتصال");}
  }
  async function unlockMemory(){
    try{
      let vaultId=memoryVaultId;
      if(!vaultId){
        const recovery=prompt("إذا كانت هذه أول مرة، اترك الحقل فارغًا لإنشاء ذاكرة جديدة. إذا كنت تنقل الذاكرة من جهاز آخر، أدخل رمز الاستعادة:");
        if(recovery===null)return;
        if(recovery.trim()){
          vaultId=recovery.trim().toLowerCase();
          if(!/^[a-f0-9]{64}$/.test(vaultId))throw new Error("رمز الاستعادة غير صالح.");
        }else{vaultId=newVaultId();memoryVaultId=vaultId;localStorage.setItem("myai_memory_vault_id_v1",vaultId);}
      }
      const passphrase=prompt("أدخل كلمة مرور قوية للذاكرة (12 حرفًا أو أكثر). لا ترسلها لأي شخص:");
      if(passphrase===null)return;
      memoryKey=await deriveMemoryKey(passphrase,vaultId);
      memoryVaultId=vaultId;
      const response=await apiFetch(API_URL.replace("/api/chat","/api/memory")+"?vaultId="+vaultId,{headers:{"Accept":"application/json"}});
      const remote=await response.json();
      if(!response.ok)throw new Error(remote.error||("HTTP "+response.status));
      if(!remote.exists && passphrase.length<12)throw new Error("لإنشاء ذاكرة جديدة، استخدم كلمة مرور من 12 حرفًا على الأقل. إذا كانت لديك ذاكرة سابقة، تحقق من رمز الاستعادة.");
      if(remote.exists){
        const restored=await decryptMemory(remote.ciphertext);
        const merged=new Map();
        [...(restored.chats||[]),...chats].forEach(chat=>merged.set(chat.id,chat));
        chats=Array.from(merged.values()).sort((a,b)=>(b.messages?.length||0)-(a.messages?.length||0));
        activeId=restored.activeId&&chats.some(x=>x.id===restored.activeId)?restored.activeId:(chats[0]?.id||"");
        localStorage.setItem(CHATS_STORAGE,JSON.stringify(chats));localStorage.setItem(ACTIVE_STORAGE,activeId);render();
        await syncMemoryToCloud();
      }else{await syncMemoryToCloud();}
      $("memoryStatus").textContent="الذاكرة مفتوحة ومشفّرة. تمت المزامنة بنجاح.";
      if(!localStorage.getItem("myai_memory_vault_notified_v1")){
        alert("احفظ رمز الاستعادة هذا الآن في مكان آمن:\n\n"+vaultId+"\n\nستحتاج إليه مع كلمة المرور على أي جهاز آخر.");
        localStorage.setItem("myai_memory_vault_notified_v1","1");
      }
    }catch(error){memoryKey=null;$("memoryStatus").textContent="تعذر فتح الذاكرة: "+(error.message||"تعذر فك التشفير. تحقق من كلمة المرور ورمز الاستعادة.");}
  }
