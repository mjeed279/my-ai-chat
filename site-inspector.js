/* Read-only indicators from Google's public PageSpeed Insights API. No MY AI credentials. */
(function(root){
  "use strict";
  const stackNames = Object.freeze({"wordpress":"WordPress","drupal":"Drupal","joomla":"Joomla","magento":"Magento","shopify":"Shopify","react":"React","angular":"Angular","vue":"Vue.js","nextjs":"Next.js","nuxt":"Nuxt","wix":"Wix","squarespace":"Squarespace","amp":"AMP"});
  function publicDomain(input){
    const raw=String(input||"").trim();
    if(!raw||raw.length>300||/\s/.test(raw)||! /^(?:https?:\/\/)?[^/?#\\:]+\/?$/i.test(raw))throw Error("اكتب نطاق موقع عام فقط، مثل example.com.");
    let url;
    try{url=new URL(raw.includes("://")?raw:"https://"+raw)}catch{throw Error("النطاق غير صالح.")}
    const h=url.hostname.toLowerCase().replace(/\.$/,"");
    if(!["http:","https:"].includes(url.protocol)||url.username||url.password||url.port||url.pathname!=="/"||url.search||url.hash||h.length>253||!h.split(".").every(s=>/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(s))||!h.includes(".")||!/[a-z]/.test(h.split(".").at(-1))||/\.(local|localhost|internal|test|invalid|example|onion|home|lan|arpa)$/.test(h))
      throw Error("اكتب نطاقًا عامًا بدون مسار أو معلومات خاصة.");
    return h;
  }
  function report(domain,result){
    const l=result?.lighthouseResult;
    if(!l||l.runtimeError||!l.audits)throw Error("لم يصل تقرير مكتمل من Google.");
    const detected=new Map();
    function add(name,evidence){if(!detected.has(name))detected.set(name,evidence)}
    for(const p of Array.isArray(l.stackPacks)?l.stackPacks:[]){
      if(typeof p?.id==="string"&&Object.hasOwn(stackNames,p.id.toLowerCase()))add(stackNames[p.id.toLowerCase()],"Lighthouse");
    }
    const items=l.audits["network-requests"]?.details?.items;
    for(const item of Array.isArray(items)?items.slice(0,3000):[]){
      let u;try{u=new URL(item.url)}catch{continue}
      const h=u.hostname.toLowerCase(),p=u.pathname.toLowerCase();
      const same=(d)=>h===d||h.endsWith("."+d);
      if(/\/(wp-content|wp-includes)\//.test(p))add("WordPress","مسار موارد معروف");
      if(p.includes("/_next/static/"))add("Next.js","مسار موارد معروف");
      if(p.includes("/_nuxt/"))add("Nuxt","مسار موارد معروف");
      if(same("shopify.com")||same("shopifycdn.net")||same("myshopify.com"))add("Shopify","موارد عامة");
      if(same("wixstatic.com"))add("Wix","موارد عامة");
      if(same("squarespace.com")||same("squarespace-cdn.com"))add("Squarespace","موارد عامة");
      if(same("googletagmanager.com"))add("Google Tag Manager / Google tag","موارد عامة");
      if(same("google-analytics.com"))add("Google Analytics","موارد عامة");
      if(same("connect.facebook.net"))add("Meta Pixel (محتمل)","موارد عامة");
      if(same("stripe.com"))add("Stripe (محتمل)","موارد عامة");
      if(same("cloudflareinsights.com"))add("Cloudflare Web Analytics","موارد عامة");
      if(same("fonts.googleapis.com")||same("fonts.gstatic.com"))add("Google Fonts","موارد عامة");
    }
    const lines=["## تحليل تقنيات الموقع: "+domain,"المصدر: Google PageSpeed Insights / Lighthouse (الصفحة العامة الرئيسية)."];
    let finalHost="";try{finalHost=new URL(l.finalDisplayedUrl||l.finalUrl).hostname}catch{}
    if(finalHost&&finalHost!==domain&&finalHost!=="www."+domain)lines.push("ملاحظة: تمت إعادة توجيه الصفحة؛ المؤشرات تخص الصفحة التي تم تحميلها.");
    const score=l.categories?.performance?.score;
    if(typeof score==="number"&&score>=0&&score<=1)lines.push("الأداء على الجوال: "+Math.round(score*100)+"/100.");
    lines.push("", "### التقنيات المرصودة");
    if(!detected.size)lines.push("لم تظهر مؤشرات معروفة في هذا التقرير؛ هذا لا يعني أن الموقع لا يستخدم تقنيات أخرى.");
    else for(const [name,evidence] of detected)lines.push("- "+name+" — "+evidence);
    lines.push("", "هذه مؤشرات وليست إثباتًا قاطعًا للتقنيات الداخلية أو بيانات العملاء والمنافسين. لا يشمل التحليل اختبارات أمنية.", "التقرير الكامل: https://pagespeed.web.dev/analysis?url="+encodeURIComponent("https://"+domain+"/"));
    return lines.join("\n");
  }
  async function inspect(domain,signal,fetcher=fetch){
    domain=publicDomain(domain);
    const endpoint=new URL("https://www.googleapis.com/pagespeedonline/v5/runPagespeed");
    endpoint.searchParams.set("url","https://"+domain+"/");
    endpoint.searchParams.set("strategy","mobile");
    endpoint.searchParams.set("category","performance");
    const res=await fetcher(endpoint.href,{signal,credentials:"omit",redirect:"error",referrerPolicy:"no-referrer"});
    if(res.status===429||res.status===403)throw Error("بلغت خدمة Google حد الاستخدام المجاني أو رفضت الطلب. جرّب لاحقًا أو افتح التقرير مباشرة.");
    if(!res.ok)throw Error("تعذر الحصول على تقرير Google. جرّب لاحقًا.");
    return report(domain,await res.json());
  }
  root.SiteInspector=Object.freeze({publicDomain,report,inspect});
})(globalThis);
