#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
🤖 Railway TCP Proxy Rotator Bot — guided flow
=============================================
ربات تلگرامی برای چرخاندن TCP Proxy های Railway، با فلو گام‌به‌گام و بدون نیاز
به متغیرهای محیطی پیچیده. کاربر فقط توکن Railway می‌دهد و بقیه را خود ربات
کشف می‌کند:

    /start → توکن Railway (اختیاری؛ /token) → لیست Workspace → انتخاب
           → لیست پروژه → انتخاب → لیست سرویس → انتخاب
           → انتخاب حالت چرخش (🎲 رندم / 🔀 دامنه‌های تأیید) → اجرا

تنها متغیر محیطی الزامی: BOT_TOKEN
تنظیمات اختیاری:
    ALLOWED_UID   شناسه تلگرام کاربر مجاز (کاما جدا) — توصیه اکید
    STATE_SECRET  کلید Fernet برای رمزنگاری توکن‌های ذخیره‌شده — توصیه اکید
    STATE_FILE    مسیر فایل state (پیش‌فرض /data/tokens.json)
    TARGET_DOMAINS  دامنه‌های هدف هوشمند (پیش‌فرض لیست ۱۲تایی)
    PORT            پورت اپ (پیش‌فرض 443)
    MAX_TRIES       سقف تلاش هر سرویس (پیش‌فرض 30)
    COOLDOWN        ثانیه بین سیکل‌ها (پیش‌فرض 8)
"""

import asyncio
import html
import json
import logging
import os
import threading
import time
import uuid as _uuid

from telegram import (Update, InlineKeyboardButton, InlineKeyboardMarkup,
                      ReplyKeyboardMarkup, KeyboardButton, BotCommand)
from telegram.constants import ParseMode
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                          ContextTypes, MessageHandler, filters)

from railway_client import RailClient, normalize_domains, DEFAULT_GOOD_DOMAINS
from token_store import TokenStore

# ── تنظیمات ────────────────────────────────────────────
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
PORT = int(os.environ.get("PORT", "443"))
MAX_TRIES = int(os.environ.get("MAX_TRIES", "30"))
COOLDOWN = float(os.environ.get("COOLDOWN", "8"))
STATE_FILE = os.environ.get("STATE_FILE", "/data/tokens.json")
STATE_SECRET = os.environ.get("STATE_SECRET", "")
TARGET_SET = normalize_domains(os.environ.get("TARGET_DOMAINS", DEFAULT_GOOD_DOMAINS))
ALLOWED_UID = {int(x.strip()) for x in os.environ.get("ALLOWED_UID", "").split(",") if x.strip().isdigit()}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

HTML = ParseMode.HTML
SEP = "━" * 24
NL = "\n"

# ── store توکن‌ها ──────────────────────────────────────
STORE = TokenStore(path=STATE_FILE, secret=STATE_SECRET)


def esc(t):
    return html.escape(str(t))


def card(title, body, emoji="✨", footer=None):
    out = f"{emoji} <b>{esc(title)}</b>" + NL + SEP + NL + body
    if footer:
        out += NL + "┄" * 24 + NL + footer
    return out


def tc(prefix, value, n=6):
    """ساخت callback_data کوتاه (با id موقت). خود value کوتاه است."""
    return f"{prefix}:{quote(value)}"


def quote(s):
    return s


def unquote(s):
    return s


# ── امنیت ──────────────────────────────────────────────
def authorized(update):
    if not ALLOWED_UID:
        return True
    return update.effective_user and update.effective_user.id in ALLOWED_UID


def deny(reply_to):
    try:
        reply_to.reply_text(
            "⛔ <b>دسترسی ندارید.</b>" + NL + "این ربات خصوصیه — فقط صاحبش می‌تونه استفاده کنه.",
            parse_mode=HTML)
    except Exception:
        pass


def get_token(uid):
    entry = STORE.get(uid)
    if entry and entry.get("token"):
        return entry["token"].strip()
    return ""


def client(uid=None, token=None, env_id="", port=PORT):
    tok = token or (get_token(uid) if uid is not None else "")
    return RailClient(tok, env_id, port=port)


def verify_token(token):
    try:
        c = RailClient(token, "", port=PORT)
        data = c.gql("{ me { workspaces { id } } }")
        ws = (data.get("data") or {}).get("me", {}).get("workspaces") or []
        return len(ws) > 0, f"{len(ws)} workspace"
    except Exception as e:
        return False, str(e)[:150]


# ── منوی اصلی ─────────────────────────────────────────
MAIN_MENU = ReplyKeyboardMarkup([
    [KeyboardButton("🚀 شروع Setup")],
    [KeyboardButton("🔑 توکن")],
    [KeyboardButton("🆘 راهنما")],
], resize_keyboard=True)

CONTINUE_KBD = None


def ws_kbd(workspaces):
    rows = []
    cb = {}
    for i, w in enumerate(workspaces, 1):
        key = f"a{i}"
        cb[key] = w["id"]
        rows.append([InlineKeyboardButton(f"{esc(w.get('name') or '?')}", callback_data=f"ws:{key}")])
    return InlineKeyboardMarkup(rows), cb


def proj_kbd(projects):
    rows = []
    cb = {}
    for i, p in enumerate(projects, 1):
        key = f"a{i}"
        cb[key] = p["id"]
        rows.append([InlineKeyboardButton(f"{esc(p.get('name') or '؟')}", callback_data=f"pj:{key}")])
    return InlineKeyboardMarkup(rows), cb


def svc_kbd(services):
    rows = []
    cb = {}
    for i, s in enumerate(services, 1):
        key = f"a{i}"
        cb[key] = s["id"]
        rows.append([InlineKeyboardButton(f"{esc(s.get('name') or '?')}", callback_data=f"sv:{key}")])
    return InlineKeyboardMarkup(rows), cb


def mode_kbd(service_id):
    rows = [
        [InlineKeyboardButton("🎲 رندم (هر دامنه‌ی وصل‌شونده)", callback_data=f"mode:rnd:{service_id}")],
        [InlineKeyboardButton("🔀 دامنه‌های تأیید (پیشنهادی)", callback_data=f"mode:good:{service_id}")],
    ]
    return InlineKeyboardMarkup(rows)


# ── وضعیت / help ──────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        deny(update.effective_message); return
    uid = update.effective_user.id
    name = update.effective_user.first_name or ""
    if not get_token(uid):
        await update.effective_message.reply_text(
            card("ربات چرخش TCP Proxy",
                 f"سلام {esc(name)} 👋" + NL + NL +
                 "این ربات TCP Proxy های سرویس‌های Railway را می‌چرخاند." + NL + NL +
                 "🔑 برای شروع، یک <b>توکن Railway</b> بده:" + NL +
                 "  1️⃣ <b>/token</b> را بزن" + NL +
                 "  2️⃣ توکن را بفرست (Railway → Settings → Tokens → New Token)" + NL + NL +
                 "بعد بقیه را خودم پیش می‌برم.",
                 emoji="🚂", footer="فقط کاربر مجاز"), parse_mode=HTML, reply_markup=MAIN_MENU)
        return
    await update.effective_message.reply_text(
        card("ربات چرخش TCP Proxy",
             f"سلام {esc(name)} 👋" + NL + NL +
             "🏗 <b>شروع Setup:</b> برای لیست پروژه‌های اکانتت <b>🚀 شروع Setup</b> را بزن" + NL +
             "🔑 برای تعویض توکن: <b>/token</b>",
             emoji="🚂"), parse_mode=HTML, reply_markup=MAIN_MENU)


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        deny(update.effective_message); return
    await update.effective_message.reply_text(
        card("راهنما",
             "🚀 <b>شروع Setup</b> — لیست پروژه‌ها و انتخاب سرویس برای چرخش" + NL +
             "🔑 <b>/token</b> — تنظیم/تعویض توکن Railway" + NL +
             "🔑 <b>/mytoken</b> — نمایش (ماسک) توکن" + NL +
             "🔑 <b>/removetoken</b> — حذف توکن" + NL +
             "❌ <b>/cancel</b> — لغو فلو / توقف" + NL + NL +
             "📌 <b>مراحل Setup:</b>" + NL +
             "  توکن → workspace → پروژه → سرویس → حالت چرخش → اجرا",
             emoji="🆘"), parse_mode=HTML, reply_markup=MAIN_MENU)


# ── چرخش (async با نمایش زنده) ─────────────────────────
async def run_rotation(update, context, env_id, service_name, service_id, targets, uid, token):
    label = "🔀 دامنه‌های تأیید" if targets else "🎲 رندم"
    stop_flag = {"kill": False}
    cancel_kbd = InlineKeyboardMarkup([[InlineKeyboardButton("🛑 توقف", callback_data="rot_cancel")]])
    context.bot_data[f"rot_{uid}"] = stop_flag

    msg = await update.effective_message.reply_text(
        card("چرخش TCP Proxy",
             f"{esc(service_name)}" + NL + f"{label}" + NL + "⏳ در حال شروع…",
             emoji="🔄"), parse_mode=HTML, reply_markup=cancel_kbd)

    rc = client(token=token, env_id=env_id, port=PORT)
    progress = {"lines": [], "res": None, "err": None, "done": False}
    started = time.time()

    def worker():
        def on_progress(line):
            progress["lines"].append(line)
        try:
            progress["res"] = rc.rotate(service_id, targets=targets,
                                        max_tries=MAX_TRIES, cooldown=COOLDOWN,
                                        on_progress=on_progress,
                                        cancel_check=lambda: stop_flag["kill"])
        except Exception as e:
            progress["err"] = str(e)
        finally:
            progress["done"] = True

    t = threading.Thread(target=worker, daemon=True)
    t.start()

    async def safe_edit(text):
        nonlocal msg
        try:
            msg = await msg.edit_text(text, parse_mode=HTML, reply_markup=cancel_kbd)
        except Exception:
            pass

    # حلقه نمایش زنده
    while not progress["done"]:
        await asyncio.sleep(3)
        tail = progress["lines"][-4:]
        parts = f"<pre>{esc(NL.join(tail) if tail else '—')}</pre>"
        body = f"{esc(service_name)}" + NL + f"{label} · ⏱ {int(time.time()-started)} ثانیه" + NL + NL + parts
        await safe_edit(card("چرخش TCP Proxy", body, emoji="🔄", footer="🛑 برای توقف بزن"))

    context.bot_data.pop(f"rot_{uid}", None)
    res, err = progress["res"], progress["err"]
    if err:
        await safe_edit(card("خطا", f"❌ {esc(err[:200])}", emoji="❌"))
    elif res:
        dom, prt = res
        await safe_edit(card("✅ چرخش موفق",
                             f"🔀 <b>{esc(service_name)}</b>" + NL +
                             f"<code>{esc(dom)}:{prt}</code>",
                             emoji="✅", footer="می‌توانی دوباره 🚀 شروع Setup را بزنی."))
        # پیام جداگانه با منوی شروع
        await update.effective_message.reply_text(
            "برای چرخش سرویس دیگری: <b>🚀 شروع Setup</b>", parse_mode=HTML, reply_markup=MAIN_MENU)
    else:
        await safe_edit(card("چرخش ناموفق",
                             f"⏹ <b>{esc(service_name)}</b> بعد از {MAX_TRIES} تلاش به هدف نرسید.",
                             emoji="⏹", footer="دوباره تلاش کن یا حالت دیگر را امتحان کن."))


# ── جریان Setup (گام به گام) ──────────────────────────
def set_step(context, uid, step, **data):
    d = context.user_data.setdefault(uid, {})
    d["step"] = step
    d.update(data)


async def setup_start(update, context):
    if not authorized(update):
        deny(update.effective_message); return
    uid = update.effective_user.id
    token = get_token(uid)
    if not token:
        await update.effective_message.reply_text(
            "🔑 اول <b>/token</b> را بزن و توکن Railway را بفرست.",
            parse_mode=HTML)
        return
    msg = await update.effective_message.reply_text("⏳ در حال دریافت workspace ها…", parse_mode=HTML)
    try:
        rc = client(token=token)
        ws = rc.list_workspaces()
        if not ws:
            await msg.edit_text(card("خطا", "توکن معتبر است ولی هیچ workspace ای ندارد.", emoji="❌"), parse_mode=HTML)
            return
        set_step(context, uid, "pick_ws")
        context.user_data[uid]["ws_list"] = ws
        kbd, _ = ws_kbd(ws)
        # بک‌اَپ به short key ها
        cb_map = {f"a{i}": w["id"] for i, w in enumerate(ws, 1)}
        context.user_data[uid]["ws_cb"] = cb_map
        body = NL.join(f"  {i}. {esc(w.get('name') or '?')}" for i, w in enumerate(ws, 1))
        await msg.edit_text(card("انتخاب Workspace", body, emoji="🏢",
                                 footer="یک workspace را انتخاب کن."), parse_mode=HTML,
                            reply_markup=kbd)
    except Exception as e:
        await msg.edit_text(card("خطا", f"❌ {esc(str(e)[:200])}", emoji="❌"), parse_mode=HTML)


async def show_projects(update, context, uid, token, workspace_id):
    msg = await update.effective_message.reply_text("⏳ در حال دریافت پروژه‌ها…", parse_mode=HTML)
    try:
        rc = client(token=token)
        projs = rc.list_projects(workspace_id)
        if not projs:
            await msg.edit_text(card("خالی", "این workspace پروژه‌ای ندارد.", emoji="📭"), parse_mode=HTML)
            return
        set_step(context, uid, "pick_proj")
        context.user_data[uid]["proj_list"] = projs
        context.user_data[uid]["proj_cb"] = {f"a{i}": p["id"] for i, p in enumerate(projs, 1)}
        body = NL.join(f"  {i}. {esc(p.get('name') or '?')}" for i, p in enumerate(projs, 1))
        await msg.edit_text(card("انتخاب پروژه", body, emoji="📦"), parse_mode=HTML,
                            reply_markup=proj_kbd(projs)[0])
    except Exception as e:
        await msg.edit_text(card("خطا", f"❌ {esc(str(e)[:200])}", emoji="❌"), parse_mode=HTML)


async def show_services(update, context, uid, token, project_id):
    msg = await update.effective_message.reply_text("⏳ در حال دریافت سرویس‌ها…", parse_mode=HTML)
    try:
        rc = client(token=token)
        env_id = rc.find_env_id(project_id)
        if not env_id:
            await msg.edit_text(card("خطا", "environment پیدا نشد.", emoji="❌"), parse_mode=HTML)
            return
        services = rc.list_services(project_id)
        # فیلتر سرویس‌هایی که proxy دارند (برای نمایش علائم)
        context.user_data[uid]["env_id"] = env_id
        context.user_data[uid]["svc_list"] = services
        context.user_data[uid]["svc_cb"] = {f"a{i}": s["id"] for i, s in enumerate(services, 1)}
        if not services:
            await msg.edit_text(card("خالی", "این پروژه سرویسی ندارد.", emoji="📭"), parse_mode=HTML)
            return
        body = NL.join(
            f"  {i}. {esc(s.get('name') or '?')}" for i, s in enumerate(services, 1))
        await msg.edit_text(card("انتخاب سرویس", body, emoji="⚙️",
                                 footer="سرویسی را انتخاب کن که TCP proxy اش را چرخاند."),
                            parse_mode=HTML, reply_markup=svc_kbd(services)[0])
    except Exception as e:
        await msg.edit_text(card("خطا", f"❌ {esc(str(e)[:200])}", emoji="❌"), parse_mode=HTML)


# ── هندلر callback ─────────────────────────────────────
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not authorized(update):
        await q.answer("⛔ دسترسی ندارید", show_alert=True)
        return
    uid = update.effective_user.id
    data = q.data

    # توقف چرخش
    if data == "rot_cancel":
        flag = context.bot_data.get(f"rot_{uid}")
        if flag:
            flag["kill"] = True
            await q.answer("در حال توقف… 🛑")
        else:
            await q.answer("چرخشی در جریان نیست", show_alert=True)
        return

    token = get_token(uid)
    if not token:
        await q.answer("توکن داری؟ /token", show_alert=True)
        return

    user_state = context.user_data.get(uid, {})
    step = user_state.get("step")

    # ── انتخاب workspace ──
    if data.startswith("ws:"):
        key = data.split(":", 1)[1]
        wid = (user_state.get("ws_cb") or {}).get(key)
        if not wid:
            await q.answer("نامعتبر", show_alert=True); return
        await q.answer()
        set_step(context, uid, "pick_proj")
        await show_projects(update, context, uid, token, wid)
        return

    # ── انتخاب پروژه ──
    if data.startswith("pj:"):
        key = data.split(":", 1)[1]
        pid = (user_state.get("proj_cb") or {}).get(key)
        if not pid:
            await q.answer("نامعتبر", show_alert=True); return
        await q.answer()
        set_step(context, uid, "pick_svc")
        await show_services(update, context, uid, token, pid)
        return

    # ── انتخاب سرویس ──
    if data.startswith("sv:"):
        key = data.split(":", 1)[1]
        sid = (user_state.get("svc_cb") or {}).get(key)
        if not sid:
            await q.answer("نامعتبر", show_alert=True); return
        await q.answer()
        # یافتن اسم سرویس
        sname = ""
        for s in user_state.get("svc_list") or []:
            if s["id"] == sid:
                sname = s.get("name") or ""
                break
        set_step(context, uid, "pick_mode", svc_id=sid, svc_name=sname)
        await q.message.edit_text(
            card("انتخاب حالت چرخش",
                 f"{esc(sname)}" + NL + NL +
                 "🎲 <b>رندم</b> — هر دامنه‌ای که وصل شود" + NL +
                 "🔀 <b>دامنه‌های تأیید</b> — از لیست ۱۲تایی پیشنهادی",
                 emoji="🔄", footer="کدام؟"),
            parse_mode=HTML, reply_markup=mode_kbd(sid))
        return

    # ── انتخاب حالت چرخش ──
    if data.startswith("mode:"):
        parts = data.split(":")
        # mode:rnd:<svc-id>  یا  mode:good:<svc-id>
        mode = parts[1]
        sid = ":".join(parts[2:])  # id ممکن است دارای ':' نباشد ولی امن
        env_id = user_state.get("env_id") or ""
        sname = user_state.get("svc_name") or sid
        targets = set() if mode == "rnd" else TARGET_SET
        await q.answer("در حال شروع… ⏳")
        await run_rotation(update, context, env_id, sname, sid, targets, uid, token)
        return

    await q.answer()


# ── توکن ───────────────────────────────────────────────
async def token_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        deny(update.effective_message); return
    uid = update.effective_user.id
    arg = "".join(context.args or []).strip()
    if arg:
        await handle_token_input(update, context, arg)
        return
    context.user_data[uid] = {"step": "await_token"}
    await update.effective_message.reply_text(
        "🔑 <b>توکن Railway را بفرست.</b>" + NL + NL +
        "از اینجا بگیر:" + NL +
        "<code>Railway → Settings → Tokens → New Token</code>" + NL +
        "(نوع Account — دسترسی کامل)" + NL + NL +
        "یا برای لغو: <b>/cancel</b>",
        parse_mode=HTML)


async def handle_token_input(update, context, token):
    if not authorized(update):
        deny(update.effective_message); return
    uid = update.effective_user.id
    token = token.strip()
    # حذف state قدیمی
    context.user_data.pop(uid, None)
    msg = await update.effective_message.reply_text("⏳ در حال بررسی توکن…", parse_mode=HTML)
    ok, detail = verify_token(token)
    if not ok:
        await msg.edit_text(
            card("خطا در توکن",
                 "❌ توکن معتبر نیست یا دسترسی ندارد." + NL +
                 f"<code>{esc(detail)}</code>",
                 emoji="❌"), parse_mode=HTML)
        return
    STORE.set(uid, {"token": token})
    await msg.edit_text(
        card("توکن Railway ذخیره شد",
             f"✅ توکن معتبر است — <b>ذخیره شد</b>." + NL +
             f"({esc(detail)})" + NL + NL +
             "حالا <b>🚀 شروع Setup</b> را بزن تا پروژه‌هایت را ببینم.",
             emoji="✅"), parse_mode=HTML, reply_markup=MAIN_MENU)


async def mytoken_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        deny(update.effective_message); return
    uid = update.effective_user.id
    tok = STORE.get(uid)
    if tok and tok.get("token"):
        t = tok["token"]
        masked = ("…" + t[-6:]) if len(t) > 8 else "🔒"
        await update.effective_message.reply_text(
            card("توکن شما", f"🔑 توکن ذخیره شده: <code>{esc(masked)}</code>", emoji="🔑"),
            parse_mode=HTML)
    else:
        await update.effective_message.reply_text(
            card("توکن شما", "توکن ذخیره‌ای نداری. برای ذخیره: <b>/token</b>", emoji="🔑"),
            parse_mode=HTML)


async def removetoken_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        deny(update.effective_message); return
    uid = update.effective_user.id
    if STORE.delete(uid):
        await update.effective_message.reply_text("🗑 توکن حذف شد.", parse_mode=HTML)
    else:
        await update.effective_message.reply_text("توکن ذخیره‌ای موجود نیست.", parse_mode=HTML)


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        deny(update.effective_message); return
    uid = update.effective_user.id
    context.user_data.pop(uid, None)
    flag = context.bot_data.get(f"rot_{uid}")
    if flag:
        flag["kill"] = True
    await update.effective_message.reply_text(
        "❌ لغو شد. فلو از ابتدا شروع می‌شود." + NL +
        "برای شروع مجدد: <b>🚀 شروع Setup</b>", parse_mode=HTML, reply_markup=MAIN_MENU)


# ── متن عمومی ─────────────────────────────────────────
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        deny(update.effective_message); return
    uid = update.effective_user.id
    text = (update.effective_message.text or "").strip()
    user_state = context.user_data.get(uid, {})

    if user_state.get("step") == "await_token":
        if len(text) < 10:
            await update.effective_message.reply_text(
                "⚠️ این شبیه توکن نیست. یا <b>/cancel</b> را بزن.", parse_mode=HTML)
            return
        await handle_token_input(update, context, text)
        return

    if text == "🚀 شروع Setup":
        await setup_start(update, context); return
    if text == "🔑 توکن":
        await token_cmd(update, context); return
    if text == "🆘 راهنما":
        await help_cmd(update, context); return

    await update.effective_message.reply_text(
        "من متوجه نشدم 🤔" + NL + "برای راهنما: <b>/help</b>", parse_mode=HTML)


# ── main ───────────────────────────────────────────────
async def post_init(app):
    await app.bot.set_my_commands([
        BotCommand("start", "شروع / منوی اصلی"),
        BotCommand("setup", "شروع Setup (پروژه‌ها)"),
        BotCommand("token", "تنظیم توکن Railway"),
        BotCommand("mytoken", "نمایش توکن"),
        BotCommand("removetoken", "حذف توکن"),
        BotCommand("cancel", "لغو / توقف"),
        BotCommand("help", "راهنما"),
    ])


def main():
    if not BOT_TOKEN:
        raise SystemExit("❌ BOT_TOKEN ست نشده است.")
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("setup", setup_start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("token", token_cmd))
    app.add_handler(CommandHandler("mytoken", mytoken_cmd))
    app.add_handler(CommandHandler("removetoken", removetoken_cmd))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(CallbackQueryHandler(on_callback))
    logger.info("Bot started. ALLOWED_UID=%s", sorted(ALLOWED_UID))
    logger.info("State file=%s encryption=%s", STATE_FILE, "ON" if STATE_SECRET else "OFF")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()