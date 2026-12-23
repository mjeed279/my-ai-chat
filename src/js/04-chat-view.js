  function current(){return chats.find(c=>c.id===activeId)}
  function makeChat(){const c={id:crypto.randomUUID?crypto.randomUUID():String(Date.now()),title:"محادثة جديدة",project:projectFilter,messages:[]};chats.unshift(c);activeId=c.id;save();render();return c}
  function escapeHtml(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]))}
  const homeView=$("welcome").outerHTML;
  function render(){
    engSync();
    const root=$("messages");root.innerHTML="";
    const chat=current();
    if(!chat||!chat.messages.length){transitionChat(root,chat);root.innerHTML=homeView;return}
    for(const m of chat.messages){
      const el=document.createElement("div");el.className="msg "+(m.role==="user"?"user":"assistant");
      const role=document.createElement("div");role.className="role";role.textContent=m.role==="user"?"أنت":"MY AI";if(m.role!=="user"){const avatar=document.createElement("span");avatar.className="reply-avatar";avatar.textContent="✦";role.prepend(avatar);}
      const body=document.createElement("div");body.className="msg-body";body.dir="auto";
      const raw=String(m.content??"");
      const fence=/```[^\n]*\n([\s\S]*?)```/g;
      let cursor=0,match;
      while((match=fence.exec(raw))!==null){
        body.append(document.createTextNode(raw.slice(cursor,match.index)));
        const pre=document.createElement("pre"),code=document.createElement("code");
        code.textContent=match[1];pre.append(code);body.append(pre);cursor=fence.lastIndex;
        if(m.role==="assistant")fileTools(body,match[1],match[0].slice(3).split(/\s/)[0].toLowerCase());
      }
      body.append(document.createTextNode(raw.slice(cursor)));
      el.append(role,body);
      if(m.role==="assistant"){
        const tools=document.createElement("div");tools.className="msg-tools";
        const copy=document.createElement("button");copy.type="button";copy.textContent="نسخ الإجابة";copy.classList.add("copy-action");
        copy.addEventListener("click",async()=>{try{await navigator.clipboard.writeText(raw);copy.textContent="تم النسخ";setTimeout(()=>copy.textContent="نسخ الإجابة",1500)}catch{setStatus("تعذر النسخ تلقائيًا؛ يمكنك تحديد النص ونسخه.")}});
        tools.append(copy);
        if("speechSynthesis" in window){const speak=document.createElement("button");speak.type="button";speak.textContent="استماع";speak.addEventListener("click",()=>{const synth=window.speechSynthesis;if(synth.speaking){synth.cancel();return}const utterance=new SpeechSynthesisUtterance(raw.slice(0,5000));utterance.lang=/[\u0600-\u06ff]/.test(raw)?"ar-SA":"en-US";synth.speak(utterance)});tools.append(speak)}
        el.append(tools);
      }
      root.appendChild(el);
    }
    transitionChat(root,chat);
    showLiveReply();
    $("main").scrollTop=$("main").scrollHeight;
  }
  function addMessage(role,content){const c=current()||makeChat();c.messages.push({role,content});if(c.title==="محادثة جديدة"&&role==="user")c.title=content.slice(0,36);save();render()}
  function setStatus(t){$("status").textContent=t}
  function updateRequestActions(){
    $("status").classList.toggle("waiting",busy);
    $("requestActions").hidden=!busy&&!failedRequest;
    $("stopRequest").hidden=!busy;
    $("retryRequest").hidden=busy||!failedRequest;
  }
