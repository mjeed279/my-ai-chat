const ALLOWED_ORIGIN = "https://mjeed279.github.io";
const UNLID_MODELS_URL = "https://api.unlid.ai/v1/models";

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

async function getFreeModels(env) {
  const now = Date.now();
  if (modelCache && now - modelCacheAt < 60000) return modelCache;
  if (!env.UNLID_API_KEY) throw new Error("Text provider is not configured");

  const response = await fetch(UNLID_MODELS_URL, {
    headers: { "Authorization": `Bearer ${env.UNLID_API_KEY}` },
    signal: AbortSignal.timeout(15000)
  });
  if (!response.ok) throw new Error("Unable to load model catalog");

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
      uncensored: model.unlid?.uncensored === true,
      label: model.id + (model.unlid?.uncensored === true ? " · مجاني · Uncensored" : " · مجاني"),
      contextLength: Number(model.unlid?.context_length) || null,
      maxOutput: Number(model.unlid?.max_output) || 1024
    }));

  modelCache = models;
  modelCacheAt = now;
  return models;
}

export default {
  async fetch(request, env) {
    const origin = request.headers.get("Origin") || "";
    if (origin !== ALLOWED_ORIGIN) return new Response("Forbidden", { status: 403 });

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders(origin) });
    }

    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/api/models") {
      try {
        const models = await getFreeModels(env);
        const preferred = "deepseek-v4.1-flash-abliterated:free";
        const defaultModel = models.some(model => model.id === preferred)
          ? preferred
          : (models[0]?.id || "");
        return jsonResponse({
          models,
          defaultModel,
          policy: "all_available_free_models",
          uncensoredCount: models.filter(model => model.uncensored).length
        }, 200, origin);
      } catch {
        return jsonResponse({ error: "تعذر تحميل قائمة النماذج المجانية حاليًا." }, 502, origin);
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
        const models = await getFreeModels(env);
        if (!models.length) return jsonResponse({ error: "لا توجد نماذج مجانية متاحة حاليًا." }, 503, origin);
        modelId = typeof body.model === "string" ? body.model : "deepseek-v4.1-flash-abliterated:free";
        const selected = models.find(model => model.id === modelId);
        if (!selected) return jsonResponse({ error: "النموذج غير متاح ضمن قائمة النماذج المجانية." }, 400, origin);
        provider = {
          url: "https://api.unlid.ai/v1/chat/completions",
          secret: "UNLID_API_KEY"
        };
        maxTokens = Math.min(selected.maxOutput || 1024, 1024);
      }

      const apiKey = env[provider.secret];
      if (!apiKey) return jsonResponse({ error: "Provider secret is not configured" }, 500, origin);

      const upstream = await fetch(provider.url, {
        method: "POST",
        headers: {
          "Authorization": `Bearer ${apiKey}`,
          "Content-Type": "application/json"
        },
        body: JSON.stringify({
          model: modelId,
          messages: body.messages,
          max_tokens: maxTokens,
          stream: false
        }),
        signal: AbortSignal.timeout(60000)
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
