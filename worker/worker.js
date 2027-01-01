/**
 * worker.js — Cloudflare Worker: instant Telegram webhook handler.
 * Handles /start, language selection, interest selection, /news, /help.
 * Reads/writes user prefs directly to Google Sheets.
 * For actual news content, triggers a GitHub Actions workflow_dispatch
 * (fast, one-off — not a slow cron poll) which does the heavy AI/RSS work
 * and sends the digest to the user.
 *
 * Required Worker secrets (set via wrangler secret put):
 *   TELEGRAM_BOT_TOKEN
 *   GOOGLE_CREDENTIALS_JSON   (raw service account JSON string)
 *   GOOGLE_SHEET_ID
 *   GH_PAT_FOR_WORKER         (GitHub PAT with repo+workflow scope)
 *   WEBHOOK_SECRET            (random string, verified against Telegram header)
 *
 * Channel membership gate (Tara, 2026-12-25): using the bot requires
 * membership of @WIDD_Iran (REQUIRED_CHANNEL var in wrangler.toml).
 * IMPORTANT: the bot must be an ADMINISTRATOR of that channel or
 * Telegram refuses getChatMember. On any API/network error the gate
 * FAILS OPEN (allows the user, logs the error) so a missing channel
 * admin can never lock everyone out; only a definitive left/kicked
 * answer blocks. See isChannelMember below.
 */

const GITHUB_REPO = "taraa-lab/design-news-bot";
const SHEET_NAME = "users";

const INTERESTS_FA = {
  automotive: "🚗 طراحی خودرو",
  product:    "📦 طراحی محصول",
  furniture:  "🛋️ طراحی مبلمان",
  jewelry:    "💍 طراحی جواهرات",
  accessory:  "👜 طراحی اکسسوری",
  service:    "🔧 طراحی خدمات",
};
const INTERESTS_EN = {
  automotive: "🚗 Automotive Design",
  product:    "📦 Product Design",
  furniture:  "🛋️ Furniture Design",
  jewelry:    "💍 Jewelry Design",
  accessory:  "👜 Accessory Design",
  service:    "🔧 Service Design",
};

const TEXTS = {
  fa: {
    welcome: "سلام! 👋 زبان مورد نظرت را انتخاب کن:",
    choose_int: "حوزه‌های علاقه‌مندیت را انتخاب کن (چند تا هم می‌شه):",
    done_btn: "✅ تأیید و دریافت اخبار",
    no_interest: "⚠️ حداقل یک حوزه انتخاب کن!",
    error_retry: "⚠️ یه مشکلی پیش اومد؛ لطفاً دوباره بزن.",
    saved: "✅ تنظیمات ذخیره شد!\n⏳ در حال آماده‌سازی اخبار امروز برات... (حدود ۱ دقیقه)",
    saved2: "از فردا هر روز ساعت ۸ صبح اخبار مرتبط با علاقه‌مندی‌هات می‌رسه.\n\n⭐ اخبار اختصاصی — خبرهای حوزه‌های خودت، دکمه‌ی زیر\n🏆 مسابقات طراحی — دکمه‌ی زیر یا /competitions\n📝 فراخوان مقالات — دکمه‌ی زیر یا /papers\n📰 اخبار عمومی — دکمه‌ی زیر یا /general\n📨 ارسال خبر | 🩷 دونیت — دکمه‌های زیر\n/news — اخبار همین الان\n/start — تغییر زبان و علاقه‌مندی‌ها\n/help — راهنما",
    news_wait: "⏳ در حال آماده‌سازی اخبار... حدود ۱ دقیقه صبر کن.",
    confirm_btn: "✅ تأیید",
    not_reg: "ابتدا /start بزن تا زبان و علاقه‌مندی‌هات را انتخاب کنی.",
    help: "📚 راهنما\n/competitions — فراخوان‌های فعال مسابقات و جوایز طراحی (ثبت‌نام و مهلت)\n/papers — فراخوان‌های فعال مقالات کنفرانس‌ها و مجلات دیزاین\n/general — اخبار عمومی دیزاین (تکنولوژی، هوش مصنوعی، پایداری و…)\n/submit — ارسال خبر به تیم WIDD\n/news — اخبار همین الان\n/start — تغییر زبان و علاقه‌مندی‌ها\n/help — این پیام\n\nدکمه‌های زیر همین پیام: ⭐ اخبار اختصاصی، 🏆 مسابقات، 📝 فراخوان مقالات، 📰 اخبار عمومی، 📨 ارسال خبر و 🩷 دونیت.\nهر روز ۸ صبح تهران اخبار می‌رسد.",
  },
  en: {
    welcome: "Hello! 👋 Choose your language:",
    choose_int: "Select your areas of interest (multiple allowed):",
    done_btn: "✅ Confirm & Get News",
    no_interest: "⚠️ Select at least one area!",
    error_retry: "⚠️ Something went wrong; please tap again.",
    saved: "✅ Settings saved!\n⏳ Preparing today's news for you... (about 1 min)",
    saved2: "From tomorrow you'll get relevant news every morning at 8AM Tehran time.\n\n⭐ My News — news for your areas, button below\n🏆 Design Competitions — the button below or /competitions\n📝 Call for Papers — the button below or /papers\n📰 General News — the button below or /general\n📨 Submit news | 🩷 Donate — buttons below\n/news — Get news now\n/start — Change language & interests\n/help — Help",
    news_wait: "⏳ Preparing news... about 1 minute.",
    confirm_btn: "✅ Confirm",
    not_reg: "Please /start first to set your language and interests.",
    help: "📚 Help\n/competitions — Open design competition & award calls (registration & deadlines)\n/papers — Open design calls for papers (conferences & journals)\n/general — General design news (technology, AI, sustainability & more)\n/submit — Send news to the WIDD team\n/news — Get news now\n/start — Change language & interests\n/help — This message\n\nButtons below this message: ⭐ My News, 🏆 Competitions, 📝 Call for Papers, 📰 General News, 📨 Submit news and 🩷 Donate.\nNews sent daily at 8AM Tehran time.",
  },
};

// ─────────────────────────────────────────────
// Telegram helpers
// ─────────────────────────────────────────────
async function tg(env, method, payload) {
  const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return r.json();
}

function sendMessage(env, chat_id, text, keyboard) {
  const payload = { chat_id, text, parse_mode: "Markdown", disable_web_page_preview: true };
  if (keyboard) payload.reply_markup = keyboard;
  return tg(env, "sendMessage", payload);
}

function editMessageText(env, chat_id, message_id, text, keyboard) {
  const payload = { chat_id, message_id, text, parse_mode: "Markdown" };
  if (keyboard) payload.reply_markup = keyboard;
  return tg(env, "editMessageText", payload);
}

function editMessageReplyMarkup(env, chat_id, message_id, keyboard) {
  return tg(env, "editMessageReplyMarkup", { chat_id, message_id, reply_markup: keyboard });
}

// Edit a message's text in place (HTML parse mode, like sendHtml).
// Returns true if the message now shows the new text — or already
// did: Telegram's "message is not modified" is swallowed, not an
// error (tapping the same menu twice must not crash or spam).
// Returns false if the edit failed outright (e.g. the message is too
// old to edit) — the caller then falls back to sending a new message.
// Never throws: network errors also mean "fall back".
async function editHtml(env, chat_id, message_id, text, keyboard) {
  const plain = (t) => t
    .replace(/<a href="([^"]+)">([^<]*)<\/a>/g, "$2: $1")
    .replace(/<[^>]+>/g, "")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
  const tryEdit = async (t) => {
    const payload = { chat_id, message_id, text: t, parse_mode: "HTML", disable_web_page_preview: true };
    if (keyboard) payload.reply_markup = keyboard;
    const res = await tg(env, "editMessageText", payload);
    if (res.ok) return true;
    if (/message is not modified/i.test(String(res.description || ""))) return true;
    return false;
  };
  try {
    if (await tryEdit(text)) return true;
    console.error("editMessageText failed, retrying plain text");
    return await tryEdit(plain(text));
  } catch (e) {
    console.error("editMessageText error:", e);
    return false;
  }
}

function answerCallback(env, callback_id, text, alert) {
  const payload = { callback_query_id: callback_id };
  if (text) { payload.text = text; payload.show_alert = !!alert; }
  return tg(env, "answerCallbackQuery", payload);
}

// ─────────────────────────────────────────────
// 📢 Required channel membership (@WIDD_Iran)
// To start/use the bot, the user must be a member of the channel.
// Gated entry points: /start, /lang, /news, /competitions,
// comp_/compcat_ callbacks, /papers, papers_/papercat_ callbacks,
// /general, general_ callback, personal_ callback, /interests,
// /donate, submit_ callback
// and /submit, donate_/donate_amt_/donate_other_ callbacks, menu_
// callback (back to main menu).
// NOT gated: admin approve/reject (sub_ok/sub_no), mid-onboarding
// steps (lang_/int_/int_done — the user just passed the gate at
// /start, re-checking could strand them), a Reply to an already
// issued 📨 submit prompt (don't lose a submission mid-flow; the
// entry points are gated), and /help (information only).
// The admin account (ADMIN_USERNAME) is exempt so admin
// auto-registration can never be blocked by the gate.
// ─────────────────────────────────────────────
const JOIN_TEXTS = {
  fa: {
    prompt: "📢 برای استفاده از ربات اخبار دیزاین، اول باید عضو کانال <b>WIDD_Iran</b> بشی.\n\nعضو شو و بعد دکمه «✅ عضو شدم، بررسی کن» رو بزن.",
    joinBtn: "📢 عضویت در کانال WIDD_Iran",
    checkBtn: "✅ عضو شدم، بررسی کن",
    stillNot: "هنوز عضو کانال نیستی. اول عضو شو، بعد دوباره بررسی کن.",
    joined: "✅ عضویتت تأیید شد!",
  },
  en: {
    prompt: "📢 To use the Design News bot, you first need to join the <b>WIDD_Iran</b> channel.\n\nJoin the channel, then tap “✅ I joined, check”.",
    joinBtn: "📢 Join the WIDD_Iran channel",
    checkBtn: "✅ I joined, check",
    stillNot: "You are not a channel member yet. Join first, then check again.",
    joined: "✅ Membership confirmed!",
  },
};

function requiredChannel(env) {
  // Var in wrangler.toml; code default keeps deploys working if absent.
  // Set REQUIRED_CHANNEL to "" to disable the gate entirely.
  const v = env.REQUIRED_CHANNEL;
  return v === undefined || v === null ? "@WIDD_Iran" : String(v).trim();
}

function requiredChannelUrl(env) {
  const ch = requiredChannel(env);
  return ch.startsWith("@") ? `https://t.me/${ch.slice(1)}` : CHANNEL_URL;
}

// true = joined (or gate disabled, or check impossible — see below).
// FAIL-OPEN on API/network error: Telegram only answers getChatMember
// reliably when the bot is an administrator of the channel; if Tara
// hasn't added the bot as channel admin yet, every check errors
// ("member list is inaccessible" etc.) and failing closed would lock
// EVERYONE out. So an error allows the user and logs loudly, while a
// definitive left/kicked/restricted-not-member answer blocks.
async function isChannelMember(env, userId) {
  const channel = requiredChannel(env);
  if (!channel || !userId) return true;
  try {
    const res = await tg(env, "getChatMember", { chat_id: channel, user_id: userId });
    if (!res || !res.ok || !res.result) {
      console.error("getChatMember failed (fail-open; is the bot an admin of " +
        channel + "?):", JSON.stringify(res));
      return true;
    }
    const m = res.result;
    if (["creator", "administrator", "member"].includes(m.status)) return true;
    if (m.status === "restricted") return m.is_member === true;
    return false; // left / kicked
  } catch (e) {
    console.error("getChatMember error (fail-open):", e);
    return true;
  }
}

function joinKeyboard(env, lang) {
  const T = JOIN_TEXTS[lang];
  return { inline_keyboard: [
    [{ text: T.joinBtn, url: requiredChannelUrl(env) }],
    [{ text: T.checkBtn, callback_data: `check_join_${lang}` }],
  ] };
}

async function sendJoinPrompt(env, chatId, lang) {
  if (lang !== "en") lang = "fa";
  await sendHtml(env, chatId, JOIN_TEXTS[lang].prompt, joinKeyboard(env, lang));
}

// Returns true if the user may proceed; otherwise shows the join
// prompt (instead of the requested action) and returns false. When
// the tap came from a button (messageId given), the tapped message
// is edited into the join prompt in place — a non-member tapping
// gated buttons must not pile up a new prompt message per tap.
async function ensureChannelMember(env, chatId, userId, lang, messageId) {
  if (await isChannelMember(env, userId)) return true;
  if (lang !== "en") lang = "fa";
  if (messageId && await editHtml(env, chatId, messageId, JOIN_TEXTS[lang].prompt, joinKeyboard(env, lang)))
    return false;
  await sendJoinPrompt(env, chatId, lang);
  return false;
}

// ─────────────────────────────────────────────
// 🏆 Competitions tab — reads the daily cache straight from the repo
// (instant: no AI call, no GitHub Actions run)
// ─────────────────────────────────────────────
const CHANNEL_URL = "https://t.me/WIDD_Iran";
const COMP_CATS = ["جوایز طراحی", "مسابقات طراحی", "Design Awards", "Design Competitions"];
const IMP_ORDER = { "بالا": 0, "High": 0, "متوسط": 1, "Medium": 1, "پایین": 2, "Low": 2 };

const COMP_TEXTS = {
  fa: {
    btn: "🏆 مسابقات طراحی",
    head: "🏆 <b>فراخوان‌های فعال مسابقات و جوایز طراحی</b>",
    items: "فراخوان فعال",
    updated: "آخرین به‌روزرسانی",
    cat: "🏷 دسته‌بندی",
    deadline: "⏰ مهلت",
    link: "لینک خبر و ثبت‌نام",
    none: "فعلاً فراخوان فعالی برای ثبت‌نام در مسابقات و جوایز طراحی نیست. هر روز سر بزن؛ به‌محض انتشار فراخوان جدید همین‌جا می‌بینی‌اش.",
    unavailable: "اخبار هنوز آماده نیست. چند دقیقه‌ی دیگر دوباره امتحان کن.",
    menu: "🏆 <b>فراخوان‌های فعال مسابقات و جوایز طراحی</b>\nکدوم رو می‌خوای ببینی؟",
    otherBtn: "سایر مسابقات",
    otherName: "سایر مسابقات",
    headBrand: "🏆 <b>فراخوان‌های فعال {brand}</b>",
    noneBrand: "فعلاً فراخوان فعالی برای {brand} نیست. هر روز سر بزن؛ به‌محض انتشار فراخوان جدید همین‌جا می‌بینی‌اش.",
  },
  en: {
    btn: "🏆 Design Competitions",
    head: "🏆 <b>Open design competition &amp; award calls</b>",
    items: "open calls",
    updated: "Last updated",
    cat: "🏷 Category",
    deadline: "⏰ Deadline",
    link: "Details &amp; registration",
    none: "No open design competition or award calls right now. Check back daily — new calls for entries will appear here as soon as they are announced.",
    unavailable: "The news is not ready yet. Please try again in a few minutes.",
    menu: "🏆 <b>Open design competition &amp; award calls</b>\nWhich one do you want to see?",
    otherBtn: "Other competitions",
    otherName: "other competitions",
    headBrand: "🏆 <b>Open {brand} calls</b>",
    noneBrand: "No open {brand} calls right now. Check back daily — new calls for entries will appear here as soon as they are announced.",
  },
};

// ─────────────────────────────────────────────
// Open-call filter (Tara, 2026-12-25): the competitions section shows
// ONLY actionable calls — فراخوان / registration / deadline — never
// winners, results, ceremonies or misc award news (those stay in the
// daily digest). Mirror of src/open_call.py — KEEP THE LISTS IN SYNC.
// Title counts double; an item needs positive >= 2 and positive >
// negative. The AI is_open_call flag (new caches) also counts, but a
// clear winners/results signal vetoes everything.
// ─────────────────────────────────────────────
const OPEN_CALL_POSITIVE = [
  [/فراخوان/, 3],
  [/مهلت\s*(ارسال|ثبت نام|شرکت|پذیرش)/, 3],
  [/تمدید مهلت|آخرین مهلت|مهلت نهایی/, 3],
  [/ارسال آثار|ارسال اثر|پذیرش آثار|ثبت آثار/, 3],
  [/دعوت به شرکت|دعوت از طراحان/, 3],
  [/ثبت نام[^.]{0,40}(آغاز|شروع|باز شد|باز است)/, 3],
  [/(آغاز|شروع)\s*(ثبت نام|پذیرش آثار|ارسال آثار)/, 3],
  [/call for (entries|submissions|designs|proposals|applications)/i, 3],
  [/open call/i, 3],
  [/(entries|registration|submissions) (are |is )?(now )?open/i, 3],
  [/now accepting (entries|submissions|applications)|accepting entries/i, 3],
  [/submit your (design|entry|entries|work|project)/i, 3],
  [/apply now|enter now|register now/i, 3],
  [/(entry|submission|registration) deadline|deadline (extended|approaching|for entries)/i, 3],
  [/ثبت نام|نام نویسی/, 2],
  [/مهلت/, 2],
  [/آثار[^.]{0,40}(ارسال|ثبت)\s*(کنند|کنید|شود|می شود)/, 2],
  [/شرکت کنید|برای شرکت در/, 2],
  [/(مسابقه|رقابت)[^.]{0,30}برگزار می (شود|کند)/, 2],
  [/how to enter|entry fee|early bird|last chance to enter|final call/i, 2],
  [/registration|deadline/i, 2],
  [/(launches|announces|opens)[^.]{0,40}(competition|award|call for)/i, 2],
  [/شرکت در (مسابقه|رقابت|جایزه)/, 1],
  [/participate|take part/i, 1],
];
const OPEN_CALL_NEGATIVE = [
  [/برندگان/, 3],
  [/برنده\s*(شد|شدند|مسابقه|جایزه|رقابت)/, 3],
  [/اعلام (نتایج|برندگان)|نتایج[^.]{0,30}اعلام|برندگان[^.]{0,40}(معرفی|اعلام|مشخص)/, 3],
  [/کسب (جایزه|جوایز|مدال|عنوان)|مدال (طلا|نقره|برنز)/, 3],
  [/جایزه[^.]{0,30}دریافت|به پیروزی رسید|پیروزی[^.]{0,30}در (مسابقه|رقابت)/, 3],
  [/مراسم (اهدای|اعلام)|اهدای جوایز/, 3],
  [/(ثبت نام|مهلت|پذیرش آثار|ارسال آثار)[^.]{0,40}(به پایان|تمام شد|گذشت|پایان یافت)/, 3],
  [/winners? (announced|revealed|named)|announces? (the )?winners/i, 3],
  [/results announced|shortlist(ed)? (announced|revealed)|finalists announced/i, 3],
  [/award ceremony|\bceremony\b/i, 3],
  [/entries closed|registration closed|submissions closed|deadline (has )?passed|no longer accepting/i, 3],
  [/برنده|برگزیده|برگزیدگان|انتخاب شد|تقدیر/, 2],
  [/\bwinner|\bwinners|award-winning|\bwon\b|\bwins\b|shortlist|finalists|honou?red/i, 2],
  [/نتایج|\bresults\b/i, 1],
];

function normalizeFa(text) {
  return String(text || "").toLowerCase().replace(/\u200c/g, " ").replace(/ي/g, "ی").replace(/ك/g, "ک");
}

function openCallScores(title, summary) {
  let pos = 0, neg = 0;
  for (const [text, mult] of [[normalizeFa(title), 2], [normalizeFa(summary), 1]]) {
    if (!text) continue;
    for (const [rx, w] of OPEN_CALL_POSITIVE) if (rx.test(text)) pos += mult * w;
    for (const [rx, w] of OPEN_CALL_NEGATIVE) if (rx.test(text)) neg += mult * w;
  }
  return [pos, neg];
}

function isOpenCallItem(a) {
  const [pos, neg] = openCallScores(a.title, a.summary);
  if (neg >= 6 && neg > pos) return false;   // clear winners/results: veto
  if (a.is_open_call === true) return true;  // AI flag from new caches
  return pos >= 2 && pos > neg;              // keyword fallback (old caches)
}

// ─────────────────────────────────────────────
// Brand detection for the competitions submenu (Tara, 2026-12-25):
// 🏆 مسابقات طراحی → [IDA] [A' Award] [iF] [Red Dot] [سایر مسابقات].
// Each brand button shows ONLY that award's open calls; سایر = none of
// the four. Mirror of src/open_call.py detect_brand — KEEP IN SYNC.
// Guards: bare IDA/iF are case-sensitive + need design/award context
// ("Florida" ≠ IDA, English "if" ≠ iF); generic "a design award" ≠
// A' Design Award; «جایزه بین‌المللی طراحی» alone ≠ IDA; «نقطه قرمز»
// needs award/design context. Field priority: title, url/source, summary.
// ─────────────────────────────────────────────
const COMP_BRANDS = [
  { key: "ida",    btn: "IDA",       name: "IDA" },
  { key: "aaward", btn: "A' Award",  name: "A' Design Award" },
  { key: "if",     btn: "iF",        name: "iF Design Award" },
  { key: "reddot", btn: "Red Dot",   name: "Red Dot" },
];
const BRAND_PATTERNS = {
  ida: [
    [/international design awards/, /idesignawards\.com/, /\bida design awards?\b/, /آی دی ای/],
    [/\bIDA\b[^.]{0,40}(design|award|جایزه|طراحی)/, /(design|award|جایزه|طراحی)[^.]{0,40}\bIDA\b/],
  ],
  aaward: [
    [/a' design award/, /adesignaward\.com/, /\ba design award (?:19|20)\d\d\b/, /ای دیزاین/],
    [],
  ],
  if: [
    [/ifdesign\.com/, /آی اف/],
    [/\biF (?:DESIGN|Design)\b/, /\biF\b[^.]{0,40}(design|award|جایزه|طراحی)/, /(design|award|جایزه|طراحی)[^.]{0,40}\biF\b/],
  ],
  reddot: [
    [/\bred[ -]?dot\b/, /reddot\.org|red-dot\.org/, /رد دات/,
     /نقطه قرمز[^.]{0,40}(جایزه|طراحی|دیزاین|award|design)/,
     /(جایزه|طراحی|دیزاین|award|design)[^.]{0,40}نقطه قرمز/],
    [],
  ],
};

function fieldBrand(text) {
  if (!text) return null;
  const lower = normalizeFa(text).replace(/[\u2019\u2018\u00b4]/g, "'");
  const orig = String(text).replace(/\u200c/g, " ");
  for (const { key } of COMP_BRANDS) {
    const [lowerRx, origRx] = BRAND_PATTERNS[key];
    if (lowerRx.some((rx) => rx.test(lower))) return key;
    if (origRx.some((rx) => rx.test(orig))) return key;
  }
  return null;
}

function detectBrand(a) {
  for (const text of [a.title || "", `${a.url || ""} ${a.source || ""}`, a.summary || ""]) {
    const brand = fieldBrand(text);
    if (brand) return brand;
  }
  return null;
}

function brandName(lang, brand) {
  if (brand === "other") return COMP_TEXTS[lang].otherName;
  return (COMP_BRANDS.find((b) => b.key === brand) || {}).name || brand;
}

// ─────────────────────────────────────────────
// 📨 Audience submissions → admin review (@widd_iran_admin)
// ─────────────────────────────────────────────
const SUBMIT_MARK = "📨";
const SUBMIT_TEXTS = {
  fa: {
    btn: "📨 ارسال خبر",
    prompt: "📨 ارسال خبر\n\nخبر، لینک یا عکسِ خبرت را همین‌جا به‌صورت «پاسخ (Reply)» به همین پیام بفرست.\nبعد از بررسی تیم WIDD، در صورت تأیید منتشر می‌شود.",
    placeholder: "متن یا لینک خبر…",
    thanks: "✅ ممنون! خبرت برای بررسی به تیم WIDD رسید.",
    unavailable: "فعلاً امکان دریافت خبر فعال نیست. کمی بعد دوباره امتحان کن.",
    empty: "پیام خالی بود. متن، لینک یا عکس خبر را بفرست.",
    adminOk: "✅ شما به‌عنوان ادمین دریافت خبرِ مخاطبین ثبت شدید. از این پس خبرهای ارسالی مخاطبین در همین گفتگو می‌آید.",
  },
  en: {
    btn: "📨 Submit news",
    prompt: "📨 Submit news\n\nSend your news item, link or photo here as a Reply to this message.\nThe WIDD team will review it and publish it if approved.",
    placeholder: "News text or link…",
    thanks: "✅ Thank you! Your submission was sent to the WIDD team for review.",
    unavailable: "News submissions are not available right now. Please try again later.",
    empty: "The message was empty. Send the news text, a link or a photo.",
    adminOk: "✅ You are registered as the admin who receives audience submissions.",
  },
};

function isAdminUser(env, from) {
  const admin = String(env.ADMIN_USERNAME || "widd_iran_admin").toLowerCase();
  return !!(from && from.username && from.username.toLowerCase() === admin);
}

function isSubmitReply(msg) {
  const r = msg.reply_to_message;
  return !!(r && r.from && r.from.is_bot && typeof r.text === "string" && r.text.startsWith(SUBMIT_MARK));
}

function userLang(msg) {
  return String(msg.from?.language_code || "").toLowerCase().startsWith("en") ? "en" : "fa";
}

// The bot's own language setting (Sheets) wins over the Telegram
// app language. userLang() alone flipped replies to English for a
// fa bot user whose Telegram UI is en (Tara, 2027-01-01, donate
// amount reply). Falls back to the app language only when the user
// has no stored row or Sheets is unreachable.
async function storedLang(env, msg, token) {
  try {
    const t = token || await getGoogleAccessToken(env);
    const user = await getUser(env, t, msg.chat.id);
    if (user?.lang === "en" || user?.lang === "fa") return user.lang;
  } catch (e) { console.error("storedLang error:", e); }
  return userLang(msg);
}

async function sendSubmitPrompt(env, chatId, lang) {
  const T = SUBMIT_TEXTS[lang];
  await tg(env, "sendMessage", {
    chat_id: chatId,
    text: T.prompt,
    reply_markup: { force_reply: true, input_field_placeholder: T.placeholder },
  });
}

async function getAdminIds(env, token) {
  const ids = new Set(String(env.ADMIN_CHAT_IDS || "").split(",").map((s) => s.trim()).filter(Boolean));
  try {
    const r = await fetch(`https://sheets.googleapis.com/v4/spreadsheets/${env.GOOGLE_SHEET_ID}/values/admins!A:C`,
      { headers: { Authorization: `Bearer ${token}` } });
    if (r.ok) {
      const d = await r.json();
      for (const row of (d.values || []).slice(1)) if (row[0]) ids.add(String(row[0]));
    }
  } catch (e) { console.error("admins read error:", e); }
  return [...ids];
}

async function registerAdmin(env, token, msg) {
  const id = String(msg.chat.id);
  if ((await getAdminIds(env, token)).includes(id)) return false;
  const base = `https://sheets.googleapis.com/v4/spreadsheets/${env.GOOGLE_SHEET_ID}`;
  const auth = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
  const meta = await (await fetch(`${base}?fields=sheets.properties.title`, { headers: auth })).json();
  const titles = (meta.sheets || []).map((s) => s.properties.title);
  if (!titles.includes("admins")) {
    await fetch(`${base}:batchUpdate`, { method: "POST", headers: auth,
      body: JSON.stringify({ requests: [{ addSheet: { properties: { title: "admins" } } }] }) });
    await fetch(`${base}/values/admins!A1?valueInputOption=RAW`, { method: "PUT", headers: auth,
      body: JSON.stringify({ values: [["chat_id", "username", "registered_at"]] }) });
  }
  await fetch(`${base}/values/admins!A:C:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS`, { method: "POST", headers: auth,
    body: JSON.stringify({ values: [[id, msg.from.username || "", new Date().toISOString()]] }) });
  return true;
}

const SUB_SEP = "━━━━━━━━━━";

function utf8ToB64(str) {
  const bytes = new TextEncoder().encode(str);
  let bin = "";
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin);
}
function b64ToUtf8(b64) {
  const bin = atob(String(b64).replace(/\n/g, ""));
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new TextDecoder().decode(bytes);
}

function draftFromSubmission(body) {
  const url = (body.match(/https?:\/\/[^\s<>"')]+/) || [])[0] || CHANNEL_URL;
  const lines = body.split("\n").map((s) => s.trim()).filter(Boolean).filter((l) => !/^https?:\/\/\S+$/.test(l));
  const first = lines[0] || "خبر ارسالی مخاطب";
  const rest = lines.slice(1).join(" ").trim();
  const now = new Date();
  const p2 = (n) => String(n).padStart(2, "0");
  const id = `m-${now.getUTCFullYear()}${p2(now.getUTCMonth() + 1)}${p2(now.getUTCDate())}-${p2(now.getUTCHours())}${p2(now.getUTCMinutes())}${p2(now.getUTCSeconds())}-${Math.random().toString(36).slice(2, 5)}`;
  return {
    id, title_fa: shorten(first, 90), summary_fa: shorten(rest || first || "(متن خبر را در داشبورد ویرایش کن)", 380),
    title_en: "", summary_en: "", category: "سایر", importance: "medium", url, source: "ارسالی مخاطب", ttl_hours: 30,
    created_at: now.toISOString(), expires_at: new Date(+now + 30 * 3600e3).toISOString(), mode: "draft",
  };
}

async function addManualDraft(env, item) {
  const url = `https://api.github.com/repos/${GITHUB_REPO}/contents/data/manual_news.json`;
  const headers = { Authorization: `token ${String(env.GH_PAT_FOR_WORKER || "").trim()}`, Accept: "application/vnd.github+json",
                    "User-Agent": "design-news-bot-worker", "Content-Type": "application/json" };
  for (let attempt = 0; attempt < 3; attempt++) {
    const g = await fetch(`${url}?ref=main`, { headers });
    let data = { items: [] }, sha;
    if (g.ok) { const j = await g.json(); sha = j.sha; try { data = JSON.parse(b64ToUtf8(j.content)); } catch { data = { items: [] }; } }
    else if (g.status !== 404) throw new Error("GitHub read " + g.status);
    data.items = [item, ...(data.items || [])];
    const body = { message: "bot: audience submission approved -> draft", content: utf8ToB64(JSON.stringify(data, null, 2) + "\n"), branch: "main" };
    if (sha) body.sha = sha;
    const p = await fetch(url, { method: "PUT", headers, body: JSON.stringify(body) });
    if (p.ok) return item;
    if (![409, 422].includes(p.status)) throw new Error("GitHub write " + p.status);
  }
  throw new Error("GitHub write conflict");
}

async function handleSubmissionDecision(env, cq, approve) {
  const chatId = cq.message.chat.id, messageId = cq.message.message_id;
  const token = await getGoogleAccessToken(env);
  const admins = await getAdminIds(env, token);
  if (!admins.includes(String(cq.from.id))) { await answerCallback(env, cq.id, "فقط ادمین می‌تواند تأیید یا رد کند.", true); return; }
  const mark = (text) => tg(env, "editMessageReplyMarkup", { chat_id: chatId, message_id: messageId, reply_markup: { inline_keyboard: [[{ text, callback_data: "noop" }]] } });
  if (!approve) { await answerCallback(env, cq.id, "رد شد"); await mark("❌ رد شد"); return; }
  const raw = String(cq.message.text || "");
  const i = raw.indexOf(SUB_SEP);
  const body = i >= 0 ? raw.slice(i + SUB_SEP.length).trim() : "";
  try {
    const item = await addManualDraft(env, draftFromSubmission(body));
    await answerCallback(env, cq.id, "پیش‌نویس ساخته شد");
    await mark("✅ تأیید شد — پیش‌نویس در داشبورد");
    await sendHtml(env, chatId, `✅ پیش‌نویس ساخته شد:\n<b>${escHtml(item.title_fa)}</b>\nدر داشبورد (تب «خبر دستی») دسته‌بندی را تنظیم کن، آزمایشی بفرست و منتشرش کن.`);
  } catch (e) {
    console.error("draft creation failed:", e);
    await answerCallback(env, cq.id, "ساخت پیش‌نویس ناموفق بود؛ دوباره امتحان کن.", true);
  }
}

async function handleSubmission(env, msg, inlineText) {
  const chatId = msg.chat.id;
  const token = await getGoogleAccessToken(env);
  const lang = await storedLang(env, msg, token);
  const T = SUBMIT_TEXTS[lang];
  const hasMedia = !!(msg.photo || msg.document || msg.video || msg.animation);
  if (!inlineText && !(msg.text || msg.caption) && !hasMedia) { await sendHtml(env, chatId, T.empty); return; }

  const admins = await getAdminIds(env, token);
  if (!admins.length) {
    console.error("submission received but no admin is registered");
    await sendHtml(env, chatId, T.unavailable);
    return;
  }

  const u = msg.from || {};
  const name = [u.first_name, u.last_name].filter(Boolean).join(" ") || "—";
  const body = String(inlineText || msg.text || msg.caption || "").trim().slice(0, 3000);
  const head = `📨 <b>خبر جدید از مخاطب</b>\nنام: ${escHtml(name)}\nیوزرنیم: ${u.username ? "@" + escHtml(u.username) : "—"}\nشناسه: <code>${escHtml(u.id)}</code>`;
  const info = body ? `${head}\n${SUB_SEP}\n${escHtml(body)}` : head;
  const kb = { inline_keyboard: [[{ text: "✅ تأیید و ساخت پیش‌نویس", callback_data: "sub_ok" }, { text: "❌ رد", callback_data: "sub_no" }]] };
  let delivered = 0;
  for (const aid of admins) {
    const r1 = await tg(env, "sendMessage", { chat_id: aid, text: info, parse_mode: "HTML", disable_web_page_preview: true, reply_markup: kb });
    if (r1.ok) delivered++;
    if (hasMedia) await tg(env, "copyMessage", { chat_id: aid, from_chat_id: chatId, message_id: msg.message_id });
  }
  await sendHtml(env, chatId, delivered > 0 ? T.thanks : T.unavailable);
}

// 🏠 Back to main menu (Tara, 2026-12-27): after checking any section
// the user should be able to return
// to the main menu and pick another section, instead of waiting for a
// new digest. The button is the last row of both submenu keyboards,
// and menu_{lang} transforms the SAME message's buttons back into the
// main menu buttons (editMessageText in place — no new message).
// Gated like comp_/papers_/general_.
const MENU_TEXTS = {
  fa: {
    btn: "🏠 منوی اصلی",
    msg: "🏠 منوی اصلی — چی می‌خوای ببینی؟",
  },
  en: {
    btn: "🏠 Main menu",
    msg: "🏠 Main menu — What do you want to see?",
  },
};

// Submit and donate share one row, half width each (Tara, 2027-01-01).
function submitDonateRow(lang) {
  return [
    { text: SUBMIT_TEXTS[lang].btn, callback_data: `submit_${lang}` },
    { text: DONATE_TEXTS[lang].btn, callback_data: `donate_${lang}` },
  ];
}

// The main menu keyboard (historical name: it started as the
// competitions keyboard). No 🎯 interests button anywhere (Tara,
// 2027-01-01): language + interests change only via /start.
function competitionsKeyboard(lang) {
  return { inline_keyboard: [
    [{ text: PERSONAL_TEXTS[lang].btn, callback_data: `personal_${lang}` }],
    [{ text: COMP_TEXTS[lang].btn, callback_data: `comp_${lang}` }],
    [{ text: PAPERS_TEXTS[lang].btn, callback_data: `papers_${lang}` }],
    [{ text: GENERAL_TEXTS[lang].btn, callback_data: `general_${lang}` }],
    submitDonateRow(lang),
  ] };
}

async function editMainMenu(env, chatId, messageId, lang) {
  if (lang !== "en") lang = "fa";
  // Edit the tapped message in place: its buttons become the main
  // menu buttons. No new message is sent. The loading spinner was
  // already dismissed by the answerCallback() call in handleCallback.
  await editMessageText(env, chatId, messageId, MENU_TEXTS[lang].msg, competitionsKeyboard(lang));
}

// ─────────────────────────────────────────────
// 📝 Call for Papers tab (Tara, 2026-12-27): like the competitions
// section, but for conferences + journals / special issues. Only
// actionable CFPs — فراخوان مقاله / call for papers / submission
// deadline — never winners, results or closed calls. Mirror of
// src/cfp.py — KEEP THE PATTERN LISTS IN SYNC.
// ─────────────────────────────────────────────
const PAPERS_TEXTS = {
  fa: {
    btn: "📝 فراخوان مقالات",
    head: "📝 <b>فراخوان‌های فعال مقالات دیزاین</b>",
    items: "فراخوان فعال",
    updated: "آخرین به‌روزرسانی",
    cat: "🏷 دسته‌بندی",
    deadline: "⏰ مهلت",
    link: "لینک خبر و ارسال مقاله",
    none: "فعلاً فراخوان مقاله‌ی فعالی برای کنفرانس‌ها و مجلات دیزاین نیست. هر روز سر بزن؛ به‌محض انتشار فراخوان جدید همین‌جا می‌بینی‌اش.",
    unavailable: "اخبار هنوز آماده نیست. چند دقیقه‌ی دیگر دوباره امتحان کن.",
    menu: "📝 <b>فراخوان‌های فعال مقالات دیزاین</b>\nکدوم رو می‌خوای ببینی؟",
    confBtn: "کنفرانس‌ها",
    confName: "کنفرانس‌ها",
    journalBtn: "مجلات و ویژه‌نامه‌ها",
    journalName: "مجلات و ویژه‌نامه‌ها",
    allBtn: "همه",
    allName: "همه فراخوان‌ها",
    headCat: "📝 <b>فراخوان‌های فعال {kind}</b>",
    noneCat: "فعلاً فراخوان مقاله‌ی فعالی برای {kind} نیست. هر روز سر بزن؛ به‌محض انتشار فراخوان جدید همین‌جا می‌بینی‌اش.",
  },
  en: {
    btn: "📝 Call for Papers",
    head: "📝 <b>Open design calls for papers</b>",
    items: "open calls",
    updated: "Last updated",
    cat: "🏷 Category",
    deadline: "⏰ Deadline",
    link: "Details &amp; submission",
    none: "No open design calls for papers right now. Check back daily — new calls will appear here as soon as they are announced.",
    unavailable: "The news is not ready yet. Please try again in a few minutes.",
    menu: "📝 <b>Open design calls for papers</b>\nWhich one do you want to see?",
    confBtn: "Conferences",
    confName: "conferences",
    journalBtn: "Journals &amp; special issues",
    journalName: "journals &amp; special issues",
    allBtn: "All",
    allName: "all calls",
    headCat: "📝 <b>Open {kind} calls for papers</b>",
    noneCat: "No open calls for papers for {kind} right now. Check back daily — new calls will appear here as soon as they are announced.",
  },
};

// ─────────────────────────────────────────────
// 📰 General news tab (Tara, 2026-12-29): the digest only sends news
// matching each user's interests, so the categories no interest maps
// to reached nobody. They have their own tab, like 🏆 and 📝 — any
// user can browse them regardless of interests. Mirror of
// src/general.py GENERAL_CATEGORIES — KEEP IN SYNC. Comparison uses
// normalizeFa on both sides, so ZWNJ differences in the fa category
// names can never break the match.
// ─────────────────────────────────────────────
const GENERAL_CATS = [
  // fa
  "همایش‌ها و رویدادها", "آموزش طراحی", "پایداری و محیط زیست",
  "تکنولوژی", "مواد و متریال", "هوش مصنوعی در طراحی", "کسب‌وکار",
  "استارتاپ", "لوازم الکترونیکی", "طراحی پزشکی", "بسته‌بندی", "سایر",
  // en
  "Conferences & Events", "Design Education", "Sustainability",
  "Technology", "Materials", "AI in Design", "Business", "Startups",
  "Consumer Electronics", "Medical Design", "Packaging", "Other",
];
const GENERAL_CATS_NORM = new Set(GENERAL_CATS.map((c) => normalizeFa(c)));

const GENERAL_TEXTS = {
  fa: {
    btn: "📰 اخبار عمومی",
    head: "📰 <b>اخبار عمومی دیزاین</b>",
    items: "خبر",
    updated: "آخرین به‌روزرسانی",
    date: "📅 تاریخ",
    cat: "🏷 دسته‌بندی",
    link: "لینک خبر",
    none: "فعلاً خبر عمومی تازه‌ای نیست. هر روز سر بزن؛ خبرهای تکنولوژی، هوش مصنوعی، پایداری و بقیهٔ حوزه‌ها همین‌جا می‌رسن.",
    unavailable: "اخبار هنوز آماده نیست. چند دقیقه‌ی دیگر دوباره امتحان کن.",
  },
  en: {
    btn: "📰 General News",
    head: "📰 <b>General design news</b>",
    items: "stories",
    updated: "Last updated",
    date: "📅 Date",
    cat: "🏷 Category",
    link: "Read more",
    none: "No fresh general news right now. Check back daily — technology, AI, sustainability and the rest show up here.",
    unavailable: "The news is not ready yet. Please try again in a few minutes.",
  },
};

// ─────────────────────────────────────────────
// ⭐ Personal news tab (Tara, 2027-01-01): after the digest arrives
// and the user taps into another section, the interest-matched news
// was unreachable. This re-shows it in place, rendered from the
// daily cache in the Worker (no pipeline dispatch), so it is
// instant. CONTENT RULE (Tara, 2027-01-01): the morning digest,
// /news and ⭐ اخبار اختصاصی must carry identical content — same
// items (cache + manual admin items, audiences targeting included),
// same filter, same order, same header/groups/item layout. This
// section is therefore a faithful mirror of src/sender.py
// build_personal_digest_chunks + src/manual.py — KEEP IN SYNC.
// ─────────────────────────────────────────────
const INTEREST_CATEGORIES = {
  automotive: ["خودرو", "Automotive"],
  product:    ["طراحی محصول", "Product Design", "طراحی صنعتی", "Industrial Design"],
  furniture:  ["مبلمان", "Furniture"],
  jewelry:    ["جواهرات", "Jewelry", "Jewelry Design", "طراحی جواهرات"],
  accessory:  ["اکسسوری", "Accessory", "Accessory Design", "طراحی اکسسوری"],
  service:    ["UX و طراحی خدمات", "UX / Service Design", "طراحی خدمات"],
};

const PERSONAL_TEXTS = {
  fa: {
    btn: "⭐ اخبار اختصاصی",
    head: "⭐ <b>اخبار اختصاصی تو</b>",
    items: "خبر",
    updated: "آخرین به‌روزرسانی",
    date: "📅 تاریخ",
    cat: "🏷 دسته‌بندی",
    link: "لینک خبر",
    none: "امروز خبری در حوزه‌های انتخابی تو پیدا نشد. با /start می‌تونی حوزه‌ها رو عوض کنی.",
    noInterests: "هنوز حوزه‌ای انتخاب نکردی. با /start حوزه‌های مورد علاقه‌ت رو انتخاب کن تا خبرهاش اینجا بیاد.",
    unavailable: "اخبار هنوز آماده نیست. چند دقیقه‌ی دیگر دوباره امتحان کن.",
  },
  en: {
    btn: "⭐ My News",
    head: "⭐ <b>Your news</b>",
    items: "stories",
    updated: "Last updated",
    date: "📅 Date",
    cat: "🏷 Category",
    link: "Read more",
    none: "No news for your selected areas today. Send /start to change your areas.",
    noInterests: "You have not picked any areas yet. Send /start to pick your areas and their news will show up here.",
    unavailable: "The news is not ready yet. Please try again in a few minutes.",
  },
};

function personalKeyboard(lang) {
  return { inline_keyboard: [
    [{ text: MENU_TEXTS[lang].btn, callback_data: `menu_${lang}` }],
  ] };
}

// Mirror of src/manual.py load_manual_articles: only mode=="digest"
// items that have not expired; audiences list = targeted, otherwise
// force_all. Category names are stored in fa; en maps via FA_TO_EN
// (mirror of src/categories.py — KEEP IN SYNC).
const FA_TO_EN = {
  "طراحی محصول": "Product Design", "طراحی صنعتی": "Industrial Design",
  "جوایز طراحی": "Design Awards", "مسابقات طراحی": "Design Competitions",
  "همایش‌ها و رویدادها": "Conferences & Events", "آموزش طراحی": "Design Education",
  "پایداری و محیط زیست": "Sustainability", "تکنولوژی": "Technology",
  "مواد و متریال": "Materials", "هوش مصنوعی در طراحی": "AI in Design",
  "کسب‌وکار": "Business", "استارتاپ": "Startups", "خودرو": "Automotive",
  "مبلمان": "Furniture", "لوازم الکترونیکی": "Consumer Electronics",
  "طراحی پزشکی": "Medical Design", "بسته‌بندی": "Packaging",
  "UX و طراحی خدمات": "UX / Service Design", "طراحی جواهرات": "Jewelry Design",
  "طراحی اکسسوری": "Accessory Design", "سایر": "Other",
};
const MANUAL_IMP = { high: ["بالا", "High"], medium: ["متوسط", "Medium"], low: ["پایین", "Low"] };

async function loadManualArticles(lang) {
  try {
    const r = await fetch(`https://raw.githubusercontent.com/${GITHUB_REPO}/main/data/manual_news.json`,
      { headers: { "User-Agent": "design-news-bot-worker" } });
    if (!r.ok) return [];
    const data = await r.json();
    const now = Date.now();
    const out = [];
    for (const it of (Array.isArray(data?.items) ? data.items : [])) {
      if ((it.mode || "digest") !== "digest" || !it.url || !(it.title_fa || it.title_en)) continue;
      const created = Date.parse(it.created_at || "") || now;
      const expires = Date.parse(it.expires_at || "") || (created + 30 * 3600e3);
      if (expires < now) continue;
      const fa = lang === "fa";
      const aud = Array.isArray(it.audiences) && it.audiences.length ? it.audiences : null;
      out.push({
        title: ((fa ? it.title_fa : (it.title_en || it.title_fa)) || "").trim(),
        summary: ((fa ? it.summary_fa : (it.summary_en || it.summary_fa)) || "").trim(),
        url: String(it.url).trim(),
        source: it.source || "WIDD Iran",
        published: new Date(created).toISOString(),
        category: fa ? (it.category || "سایر") : (FA_TO_EN[it.category] || "Other"),
        importance: (MANUAL_IMP[String(it.importance || "medium").toLowerCase()] || MANUAL_IMP.medium)[fa ? 0 : 1],
        audiences: aud, force_all: !aud,
      });
    }
    return out;
  } catch (e) {
    console.error("manual load error:", e);
    return [];
  }
}

// Mirror of src/sender.py _filter_for_user.
function filterForUser(articles, interests) {
  const allowed = new Set();
  for (const i of interests) for (const c of INTEREST_CATEGORIES[i] || []) allowed.add(c);
  const interestSet = new Set(interests);
  const out = [], seen = new Set();
  for (const a of articles) {
    if (!a.url || seen.has(a.url)) continue;
    if (Array.isArray(a.audiences) && a.audiences.length) {
      if (a.audiences.some((x) => interestSet.has(x))) { out.push(a); seen.add(a.url); }
      continue;
    }
    if (a.force_all || allowed.has(a.category)) { out.push(a); seen.add(a.url); }
  }
  return out;
}

// Mirror of src/sender.py item_block.
function digestItemBlock(a, lang) {
  const linkWord = lang === "fa" ? "لینک خبر" : "Read more";
  const title = (a.title || "").trim();
  let summary = (a.summary || "").trim();
  if (summary === title) summary = "";
  const lines = [];
  if (title) lines.push(`<b>${escHtml(title)}</b>`);
  if (summary) lines.push(`<blockquote>${escHtml(shorten(summary, 380))}</blockquote>`);
  if (a.is_open_call && a.deadline)
    lines.push(`⏰ ${lang === "fa" ? "مهلت" : "Deadline"}: ${escHtml(formatDeadline(a.deadline, lang))}`);
  const meta = [];
  const tag = String(a.category || "").replace(/[^\p{L}\p{N}_\u0600-\u06FF]+/gu, "_").replace(/^_+|_+$/g, "");
  if (tag) meta.push(`🏷 #${tag}`);
  if (a.source) meta.push(`📰 ${escHtml(a.source)}`);
  if (meta.length) lines.push(meta.join("   "));
  lines.push(`<a href="${escHtml(a.url).replace(/"/g, "&quot;")}">🔗 ${linkWord}</a>`);
  return lines.join("\n");
}

// Mirror of src/jalali.py format_date (Tehran today).
function digestHeaderDate(lang) {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Tehran",
    year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(new Date());
  const p = {};
  for (const x of parts) p[x.type] = x.value;
  const y = +p.year, m = +p.month, d = +p.day;
  const dow = new Date(Date.UTC(y, m - 1, d)).getUTCDay();
  if (lang === "fa") {
    const weekdays = ["یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه"];
    const [jy, jm, jd] = gregorianToJalali(y, m, d);
    return `${weekdays[dow]} ${faDigits(jd)} ${FA_MONTHS[jm - 1]} ${faDigits(jy)}`;
  }
  const wd = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][dow];
  const mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][m - 1];
  return `${wd}, ${String(d).padStart(2, "0")} ${mon} ${y}`;
}

// Mirror of src/sender.py build_personal_digest_chunks: identical
// content to the morning digest and /news (Tara, 2027-01-01).
function buildPersonalDigestChunks(articles, interests, lang) {
  const filtered = filterForUser(articles, interests);
  if (!filtered.length) return [];
  const ts = (a) => Date.parse(a.published || "") || 0;
  const ordered = [...filtered].sort((x, y) =>
    ((IMP_ORDER[x.importance] ?? 2) - (IMP_ORDER[y.importance] ?? 2)) || (ts(y) - ts(x)));
  const date = digestHeaderDate(lang);
  const HEAD_SEP = "━━━━━━━━━━━━━━";
  const ITEM_SEP = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈";
  let header, labels;
  if (lang === "fa") {
    header = `🎨 <b>اخبار روز دیزاین و طراحی صنعتی</b>\n📆 ${date}  ·  ${faDigits(filtered.length)} خبر برای شما\n${HEAD_SEP}`;
    labels = { "بالا": "🔴 مهم‌ترین اخبار", "متوسط": "🟡 اخبار مهم", "پایین": "🟢 سایر اخبار",
               "High": "🔴 مهم‌ترین اخبار", "Medium": "🟡 اخبار مهم", "Low": "🟢 سایر اخبار" };
  } else {
    header = `🎨 <b>Design &amp; Industrial Design News</b>\n📆 ${date}  ·  ${filtered.length} stories for you\n${HEAD_SEP}`;
    labels = { "High": "🔴 Top stories", "Medium": "🟡 Important", "Low": "🟢 More news",
               "بالا": "🔴 Top stories", "متوسط": "🟡 Important", "پایین": "🟢 More news" };
  }
  const blocks = [header];
  let current = null;
  for (const a of ordered) {
    const imp = a.importance || "متوسط";
    if (imp !== current) {
      current = imp;
      blocks.push(`<b>${labels[imp] || escHtml(imp)}</b>\n\n${digestItemBlock(a, lang)}`);
    } else {
      blocks.push(`${ITEM_SEP}\n${digestItemBlock(a, lang)}`);
    }
  }
  const footer = `\n${CHANNEL_URL}`;
  let chunks = packBlocks(blocks);
  if (chunks.length && chunks[chunks.length - 1].length + footer.length > 3800)
    chunks = packBlocks(blocks, 3800 - footer.length);
  if (chunks.length) chunks[chunks.length - 1] += footer;
  return chunks;
}

async function sendPersonal(env, chatId, lang, messageId, interests) {
  if (lang !== "en") lang = "fa";
  const T = PERSONAL_TEXTS[lang];
  if (!interests || !interests.length) {
    await showSingle(env, chatId, messageId, T.noInterests, personalKeyboard(lang));
    return;
  }
  const [cache, manual] = await Promise.all([loadCache(lang), loadManualArticles(lang)]);
  const cacheItems = cache && Array.isArray(cache.articles) ? cache.articles : null;
  if (!cacheItems && !manual.length) {
    await showSingle(env, chatId, messageId, T.unavailable, personalKeyboard(lang));
    return;
  }
  const chunks = buildPersonalDigestChunks([...(cacheItems || []), ...manual], interests, lang);
  if (!chunks.length) {
    await showSingle(env, chatId, messageId, T.none, personalKeyboard(lang));
    return;
  }
  await deliverChunks(env, chatId, messageId, chunks, personalKeyboard(lang));
}

// ─────────────────────────────────────────────
// 🩷 Donate (Tara, 2027-01-01): amount picker only — there is NO
// payment gateway yet, so the flow ends at a confirmation naming
// the amount. No payment link is invented and no payment is
// recorded. Telegram inline buttons cannot be colored, so the pink
// is the 🩷 in the label. Custom amounts use the same force-reply
// pattern as submit-news, with a different mark (🩷 vs 📨) so the
// two pending states can never swallow each other's replies.
// ─────────────────────────────────────────────
const DONATE_MARK = "🩷";
const DONATE_AMOUNTS = [10000, 20000, 50000];
const DONATE_MIN = 1000;
const DONATE_MAX = 100000000;
const DONATE_TEXTS = {
  fa: {
    btn: "🩷 دونیت",
    head: "🩷 <b>حمایت از ربات اخبار دیزاین</b>\nمبلغ مورد نظرت رو انتخاب کن:",
    otherBtn: "مبالغ دیگر",
    prompt: "لطفا مبلغ مورد نظر خود را به تومان وارد کنید",
    placeholder: "مبلغ به تومان…",
    invalid: "مبلغ رو متوجه نشدم. لطفا مبلغ مورد نظر خود را به تومان وارد کنید (فقط عدد، مثلاً ۳۰۰۰۰):",
    chosen: "🩷 مبلغ {amount} تومان انتخاب شد.\nدرگاه پرداخت به‌زودی فعال می‌شود اما ممنون از نیت و انرژی خوبت😘🥰!",
  },
  en: {
    btn: "🩷 Donate",
    head: "🩷 <b>Support the Design News bot</b>\nChoose an amount:",
    otherBtn: "Other amount",
    prompt: "Please enter the amount in Toman.",
    placeholder: "Amount in Toman…",
    invalid: "I could not read that amount. Please enter the amount in Toman (numbers only, e.g. 30000):",
    chosen: "🩷 {amount} Toman selected.\nThe payment gateway will be available soon, but thank you for your kind intention and good energy 😘🥰!",
  },
};

function formatAmount(amount, lang) {
  const grouped = String(amount).replace(/\B(?=(\d{3})+(?!\d))/g, lang === "fa" ? "٬" : ",");
  return lang === "fa" ? faDigits(grouped) : grouped;
}

function donateKeyboard(lang) {
  const T = DONATE_TEXTS[lang];
  const unit = lang === "fa" ? " تومان" : " Toman";
  return { inline_keyboard: [
    DONATE_AMOUNTS.map((a) => ({
      text: formatAmount(a, lang) + unit,
      callback_data: `donate_amt_${lang}_${a}`,
    })),
    [{ text: T.otherBtn, callback_data: `donate_other_${lang}` }],
    [{ text: MENU_TEXTS[lang].btn, callback_data: `menu_${lang}` }],
  ] };
}

async function sendDonateMenu(env, chatId, lang, messageId) {
  if (lang !== "en") lang = "fa";
  await showSingle(env, chatId, messageId, DONATE_TEXTS[lang].head, donateKeyboard(lang));
}

async function sendDonatePrompt(env, chatId, lang, text) {
  const T = DONATE_TEXTS[lang];
  await tg(env, "sendMessage", {
    chat_id: chatId,
    text: `${DONATE_MARK} ${text || T.prompt}`,
    reply_markup: { force_reply: true, input_field_placeholder: T.placeholder },
  });
}

function isDonateReply(msg) {
  const r = msg.reply_to_message;
  if (!(r && r.from && r.from.is_bot && typeof r.text === "string")) return false;
  // Only the amount prompt / invalid-amount correction count. The
  // confirmation also starts with 🩷, and replying to it must not
  // re-enter amount parsing.
  const prefixes = [DONATE_TEXTS.fa.prompt, DONATE_TEXTS.en.prompt,
                    "مبلغ رو متوجه نشدم", "I could not read that amount"];
  return prefixes.some((p) => r.text.startsWith(`${DONATE_MARK} ${p}`));
}

// Parse a typed amount: fa/en/ar digits, thousand separators optional.
// Returns a positive integer within bounds, or null.
function parseAmount(text) {
  const digits = String(text || "")
    .replace(/[۰-۹]/g, (c) => "۰۱۲۳۴۵۶۷۸۹".indexOf(c))
    .replace(/[٠-٩]/g, (c) => "٠١٢٣٤٥٦٧٨٩".indexOf(c))
    .replace(/[٬,\s_]/g, "");
  if (!/^\d+$/.test(digits)) return null;
  const n = parseInt(digits, 10);
  return n >= DONATE_MIN && n <= DONATE_MAX ? n : null;
}

async function handleDonateAmountReply(env, msg) {
  const lang = await storedLang(env, msg);
  const T = DONATE_TEXTS[lang];
  const chatId = msg.chat.id;
  const amount = parseAmount(msg.text || "");
  if (amount === null) {
    // Keep waiting: a fresh force-reply prompt with the correction.
    await sendDonatePrompt(env, chatId, lang, T.invalid);
    return;
  }
  // Confirm by editing the prompt message in place (it is the bot's
  // own message), with the main menu attached. No gateway yet: the
  // confirmation names the amount and says payment is coming soon.
  const text = T.chosen.replace("{amount}", formatAmount(amount, lang));
  const promptId = msg.reply_to_message?.message_id;
  if (!(promptId && await editHtml(env, chatId, promptId, text, competitionsKeyboard(lang))))
    await sendHtml(env, chatId, text, competitionsKeyboard(lang));
}

const CFP_POSITIVE = [
  [/فراخوان مقاله/, 3],
  [/فراخوان (مقالات|پژوهش|پایان نامه)/, 3],
  [/مهلت\s*(ارسال|ثبت)?\s*(مقاله|پایان نامه)/, 3],
  [/ارسال مقاله|پذیرش مقاله|ثبت مقاله/, 3],
  [/دعوت به ارسال مقاله|ارسال چکیده/, 3],
  [/call for papers/i, 3],
  [/call for (paper )?submissions/i, 3],
  [/call for contributions/i, 3],
  [/paper submission deadline|submission deadline/i, 3],
  [/special issue[^.]{0,60}(call for|submission|open for)/i, 3],
  [/abstract submission deadline/i, 3],
  [/submit (your )?(paper|abstract|manuscript)/i, 3],
  [/فراخوان/, 2],
  [/ویژه نامه[^.]{0,40}(فراخوان|ارسال|پذیرش)/, 2],
  [/special issue/i, 2],
  [/call for (abstracts|manuscripts|proposals)/i, 2],
  [/submissions? (are |is )?(now )?open/i, 2],
  [/now accepting (papers|submissions|abstracts)/i, 2],
  [/مقاله/, 1],
  [/\bpaper\b|\bpapers\b/i, 1],
];
const CFP_NEGATIVE = [
  [/(مهلت|ارسال مقاله|پذیرش مقاله|ثبت نام)[^.]{0,40}(به پایان|تمام شد|گذشت|پایان یافت|بسته شد)/, 3],
  [/به پایان رسید|تمام شد|پایان یافت/, 3],
  [/برندگان|اعلام (نتایج|برندگان)/, 3],
  [/مراسم (اهدای|اعلام)|اهدای جوایز/, 3],
  [/(call for papers|submissions?|registration) (is |has )?(now )?closed/i, 3],
  [/submissions? closed/i, 3],
  [/deadline (has )?passed/i, 3],
  [/no longer accepting/i, 3],
  [/winners? (announced|revealed|named)/i, 3],
  [/results announced/i, 3],
  [/finalists announced/i, 3],
  [/award ceremony|\bceremony\b/i, 3],
  [/برنده|برگزیده|نتایج/, 2],
  [/\bwinner|\bwinners|\bresults\b|shortlist|finalists/i, 2],
  [/گذشته|تمام شده/, 1],
  [/\bclosed\b|\bpast\b/i, 1],
];

const CFP_CLOSED = [
  [/(مهلت|ارسال مقاله|پذیرش مقاله|ثبت نام)[^.]{0,40}(به پایان|تمام شد|گذشت|پایان یافت|بسته شد)/, 3],
  [/به پایان رسید|تمام شد|پایان یافت/, 3],
  [/(call for papers|submissions?|registration) (is |has )?(now )?closed/i, 3],
  [/submissions? closed/i, 3],
  [/deadline (has )?passed/i, 3],
  [/no longer accepting/i, 3],
];

function cfpScores(title, summary) {
  let pos = 0, neg = 0;
  for (const [text, mult] of [[normalizeFa(title), 2], [normalizeFa(summary), 1]]) {
    if (!text) continue;
    for (const [rx, w] of CFP_POSITIVE) if (rx.test(text)) pos += mult * w;
    for (const [rx, w] of CFP_NEGATIVE) if (rx.test(text)) neg += mult * w;
  }
  return [pos, neg];
}

function isCfpItem(a) {
  const [pos, neg] = cfpScores(a.title, a.summary);
  // Closed signals are decisive: a "deadline passed" / "submissions
  // closed" notice is closed no matter how strong the CFP wording is.
  let closed = 0;
  for (const [text, mult] of [[normalizeFa(a.title), 2], [normalizeFa(a.summary), 1]]) {
    if (!text) continue;
    for (const [rx, w] of CFP_CLOSED) if (rx.test(text)) closed += mult * w;
  }
  if (closed >= 3) return false;
  if (neg >= 6 && neg > pos) return false;   // clear winners/results: veto
  if (a.is_cfp === true) return true;        // explicit flag
  return pos >= 2 && pos > neg;              // keyword fallback
}

// Journal signals win over conference signals (a special issue
// announced at a conference is still a journal call). Mirror of
// src/cfp.py classify_cfp_kind — KEEP IN SYNC.
function classifyCfpKind(a) {
  const kind = String(a.kind || "").trim().toLowerCase();
  if (kind === "conf" || kind === "journal") return kind;
  const text = normalizeFa(`${a.title || ""} ${a.summary || ""} ${a.url || ""} ${a.source || ""}`);
  if (/special issue|ویژه.?نامه|\bjournal\b|مجله|guest editor|ویراستار مهمان/.test(text)) return "journal";
  if (/\bconference\b|کنفرانس|\bworkshop\b|کارگاه|\bsymposium\b|سمپوزیوم|نشست|\bcongress\b|کنگره/.test(text)) return "conf";
  return null;
}

const CFP_TTL_MS = 30 * 24 * 3600e3;
const CFP_MAX_SHOWN = 25;

async function loadCfp() {
  try {
    const r = await fetch(`https://raw.githubusercontent.com/${GITHUB_REPO}/main/data/cfp.json`,
      { headers: { "User-Agent": "design-news-bot-worker" } });
    if (!r.ok) return null;
    return await r.json();
  } catch (e) {
    console.error("cfp load error:", e);
    return null;
  }
}

function cfpExpired(a, nowMs) {
  const deadline = parseDeadlineMs(a.deadline);
  if (deadline !== null) return deadline < nowMs - (nowMs % 86400e3); // deadline day counts
  const firstSeen = Date.parse(a.first_seen || "");
  return !isNaN(firstSeen) && nowMs - firstSeen > CFP_TTL_MS;
}

function papersMenuKeyboard(lang) {
  return { inline_keyboard: [
    [{ text: PAPERS_TEXTS[lang].confBtn, callback_data: `papercat_${lang}_conf` },
     { text: PAPERS_TEXTS[lang].journalBtn, callback_data: `papercat_${lang}_journal` }],
    [{ text: PAPERS_TEXTS[lang].allBtn, callback_data: `papercat_${lang}_all` }],
    submitDonateRow(lang),
    [{ text: MENU_TEXTS[lang].btn, callback_data: `menu_${lang}` }],
  ] };
}

async function sendPapersMenu(env, chatId, lang, messageId) {
  if (lang !== "en") lang = "fa";
  await showSingle(env, chatId, messageId, PAPERS_TEXTS[lang].menu, papersMenuKeyboard(lang));
}

// kind: "conf" | "journal" | "all". Only that kind's actionable CFPs.
async function sendPapers(env, chatId, lang, kind, messageId) {
  if (lang !== "en") lang = "fa";
  if (!["conf", "journal", "all"].includes(kind)) kind = "all";
  const T = PAPERS_TEXTS[lang];
  const name = kind === "all" ? T.allName : kind === "conf" ? T.confName : T.journalName;
  const [stored, cache] = await Promise.all([loadCfp(), loadCache(lang)]);
  const storedItems = stored && Array.isArray(stored[lang]) ? stored[lang] : null;
  const cacheItems = cache && Array.isArray(cache.articles) ? cache.articles : null;
  if (!storedItems && !cacheItems) {
    await showSingle(env, chatId, messageId, T.unavailable, papersMenuKeyboard(lang));
    return;
  }

  const nowMs = Date.now();
  const byUrl = new Map();
  for (const a of storedItems || []) {
    if (!a.url || byUrl.has(a.url) || cfpExpired(a, nowMs)) continue;
    // Stored items were vetted on entry; re-check so a closed call can
    // never slip into this section.
    if (isCfpItem(a) && classifyCfpKind(a)) byUrl.set(a.url, a);
  }
  for (const a of cacheItems || []) {
    if (!a.url) continue;
    // Only actionable CFPs (فراخوان مقاله / call for papers / deadline);
    // closed calls and misc conference news stay in the daily digest.
    if (!isCfpItem(a) || !classifyCfpKind(a) || cfpExpired(a, nowMs)) continue;
    const prev = byUrl.get(a.url);
    byUrl.set(a.url, prev ? { ...a, kind: classifyCfpKind(a), first_seen: prev.first_seen, deadline: a.deadline || prev.deadline } : { ...a, kind: classifyCfpKind(a) });
  }
  const items = [...byUrl.values()].filter((a) => kind === "all" || classifyCfpKind(a) === kind);
  if (!items.length) {
    await showSingle(env, chatId, messageId, T.noneCat.replace("{kind}", name), papersMenuKeyboard(lang));
    return;
  }

  const ts = (a) => Date.parse(a.last_seen || a.published || "") || 0;
  items.sort((x, y) => {
    const dx = parseDeadlineMs(x.deadline), dy = parseDeadlineMs(y.deadline);
    if ((dx === null) !== (dy === null)) return dx === null ? 1 : -1; // dated first
    if (dx !== null && dx !== dy) return dx - dy;                     // soonest deadline
    return ((IMP_ORDER[x.importance] ?? 2) - (IMP_ORDER[y.importance] ?? 2)) || (ts(y) - ts(x));
  });
  const shown = items.slice(0, CFP_MAX_SHOWN);

  const updated = [stored?.updated_at, cache?.generated_at].filter(Boolean).sort().pop() || "";
  const date = formatUpdated(String(updated).slice(0, 10), lang);
  const header = `${T.headCat.replace("{kind}", name)}\n<i>${shown.length} ${T.items}${date ? ` · ${T.updated}: ${date}` : ""}</i>`;
  const blocks = [header, ...shown.map((a) => compItemBlock(a, T, lang))];
  // Channel link exactly once, as the last line of the last chunk
  // (above the buttons), same as the competitions section.
  const footer = `\n${CHANNEL_URL}`;
  let chunks = packBlocks(blocks);
  if (chunks.length && chunks[chunks.length - 1].length + footer.length > 3800)
    chunks = packBlocks(blocks, 3800 - footer.length);
  if (chunks.length) chunks[chunks.length - 1] += footer;
  // First chunk edits the tapped message in place; the rest (if any)
  // arrive as new messages. Submenu on the last chunk.
  await deliverChunks(env, chatId, messageId, chunks, papersMenuKeyboard(lang));
}

// ─────────────────────────────────────────────
// 📰 General news tab (Tara, 2026-12-29): like the competitions /
// papers sections, but for the categories no interest maps to.
// Mirror of src/general.py — KEEP THE CATEGORY LIST AND TTL IN SYNC.
// ─────────────────────────────────────────────
const GENERAL_TTL_MS = 7 * 24 * 3600e3;
const GENERAL_MAX_SHOWN = 25;

async function loadGeneral() {
  try {
    const r = await fetch(`https://raw.githubusercontent.com/${GITHUB_REPO}/main/data/general_news.json`,
      { headers: { "User-Agent": "design-news-bot-worker" } });
    if (!r.ok) return null;
    return await r.json();
  } catch (e) {
    console.error("general load error:", e);
    return null;
  }
}

function isGeneralItem(a) {
  return !!a.url && GENERAL_CATS_NORM.has(normalizeFa(a.category || ""));
}

function generalExpired(a, nowMs) {
  const firstSeen = Date.parse(a.first_seen || "");
  if (!isNaN(firstSeen) && nowMs - firstSeen > GENERAL_TTL_MS) return true;
  const pub = Date.parse(a.published || "");
  return !isNaN(pub) && nowMs - pub > GENERAL_TTL_MS;
}

function generalKeyboard(lang) {
  return { inline_keyboard: [
    submitDonateRow(lang),
    [{ text: MENU_TEXTS[lang].btn, callback_data: `menu_${lang}` }],
  ] };
}

function generalItemBlock(a, T, lang) {
  const title = (a.title || "").trim();
  let summary = (a.summary || "").trim();
  if (summary === title) summary = "";
  const lines = [];
  if (title) lines.push(`<b>${escHtml(title)}</b>`);
  if (summary) lines.push(escHtml(shorten(summary, 380)));
  // Publish date: fa shows Jalali (Gregorian ISO is converted by
  // formatUpdated); en keeps the ISO date. Never invented.
  const pub = String(a.published || "").slice(0, 10);
  if (pub) lines.push(`${T.date}: ${escHtml(formatUpdated(pub, lang))}`);
  lines.push(`${T.cat}: ${escHtml(a.category)}`);
  lines.push(`<a href="${escHtml(a.url).replace(/"/g, "&quot;")}">${T.link}</a>`);
  // No channel link per item: it appears once, as the last line of
  // the last chunk (see sendGeneral).
  return lines.join("\n");
}

async function sendGeneral(env, chatId, lang, messageId) {
  if (lang !== "en") lang = "fa";
  const T = GENERAL_TEXTS[lang];
  // Accumulated general news first (last 7 days), merged with today's
  // cache so news found today shows immediately, even before
  // data/general_news.json is committed. Either source alone is
  // enough; both missing means the news is not ready.
  const [stored, cache] = await Promise.all([loadGeneral(), loadCache(lang)]);
  const storedItems = stored && Array.isArray(stored[lang]) ? stored[lang] : null;
  const cacheItems = cache && Array.isArray(cache.articles) ? cache.articles : null;
  if (!storedItems && !cacheItems) {
    await showSingle(env, chatId, messageId, T.unavailable, generalKeyboard(lang));
    return;
  }

  const nowMs = Date.now();
  const byUrl = new Map();
  for (const a of storedItems || []) {
    if (!a.url || byUrl.has(a.url) || generalExpired(a, nowMs)) continue;
    if (isGeneralItem(a)) byUrl.set(a.url, a);
  }
  for (const a of cacheItems || []) {
    if (!a.url || !isGeneralItem(a) || generalExpired(a, nowMs)) continue;
    const prev = byUrl.get(a.url);
    byUrl.set(a.url, prev ? { ...a, first_seen: prev.first_seen } : a);
  }
  const items = [...byUrl.values()];
  if (!items.length) {
    await showSingle(env, chatId, messageId, T.none, generalKeyboard(lang));
    return;
  }

  const ts = (a) => Date.parse(a.published || a.last_seen || "") || 0;
  items.sort((x, y) =>
    ((IMP_ORDER[x.importance] ?? 2) - (IMP_ORDER[y.importance] ?? 2)) || (ts(y) - ts(x)));
  const shown = items.slice(0, GENERAL_MAX_SHOWN);

  const updated = [stored?.updated_at, cache?.generated_at].filter(Boolean).sort().pop() || "";
  const date = formatUpdated(String(updated).slice(0, 10), lang);
  const header = `${T.head}\n<i>${shown.length} ${T.items}${date ? ` · ${T.updated}: ${date}` : ""}</i>`;
  const blocks = [header, ...shown.map((a) => generalItemBlock(a, T, lang))];
  // Channel link exactly once, as the last line of the last chunk
  // (above the buttons), same as the other sections.
  const footer = `\n${CHANNEL_URL}`;
  let chunks = packBlocks(blocks);
  if (chunks.length && chunks[chunks.length - 1].length + footer.length > 3800)
    chunks = packBlocks(blocks, 3800 - footer.length);
  if (chunks.length) chunks[chunks.length - 1] += footer;
  // First chunk edits the tapped message in place; the rest (if any)
  // arrive as new messages. Submenu on the last chunk.
  await deliverChunks(env, chatId, messageId, chunks, generalKeyboard(lang));
}

// Competitions submenu: one button per award brand + سایر مسابقات
// (open calls belonging to none of the four). 📨 ارسال خبر stays
// reachable. Callback data stays far below Telegram's 64-byte limit.
function competitionsMenuKeyboard(lang) {
  const btn = (b) => ({ text: b.btn, callback_data: `compcat_${lang}_${b.key}` });
  return { inline_keyboard: [
    [btn(COMP_BRANDS[0]), btn(COMP_BRANDS[1])],          // IDA | A' Award
    [btn(COMP_BRANDS[2]), btn(COMP_BRANDS[3])],          // iF | Red Dot
    [{ text: COMP_TEXTS[lang].otherBtn, callback_data: `compcat_${lang}_other` }],
    submitDonateRow(lang),
    [{ text: MENU_TEXTS[lang].btn, callback_data: `menu_${lang}` }],
  ] };
}

function escHtml(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function shorten(text, limit) {
  text = (text || "").trim();
  if (text.length <= limit) return text;
  const cut = text.slice(0, limit);
  const sp = cut.lastIndexOf(" ");
  return (sp > 0 ? cut.slice(0, sp) : cut).replace(/[.,،؛ ]+$/, "") + "…";
}

function compItemBlock(a, T, lang) {
  const title = (a.title || "").trim();
  let summary = (a.summary || "").trim();
  if (summary === title) summary = "";
  const lines = [];
  if (title) lines.push(`<b>${escHtml(title)}</b>`);
  if (summary) lines.push(escHtml(shorten(summary, 380)));
  // fa: Jalali deadline (original Gregorian in parentheses when the
  // source gave one); en: original text unchanged. See formatDeadline.
  if (a.deadline) lines.push(`${T.deadline}: ${escHtml(formatDeadline(a.deadline, lang))}`);
  lines.push(`${T.cat}: ${escHtml(a.category)}`);
  lines.push(`<a href="${escHtml(a.url).replace(/"/g, "&quot;")}">${T.link}</a>`);
  // No channel link per item: it appears once, as the last line of
  // the last chunk (see sendCompetitions).
  return lines.join("\n");
}

function packBlocks(blocks, max = 3800) {
  const chunks = [];
  let cur = "";
  for (let b of blocks) {
    b = b.slice(0, max);
    if (cur && cur.length + 2 + b.length > max) { chunks.push(cur); cur = b; }
    else cur = cur ? `${cur}\n\n${b}` : b;
  }
  if (cur) chunks.push(cur);
  return chunks;
}

async function loadCache(lang) {
  try {
    const r = await fetch(`https://raw.githubusercontent.com/${GITHUB_REPO}/main/data/cache_${lang}.json`,
      { headers: { "User-Agent": "design-news-bot-worker" } });
    if (!r.ok) return null;
    return await r.json();
  } catch (e) {
    console.error("cache load error:", e);
    return null;
  }
}

// Persistent open-calls list (data/open_calls.json, accumulated daily by
// src/open_calls.py): a call announced days ago stays visible until its
// deadline passes, or 30 days from first_seen if no deadline parses.
// Mirror of the Python expiry rules — keep TTL in sync (30 days).
const OPEN_CALLS_TTL_MS = 30 * 24 * 3600e3;
const OPEN_CALLS_MAX_SHOWN = 25;

async function loadOpenCalls() {
  try {
    const r = await fetch(`https://raw.githubusercontent.com/${GITHUB_REPO}/main/data/open_calls.json`,
      { headers: { "User-Agent": "design-news-bot-worker" } });
    if (!r.ok) return null;
    return await r.json();
  } catch (e) {
    console.error("open calls load error:", e);
    return null;
  }
}

const EN_MONTHS = { january: 0, february: 1, march: 2, april: 3, may: 4, june: 5,
  july: 6, august: 7, september: 8, october: 9, november: 10, december: 11,
  jan: 0, feb: 1, mar: 2, apr: 3, jun: 5, jul: 6, aug: 7, sep: 8, oct: 9, nov: 10, dec: 11 };
const FA_GREG_MONTHS = { "ژانویه": 0, "فوریه": 1, "مارس": 2, "آوریل": 3, "مه": 4,
  "ژوئن": 5, "ژوئیه": 6, "اوت": 7, "آگوست": 7, "سپتامبر": 8, "اکتبر": 9, "نوامبر": 10, "دسامبر": 11 };
const JALALI_MONTHS = { "فروردین": 1, "اردیبهشت": 2, "خرداد": 3, "تیر": 4, "مرداد": 5,
  "شهریور": 6, "مهر": 7, "آبان": 8, "آذر": 9, "دی": 10, "بهمن": 11, "اسفند": 12 };

function jalaliToGregorianMs(jy, jm, jd) {
  jy += 1595;
  let days = -355668 + 365 * jy + Math.floor(jy / 33) * 8 + Math.floor((jy % 33 + 3) / 4) + jd;
  days += jm < 7 ? (jm - 1) * 31 : (jm - 7) * 30 + 186;
  let gy = 400 * Math.floor(days / 146097);
  days %= 146097;
  if (days > 36524) {
    gy += 100 * Math.floor((days - 1) / 36524);
    days = (days - 1) % 36524;
    if (days >= 365) days += 1;
  }
  gy += 4 * Math.floor(days / 1461);
  days %= 1461;
  if (days > 365) { gy += Math.floor((days - 1) / 365); days = (days - 1) % 365; }
  let gd = days + 1;
  const leap = (gy % 4 === 0 && gy % 100 !== 0) || gy % 400 === 0;
  const md = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  let gm = 0;
  while (gm < 12 && gd > md[gm]) { gd -= md[gm]; gm++; }
  return Date.UTC(gy, gm, gd);
}

// Conservative deadline parse (year required), mirror of
// src/open_calls.py parse_deadline. Returns UTC ms at date start or null.
function parseDeadlineMs(text) {
  if (!text) return null;
  const t = String(text)
    .replace(/[۰-۹]/g, (c) => "۰۱۲۳۴۵۶۷۸۹".indexOf(c))
    .replace(/[٠-٩]/g, (c) => "٠١٢٣٤٥٦٧٨٩".indexOf(c))
    .replace(/\u200c/g, " ");
  let m = t.match(/\b(\d{4})-(\d{1,2})-(\d{1,2})\b/);
  if (m) return Date.UTC(+m[1], +m[2] - 1, +m[3]);
  const low = t.toLowerCase();
  m = low.match(/\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3,9})\.?\s+(\d{4})\b/);
  if (m && m[2] in EN_MONTHS) return Date.UTC(+m[3], EN_MONTHS[m[2]], +m[1]);
  m = low.match(/\b([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b/);
  if (m && m[1] in EN_MONTHS) return Date.UTC(+m[3], EN_MONTHS[m[1]], +m[2]);
  for (const name of Object.keys(FA_GREG_MONTHS)) {
    m = t.match(new RegExp("(\\d{1,2})\\s+" + name + "\\s+(\\d{4})\\b"));
    if (m) return Date.UTC(+m[2], FA_GREG_MONTHS[name], +m[1]);
  }
  for (const name of Object.keys(JALALI_MONTHS)) {
    m = t.match(new RegExp("(\\d{1,2})\\s+" + name + "\\s+(\\d{4})\\b"));
    if (m && +m[2] >= 1300 && +m[2] <= 1500)
      return jalaliToGregorianMs(+m[2], JALALI_MONTHS[name], +m[1]);
  }
  return null;
}

function openCallExpired(a, nowMs) {
  const deadline = parseDeadlineMs(a.deadline);
  if (deadline !== null) return deadline < nowMs - (nowMs % 86400e3); // deadline day counts
  const firstSeen = Date.parse(a.first_seen || "");
  return !isNaN(firstSeen) && nowMs - firstSeen > OPEN_CALLS_TTL_MS;
}

// ── Jalali (Hijri Shamsi) display — mirror of src/jalali.py ──────────
// Persian (fa) output shows dates in Jalali with Persian digits;
// English (en) output keeps Gregorian dates. Deadline parsing/expiry
// above still works on the underlying Gregorian date; only the display
// text changes here. Keep in sync with src/jalali.py; the mocked
// harness uses the same fixed test vectors (verified against the ICU
// Persian calendar).
const FA_MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
  "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"];

function faDigits(s) {
  return String(s).replace(/[0-9]/g, (c) => "۰۱۲۳۴۵۶۷۸۹"[+c]);
}

function gregorianToJalali(gy, gm, gd) {
  const g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334];
  const gy2 = gm > 2 ? gy + 1 : gy;
  let days = 355666 + 365 * gy + Math.floor((gy2 + 3) / 4)
    - Math.floor((gy2 + 99) / 100) + Math.floor((gy2 + 399) / 400)
    + gd + g_d_m[gm - 1];
  let jy = -1595 + 33 * Math.floor(days / 12053);
  days %= 12053;
  jy += 4 * Math.floor(days / 1461);
  days %= 1461;
  if (days > 365) { jy += Math.floor((days - 1) / 365); days = (days - 1) % 365; }
  if (days < 186) return [jy, 1 + Math.floor(days / 31), 1 + days % 31];
  return [jy, 7 + Math.floor((days - 186) / 30), 1 + (days - 186) % 30];
}

function isJalaliText(text) {
  return Object.keys(JALALI_MONTHS).some((n) => String(text).includes(n));
}

// Display text for an open-call / CFP deadline. fa: a parseable
// Gregorian-source deadline becomes «۲۵ دی ۱۴۰۵ (15 January 2027)»;
// already-Jalali text becomes just «۱۵ اسفند ۱۴۰۴»; unparseable text
// is returned unchanged (a date is never invented). en: original text.
function formatDeadline(text, lang) {
  if (!text || lang !== "fa") return text || "";
  const ms = parseDeadlineMs(text);
  if (ms === null) return text;
  const d = new Date(ms);
  const [jy, jm, jd] = gregorianToJalali(d.getUTCFullYear(), d.getUTCMonth() + 1, d.getUTCDate());
  const jalali = `${faDigits(jd)} ${FA_MONTHS[jm - 1]} ${faDigits(jy)}`;
  return isJalaliText(text) ? jalali : `${jalali} (${String(text).trim()})`;
}

// Display text for an ISO date (YYYY-MM-DD), e.g. the «last updated»
// line in list headers. fa: «۷ دی ۱۴۰۵»; en: the ISO date, unchanged.
function formatUpdated(isoDate, lang) {
  if (!isoDate || lang !== "fa") return isoDate || "";
  const m = String(isoDate).match(/^(\d{4})-(\d{1,2})-(\d{1,2})/);
  if (!m) return isoDate;
  const [jy, jm, jd] = gregorianToJalali(+m[1], +m[2], +m[3]);
  return `${faDigits(jd)} ${FA_MONTHS[jm - 1]} ${faDigits(jy)}`;
}

// Current time in Asia/Tehran as "YYYY-MM-DD HH:MM" (Sheets timestamps).
// Uses the IANA zone, not a fixed +3:30 offset.
function tehranNowStr() {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Tehran",
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false }).formatToParts(new Date());
  const p = {};
  for (const x of parts) p[x.type] = x.value;
  const hour = p.hour === "24" ? "00" : p.hour;
  return `${p.year}-${p.month}-${p.day} ${hour}:${p.minute}`;
}

async function sendHtml(env, chat_id, text, keyboard) {
  const payload = { chat_id, text, parse_mode: "HTML", disable_web_page_preview: true };
  if (keyboard) payload.reply_markup = keyboard;
  const res = await tg(env, "sendMessage", payload);
  if (!res.ok) {
    console.error("sendHtml failed:", JSON.stringify(res));
    const plain = text
      .replace(/<a href="([^"]+)">([^<]*)<\/a>/g, "$2: $1")
      .replace(/<[^>]+>/g, "")
      .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
    const p2 = { chat_id, text: plain, disable_web_page_preview: true };
    if (keyboard) p2.reply_markup = keyboard;
    await tg(env, "sendMessage", p2);
  }
}

// Single-screen navigation (menus, empty/unavailable states): edit the
// tapped message in place when messageId is given; send a new message
// only when there is no message to edit (commands) or the edit failed
// outright (message too old). This is what makes menu navigation feel
// like navigation instead of a growing pile of messages (Tara, 2026-12-27).
async function showSingle(env, chatId, messageId, text, keyboard) {
  if (messageId && await editHtml(env, chatId, messageId, text, keyboard)) return;
  await sendHtml(env, chatId, text, keyboard);
}

// Multi-chunk lists: the first chunk edits the tapped message in
// place; only the remaining chunks arrive as new messages. The
// submenu keyboard (with 🏠 منوی اصلی) stays on the last chunk, and
// the channel link — already appended to the last chunk by the
// caller — still appears exactly once, on the last line of the last
// chunk, whether that chunk was edited or sent.
async function deliverChunks(env, chatId, messageId, chunks, lastKeyboard) {
  let start = 0;
  if (messageId && chunks.length) {
    const kb = chunks.length === 1 ? lastKeyboard : undefined;
    if (await editHtml(env, chatId, messageId, chunks[0], kb)) start = 1;
    // Edit failed (message too old): send every chunk as new messages.
  }
  for (let i = start; i < chunks.length; i++) {
    await sendHtml(env, chatId, chunks[i], i === chunks.length - 1 ? lastKeyboard : undefined);
  }
}

async function sendCompetitionsMenu(env, chatId, lang, messageId) {
  if (lang !== "en") lang = "fa";
  await showSingle(env, chatId, messageId, COMP_TEXTS[lang].menu, competitionsMenuKeyboard(lang));
}

// brand: "ida" | "aaward" | "if" | "reddot" | "other" (none of the four).
// Only that brand's actionable open calls are sent.
async function sendCompetitions(env, chatId, lang, brand, messageId) {
  if (lang !== "en") lang = "fa";
  if (![...COMP_BRANDS.map((b) => b.key), "other"].includes(brand)) brand = "other";
  const T = COMP_TEXTS[lang];
  const name = brandName(lang, brand);
  // Accumulated open calls first (still-open calls from previous days),
  // merged with today's cache so a call found today shows immediately,
  // even before data/open_calls.json is committed. Either source alone
  // is enough; both missing means the news is not ready.
  const [stored, cache] = await Promise.all([loadOpenCalls(), loadCache(lang)]);
  const storedItems = stored && Array.isArray(stored[lang]) ? stored[lang] : null;
  const cacheItems = cache && Array.isArray(cache.articles) ? cache.articles : null;
  if (!storedItems && !cacheItems) {
    await showSingle(env, chatId, messageId, T.unavailable, competitionsMenuKeyboard(lang));
    return;
  }

  const nowMs = Date.now();
  const byUrl = new Map();
  for (const a of storedItems || []) {
    if (!a.url || byUrl.has(a.url) || openCallExpired(a, nowMs)) continue;
    // Stored items were vetted on entry; re-check so a winners/results
    // signal can never slip into this section.
    if (isOpenCallItem(a)) byUrl.set(a.url, a);
  }
  for (const a of cacheItems || []) {
    if (!COMP_CATS.includes(a.category) || !a.url) continue;
    // Only actionable open calls (فراخوان/ثبت‌نام/مهلت); winners/results/misc
    // stay in the daily digest, never in this section.
    if (!isOpenCallItem(a) || openCallExpired(a, nowMs)) continue;
    const prev = byUrl.get(a.url);
    // Today's version wins (fresher text/deadline), first_seen is kept.
    byUrl.set(a.url, prev ? { ...a, first_seen: prev.first_seen, deadline: a.deadline || prev.deadline } : a);
  }
  const items = [...byUrl.values()].filter((a) => {
    const b = detectBrand(a);
    return brand === "other" ? b === null : b === brand;
  });
  if (!items.length) {
    await showSingle(env, chatId, messageId, T.noneBrand.replace("{brand}", name), competitionsMenuKeyboard(lang));
    return;
  }

  const ts = (a) => Date.parse(a.last_seen || a.published || "") || 0;
  items.sort((x, y) => {
    const dx = parseDeadlineMs(x.deadline), dy = parseDeadlineMs(y.deadline);
    if ((dx === null) !== (dy === null)) return dx === null ? 1 : -1; // dated first
    if (dx !== null && dx !== dy) return dx - dy;                     // soonest deadline
    return ((IMP_ORDER[x.importance] ?? 2) - (IMP_ORDER[y.importance] ?? 2)) || (ts(y) - ts(x));
  });
  const shown = items.slice(0, OPEN_CALLS_MAX_SHOWN);

  const updated = [stored?.updated_at, cache?.generated_at].filter(Boolean).sort().pop() || "";
  const date = formatUpdated(String(updated).slice(0, 10), lang);
  const header = `${T.headBrand.replace("{brand}", name)}\n<i>${shown.length} ${T.items}${date ? ` · ${T.updated}: ${date}` : ""}</i>`;
  const blocks = [header, ...shown.map((a) => compItemBlock(a, T, lang))];
  // Channel link exactly once, as the last line of the last chunk
  // (above the buttons). Re-pack reserving its length if needed so
  // the chunk limit holds and it never becomes its own message.
  const footer = `\n${CHANNEL_URL}`;
  let chunks = packBlocks(blocks);
  if (chunks.length && chunks[chunks.length - 1].length + footer.length > 3800)
    chunks = packBlocks(blocks, 3800 - footer.length);
  if (chunks.length) chunks[chunks.length - 1] += footer;
  // First chunk edits the tapped message in place; the rest (if any)
  // arrive as new messages. Submenu on the last chunk.
  await deliverChunks(env, chatId, messageId, chunks, competitionsMenuKeyboard(lang));
}

function langKeyboard() {
  return { inline_keyboard: [[
    { text: "🇮🇷 فارسی", callback_data: "lang_fa" },
    { text: "🇬🇧 English", callback_data: "lang_en" },
  ]] };
}

// mode "onboard" (default, new user): int_ toggles + int_done
// confirm («✅ تأیید و دریافت اخبار»), which triggers the first
// personal-news send. mode "settings" (registered user re-running
// /start to change language/interests — the only path, Tara
// 2027-01-01): intset_ toggles + int_done_settings confirm
// («✅ تأیید»), which saves and returns to the main menu in place
// with NO news send, plus a 🏠 row so changing only the language
// never forces the interests step. The two modes share the
// toggle/save logic in handleCallback.
function interestsKeyboard(lang, selected, mode) {
  const items = lang === "fa" ? INTERESTS_FA : INTERESTS_EN;
  const prefix = mode === "settings" ? "intset_" : "int_";
  const kb = Object.entries(items).map(([key, label]) => {
    const tick = selected.includes(key) ? "✓ " : "";
    return [{ text: tick + label, callback_data: `${prefix}${key}` }];
  });
  kb.push([{ text: mode === "settings" ? TEXTS[lang].confirm_btn : TEXTS[lang].done_btn,
             callback_data: mode === "settings" ? "int_done_settings" : "int_done" }]);
  if (mode === "settings")
    kb.push([{ text: MENU_TEXTS[lang].btn, callback_data: `menu_${lang}` }]);
  return { inline_keyboard: kb };
}

// ─────────────────────────────────────────────
// Google Sheets via service account JWT (RS256)
// ─────────────────────────────────────────────
function base64url(buf) {
  let str = typeof buf === "string" ? btoa(buf) : btoa(String.fromCharCode(...new Uint8Array(buf)));
  return str.replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function pemToArrayBuffer(pem) {
  const b64 = pem.replace(/-----BEGIN PRIVATE KEY-----/, "")
                 .replace(/-----END PRIVATE KEY-----/, "")
                 .replace(/\s+/g, "");
  const raw = atob(b64);
  const buf = new ArrayBuffer(raw.length);
  const view = new Uint8Array(buf);
  for (let i = 0; i < raw.length; i++) view[i] = raw.charCodeAt(i);
  return buf;
}

async function getGoogleAccessToken(env) {
  const creds = JSON.parse(env.GOOGLE_CREDENTIALS_JSON);
  const now = Math.floor(Date.now() / 1000);

  const header = { alg: "RS256", typ: "JWT" };
  const claims = {
    iss: creds.client_email,
    scope: "https://www.googleapis.com/auth/spreadsheets",
    aud: "https://oauth2.googleapis.com/token",
    exp: now + 3600,
    iat: now,
  };

  const encHeader = base64url(JSON.stringify(header));
  const encClaims = base64url(JSON.stringify(claims));
  const signInput = `${encHeader}.${encClaims}`;

  const keyData = pemToArrayBuffer(creds.private_key);
  const cryptoKey = await crypto.subtle.importKey(
    "pkcs8", keyData,
    { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
    false, ["sign"]
  );
  const signature = await crypto.subtle.sign(
    "RSASSA-PKCS1-v1_5", cryptoKey, new TextEncoder().encode(signInput)
  );
  const jwt = `${signInput}.${base64url(signature)}`;

  // The token endpoint is retried once: a transient Google hiccup
  // must not strand onboarding. If the response still has no
  // access_token, throw a clear error so the caller can show the
  // user feedback instead of silently degrading to "not found".
  let data = null;
  for (let attempt = 0; attempt < 2; attempt++) {
    const resp = await fetch("https://oauth2.googleapis.com/token", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: `grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer&assertion=${jwt}`,
    });
    data = await resp.json();
    if (data.access_token) return data.access_token;
    console.error(`Google token attempt ${attempt + 1} failed:`, data.error || data);
  }
  throw new Error("Google token endpoint returned no access_token");
}

async function sheetsGetRows(env, token) {
  const url = `https://sheets.googleapis.com/v4/spreadsheets/${env.GOOGLE_SHEET_ID}/values/${SHEET_NAME}!A:F`;
  const r = await fetch(url, { headers: { Authorization: `Bearer ${token}` } });
  const data = await r.json();
  return data.values || [];
}

async function sheetsUpdateRow(env, token, rowIndex, values) {
  const url = `https://sheets.googleapis.com/v4/spreadsheets/${env.GOOGLE_SHEET_ID}/values/${SHEET_NAME}!A${rowIndex}:F${rowIndex}?valueInputOption=RAW`;
  await fetch(url, {
    method: "PUT",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({ values: [values] }),
  });
}

async function sheetsAppendRow(env, token, values) {
  const url = `https://sheets.googleapis.com/v4/spreadsheets/${env.GOOGLE_SHEET_ID}/values/${SHEET_NAME}!A:F:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS`;
  await fetch(url, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({ values: [values] }),
  });
}

async function sheetsEnsureHeader(env, token) {
  const rows = await sheetsGetRows(env, token);
  const header = ["chat_id", "name", "lang", "interests", "created_at", "updated_at"];
  if (!rows.length || JSON.stringify(rows[0]) !== JSON.stringify(header)) {
    const url = `https://sheets.googleapis.com/v4/spreadsheets/${env.GOOGLE_SHEET_ID}/values/${SHEET_NAME}!A1?valueInputOption=RAW`;
    await fetch(url, {
      method: "PUT",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      body: JSON.stringify({ values: [header] }),
    });
  }
}

async function getUser(env, token, chatId) {
  const rows = await sheetsGetRows(env, token);
  if (rows.length < 2) return null;
  const header = rows[0];
  for (let i = 1; i < rows.length; i++) {
    if (rows[i][0] === String(chatId)) {
      const obj = {};
      header.forEach((h, idx) => (obj[h] = rows[i][idx] || ""));
      obj._rowIndex = i + 1;
      return obj;
    }
  }
  return null;
}

async function saveUser(env, token, chatId, name, lang, interests) {
  await sheetsEnsureHeader(env, token);
  const nowStr = tehranNowStr();
  const existing = await getUser(env, token, chatId);
  if (existing) {
    await sheetsUpdateRow(env, token, existing._rowIndex,
      [String(chatId), name, lang, interests, existing.created_at || nowStr, nowStr]);
  } else {
    await sheetsAppendRow(env, token, [String(chatId), name, lang, interests, nowStr, nowStr]);
  }
}

// ─────────────────────────────────────────────
// GitHub Actions dispatch — triggers the heavy pipeline for ONE user
// ─────────────────────────────────────────────
async function triggerPersonalNews(env, chatId, lang, interests) {
  const url = `https://api.github.com/repos/${GITHUB_REPO}/actions/workflows/send-personal-news.yml/dispatches`;
  const patToken = (env.GH_PAT_FOR_WORKER || "").trim();
  console.log("triggerPersonalNews called, token length:", patToken.length, "chatId:", chatId);

  const resp = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `token ${patToken}`,
      Accept: "application/vnd.github.v3+json",
      "Content-Type": "application/json",
      "User-Agent": "design-news-bot-worker",
    },
    body: JSON.stringify({
      ref: "main",
      inputs: { chat_id: String(chatId), lang, interests: interests.join(",") },
    }),
  });

  const bodyText = await resp.text();
  console.log("GitHub dispatch response:", resp.status, bodyText);
  return resp.ok;
}


// ─────────────────────────────────────────────
// Daily digest trigger — Cloudflare Cron (08:00 Tehran, retry 08:15)
// GitHub's own schedule dropped the 2026-12-25 run entirely, so the
// Worker (already holding GH_PAT_FOR_WORKER) dispatches the daily
// workflow instead. The GitHub `schedule:` entry is removed to avoid
// a delayed GitHub run double-sending. Idempotent: if a daily run
// already exists today after 04:25 UTC (07:55 Tehran) — e.g. a manual
// real send — this does nothing. Note: a manual cache-only dispatch
// after 07:55 Tehran would also count; run those before 07:55.
// ─────────────────────────────────────────────
async function triggerDailyNews(env) {
  const headers = {
    Authorization: `token ${(env.GH_PAT_FOR_WORKER || "").trim()}`,
    Accept: "application/vnd.github+json",
    "User-Agent": "design-news-bot-worker",
  };
  const runsUrl = `https://api.github.com/repos/${GITHUB_REPO}/actions/workflows/daily-news.yml/runs?per_page=5`;
  const runsResp = await fetch(runsUrl, { headers });
  if (runsResp.ok) {
    const data = await runsResp.json();
    const windowStart = new Date();
    windowStart.setUTCHours(4, 25, 0, 0);
    const already = (data.workflow_runs || []).some(
      (r) => new Date(r.created_at) >= windowStart
    );
    if (already) {
      console.log("daily digest already triggered today; skipping");
      return;
    }
  } else {
    console.error("runs check failed:", runsResp.status);
  }
  const resp = await fetch(
    `https://api.github.com/repos/${GITHUB_REPO}/actions/workflows/daily-news.yml/dispatches`,
    {
      method: "POST",
      headers: { ...headers, "Content-Type": "application/json" },
      body: JSON.stringify({ ref: "main", inputs: { skip_send: "false" } }),
    }
  );
  console.log("daily digest dispatch:", resp.status, await resp.text());
}

// ─────────────────────────────────────────────
// Update handlers
// ─────────────────────────────────────────────
// Normal /start onboarding: language selection (fa welcome + both
// language buttons, as before). Reached directly by channel members
// and via the ✅ check_join button once membership is confirmed.
async function startOnboarding(env, chatId) {
  await sendMessage(env, chatId, TEXTS.fa.welcome, langKeyboard());
}

// Admin auto-registration: the @ADMIN_USERNAME account presses /start
// (or /admin, or passes check_join) once and is recorded in Sheets.
async function maybeRegisterAdmin(env, chatId, from) {
  if (!isAdminUser(env, from)) return;
  try {
    const token = await getGoogleAccessToken(env);
    if (await registerAdmin(env, token, { chat: { id: chatId }, from }))
      await sendHtml(env, chatId, SUBMIT_TEXTS[await storedLang(env, { chat: { id: chatId }, from }, token)].adminOk);
  } catch (e) { console.error("admin registration error:", e); }
}

async function handleMessage(env, msg) {
  if (msg.chat.type && msg.chat.type !== "private") return;
  const chatId = msg.chat.id;
  const text = (msg.text || msg.caption || "").trim();
  const cmd = text.startsWith("/") ? text.split(/\s/)[0].toLowerCase().split("@")[0] : "";

  // Audience submissions: a Reply to the "📨" prompt (text/photo/…), or "/submit <text>".
  // The Reply itself is NOT membership-gated: the prompt was already
  // issued through a gated entry point, and gating here could lose a
  // submission mid-flow if the user left the channel in between.
  if (isSubmitReply(msg)) { await handleSubmission(env, msg, null); return; }
  // Donate custom amount: a Reply to the 🩷 prompt. The mark differs
  // from the 📨 submit prompt, so a typed amount is never treated as
  // a news submission and a submission is never parsed as an amount.
  if (isDonateReply(msg)) { await handleDonateAmountReply(env, msg); return; }
  if (cmd === "/submit") {
    const lang = await storedLang(env, msg);
    if (!isAdminUser(env, msg.from) &&
        !(await ensureChannelMember(env, chatId, msg.from?.id, lang))) return;
    const inline = text.slice(text.split(/\s/)[0].length).trim();
    if (inline) await handleSubmission(env, msg, inline);
    else await sendSubmitPrompt(env, chatId, lang);
    return;
  }

  // Admin auto-registration: the @ADMIN_USERNAME account presses /start (or /admin) once.
  // The admin is exempt from the channel gate (see JOIN_TEXTS note).
  if (cmd === "/start" || cmd === "/admin") await maybeRegisterAdmin(env, chatId, msg.from);
  if (cmd === "/admin") return;

  if (!cmd) return;   // ordinary chatter: nothing to do (and no Sheets calls)

  if (cmd === "/start" || cmd === "/lang") {
    if (!isAdminUser(env, msg.from) &&
        !(await ensureChannelMember(env, chatId, msg.from?.id, await storedLang(env, msg)))) return;
    await startOnboarding(env, chatId);
    return;
  }

  // A Sheets failure must not kill /help and the section commands:
  // fall back to the app language and keep going. Only /news truly
  // needs the stored row, and it says so instead of staying silent.
  let user = null, sheetsOk = true;
  try {
    const token = await getGoogleAccessToken(env);
    user = await getUser(env, token, chatId);
  } catch (e) { console.error("user lookup error:", e); sheetsOk = false; }
  const lang = (user?.lang === "en" || user?.lang === "fa") ? user.lang : userLang(msg);

  if (cmd === "/news") {
    // Existing users are gated too: leaving the channel ends access.
    if (!isAdminUser(env, msg.from) &&
        !(await ensureChannelMember(env, chatId, msg.from?.id, lang))) return;
    if (!sheetsOk) {
      await sendMessage(env, chatId, TEXTS[lang].error_retry);
      return;
    }
    if (!user || !user.interests) {
      await sendMessage(env, chatId, TEXTS[lang].not_reg);
      return;
    }
    await sendMessage(env, chatId, TEXTS[lang].news_wait);
    await triggerPersonalNews(env, chatId, lang, user.interests.split(","));
    return;
  }

  if (cmd === "/competitions") {
    if (!isAdminUser(env, msg.from) &&
        !(await ensureChannelMember(env, chatId, msg.from?.id, lang))) return;
    await sendCompetitionsMenu(env, chatId, lang);
    return;
  }

  if (cmd === "/papers") {
    if (!isAdminUser(env, msg.from) &&
        !(await ensureChannelMember(env, chatId, msg.from?.id, lang))) return;
    await sendPapersMenu(env, chatId, lang);
    return;
  }

  if (cmd === "/general") {
    if (!isAdminUser(env, msg.from) &&
        !(await ensureChannelMember(env, chatId, msg.from?.id, lang))) return;
    await sendGeneral(env, chatId, lang);
    return;
  }

  // /interests (Tara, 2027-01-01): the command-menu entry for
  // interests. Opens the settings-mode keyboard directly (ticked,
  // ✅ تأیید returns to the main menu, 🏠 exits) — same screen as
  // /start after language selection, without the language step.
  if (cmd === "/interests") {
    if (!isAdminUser(env, msg.from) &&
        !(await ensureChannelMember(env, chatId, msg.from?.id, lang))) return;
    if (!sheetsOk) { await sendMessage(env, chatId, TEXTS[lang].error_retry); return; }
    if (!user) { await sendMessage(env, chatId, TEXTS[lang].not_reg); return; }
    const selected = user.interests ? user.interests.split(",").filter(Boolean) : [];
    await sendMessage(env, chatId, TEXTS[lang].choose_int,
      interestsKeyboard(lang, selected, "settings"));
    return;
  }

  // /donate (Tara, 2027-01-01): command-menu entry for the 🩷
  // amount picker, same screen as the donate button.
  if (cmd === "/donate") {
    if (!isAdminUser(env, msg.from) &&
        !(await ensureChannelMember(env, chatId, msg.from?.id, lang))) return;
    await sendDonateMenu(env, chatId, lang);
    return;
  }

  if (cmd === "/help") {
    await sendMessage(env, chatId, TEXTS[lang].help, competitionsKeyboard(lang));
    return;
  }

  // Unknown command: answer with help instead of silence.
  await sendMessage(env, chatId, TEXTS[lang].help, competitionsKeyboard(lang));
}

async function handleCallback(env, cq) {
  const chatId = cq.message.chat.id;
  const messageId = cq.message.message_id;
  const data = cq.data;
  const name = cq.from.first_name || cq.from.username || "Unknown";

  // Admin approve/reject is never membership-gated.
  if (data === "sub_ok" || data === "sub_no") { await handleSubmissionDecision(env, cq, data === "sub_ok"); return; }

  // ✅ عضو شدم، بررسی کن — re-check channel membership; on success go
  // straight into the normal /start onboarding. On failure just alert:
  // the join prompt above still has both buttons, so no duplicate
  // prompt messages pile up however often the user taps.
  if (data.startsWith("check_join_")) {
    const lang = data.split("_")[2] === "en" ? "en" : "fa";
    if (isAdminUser(env, cq.from) || await isChannelMember(env, cq.from.id)) {
      await answerCallback(env, cq.id, JOIN_TEXTS[lang].joined);
      await maybeRegisterAdmin(env, chatId, cq.from);
      // Edit the join prompt itself into onboarding; no stale prompt
      // with live buttons stays above. New message only if the edit
      // fails outright (message too old).
      if (!(await editHtml(env, chatId, messageId, TEXTS.fa.welcome, langKeyboard())))
        await startOnboarding(env, chatId);
    } else {
      await answerCallback(env, cq.id, JOIN_TEXTS[lang].stillNot, true);
    }
    return;
  }

  await answerCallback(env, cq.id);
  if (data === "noop") return;

  // Call for Papers tab: papers_{lang} opens the kind submenu;
  // papercat_{lang}_{conf|journal|all} lists only that kind's open
  // CFPs. Both are membership-gated, like /papers. Both edit the
  // tapped message in place (no new message) — see showSingle /
  // deliverChunks.
  if (data.startsWith("papercat_")) {
    const [, langPart, kind] = data.split("_");
    const lang = langPart === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    await sendPapers(env, chatId, lang, kind, messageId);
    return;
  }
  if (data.startsWith("papers_")) {
    const lang = data.split("_")[1] === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    await sendPapersMenu(env, chatId, lang, messageId);
    return;
  }

  // General news tab: general_{lang} lists the general-category news.
  // Membership-gated, like /general. Edits the tapped message in
  // place (no new message) — see showSingle / deliverChunks.
  if (data.startsWith("general_")) {
    const lang = data.split("_")[1] === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    await sendGeneral(env, chatId, lang, messageId);
    return;
  }

  // Competitions tab: language is encoded in the button, so no Sheets lookup is needed.
  // comp_{lang} opens the brand submenu; compcat_{lang}_{brand} lists
  // only that brand's open calls (other = none of the four brands).
  // Both are membership-gated, like /competitions. Both edit the
  // tapped message in place (no new message).
  if (data.startsWith("compcat_")) {
    const [, langPart, brand] = data.split("_");
    const lang = langPart === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    await sendCompetitions(env, chatId, lang, brand, messageId);
    return;
  }
  if (data.startsWith("comp_")) {
    const lang = data.split("_")[1] === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    await sendCompetitionsMenu(env, chatId, lang, messageId);
    return;
  }

  // 🏠 منوی اصلی: one tap back to the main menu from any submenu or
  // list. The SAME message is edited in place (its buttons become
  // the main menu buttons) — no new message. Membership-gated
  // exactly like comp_/papers_/general_ (admin exempt, fail-open on
  // API error via ensureChannelMember).
  if (data.startsWith("menu_")) {
    const lang = data.split("_")[1] === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    await editMainMenu(env, chatId, messageId, lang);
    return;
  }

  // ⭐ اخبار اختصاصی: today's interest-matched news from the cache,
  // edited in place like 📰 اخبار عمومی. Needs the user's interests,
  // so it reads Sheets; a failure there edits in a retry prompt
  // instead of silence (the callback was already answered above).
  if (data.startsWith("personal_")) {
    const lang = data.split("_")[1] === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    try {
      const token = await getGoogleAccessToken(env);
      const user = await getUser(env, token, chatId);
      const interests = user?.interests ? user.interests.split(",").filter(Boolean) : [];
      await sendPersonal(env, chatId, lang, messageId, interests);
    } catch (e) {
      console.error("personal news error:", e);
      await editHtml(env, chatId, messageId, TEXTS[lang].error_retry, competitionsKeyboard(lang));
    }
    return;
  }

  // 🩷 دونیت: amount picker, edited in place. Fixed amounts confirm
  // in place; «مبالغ دیگر» sends the force-reply prompt (her exact
  // text) whose Reply is parsed in handleMessage. No payment
  // gateway exists yet, so confirmation only names the amount.
  if (data.startsWith("donate_amt_")) {
    const [, , langPart, amtPart] = data.split("_");
    const lang = langPart === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    const amount = parseAmount(amtPart);
    if (amount === null) { await sendDonateMenu(env, chatId, lang, messageId); return; }
    const text = DONATE_TEXTS[lang].chosen.replace("{amount}", formatAmount(amount, lang));
    await showSingle(env, chatId, messageId, text, competitionsKeyboard(lang));
    return;
  }
  if (data.startsWith("donate_other_")) {
    const lang = data.split("_")[2] === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    await sendDonatePrompt(env, chatId, lang);
    return;
  }
  if (data.startsWith("donate_")) {
    const lang = data.split("_")[1] === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    await sendDonateMenu(env, chatId, lang, messageId);
    return;
  }

  if (data.startsWith("submit_")) {
    const lang = data.split("_")[1] === "en" ? "en" : "fa";
    if (!isAdminUser(env, cq.from) &&
        !(await ensureChannelMember(env, chatId, cq.from.id, lang, messageId))) return;
    await sendSubmitPrompt(env, chatId, lang);
    return;
  }

  // lang_/int_/int_done below are mid-onboarding steps and are NOT
  // re-gated: the user passed the membership check at /start moments
  // earlier, and re-checking could strand them halfway through.
  //
  // The whole onboarding block is wrapped so a Google/Sheets failure
  // shows the user a visible "tap again" hint instead of dying
  // silently: handleCallback already answered this callback query
  // once above, so no alert can be shown here — the feedback edits
  // the tapped message in place, like the rest of menu navigation.
  // editHtml never throws, so a failed edit just means no spam.
  // Unknown callback data: nothing to do, and no Sheets round-trip.
  if (!data.startsWith("lang_") && !data.startsWith("int_") && !data.startsWith("intset_"))
    return;
  let onboardLang = "fa";
  let onboardKeyboard = null;
  try {
    const token = await getGoogleAccessToken(env);

    if (data.startsWith("lang_")) {
      const lang = data.split("_")[1];
      onboardLang = lang;
      onboardKeyboard = langKeyboard();
      const existing = await getUser(env, token, chatId);
      const interests = existing?.interests || "";
      await saveUser(env, token, chatId, name, lang, interests);

      const selected = interests ? interests.split(",").filter(Boolean) : [];
      // Registered user (already has interests): settings mode —
      // confirm saves and returns to the main menu with no news
      // send, and 🏠 exits straight away, so changing only the
      // language is one tap. New user: onboarding, confirm sends
      // the first personal news.
      const mode = selected.length ? "settings" : "onboard";
      onboardKeyboard = interestsKeyboard(lang, selected, mode);
      await editMessageText(env, chatId, messageId, TEXTS[lang].choose_int, onboardKeyboard);
      return;
    }

    if ((data.startsWith("int_") && data !== "int_done" && data !== "int_done_settings") || data.startsWith("intset_")) {
      const mode = data.startsWith("intset_") ? "settings" : "onboard";
      const key = data.replace(mode === "settings" ? "intset_" : "int_", "");
      const existing = await getUser(env, token, chatId);
      const lang = existing?.lang || "fa";
      onboardLang = lang;
      let current = existing?.interests ? existing.interests.split(",").filter(Boolean) : [];

      if (current.includes(key)) current = current.filter((k) => k !== key);
      else current.push(key);
      // Error-retry keyboard carries the post-toggle ticks.
      onboardKeyboard = interestsKeyboard(lang, current, mode);

      await saveUser(env, token, chatId, name, lang, current.join(","));
      await editMessageReplyMarkup(env, chatId, messageId, onboardKeyboard);
      return;
    }

    if (data === "int_done_settings") {
      // Settings confirm (registered user via /start): same race
      // guard and in-place warning as int_done, but success returns
      // to the main menu in place instead of triggering a
      // personal-news send (⭐ اخبار اختصاصی is one tap away).
      let existing = await getUser(env, token, chatId);
      let lang = existing?.lang || "fa";
      onboardLang = lang;
      let interests = existing?.interests ? existing.interests.split(",").filter(Boolean) : [];
      onboardKeyboard = interestsKeyboard(lang, interests, "settings");
      if (!interests.length) {
        await new Promise((r) => setTimeout(r, 900));
        existing = await getUser(env, token, chatId);
        lang = existing?.lang || lang;
        onboardLang = lang;
        interests = existing?.interests ? existing.interests.split(",").filter(Boolean) : [];
        onboardKeyboard = interestsKeyboard(lang, interests, "settings");
      }
      if (!interests.length) {
        await editHtml(env, chatId, messageId,
          `${TEXTS[lang].no_interest}\n${TEXTS[lang].choose_int}`,
          interestsKeyboard(lang, [], "settings"));
        return;
      }
      await editHtml(env, chatId, messageId, MENU_TEXTS[lang].msg,
        competitionsKeyboard(lang));
      return;
    }

    if (data === "int_done") {
      let existing = await getUser(env, token, chatId);
      let lang = existing?.lang || "fa";
      onboardLang = lang;
      let interests = existing?.interests ? existing.interests.split(",").filter(Boolean) : [];
      onboardKeyboard = interestsKeyboard(lang, interests);

      // Race guard: the int_ toggle handler writes the choice to
      // Sheets and then updates the markup. If the user taps confirm
      // immediately after a toggle, this read can land BEFORE that
      // write — interests look empty even though a category was
      // tapped. Wait briefly and re-read once before concluding
      // that nothing was selected.
      if (!interests.length) {
        await new Promise((r) => setTimeout(r, 900));
        existing = await getUser(env, token, chatId);
        lang = existing?.lang || lang;
        onboardLang = lang;
        interests = existing?.interests ? existing.interests.split(",").filter(Boolean) : [];
        onboardKeyboard = interestsKeyboard(lang, interests);
      }

      if (!interests.length) {
        // NEVER a second answerCallback here: this callback query
        // was already answered at the top of handleCallback, and
        // Telegram rejects a second answer — the old alert could
        // never display, so the user saw literally nothing. Edit
        // the tapped message in place instead, keeping the
        // interests keyboard attached so the user can pick a
        // category and confirm again.
        await editHtml(env, chatId, messageId,
          `${TEXTS[lang].no_interest}\n${TEXTS[lang].choose_int}`,
          interestsKeyboard(lang, []));
        return;
      }

      await editMessageText(env, chatId, messageId, TEXTS[lang].saved);
      await triggerPersonalNews(env, chatId, lang, interests);
      await sendMessage(env, chatId, TEXTS[lang].saved2, competitionsKeyboard(lang));
      return;
    }
  } catch (e) {
    console.error("onboarding error:", e);
    await editHtml(env, chatId, messageId, TEXTS[onboardLang].error_retry, onboardKeyboard);
  }
}

// ─────────────────────────────────────────────
// Entry point
// ─────────────────────────────────────────────
export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(triggerDailyNews(env));
  },

  async fetch(request, env) {
    if (request.method !== "POST") {
      return new Response("Design News Bot webhook is alive.", { status: 200 });
    }

    // Verify Telegram secret token
    const secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
    if (env.WEBHOOK_SECRET && secret !== env.WEBHOOK_SECRET) {
      return new Response("Forbidden", { status: 403 });
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return new Response("Bad Request", { status: 400 });
    }

    try {
      if (update.message) {
        await handleMessage(env, update.message);
      } else if (update.callback_query) {
        await handleCallback(env, update.callback_query);
      }
    } catch (e) {
      console.error("handler error:", e);
    }

    return new Response("OK", { status: 200 });
  },
};
