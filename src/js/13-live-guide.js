  (()=>{
    const L=n=>$("lv"+n),video=L("Video"),note=t=>L("State").textContent=t,signal=t=>L("Signal").textContent=t;
    const endpoint=new URL("/api/live",API_URL);
    let secret="",peer=null,cycle=0,expiry,poll,auto,remaining=0,mic,controller,image="",previous="",mediaSeq=0,sessionSeq=0;
    async function api(action,body={},abort){
      const r=await apiFetch(endpoint,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action,...body}),signal:abort||AbortSignal.timeout(30000)});
      const d=await r.json();if(!r.ok)throw Error(d.error||"تعذر الاتصال.");return d;
    }
    const guard=fn=>async e=>{try{await fn(e)}catch(err){note(err.message||"تعذر تنفيذ الطلب.")}};
    function quiet(){window.speechSynthesis?.cancel()}
    function speak(t){
      if(!t||!window.speechSynthesis)return;
      quiet();const u=new SpeechSynthesisUtterance(t);u.lang="ar-SA";u.rate=.98;speechSynthesis.speak(u)
    }
    function prime(){if(L("Voice").checked)speak("حاضر")}
    L("Voice").onchange=()=>{if(!L("Voice").checked)quiet()};
    L("Quiet").onclick=()=>{quiet();L("Voice").checked=false};
    L("Replay").onclick=()=>speak(previous);
    L("Side").onclick=()=>{closeSidebar();openSettings("live")};
    L("All").onchange=()=>{L("Single").hidden=L("All").checked;++sessionSeq;$("liveBind").hidden=true;delete $("liveBind").dataset.key;L("PairInfo").textContent=""};
    L("Pair").onclick=guard(async()=>{
      const seq=++sessionSeq;
      let host=L("Host").value.trim().toLowerCase().replace(/^https:\/\//,"").split("/")[0];
      if(L("All").checked)host="*";
      else if(!/^[a-z0-9.-]+\.[a-z]{2,}$/.test(host))return note("اكتب اسم نطاق صحيحًا.");
      const d=await api("issue",{kind:"page",host});if(seq!==sessionSeq)return;
      const b=$("liveBind");Object.assign(b.dataset,{host:d.host,key:d.secret,expires:String(d.expires)});
      b.hidden=b.disabled=false;b.textContent="تأكيد الربط عبر Userscripts";
      L("PairInfo").textContent=host==="*"?"أكّد الربط لكل مواقع HTTPS باستخدام المرشد 1.1.0 أو أحدث.":"اضغط تأكيد الربط لهذا الموقع فقط · "+host;
      setTimeout(()=>{if(b.dataset.expires===String(d.expires)){delete b.dataset.key;b.hidden=true;L("PairInfo").textContent="انتهت مهلة الاقتران."}},1200000);
    });
    $("liveBind").onclick=()=>setTimeout(()=>{if(!$("liveBind").disabled)L("PairInfo").textContent="لم تستجب الإضافة. تأكد من حفظ الملف وتفعيل Userscripts والسماح لهذا الموقع، ثم حدّث الصفحة."},1800);
    L("Mic").onclick=guard(()=>{
      if(!SpeechRecognition)return note("استخدم زر الإملاء في لوحة المفاتيح.");
      if(mic){mic.stop();return}
      const r=mic=new SpeechRecognition();r.lang="ar-SA";r.onresult=e=>{if(mic===r)L("Goal").value=e.results[0][0].transcript};
      r.onend=()=>{mic=null;L("Mic").textContent="إملاء صوتي"};
      r.onerror=()=>note("جرّب الإملاء من لوحة المفاتيح.");r.start();L("Mic").textContent="إيقاف الإملاء"
    });
    function snapshot(src){
      const w=src.videoWidth||src.naturalWidth,h=src.videoHeight||src.naturalHeight;
      if(!w||!h)throw Error("انتظر ظهور الشاشة.");
      const scale=Math.min(1,1280/Math.max(w,h)),c=document.createElement("canvas");
      c.width=Math.round(w*scale);c.height=Math.round(h*scale);c.getContext("2d").drawImage(src,0,0,c.width,c.height);
      return c.toDataURL("image/jpeg",.74)
    }
    function halt(){
      remaining=0;clearTimeout(auto);L("Auto").textContent="متابعة ٥ لقطات";controller?.abort();controller=null;L("Ask").disabled=false;
    }
    function stop(){
      cycle++;halt();clearTimeout(expiry);clearTimeout(poll);secret="";L("Token").disabled=true;
      peer?.close();peer=null;
      video.srcObject?.getTracks().forEach(t=>t.stop());video.srcObject=null;video.hidden=true;signal("تم إيقاف الاستقبال هنا. أوقف بث الآيفون أيضًا.");
    }
    function clear(){
      mediaSeq++;halt();image=previous="";L("Still").removeAttribute("src");L("Still").hidden=L("Replay").hidden=true;
      L("Answer").textContent="";quiet()
    }
    L("Clear").onclick=clear;
    L("Select").onclick=()=>L("File").click();
    L("File").onchange=guard(async e=>{
      const f=e.target.files[0];e.target.value="";if(!f)return;
      stop();clear();const seq=mediaSeq;
      const src=new Image(),url=URL.createObjectURL(f);src.src=url;
      try{await src.decode();if(seq!==mediaSeq)return;image=snapshot(src);L("Still").src=image;L("Still").hidden=false;note("لم تُرسل اللقطة بعد.")}finally{URL.revokeObjectURL(url)}
    });
    async function guide(){
      if(controller)return;
      const goal=L("Goal").value.trim();
      if(!goal||!image&&!video.srcObject){halt();L("Answer").textContent="اكتب هدفك واختر لقطة أو ابدأ البث.";return}
      const ctrl=controller=new AbortController(),timeout=setTimeout(()=>ctrl.abort(),32000);
      L("Ask").disabled=true;L("Answer").textContent="أراجع الخطوة…";
      try{
        const d=await api("guide",{goal,previous,image:image||snapshot(video)},ctrl.signal);
        if(controller!==ctrl)return;
        previous=d.answer;L("Answer").textContent=previous;L("Replay").hidden=false;
        if(L("Voice").checked)speak(previous);
        note("متبقي اليوم للمرشد · "+d.left);
        if(remaining>0&&--remaining>0){L("Auto").textContent="إيقاف المتابعة · "+remaining;auto=setTimeout(guide,12000)}
        else L("Auto").textContent="متابعة ٥ لقطات";
      }catch(err){if(controller===ctrl){halt();L("Answer").textContent=err.name==="AbortError"?"انتهت المهلة.":err.message}}
      finally{clearTimeout(timeout);if(controller===ctrl){controller=null;L("Ask").disabled=false}}
    }
    L("Ask").onclick=()=>{halt();prime();guide()};
    L("Auto").onclick=()=>{
      if(remaining){halt();signal("توقفت المتابعة.");return}
      if(!video.srcObject||video.readyState<2)return signal("انتظر ظهور الفيديو أولًا.");
      if(!confirm("إرسال حتى خمس لقطات من شاشتك إلى Groq، بفاصل ١٢ ثانية بعد كل رد؟ أغلق الصفحات الحساسة أولًا."))return;
      halt();prime();remaining=5;L("Auto").textContent="إيقاف المتابعة";guide()
    };
    function preview(stream){
      video.srcObject=stream;video.hidden=false;video.play().catch(()=>video.controls=true);
      stream.getVideoTracks()[0].onended=()=>{if(video.srcObject===stream)stop()};
      video.onplaying=()=>signal("البث متصل. لن تُرسل لقطات للتحليل حتى تختار الإرشاد.");
    }
    L("Display").onclick=guard(async()=>{
      if(!navigator.mediaDevices?.getDisplayMedia)return signal("المتصفح لا يتيح مشاركة الشاشة. استخدم مرشد Safari أو Larix.");
      stop();clear();const id=cycle;
      const stream=await navigator.mediaDevices.getDisplayMedia({video:true,audio:false});
      if(id!==cycle)return stream.getTracks().forEach(t=>t.stop());preview(stream);
    });
    L("Pip").onclick=guard(async()=>{
      if(!video.srcObject)return signal("ابدأ الاستقبال أولًا.");
      if(video.requestPictureInPicture)await video.requestPictureInPicture();
      else if(video.webkitSetPresentationMode)video.webkitSetPresentationMode("picture-in-picture");
      else signal("النافذة العائمة غير مدعومة هنا.")
    });
    L("URL").onclick=guard(async()=>{await navigator.clipboard.writeText(endpoint.href+"/whip");signal("تم نسخ عنوان WHIP.")});
    L("Token").onclick=guard(async()=>{if(!secret)return;await navigator.clipboard.writeText(secret);signal("نُسخ رمز البث. ألصقه في خانة Bearer في Larix فقط.")});
    L("Stop").onclick=()=>{stop();quiet()};
    L("Start").onclick=guard(async()=>{
      if(!window.RTCPeerConnection)return signal("WebRTC غير متاح.");
      stop();clear();const serial=cycle;
      const grant=await api("issue",{kind:"whip"});if(serial!==cycle)return;
      secret=grant.secret;L("Token").disabled=false;
      expiry=setTimeout(()=>{if(serial===cycle)stop()},1200000);
      signal("جاهز لمدة ٢٠ دقيقة. انسخ العنوان والرمز وابدأ البث ثم ارجع هنا.");
      let id,offset=0,joined=false;
      async function check(){
        if(serial!==cycle)return;
        try{
          let d=await api("signal",{secret,id,offset});
          if(serial!==cycle)return;
          if(d.offer){
            peer?.close();const pc=peer=new RTCPeerConnection({iceServers:[]});
            pc.ontrack=e=>{if(e.track.kind==="video"&&serial===cycle)preview(new MediaStream([e.track]))};
            pc.onconnectionstatechange=()=>{if(pc!==peer)return;if(pc.connectionState==="failed"){stop();signal("فشل الاتصال المباشر. استخدم مرشد Safari.")}else if(pc.connectionState==="connected")joined=true};
            signal("جارٍ ربط الفيديو…");
            await pc.setRemoteDescription({type:"offer",sdp:d.offer});
            for(const t of pc.getTransceivers())if(t.receiver.track.kind==="audio")t.direction="inactive";
            await pc.setLocalDescription(await pc.createAnswer());
            if(pc.iceGatheringState!=="complete")await new Promise(resolve=>{pc.onicegatheringstatechange=()=>{if(pc.iceGatheringState==="complete")resolve()};setTimeout(resolve,2500)});
            if(serial!==cycle)return;
            id=d.id;offset=0;d=await api("signal",{secret,id,answer:pc.localDescription.sdp,offset});
          }
          if(serial!==cycle)return;
          if(d.waiting&&id){stop();return}
          for(const frag of d.candidates||[]){
            let mid="0";for(const line of frag.split(/\r?\n/)){
              if(line.startsWith("a=mid:"))mid=line.slice(6);
              if(line.startsWith("a=candidate:"))await peer.addIceCandidate({sdpMid:mid,candidate:line.slice(2)}).catch(()=>{});
            }
          }
          offset=d.offset||0;
          if(serial===cycle)poll=setTimeout(check,joined?5000:1800);
        }catch(e){if(serial===cycle){stop();signal("تعذر استقبال البث. "+e.message)}}
      }
      check()
    });
    function leave(){
      stop();clear();mic?.abort();mic=null;L("Goal").value="";sessionSeq++;
      delete $("liveBind").dataset.key;$("liveBind").hidden=true;
    }
    L("Revoke").onclick=guard(async()=>{leave();await api("revoke");note("ألغيت صلاحيات المرشد والبث.");L("PairInfo").textContent=""});
    $("logoutAccess").addEventListener("click",leave);
    $("settingsDialog").addEventListener("close",leave);
    document.querySelectorAll('[data-tab]').forEach(b=>b.addEventListener("click",()=>{if(b.dataset.tab!=="live")leave()}));
    window.addEventListener("pagehide",leave);
  })();

