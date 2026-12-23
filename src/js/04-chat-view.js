  function current(){return chats.find(c=>c.id===activeId)}
  function makeChat(){const c={id:crypto.randomUUID?crypto.randomUUID():String(Date.now()),title:"محادثة جديدة",project:projectFilter,messages:[]};chats.unshift(c);activeId=c.id;save();render();return c}
  function escapeHtml(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]))}
  // Replies are Markdown from a model: every piece is added as text, never as HTML, and only https links work.
  function inlineText(parent,text){
    const part=/(`[^`\n]+`)|\*\*(?=\S)([^\n]+?)\*\*|\[([^\]\n]+)\]\((https:\/\/[^\s)]+)\)|(https:\/\/[^\s<>"'«»،؛)\]]+)/g;
    let at=0,m;
    while((m=part.exec(text))){
      parent.append(text.slice(at,m.index));at=part.lastIndex;
      if(m[1]){const x=document.createElement("code");x.textContent=m[1].slice(1,-1);parent.append(x)}
      else if(m[2]){const x=document.createElement("strong");inlineText(x,m[2]);parent.append(x)}
      else{const x=document.createElement("a");x.href=m[4]||m[5];x.textContent=m[3]||m[5];x.target="_blank";x.rel="noopener noreferrer";parent.append(x)}
    }
    parent.append(text.slice(at));
  }
  function writeText(body,text){
    let list=null,para=null;
    const block=(tag,parent=body)=>{const x=document.createElement(tag);x.dir="auto";parent.append(x);return x};
    const lines=text.split("\n"),cells=l=>l.trim().replace(/^\||\|$/g,"").split("|").map(x=>x.trim());
    for(let i=0;i<lines.length;i++){
      const line=lines[i];let m;
      if(!line.trim()){para=null;continue}
      if(line.includes("|")&&/^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(lines[i+1]||"")){
        const box=block("div"),table=document.createElement("table");box.className="table-box";box.append(table);
        const row=(l,tag)=>{const tr=table.insertRow();for(const c of cells(l)){const x=document.createElement(tag);inlineText(x,c);tr.append(x)}};
        row(line,"th");i+=2;
        for(;i<lines.length&&lines[i].includes("|");i++)row(lines[i],"td");
        i--;list=para=null;continue;
      }
      if((m=/^\s{0,3}#{1,6}\s+(.+?)\s*#*$/.exec(line))){list=para=null;inlineText(block("h3"),m[1]);continue}
      if(/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)){list=para=null;block("hr");continue}
      if((m=/^(\s*)(?:[-*•]|(\d{1,3})[.)])\s+(.+)$/.exec(line))){
        const tag=m[2]?"ol":"ul";
        if(!list||list.tagName.toLowerCase()!==tag){list=block(tag);if(m[2])list.start=Number(m[2])}
        // No dir on items: the list takes its direction from their text.
        const li=document.createElement("li");list.append(li);if(m[1].length>1)li.className="deep";
        inlineText(li,m[3]);para=null;continue;
      }
      list=null;
      if(para)para.append(document.createElement("br"));else para=block("p");
      inlineText(para,line);
    }
  }
  function writeReply(body,raw,withTools=false){
    body.replaceChildren();
    const fence=/```([^\n]*)\n([\s\S]*?)(?:```|$)/g;let cursor=0,match;
    while((match=fence.exec(raw))!==null){
      writeText(body,raw.slice(cursor,match.index));
      const pre=document.createElement("pre"),code=document.createElement("code");
      code.textContent=match[2];pre.append(code);body.append(pre);cursor=fence.lastIndex;
      if(withTools&&match[0].endsWith("```"))fileTools(body,match[2],match[1].trim().split(/\s/)[0].toLowerCase());
    }
    writeText(body,raw.slice(cursor));
  }
  const toolPaths={copy:"M9 9h11v11H9zM5 15H4V4h11v1",done:"m5 12 5 5 9-10",sound:"M11 5 6 9H3v6h3l5 4zM15 9a4 4 0 0 1 0 6M18 6a8 8 0 0 1 0 12"};
  function toolIcon(button,name,label){
    const ns="http://www.w3.org/2000/svg",icon=document.createElementNS(ns,"svg"),path=document.createElementNS(ns,"path");
    icon.setAttribute("viewBox","0 0 24 24");icon.setAttribute("class","ui-icon");icon.setAttribute("aria-hidden","true");
    for(const [k,v] of Object.entries({d:toolPaths[name],fill:"none",stroke:"currentColor","stroke-width":"1.7","stroke-linecap":"round","stroke-linejoin":"round"}))path.setAttribute(k,v);
    icon.append(path);button.replaceChildren(icon);button.title=label;button.setAttribute("aria-label",label);
  }
  const homeView=$("welcome").outerHTML;
  function render(){
    engSync();
    const root=$("messages");root.innerHTML="";
    const chat=current();
    if(!chat||!chat.messages.length){transitionChat(root,chat);root.innerHTML=homeView;return}
    for(const m of chat.messages){
      const el=document.createElement("div");el.className="msg "+(m.role==="user"?"user":"assistant");
      const role=document.createElement("div");role.className="role";role.textContent=m.role==="user"?"أنت":"MY AI";if(m.role!=="user"){const avatar=document.createElement("span");avatar.className="reply-avatar";avatar.textContent="✦";role.prepend(avatar);}
      const body=document.createElement("div");body.className="msg-body";if(m.role==="user")body.dir="auto";
      const raw=String(m.content??"");
      if(m.role==="assistant")writeReply(body,raw,true);else body.textContent=raw;
      el.append(role,body);
      if(m.role==="assistant"){
        const tools=document.createElement("div");tools.className="msg-tools";
        const copy=document.createElement("button");copy.type="button";copy.classList.add("copy-action");toolIcon(copy,"copy","نسخ الإجابة");
        copy.addEventListener("click",async()=>{try{await navigator.clipboard.writeText(raw);toolIcon(copy,"done","تم النسخ");setTimeout(()=>toolIcon(copy,"copy","نسخ الإجابة"),1500)}catch{setStatus("تعذر النسخ تلقائيًا؛ يمكنك تحديد النص ونسخه.")}});
        tools.append(copy);
        if("speechSynthesis" in window){const speak=document.createElement("button");speak.type="button";toolIcon(speak,"sound","استماع");speak.addEventListener("click",()=>{const synth=window.speechSynthesis;if(synth.speaking){synth.cancel();return}const utterance=new SpeechSynthesisUtterance(raw.slice(0,5000));utterance.lang=/[\u0600-\u06ff]/.test(raw)?"ar-SA":"en-US";synth.speak(utterance)});tools.append(speak)}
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
