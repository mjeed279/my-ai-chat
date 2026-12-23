// OLD SNAPSHOT, DO NOT DEPLOY: this copy has no owner login. The live server is my-ai-secure;
// its full source is kept in the private repo mjeed279/My-ai-core (secure/worker.js).
const ALLOWED_ORIGIN = "https://mjeed279.github.io";
const UNLID_MODELS_URL = "https://api.unlid.ai/v1/models";
const INFERWAY_CHAT_URL = "https://api.inferway.ai/v1/chat/completions";
const TOKEN_HARBOR_MODELS_URL = "https://tokenharbor.ai/v1/models";
const TOKEN_HARBOR_CHAT_URL = "https://tokenharbor.ai/v1/chat/completions";

const INFERWAY_MODELS = [
  {
    id: "qwen/qwen4-35b-a3b-uncensored",
    provider: "inferway",
    uncensored: true,
    label: "Qwen4 35B-A3B Uncensored · Inferway · مجاني حتى 2M رمز/يوم",
    contextLength: 1048576,
    maxOutput: 262144,
    dailyQuota: 2000000
  },
  {
    id: "inferway/qwen3.8-27b-uncensored",
    provider: "inferway",
    uncensored: true,
    label: "Qwen3.8 27B Uncensored · Inferway · مجاني حتى 600K رمز/يوم",
    contextLength: 262144,
    maxOutput: 131072,
    dailyQuota: 600000
  }
];

const PROVIDERS = {
  vision: {
    url: "https://api.groq.com/openai/v1/chat/completions",
    model: "qwen/qwen3.8-27b",
    secret: "GROQ_API_KEY",
    maxTokens: 512
  }
};

let modelCache = null;
let modelCacheAt = 0;
let unlidCache = null;
let unlidCacheAt = 0;

function corsHeaders(origin) {
  return {
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Vary": "Origin"
  };
}

function jsonResponse(data, status, origin) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      ...corsHeaders(origin),
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store"
    }
  });
}

function validMessages(messages) {
  if (!Array.isArray(messages) || messages.length < 1 || messages.length > 50) return false;

  return messages.every(message => {
    if (!message || !["user", "assistant"].includes(message.role)) return false;
    if (typeof message.content === "string") return message.content.length <= 20000;

    if (Array.isArray(message.content)) {
      if (message.content.length > 4) return false;
      return message.content.every(part => {
        if (part?.type === "text") return typeof part.text === "string" && part.text.length <= 20000;
        if (part?.type === "image_url") {
          const url = part.image_url?.url;
          return typeof url === "string" &&
            /^data:image\/(jpeg|png|webp|gif);base64,/i.test(url) &&
            url.length <= 8000000;
        }
        return false;
      });
    }
    return false;
  });
}

async function getUnlidFreeModels(env) {
  const now = Date.now();
  if (unlidCache && now - unlidCacheAt < 60000) return unlidCache;
  if (!env.UNLID_API_KEY) return [];

  const response = await fetch(UNLID_MODELS_URL, {
    headers: { "Authorization": `Bearer ${env.UNLID_API_KEY}` },
    signal: AbortSignal.timeout(15000)
  });
  if (!response.ok) throw new Error("Unable to load Unlid model catalog");

  const payload = await response.json();
  const models = (Array.isArray(payload.data) ? payload.data : [])
    .filter(model => {
      const pricing = model.unlid?.pricing || {};
      return model.unlid?.available === true &&
        Number(pricing.input_usd_per_m) === 0 &&
        Number(pricing.output_usd_per_m) === 0;
    })
    .map(model => ({
      id: model.id,
      provider: "unlid",
      uncensored: model.unlid?.uncensored === true,
      label: model.id + (model.unlid?.uncensored === true ? " · Unlid · مجاني · Uncensored" : " · Unlid · مجاني"),
      contextLength: Number(model.unlid?.context_length) || null,
      maxOutput: Number(model.unlid?.max_output) || 1024
    }));

  unlidCache = models;
  unlidCacheAt = now;
  return models;
}

async function getTokenHarborFreeModels(env) {
  if (!env.TOKEN_HARBOR_API_KEY) return [];
  try {
    const response = await fetch(TOKEN_HARBOR_MODELS_URL, {
      headers: { "Authorization": `Bearer ${env.TOKEN_HARBOR_API_KEY}` },
      signal: AbortSignal.timeout(15000)
    });
    if (!response.ok) return [];
    const payload = await response.json();
    return (Array.isArray(payload.data) ? payload.data : [])
      .filter(model => typeof model.id === "string" && model.id.endsWith(":free"))
      .map(model => ({
        id: model.id,
        provider: "tokenharbor",
        uncensored: model.uncensored === true,
        label: model.id + " · Token Harbor · مجاني بحصة أسبوعية",
        contextLength: Number(model.context_length) || null,
        maxOutput: Number(model.max_output) || 2048
      }));
  } catch {
    return [];
  }
}

async function getModels(env) {
  const now = Date.now();
  if (modelCache && now - modelCacheAt < 60000) return modelCache;

  let unlid = [];
  try { unlid = await getUnlidFreeModels(env); } catch {}
  const models = [
    ...unlid,
    ...INFERWAY_MODELS,
    ...await getTokenHarborFreeModels(env)
  ];
  modelCache = models;
  modelCacheAt = now;
  return models;
}

function bytesToBase64(bytes) {
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, Math.min(i + chunkSize, bytes.length)));
  }
  return btoa(binary);
}

const IMAGE_MODELS = [
  { id: "flux-klein-4b", label: "FLUX.2 Klein 4B · سريع واقتصادي", provider: "Cloudflare Workers AI", enabled: true, price: "يعتمد على حصة Neurons المجانية ثم الاستخدام" },
  { id: "flux-2-dev", label: "FLUX.2 Dev · تفاصيل وجودة أعلى", provider: "Cloudflare Workers AI", enabled: true, price: "استهلاك أعلى من Klein" },
  { id: "z-image-turbo", label: "Z-Image Turbo · سريع", provider: "Cloudflare AI Gateway / Pruna", enabled: true, price: "حوالي 0.005 دولار للصورة" },
  { id: "qwen-image-2.1-turbo", label: "Qwen Image 2.1 Turbo · يحتاج ربط API", provider: "Qwen Cloud / OpenRouter", enabled: false, price: "يتطلب مفتاح مزود خارجي" }
];

async function generateImage(env, body) {
  if (!env.AI) throw new Error("خدمة توليد الصور غير مربوطة على Worker.");
  const prompt = typeof body.prompt === "string" ? body.prompt.trim() : "";
  if (!prompt || prompt.length > 6000) throw new Error("اكتب وصفًا للصورة لا يتجاوز 6000 حرف.");

  const sizes = {
    square: [1024, 1024],
    portrait: [768, 1024],
    landscape: [1024, 768],
    story: [768, 1365]
  };
  const [width, height] = sizes[body.size] || sizes.square;
  let result;

  if (body.model === "flux-klein-4b" || body.model === "flux-2-dev") {
    const modelId = body.model === "flux-klein-4b"
      ? "@cf/black-forest-labs/flux-2-klein-4b"
      : "@cf/black-forest-labs/flux-2-dev";
    const form = new FormData();
    form.append("prompt", prompt);
    form.append("width", String(width));
    form.append("height", String(height));
    if (body.model === "flux-2-dev") {
      form.append("steps", "28");
      form.append("guidance", "3.5");
    }
    const multipart = new Response(form);
    result = await env.AI.run(modelId, {
      multipart: {
        body: multipart.body,
        contentType: multipart.headers.get("content-type")
      }
    });
  } else if (body.model === "z-image-turbo") {
    result = await env.AI.run("pruna/z-image-turbo", {
      prompt,
      width,
      height,
      output_format: "png",
      go_fast: true
    });
  } else if (body.model === "qwen-image-2.1-turbo") {
    throw new Error("Qwen Image 2.1 Turbo يحتاج مفتاح API من مزود خارجي. لم نفعّل طلبات مدفوعة أو نستخدم مفتاحًا غير موجود.");
  } else {
    throw new Error("النموذج المطلوب غير معروف.");
  }

  let image = result?.image ?? result?.result?.image ?? result?.data?.image;
  if (typeof image !== "string" || !image) {
    throw new Error("أعاد مزود الصور استجابة غير متوقعة.");
  }
  if (/^https?:\/\//i.test(image)) {
    const imageResponse = await fetch(image, { signal: AbortSignal.timeout(45000) });
    if (!imageResponse.ok) throw new Error("تعذر تنزيل الصورة الناتجة من مزود الصور.");
    const bytes = new Uint8Array(await imageResponse.arrayBuffer());
    if (bytes.byteLength > 12000000) throw new Error("حجم الصورة الناتجة أكبر من الحد المسموح.");
    const type = imageResponse.headers.get("content-type") || "image/png";
    return { imageData: "data:" + (type.startsWith("image/") ? type : "image/png") + ";base64," + bytesToBase64(bytes), model: body.model };
  }
  if (image.startsWith("data:image/")) return { imageData: image, model: body.model };
  return { imageData: "data:image/png;base64," + image, model: body.model };
}

export default {
  async fetch(request, env) {
    const origin = request.headers.get("Origin") || "";
    if (origin !== ALLOWED_ORIGIN) return new Response("Forbidden", { status: 403 });

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders(origin) });
    }

    const url = new URL(request.url);

    if (url.pathname === "/api/memory") {
      if (!env.MY_AI_MEMORY) return jsonResponse({ error: "التخزين السحابي غير مربوط." }, 503, origin);
      if (request.method === "GET") {
        const vaultId = url.searchParams.get("vaultId") || "";
        if (!/^[a-f0-9]{64}$/.test(vaultId)) return jsonResponse({ error: "معرّف الذاكرة غير صالح." }, 400, origin);
        const row = await env.MY_AI_MEMORY.prepare("SELECT ciphertext, updated_at FROM encrypted_memory WHERE vault_id = ?1").bind(vaultId).first();
        return jsonResponse({ exists: Boolean(row), ciphertext: row?.ciphertext || null, updatedAt: row?.updated_at || null }, 200, origin);
      }
      if (request.method === "POST") {
        const declaredLength = Number(request.headers.get("Content-Length") || 0);
        if (declaredLength > 2500000) return jsonResponse({ error: "حجم الذاكرة أكبر من المسموح." }, 413, origin);
        const body = await request.json();
        if (typeof body.vaultId !== "string" || !/^[a-f0-9]{64}$/.test(body.vaultId) ||
            typeof body.ciphertext !== "string" || body.ciphertext.length < 30 || body.ciphertext.length > 2200000) {
          return jsonResponse({ error: "بيانات الذاكرة غير صالحة." }, 400, origin);
        }
        await env.MY_AI_MEMORY.prepare("INSERT INTO encrypted_memory (vault_id, ciphertext, updated_at) VALUES (?1, ?2, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')) ON CONFLICT(vault_id) DO UPDATE SET ciphertext = excluded.ciphertext, updated_at = excluded.updated_at")
          .bind(body.vaultId, body.ciphertext).run();
        return jsonResponse({ saved: true }, 200, origin);
      }
      return jsonResponse({ error: "Method not allowed" }, 405, origin);
    }

    if (request.method === "GET" && url.pathname === "/api/image/models") {
      return jsonResponse({ models: IMAGE_MODELS, defaultModel: "flux-klein-4b" }, 200, origin);
    }

    if (request.method === "POST" && url.pathname === "/api/image") {
      try {
        const declaredLength = Number(request.headers.get("Content-Length") || 0);
        if (declaredLength > 20000) return jsonResponse({ error: "حجم الطلب أكبر من المسموح." }, 413, origin);
        const body = await request.json();
        const result = await generateImage(env, body || {});
        return jsonResponse(result, 200, origin);
      } catch (error) {
        const message = error?.message || "تعذر توليد الصورة.";
        const status = /يحتاج مفتاح API/.test(message) ? 501 : /وصفًا للصورة|غير معروف/.test(message) ? 400 : 502;
        return jsonResponse({ error: message }, status, origin);
      }
    }

    if (request.method === "GET" && url.pathname === "/api/models") {
      try {
        const models = await getModels(env);
        const preferred = "deepseek-v4.1-flash-abliterated:free";
        const defaultModel = models.some(model => model.id === preferred)
          ? preferred
          : (models[0]?.id || INFERWAY_MODELS[0].id);
        return jsonResponse({
          models,
          defaultModel,
          policy: "multi_provider_free_models",
          uncensoredCount: models.filter(model => model.uncensored).length,
          providerCounts: {
            unlid: models.filter(model => model.provider === "unlid").length,
            inferway: models.filter(model => model.provider === "inferway").length,
            tokenharbor: models.filter(model => model.provider === "tokenharbor").length
          },
          tokenHarborConnected: Boolean(env.TOKEN_HARBOR_API_KEY)
        }, 200, origin);
      } catch {
        return jsonResponse({ error: "تعذر تحميل قائمة النماذج حاليًا." }, 502, origin);
      }
    }

    if (request.method !== "POST") return jsonResponse({ error: "Method not allowed" }, 405, origin);
    if (url.pathname !== "/api/chat") return jsonResponse({ error: "Not found" }, 404, origin);

    try {
      const declaredLength = Number(request.headers.get("Content-Length") || 0);
      if (declaredLength > 25000000) return jsonResponse({ error: "Request too large" }, 413, origin);

      const body = await request.json();
      if (!validMessages(body.messages)) return jsonResponse({ error: "Invalid messages" }, 400, origin);

      const hasImages = body.messages.some(message =>
        Array.isArray(message.content) && message.content.some(part => part.type === "image_url")
      );

      let provider;
      let modelId;
      let maxTokens;

      if (hasImages) {
        provider = PROVIDERS.vision;
        modelId = provider.model;
        maxTokens = provider.maxTokens;
      } else {
        const models = await getModels(env);
        if (!models.length) return jsonResponse({ error: "لا توجد نماذج متاحة حاليًا." }, 503, origin);
        modelId = typeof body.model === "string" ? body.model : "deepseek-v4.1-flash-abliterated:free";
        const selected = models.find(model => model.id === modelId);
        if (!selected) return jsonResponse({ error: "النموذج غير متاح ضمن قائمة النماذج المجانية." }, 400, origin);

        if (selected.provider === "inferway") {
          provider = {
            url: INFERWAY_CHAT_URL,
            secret: "INFERWAY_API_KEY",
            optionalSecret: true
          };
          maxTokens = Math.min(selected.maxOutput || 2048, 4096);
        } else if (selected.provider === "tokenharbor") {
          provider = {
            url: TOKEN_HARBOR_CHAT_URL,
            secret: "TOKEN_HARBOR_API_KEY"
          };
          maxTokens = Math.min(selected.maxOutput || 2048, 4096);
        } else {
          provider = {
            url: "https://api.unlid.ai/v1/chat/completions",
            secret: "UNLID_API_KEY"
          };
          maxTokens = Math.min(selected.maxOutput || 1024, 1024);
        }
      }

      const apiKey = env[provider.secret];
      if (!apiKey && !provider.optionalSecret) {
        return jsonResponse({ error: "مفتاح المزوّد غير مضاف إلى الخادم بعد." }, 503, origin);
      }

      const headers = { "Content-Type": "application/json" };
      if (apiKey) headers.Authorization = `Bearer ${apiKey}`;

      const upstream = await fetch(provider.url, {
        method: "POST",
        headers,
        body: JSON.stringify({
          model: modelId,
          messages: body.messages,
          max_tokens: maxTokens,
          stream: false
        }),
        signal: AbortSignal.timeout(90000)
      });

      const result = await upstream.text();
      return new Response(result, {
        status: upstream.status,
        headers: {
          ...corsHeaders(origin),
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": "no-store"
        }
      });
    } catch (error) {
      return jsonResponse({
        error: "Request failed",
        message: error.name === "TimeoutError" ? "Provider request timed out" : "Unable to process request"
      }, 500, origin);
    }
  }
};