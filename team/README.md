# MY-AI TEAM v2 — منصة فريق متعددة المشاريع على Telegram

مجموعة Telegram تجمع المالك مع ChatGPT وClaude (التطوير) وGemini وGrok (الاستشارة)، ومعهم **مساعد احتياطي منفصل** (Llama 3.3 عبر Workers AI) ليس أحد الأربعة. تخدم أي مشروع، وأي نقاش عام، وتبني على غرفة `hub/` و`coordination/` الموجودة.

- **الـ Worker:** `my-ai-team` على `https://my-ai-team.m-j-d-22002233.workers.dev` (`/health` حالة دون أسرار).
- **الذاكرة:** D1 `my-ai-team`. المخطط الأساسي في `schema.sql`، وترقيات v2 في `MIGRATIONS` داخل `worker.js` (تُطبَّق تلقائياً ولا تتكرر).
- **التنظيم:** Durable Object `TeamDO` ينفذ دوراً واحداً كل مرة بمنبه (alarm)، لأن حصة Cron المجانية (5) مستهلكة.
- **الاختبارات:** `node --test tests/team/team.test.mjs` (35 اختباراً، D1 حقيقي عبر `node:sqlite`، والمزودون وTelegram وGitHub بمحاكاة).

## المشاريع والنقاش العام

| الأمر | الأثر |
|---|---|
| `/projects` | قائمة المشاريع |
| `/project new <slug> <الاسم> \| <وصف>` | مشروع جديد يصبح النشط |
| `/project <slug>` | تبديل المشروع النشط |
| `/project repo owner/repo` و`/project desc …` | ربط مستودع ووصف |
| `/project archive <slug>` | أرشفة |
| `/general` أو بادئة `عام:` | نقاش عام غير مرتبط بمشروع |
| بادئة `#slug` | رسالة واحدة لمشروع محدد |

لكل مشروع رسائله وملاحظاته ومهامه وتوصياته وملفاته وPRs الخاصة به. تعليمات المالك العامة (`project='*'`) تظهر في كل المشاريع. الملفات النصية المرسلة في المجموعة (حتى 200KB) تُحفظ في ملفات المشروع النشط، ويقرؤها الفريق بـ `read_file file:الاسم`.

المشاريع الأولية: `general` و`trading` (MY-AI Trading Pro) و`team` (تطوير هذه المنصة).

## الصلاحيات (مفروضة في الكود)

| الإجراء | ChatGPT / Claude | Gemini / Grok | المساعد الاحتياطي |
|---|---|---|---|
| `read_file` و`list_dir` | ✅ | ✅ | ✅ |
| `ask` | ✅ | ✅ | ⛔ |
| `recommend` | ⛔ | ✅ | ✅ |
| `note` | قرارات، أخطاء، حلول، نتائج، إصدارات، تقييم | أخطاء، تحليل، نتائج | تحليل |
| `task_add` و`task_update` (الإغلاق يحتاج دليل https) و`rec_decide` و`save_file` | ✅ | ⛔ | ⛔ |
| `propose_pr` (فرع `<agent>/tg-*` فقط، ولا main أبداً) | ✅ | ⛔ | ⛔ |
| `review_pr` (لا يراجع أحد عمله) | ✅ | ⛔ | ⛔ |
| `merge_pr` | ✅ غير المحمي فقط، بعد موافقة الزميل ونجاح كل الفحوص | ⛔ | ⛔ |

**المسارات المحمية** (`team/` و`tests/team/` و`cloudflare/` و`.github/` و`AGENTS.md` و`CLAUDE.md` و`coordination/README.md`):
1. يفتح المطوّر PR يُوسم `team:protected`، ويُطلب من زميله مراجعته تلقائياً.
2. يوافق الزميل بـ `review_pr` فيُوسم `team:peer-approved-<commit>`. الموافقة لهذا الـ commit وحده: أي commit جديد يحتاج موافقة جديدة، في الكود وفي `team-guard.yml`.
3. يدمجه **المالك فقط** بـ `/merge <رقم>`، وبعد نجاح كل الفحوص.

لا يستطيع أي نموذج دمج تغيير على صلاحياته أو على CI. لا يضيف إجراء صلاحية جديدة، ولا يغيّر هذا الجدول، إلا PR محمي يمر بالخطوات الثلاث. اختبار `permission invariants` يفشل إذا اكتسب مستشار أو المساعد أي إجراء كتابة. `/merge <رقم> force` يتجاوز مراجعة الزميل في غير المحمي فقط، ويرفضه الكود في المحمي. وأي دمج يشترط نجاح فحص `guard`.

## المساعد الاحتياطي (ليس أحد الأربعة)

- يرد فقط حين تناديه (`احتياطي`، `llama`، `المساعد`)، أو حين `/helper on`، أو في الوضع الافتراضي `auto` عندما لا يستطيع أي من النماذج المخاطَبة الرد إطلاقاً.
- كل رده يبدأ بـ «المساعد الاحتياطي (Llama 3.3 70B) — ليس أحد النماذج الأربعة». يُكتب في الذاكرة باسمه هو، لا باسم أي نموذج.
- إذا تعذر نموذج حقيقي، يُعلَن ذلك مرة واحدة، ويُحفظ طلبه ويُستأنف عند عودته، **ولا يرد أحد باسمه**.
- بوت خاص اختياري: `TG_TOKEN_HELPER`. بدونه ينشر أحد بوتات الفريق ردوده بوسم «[المساعد الاحتياطي]».

## جسر Claude Code المباشر (`/bridge claude routine`) — المسار الموصى به

رسالة المالك ← الـ Worker ← [واجهة `/fire` الرسمية](https://platform.claude.com/docs/en/api/claude-code/routines-fire) ← جلسة Claude Code سحابية **على اشتراك المالك** ← `POST /bridge/reply` ← المجموعة عبر @MjeedClaudeBot.

- لا يمر النص بالمستودع العام، ولا يحتاج `GITHUB_TOKEN` ولا `ANTHROPIC_API_KEY`، ويعمل في النقاش العام ولأي مشروع.
- **الأسرار (Cloudflare فقط):** `CLAUDE_ROUTINE_URL` و`CLAUDE_ROUTINE_TOKEN`. توكن الـ routine يشغّل هذه المهمة وحدها ولا يقرأ شيئاً من الحساب. الرابط مقيّد في الكود بعنوان Anthropic.
- **عدة مشاريع:** أضف المستودع إلى نفس الـ routine، أو أنشئ واحدة مستقلة وأضف `CLAUDE_ROUTINE_URL_<SLUG>` و`CLAUDE_ROUTINE_TOKEN_<SLUG>` (‏`my-shop` ← `MY_SHOP`).
- **الرد:** لكل طلب توكن لمرة واحدة (يُخزن الـ hash فقط)، وينتهي بالرد أو `/stop` أو بعد 120 دقيقة. حتى 8 رسائل تقدم ورد نهائي واحد.
- **التعاون:** ينهي Claude رده بـ `ask` لـ Gemini أو ChatGPT، ويسألونه بالمثل. طلب الزميل يصله بوسم `requested_by: colleague` فيحلل ولا يكتب كوداً. لا مراجعة ولا دمج عبر الجسر. `pr_opened` يسجل الـ PR ليراجعه الزميل.
- **الحصة:** كل طلب جلسة كاملة. السقف 10 يومياً (`/cap claude-routine 20`). لا إعادة محاولة تلقائية، لأن الواجهة بلا idempotency. أوقف **usage credits** في claude.ai/settings/usage حتى لا يحدث تجاوز مدفوع.
- **الواجهة تجريبية** (research preview) وقد تتغير. البديلان: `action` و`room`.
- تعليمات الـ routine في `routine-prompt.md`. **دون أي Connectors** (خصوصاً حسابات التداول والبريد). بيئتها تسمح بعنوان الـ Worker.

## الاشتراكات بدل API المدفوع (جسور GitHub الرسمية)

| الجسر | الأمر | ما يحدث | يحتاج |
|---|---|---|---|
| Claude عبر GitHub Actions | `/bridge claude action` | تعليق `@claude` على Issue الجسر، يرد Claude Code بالإجراء الرسمي على اشتراكك، ويُنقل الرد إلى Telegram | `GITHUB_TOKEN` في Cloudflare، و`CLAUDE_CODE_OAUTH_TOKEN` في أسرار GitHub (`claude setup-token`) |
| الغرفة | `/bridge claude room` | Issue بعنوان `[Hub] رسالة للغرفة` تنقلها `hub-inbox.yml` إلى الغرفة، فترد المهمة المجدولة كل ساعة (Claude باشتراكك)، ويُنقل الرد | `GITHUB_TOKEN` فقط |
| Codex | `/bridge chatgpt codex` | `@codex` على PR الجسر، ومراجعة `@codex review` تلقائية لكل PR يفتحه Claude | ربط GitHub بـ Codex في ChatGPT وتفعيله على المستودع |

- الجسور تُستخدم فقط حين لا يتوفر API للنموذج. كل رد يُنشر مع قناته الحقيقية ورابطه.
- **المستودع عام:** نص الطلب وسياقه المختصر يظهران في GitHub. لا أسرار.
- `claude.yml` لا يعمل إلا لتعليقات حساب المالك (id 206410576)، فلا يستطيع غيره استهلاك اشتراكك.
- Gemini وGrok لا جسر اشتراك رسمياً لهما.

## الحصص والتكاليف

- **الافتراضي صفر:** كل مزود معطل حتى `/enable`، ولكل مزود سقف يومي (`/cap`، الافتراضي 40)، ونموذج قابل للتغيير (`/model`).
- **Gemini:** طبقة مجانية رسمية، وحدودها لكل مشروع في AI Studio، وتتجدد يومياً عند منتصف الليل بتوقيت المحيط الهادئ. النموذج الافتراضي `gemini-flash-lite-latest` لأن حدوده اليومية الأعلى بين النماذج المجانية. البيانات في الطبقة المجانية قد تُستخدم لتحسين منتجات Google.
- **Grok (xAI):** مدفوع مسبقاً، ولا تذكر وثائقه طبقة مجانية.
- **OpenAI وAnthropic:** فوترة API منفصلة عن الاشتراكات، فالجسور هي الطريق المجاني.
- **المساعد:** Workers AI، 6,000 نيورون يومياً كحد (من 10,000 مجانية للحساب).
- `/verify` يرسل طلباً حقيقياً صغيراً لكل مزود **مفعّل** فقط، ويفحص البوتات والـ webhooks وGitHub.

## الإعداد

1. **BotFather:** بوت لكل نموذج (4)، وبوت خامس اختياري للمساعد. ولكل بوت: `/setprivacy` ← Disable.
2. رقمك من `@userinfobot`.
3. **Cloudflare** ← `my-ai-team` ← Settings ← Variables and Secrets (نوع Secret): `OWNER_TELEGRAM_ID`، و`TG_TOKEN_CHATGPT`، و`TG_TOKEN_CLAUDE`، و`TG_TOKEN_GEMINI`، و`TG_TOKEN_GROK`، و`TG_TOKEN_HELPER` (اختياري)، و`GEMINI_API_KEY`، و`GITHUB_TOKEN` (fine-grained على هذا المستودع: Contents وIssues وPull requests: Read and write، وActions: Read).
4. افتح `/health`، ثم أنشئ المجموعة وأضف البوتات واكتب رسالة. تُربط المجموعة بأول رسالة منك.
5. `/enable gemini` ثم `/verify`.
6. للجسور: `/bridge claude room` فوراً، ثم `/bridge claude action` بعد إضافة `CLAUDE_CODE_OAUTH_TOKEN`، و`/bridge chatgpt codex` بعد ربط Codex.

## النشر

- `team-deploy.yml` ينشر `team/` تلقائياً بعد الدمج **إذا** أضاف المالك `CLOUDFLARE_API_TOKEN` إلى أسرار GitHub، وإلا يتخطى. `wrangler deploy` يحافظ على الأسرار.
- بدون التوكن تنشر جلسة Claude عبر Cloudflare API. سجّل الـ SHA ورقم النسخة في `coordination/HANDOFF.md`. التراجع من Cloudflare ← Deployments.
