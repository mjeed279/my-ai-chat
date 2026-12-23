  function renderImagePreview(){
    const box=$("imagePreview");box.innerHTML="";
    pendingImages.forEach((img,index)=>{
      const item=document.createElement("div");item.className="preview-item";
      const picture=document.createElement("img");picture.src=img.data;picture.alt="صورة مرفقة";
      const remove=document.createElement("button");remove.type="button";remove.textContent="×";remove.setAttribute("aria-label","حذف الصورة");
      remove.addEventListener("click",()=>{pendingImages.splice(index,1);renderImagePreview()});
      item.append(picture,remove);box.appendChild(item);
    });
  }
  function compressImage(file,maxSide=1600){
    return new Promise((resolve,reject)=>{
      const objectUrl=URL.createObjectURL(file);
      const img=new Image();
      img.onload=()=>{
        try{
          const scale=Math.min(1,maxSide/Math.max(img.naturalWidth,img.naturalHeight));
          const canvas=document.createElement("canvas");
          canvas.width=Math.max(1,Math.round(img.naturalWidth*scale));
          canvas.height=Math.max(1,Math.round(img.naturalHeight*scale));
          const ctx=canvas.getContext("2d");
          ctx.drawImage(img,0,0,canvas.width,canvas.height);
          URL.revokeObjectURL(objectUrl);
          resolve(canvas.toDataURL("image/jpeg",0.82));
        }catch(e){URL.revokeObjectURL(objectUrl);reject(e)}
      };
      img.onerror=()=>{URL.revokeObjectURL(objectUrl);reject(new Error("تعذر فتح الصورة. جرّب اختيارها بصيغة JPG أو PNG."))};
      img.src=objectUrl;
    });
  }
  $("attach").addEventListener("click",()=>{if(!busy)$("imageInput").click()});
  $("imageInput").addEventListener("change",async e=>{
    const files=Array.from(e.target.files||[]);
    e.target.value="";
    if(!files.length)return;
    if(pendingImages.length+files.length>3){setStatus("يمكنك إرفاق 3 صور كحد أقصى.");return}
    for(const file of files){
      if(!file.type.startsWith("image/"))continue;
      try{setStatus("تجهيز الصور...");const data=await compressImage(file);pendingImages.push({data});}
      catch(err){setStatus(err.message||"تعذر تجهيز إحدى الصور.");}
    }
    renderImagePreview();
    if(pendingImages.length)setStatus("تم تجهيز "+pendingImages.length+" صورة. اكتب سؤالك ثم اضغط إرسال.");
  } );
  let generatedImageData = "";
  async function loadImageModels(){
    const select=$("imageModelSelect");
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/image/models"),{headers:{"Accept":"application/json"}});
      const data=await response.json();
      if(!response.ok||!Array.isArray(data.models))throw new Error(data.error||"تعذر تحميل مولدات الصور.");
      select.innerHTML="";
      data.models.forEach(model=>{
        const option=document.createElement("option");
        option.value=model.id;
        option.textContent=model.label+(model.enabled?"":" · غير مربوط");
        option.disabled=!model.enabled;
        select.appendChild(option);
      });
      const preferred=localStorage.getItem("myai_selected_image_model_v1")||data.defaultModel||"flux-klein-4b";
      select.value=data.models.some(m=>m.id===preferred&&m.enabled)?preferred:(data.defaultModel||"flux-klein-4b");
      select.disabled=false;artOptions();
      select.onchange=()=>localStorage.setItem("myai_selected_image_model_v1",select.value);
    }catch(error){
      select.innerHTML='<option value="">تعذر تحميل مولدات الصور</option>';
      select.disabled=true;
      $("imageStudioStatus").textContent=error.message||"تعذر تحميل مولدات الصور.";
    }
  }
  let studioRefs=[],studioPending=false;
  function drawStudioRefs(){
    const area=$("studioRefs");
    area.replaceChildren();
    studioRefs.forEach((src,i)=>{
      const b=document.createElement("button"),img=new Image();
      img.src=src;img.alt="صورة "+(i+1);
      b.append(img,document.createTextNode("حذف "+(i+1)+" ×"));
      b.disabled=studioPending;
      b.onclick=()=>{studioRefs.splice(i,1);drawStudioRefs()};
      area.append(b);
    });
    $("generateImage").textContent=studioRefs.length?"تنفيذ التعديل":"إنشاء الصورة";
    $("imagePrompt").placeholder=studioRefs.length?"مثلاً غيّر الخلفية إلى شاطئ وقت الغروب وحافظ على ملامح الوجه":"اكتب وصف الصورة التي تريد إنشاءها…";
    $("studioAttach").disabled=studioPending||studioRefs.length>=4;
    $("generateImage").disabled=studioPending;
    $("reuseGenerated").hidden=!generatedImageData;
    $("reuseGenerated").disabled=$("clearGeneratedImage").disabled=studioPending;
    $("downloadGeneratedImage").disabled=!generatedImageData;
  }
  async function addStudioRefs(files,replace=false){
    if(studioPending||!files.length)return;
    if(files.length+(replace?0:studioRefs.length)>4){$("imageStudioStatus").textContent="الحد أربع صور. احذف صورة أو اختر عددًا أقل.";return}
    studioPending=true;drawStudioRefs();
    $("imageStudioStatus").textContent="جارٍ تجهيز الصور على جهازك…";
    try{
      const items=[];
      for(const file of files){
        if(file.size>25000000)throw Error();
        const ref=await compressImage(file,496);
        if(!ref.startsWith("data:image/jpeg;base64,/9j/")||ref.length>470000)throw Error();
        items.push(ref);
      }
      studioRefs=replace?items:studioRefs.concat(items);
      if(replace)$("imagePrompt").value="";
      $("imageStudioStatus").textContent="اكتب التعديل المطلوب واختر أحد نموذجي FLUX.2.";
      $("imagePrompt").scrollIntoView({block:"center"});
    }catch{$("imageStudioStatus").textContent="تعذر تجهيز الصورة. جرّب JPEG أو PNG أصغر من 25 ميغابايت."}
    finally{studioPending=false;drawStudioRefs()}
  }
  $("studioAttach").onclick=()=>$("studioPicker").click();
  $("studioPicker").onchange=e=>{const files=Array.from(e.target.files);e.target.value="";addStudioRefs(files)};
  $("reuseGenerated").onclick=async()=>{
    if(!generatedImageData||studioPending)return;
    try{await addStudioRefs([await (await fetch(generatedImageData)).blob()],true)}
    catch{$("imageStudioStatus").textContent="تعذر فتح النتيجة للتعديل."}
  };
  async function createImage(){
    if(studioPending)return;
    const prompt=$("imagePrompt").value.trim();
    const model=$("imageModelSelect").value;
    if(!prompt){$("imageStudioStatus").textContent="اكتب وصف الصورة أولًا.";return}
    if(!model){$("imageStudioStatus").textContent="اختر مولّد صور متاحًا.";return}
    if(studioRefs.length&&!["flux-klein-4b","flux-2-dev"].includes(model)){$("imageStudioStatus").textContent="اختر FLUX.2 لتعديل الصور.";return}
    const lucid=model==="lucid-origin",seed=lucid&&$("artSeed").value!==""?Number($("artSeed").value):undefined;
    if(lucid&&!$("artSeed").checkValidity()){$("imageStudioStatus").textContent="اختر عددًا صحيحًا من صفر إلى 2147483647.";return}
    if(!confirm("قد يُخصم من حصة المزوّد أو رصيدك حسب الخطة. توليد صورة واحدة؟"))return;
    studioPending=true;drawStudioRefs();
    const button=$("generateImage");
    button.disabled=true;
    $("downloadGeneratedImage").disabled=true;
    $("imageStudioStatus").textContent="يجري إنشاء الصورة؛ قد يستغرق ذلك بعض الوقت...";
    try{
      const response=await apiFetch(API_URL.replace("/api/chat","/api/image"),{
        method:"POST",
        headers:{"Content-Type":"application/json"},
        body:JSON.stringify({prompt,model,seed,detail:lucid&&$("artDetail").checked,references:studioRefs,size:$("imageSizeSelect").value})
      });
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(data.error||("HTTP "+response.status));
      if(typeof data.imageData!=="string"||!data.imageData.startsWith("data:image/"))throw new Error("لم تصل صورة صالحة من المزوّد.");
      generatedImageData=data.imageData;
      $("generatedImage").src=generatedImageData;
      $("generatedImage").hidden=false;
      $("downloadGeneratedImage").disabled=false;
      $("imageStudioStatus").textContent="تم إنشاء الصورة بنجاح · "+model;
    }catch(error){
      $("imageStudioStatus").textContent="تعذر إنشاء الصورة: "+(error.message||"خطأ غير معروف");
    }finally{studioPending=false;drawStudioRefs()}
  }
  $("imageStudioOpen").addEventListener("click",()=>{$("imageStudioDialog").showModal()});
  $("closeImageStudio").addEventListener("click",()=>$("imageStudioDialog").close());
  $("generateImage").addEventListener("click",createImage);
  $("downloadGeneratedImage").addEventListener("click",()=>{
    if(!generatedImageData)return;
    const link=document.createElement("a");link.href=generatedImageData;link.download=generatedImageData.startsWith("data:image/jpeg")?"my-ai-image.jpg":"my-ai-image.png";document.body.appendChild(link);link.click();link.remove();
  });
  $("clearGeneratedImage").addEventListener("click",()=>{
    generatedImageData="";drawStudioRefs();$("generatedImage").removeAttribute("src");$("generatedImage").hidden=true;$("downloadGeneratedImage").disabled=true;$("imageStudioStatus").textContent="تم مسح نتيجة التوليد.";
  });
