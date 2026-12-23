  const reduceFX=matchMedia("(prefers-reduced-motion: reduce)");
  const fxPref=$("motionPref");
  fxPref.checked=localStorage.getItem("studio.still")==="1";
  function applyFX(){document.documentElement.classList.toggle("still",fxPref.checked||reduceFX.matches)}
  applyFX();
  fxPref.onchange=()=>{applyFX();localStorage.setItem("studio.still",fxPref.checked?"1":"0")};
  reduceFX.addEventListener?.("change",applyFX);
  let shownChat,shownCount=0;
  function transitionChat(root,chat){
    const count=chat?.messages.length||0;
    root.classList.remove("switched");
    if(shownChat&&shownChat!==chat?.id){void root.offsetWidth;root.classList.add("switched")}
    else if(count>shownCount&&shownChat===chat?.id)root.lastElementChild?.classList.add("freshMsg");
    shownChat=chat?.id;shownCount=count;
  }
  // Start inside the browser's native edge gesture zone, leaving the edge itself alone.
  let gesture=null;
  document.addEventListener("touchstart",e=>{
    gesture=null;
    if(e.touches.length!==1||innerWidth>=850||document.querySelector("dialog[open]")||e.target.closest("input,textarea,select,pre,button,a"))return;
    const t=e.touches[0],open=$("sidebar").classList.contains("open");
    if(open||innerWidth-t.clientX>=20&&innerWidth-t.clientX<=72)gesture={x:t.clientX,y:t.clientY,open};
  },{passive:true});
  document.addEventListener("touchcancel",()=>gesture=null);
  document.addEventListener("touchend",e=>{
    const g=gesture;gesture=null;if(!g||!e.changedTouches.length)return;
    const t=e.changedTouches[0],dx=t.clientX-g.x;
    if(Math.abs(dx)<55||Math.abs(dx)<1.8*Math.abs(t.clientY-g.y))return;
    if(g.open&&dx>0)closeSidebar();else if(!g.open&&dx<0)openSidebar();
  },{passive:true});
  const art=$("studioMotion");
  function showArt(source){
    if(art.open)return;
    const frame=document.createElement("iframe");
    frame.sandbox="allow-scripts allow-downloads";
    frame.title="تحرير الصور والحركة";
    frame.referrerPolicy="no-referrer";
    frame.onload=()=>frame.contentWindow.postMessage({kind:"studioStart",still:document.documentElement.classList.contains("still"),source},"*");
    frame.src="./motion-studio.html?v=1";
    art.append(frame);art.showModal();
  }
  $("launchArtSide").onclick=()=>{closeSidebar();showArt("")};
  $("launchArt").onclick=()=>showArt(generatedImageData);
  $("artClose").onclick=()=>art.close();
  art.onclose=()=>art.querySelector("iframe")?.remove();

  function renderHistory(){
    const box=$("historyList");if(!box)return;box.innerHTML="";
    refreshProjects();
    const query=$("historySearch").value.trim().toLocaleLowerCase();
    const saved=chats.filter(c=>c.messages&&c.messages.length&&(!projectFilter||c.project===projectFilter)&&(!query||String(c.title||"").toLocaleLowerCase().includes(query)||c.messages.some(m=>String(m.content||"").toLocaleLowerCase().includes(query))));
    if(!saved.length){box.innerHTML='<div class="empty-history">'+(query?"لا توجد نتائج مطابقة.":"لا توجد محادثات سابقة حتى الآن.")+'</div>';return}
    saved.forEach(chat=>{
      const row=document.createElement("div");row.className="history-item"+(chat.id===activeId?" active":"");
      const open=document.createElement("button");open.className="history-title";open.textContent=chat.title||"محادثة جديدة";open.title=chat.title||"محادثة جديدة";
      open.addEventListener("click",()=>{activeId=chat.id;save();render();closeSidebar();setStatus("تم فتح المحادثة السابقة.")});
      const del=document.createElement("button");del.className="delete-chat";del.textContent="⋯";del.title="حذف المحادثة";
      del.addEventListener("click",()=>{if(!confirm("هل تريد حذف هذه المحادثة؟"))return;chats=chats.filter(x=>x.id!==chat.id);if(activeId===chat.id)activeId=chats[0]?.id||"";if(!current()&&!activeId)makeChat();else{save();render()}});
      if(chat.project){const tag=document.createElement("small");tag.className="project-tag";tag.textContent=chat.project;open.append(document.createElement("br"),tag)}
      row.append(open,del);box.appendChild(row);
    });
  }
  function renderSettingsChats(){
    const box=$("settingsChatList");if(!box)return;box.innerHTML="";
    const saved=chats.filter(c=>c.messages&&c.messages.length);
    if(!saved.length){box.innerHTML='<div class="empty-history">لا توجد محادثات محفوظة بعد.</div>';return}
    saved.forEach(chat=>{
      const row=document.createElement("div");row.className="settings-chat";
      const open=document.createElement("button");open.className="settings-chat-title";open.textContent=chat.title||"محادثة جديدة";open.title="فتح المحادثة";
      open.addEventListener("click",()=>{activeId=chat.id;save();render();$("settingsDialog").close();setStatus("تم فتح المحادثة.")});
      const del=document.createElement("button");del.className="settings-chat-delete";del.textContent="حذف";del.title="حذف هذه المحادثة";
      del.addEventListener("click",()=>{if(!confirm("هل تريد حذف هذه المحادثة؟"))return;chats=chats.filter(x=>x.id!==chat.id);if(activeId===chat.id)activeId="";if(!current())makeChat();else save();render();setStatus("تم حذف المحادثة.")});
      row.append(open,del);box.appendChild(row);
    });
  }
  function openSidebar(){$("sidebar").classList.add("open");$("sideBackdrop").classList.add("show")}
  function closeSidebar(){$("sidebar").classList.remove("open");$("sideBackdrop").classList.remove("show")}
  function shelf(open){
    $("toolShelf").hidden=!open;
    for(const id of ["toolsToggle","modeName"])$(id).setAttribute("aria-expanded",String(open));
    $("toolsToggle").setAttribute("aria-label",open?"إغلاق الأدوات":"فتح الأدوات");
  }
  $("toolsToggle").onclick=$("modeName").onclick=()=>shelf($("toolShelf").hidden);
  $("toolShelf").addEventListener("click",e=>{if(e.target.closest("button"))shelf(false)});
  $("activeSearch").onclick=()=>$("webSearchToggle").click();
  document.addEventListener("pointerdown",e=>{if(!e.target.closest("#toolShelf,#toolsToggle,#modeName"))shelf(false)});
  document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!$("toolShelf").hidden){shelf(false);$("toolsToggle").focus()}});
  function showSettingsTab(name){
    $("settingsDialog").scrollTop=0;
    const tab=["agents","live","colab","weights"].includes(name)?"tools":name;
    document.querySelectorAll("[data-tab]").forEach(b=>b.classList.toggle("active",b.dataset.tab===tab));
    // The encrypted memory shares the personal tab.
    document.querySelectorAll(".settings-panel").forEach(p=>p.classList.toggle("active",p.id==="panel-"+name||(name==="personal"&&p.id==="panel-memory")));
  }
