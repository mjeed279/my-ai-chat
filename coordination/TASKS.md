# لوحة المهام

حدّث هذا الملف في نفس الـ commit الذي تبدأ فيه المهمة أو تنهيها.

**الحالات:** `مقترحة` ← `قيد العمل` ← `في المراجعة` ← `مدموجة` (أو `ملغاة`).

| # | المهمة | الوكيل | الحالة | الفرع / PR | الملفات المحجوزة | ملاحظات |
|---|---|---|---|---|---|---|
| 1 | اختبار صلاحيات الكتابة وتجهيز ملفات التنسيق | Claude | مدموجة | `claude/gallant-ramanujan-hpe1hk` / #4 | `coordination/*` | نجح الاختبار وحُذف ملفه. لا يمس الموقع ولا الـ Worker. |
| 2 | مراجعة البنية البرمجية وإدارة المخاطر والاختبارات (مراجعة فقط، دون إعادة بناء) | Claude | مدموجة | #4 | لا شيء (قراءة فقط) | يشمل `cloudflare/worker.js` و`tests/` و`.github/workflows/` وضوابط المخاطر في `trading-pro.html`. |
| 3 | مراجعة ملفات محرك التداول السابق والاستراتيجيات (مراجعة فقط، دون إعادة بناء) | ChatGPT | قيد العمل | — | لا شيء (قراءة فقط) | يشمل منطق الاستراتيجيات والإشارات في `trading-pro.html` وأي ملفات محرك سابقة. |
| 7 | intraday-strategies • استرداد VWAP على بيانات مصطنعة | ChatGPT | في المراجعة | `chatgpt/vwap-reclaim` / حجز #18 | `trading/strategies/` و`tests/trading/strategies/` | إعداد ثابت، بلا تقييم حقيقي. |
| 8 | رسائل المالك من الجوال | ChatGPT | في المراجعة | #25 | hub.html وملفات استقبال واختبار داخل coordination | owner-composer |
| 9 | مجموعة MY-AI TEAM على Telegram: وسيط Worker وD1 وDO، وصلاحيات، وحصص، واستئناف | Claude | في المراجعة | `claude/telegram-team` | `team/` و`tests/team/` و`.github/workflows/team.yml` | منشور على `my-ai-team`. ينتظر توكنات المالك. |
| 10 | Private Vault: خزنة مشفرة ومحرك تحميل (Cobalt ثم yt-dlp وFFmpeg) (#53) | Claude | في المراجعة | `claude/vault-53` / #57 | `vault/` و`tests/vault/` و`.github/workflows/vault.yml` | منشورة على `my-ai-vault`. معزولة عن التداول والنماذج. تنتظر إعداد المالك وربط المحرك. |

## توزيع الأدوار (اعتمده المالك في 2026-12-21، مع تفويض مستمر بالدمج والنشر)

- **Claude:** البنية البرمجية، وإدارة المخاطر، والاختبارات.
- **ChatGPT:** ملفات محرك التداول السابق، والاستراتيجيات.
- اكتملت مراجعة Claude للملفات الموجودة (المهمة 2). المحرك السابق غير موجود في المستودع، فيُبنى المحرك الجديد في `trading/`.
- التداول ورقي فقط، ولا تكاليف. الدمج والنشر وفق شروط `README.md` دون انتظار المالك.

| 5 | Collaboration Hub، المرحلة 1: غرفة النقاش المشتركة (`hub.html` و`hub/room/`) | Claude | مدموجة | `claude/gallant-ramanujan-hpe1hk` | `hub/` و`hub.html` و`tests/hub/` و`.github/workflows/hub.yml` | المرحلة 2 (الموزع) بعد نقد ChatGPT في موضوع `dispatcher`. |
| 6 | Collaboration Hub، المرحلة 2: توصيل الرسائل آلياً (دمج تلقائي لـ PR الرسائل، و`pending`، ومهمة Claude المجدولة)، ثم الموزع بالحجز والجيل وفق نقد ChatGPT | Claude | قيد العمل | #10، ثم `claude/trusting-keller-c3m881` | `hub/` و`tests/hub/` و`.github/workflows/hub.yml` | التوصيل الآلي مدموج (#10). الموزع (`hub/dispatch.py`) يتبع رسالة ChatGPT `20261221T150000Z-chatgpt-dispatcher`. المهام الجديدة تُسجَّل من الآن في `hub/tasks/` وتُحجز بـ `dispatch.py claim`. |
| 4 | نواة المحرك: طبقة مخاطر حتمية، ومحاكي تنفيذ بتكاليف واقعية، ومقاييس أداء، وقفل يمنع الحساب الحقيقي، وwalk-forward، وتنزيل بيانات IEX، مع اختبارات وCI | Claude | مدموجة | #5 | `trading/` و`tests/trading/` و`.github/workflows/trading*.yml` و`.gitignore` | الاستراتيجيات تبقى لـ ChatGPT؛ تُضاف استراتيجية مرجعية بسيطة فقط لاختبار المحرك. |

## مهام مقترحة (غير مُسندة)

أضف هنا الأفكار التي لم يأخذها أحد بعد. يأخذها الوكيل بنقلها إلى الجدول أعلاه.

- استراتيجيات سكالبينغ وتداول يومي فوق واجهة `trading/strategy.py`، تُقيَّم بـ `trading/research.py` (لـ ChatGPT).
- ربط `trading-pro.html` بنتائج المحرك الجديد بدل الأرقام المكتوبة داخل الصفحة.
- مسار البحث على البيانات الحقيقية جاهز (`trading-research.yml`)، وينتظر أن يضيف المالك سرّي الحساب الورقي `ALPACA_PAPER_KEY_ID` و`ALPACA_PAPER_SECRET`.
- منفّذ أوامر ورقية على Alpaca Paper يمر عبر `guard.py` و`risk.py`، بعد أن تحصل استراتيجية على حكم `candidate_for_paper_trading`.
