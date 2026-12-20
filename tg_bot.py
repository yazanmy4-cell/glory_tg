import asyncio, os, sys, time, logging
from datetime import datetime

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CallbackQueryHandler, MessageHandler, filters, ContextTypes, CommandHandler
from telegram.constants import ParseMode

import app
import br_engine
from storage import (
    ensure_user, get_user, is_admin, add_admin,
    add_credits, set_credits, create_coupon, redeem_coupon,
    list_teams, load_users, save_users, load_coupons, deduct_credits,
)

logging.basicConfig(level=logging.WARNING)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "9219152708:AAEEo_tV_7JNU3HmWe3JBAo12IWjMlZ3yo4")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "7349206266"))

ADMINS = set()
if ADMIN_ID:
    ADMINS.add(ADMIN_ID); add_admin(ADMIN_ID)

def is_admin_uid(uid): return uid in ADMINS or is_admin(uid)
def fmt(n): return f"{int(n):,}"
def esc(s): return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

MAIN_MENU = InlineKeyboardMarkup([
    [InlineKeyboardButton("🚀 Buy Squad", callback_data="buy_squad")],
    [InlineKeyboardButton("📊 My Squads", callback_data="my_squads"), InlineKeyboardButton("🎁 Redeem", callback_data="redeem")],
    [InlineKeyboardButton("💰 Credits", callback_data="credits")],
    [InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")],
])

ADMIN_MENU = InlineKeyboardMarkup([
    [InlineKeyboardButton("🎟 Create Coupon", callback_data="adm_coupon")],
    [InlineKeyboardButton("💎 Credits to User", callback_data="adm_credits")],
    [InlineKeyboardButton("🚀 Create Squad (no charge)", callback_data="adm_squad")],
    [InlineKeyboardButton("📋 All Squads", callback_data="adm_all_squads")],
    [InlineKeyboardButton("👤 Add Admin", callback_data="adm_add_admin")],
    [InlineKeyboardButton("🔙 Back", callback_data="back_main")],
])

REGIONS = ["BD", "IND", "ID", "VN", "TH", "PK", "TW", "RU", "SAC", "BR", "NA", "SG", "US", "EU", "ME"]
REGION_KB = InlineKeyboardMarkup(
    [[InlineKeyboardButton(r, callback_data=f"reg_{r}") for r in REGIONS[i:i+3]] for i in range(0, len(REGIONS), 3)]
    + [[InlineKeyboardButton("🔙 Back", callback_data="back_main")]]
)

STATE = {}

async def send_or_edit(q, text, kb=None):
    try:
        if q.message:
            await q.edit_message_text(text, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        else:
            await q.message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    except Exception:
        try: await q.message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        except Exception: pass

def main_menu_text(user):
    return (f"<b>🎯 Yazan E-Sports</b>\n━━━━━━━━━━━━━━\n"
            f"👋 Welcome, <b>{esc(user.get('username', 'User'))}</b>\n"
            f"💰 Credits: <b>{fmt(user.get('credits', 0))}</b>\n"
            f"━━━━━━━━━━━━━━\nSelect an option below:")

async def start_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    user = ensure_user(uid, update.effective_user.username or update.effective_user.first_name or "User")
    await update.message.reply_text(main_menu_text(user), reply_markup=MAIN_MENU, parse_mode=ParseMode.HTML)

async def cb_main(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    user = ensure_user(q.from_user.id, q.from_user.username or "User")
    await send_or_edit(q, main_menu_text(user), MAIN_MENU)

async def cb_buy(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    STATE[q.from_user.id] = {"step": "choose_region"}
    await send_or_edit(q, "<b>🌍 Choose Region</b>\n\nSelect the region for your bots:", REGION_KB)

async def cb_region(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    uid = q.from_user.id; region = q.data.split("_", 1)[1]
    STATE.setdefault(uid, {})["region"] = region; STATE[uid]["step"] = "choose_count"
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("1 Bot · 1💎", callback_data="cnt_1")],
        [InlineKeyboardButton("2 Bots · 2💎", callback_data="cnt_2")],
        [InlineKeyboardButton("3 Bots · 3💎", callback_data="cnt_3")],
        [InlineKeyboardButton("4 Bots · 4💎", callback_data="cnt_4")],
        [InlineKeyboardButton("🔙 Back", callback_data="buy_squad")],
    ])
    await send_or_edit(q, f"<b>🌍 Region: {region}</b>\n\n<b>How many bots?</b>", kb)

async def cb_count(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    uid = q.from_user.id; count = int(q.data.split("_", 1)[1])
    STATE.setdefault(uid, {})["count"] = count; STATE[uid]["step"] = "choose_clan"
    await send_or_edit(q, "<b>🆔 Enter Guild / Clan ID:</b>\n\nSend the clan ID as text.",
                       InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="buy_squad")]]))

async def cb_my_squads(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    groups = app.list_user_groups(q.from_user.id)
    if not groups:
        await send_or_edit(q, "<b>📊 My Squads</b>\n\n<i>You have no active squads yet.</i>",
                           InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Buy Squad", callback_data="buy_squad"),
                                                  InlineKeyboardButton("🔙 Back", callback_data="back_main")]]))
        return
    kb = []
    for g in groups:
        gid = str(g.get("group_id")); region = str(g.get("region", "BD")); cid = str(g.get("clan_id", ""))
        kb.append([InlineKeyboardButton(f"🆔 {cid} · {region}", callback_data=f"squad_{gid}")])
    kb.append([InlineKeyboardButton("🔙 Back", callback_data="back_main")])
    await send_or_edit(q, "<b>📊 My Squads</b>\n\nSelect a squad:", InlineKeyboardMarkup(kb))

async def cb_squad_view(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    gid = q.data.split("_", 1)[1]
    stats = app.get_group_stats(gid)
    if not stats:
        await send_or_edit(q, "<b>❌ Squad not found</b>", MAIN_MENU); return
    await send_or_edit(q, format_squad_message(stats), squad_kb(gid))

def format_squad_message(stats):
    reg = stats["region"]; cid = stats["clan_id"]; active = stats["active"]
    closed = stats["closed_matches"]; total_glory = stats["total_glory_global"]
    gained = stats["total_gained_exp"]; accounts = stats["accounts"]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"<b>🎯 Yazan E-Sports</b>",
        f"<b>{esc(stats.get('team_name') or 'Squad')} · {reg}</b>",
        f"🟢 RUNNING · {reg}",
        f"🆔 Guild: {cid}",
        "░░░░░░░░░░",
        f"🟢 {active} active · 🏁 {closed} closed",
        "",
        f"✨ Glory: +{fmt(gained)}",
        f"📊 Total: {fmt(total_glory)}",
        "",
        f"<b>👥 Accounts ({len(accounts)}):</b>",
    ]
    for i, a in enumerate(accounts, 1):
        lines.append(f"{i}. {esc(a.get('nickname', 'Yazan'))} · {a.get('uid', '')}")
        lines.append(f"   {a.get('status', 'OFFLINE')} · 🏁 {a.get('matches_played', 0)} · ✨ {fmt(a.get('glory', 0))}")
    lines.append("")
    lines.append(f"🕐 {now}")
    return "\n".join(lines)

def squad_kb(gid):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh", callback_data=f"squad_{gid}"),
         InlineKeyboardButton("⏸ Pause All", callback_data=f"pause_{gid}")],
        [InlineKeyboardButton("🔙 Back", callback_data="my_squads")],
    ])

async def cb_squad_pause(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    gid = q.data.split("_", 1)[1]
    stats = app.get_group_stats(gid)
    if not stats:
        await send_or_edit(q, "<b>❌ Squad not found</b>", MAIN_MENU); return
    accs = stats["accounts"]
    all_paused = all(a.get("is_paused") for a in accs) if accs else False
    new_state = not all_paused
    for a in accs: app.bot_state.toggle_pause(a["uid"], new_state)
    await send_or_edit(q, format_squad_message(app.get_group_stats(gid)), squad_kb(gid))

async def cb_redeem(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    STATE[q.from_user.id] = {"step": "await_redeem"}
    await send_or_edit(q, "<b>🎁 Redeem Coupon</b>\n\nSend the coupon code as text.",
                       InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_main")]]))

async def cb_credits(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    user = ensure_user(q.from_user.id, "User")
    text = (f"<b>💰 Credits</b>\n━━━━━━━━━━━━━━\n"
            f"Current Balance: <b>{fmt(user.get('credits', 0))}</b> credits\n"
            f"━━━━━━━━━━━━━━\nEach squad bot costs 1💎.")
    await send_or_edit(q, text, InlineKeyboardMarkup([
        [InlineKeyboardButton("🎁 Redeem", callback_data="redeem"), InlineKeyboardButton("🔙 Back", callback_data="back_main")]
    ]))

async def cb_admin_panel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    if not is_admin_uid(q.from_user.id):
        await send_or_edit(q, "<b>⛔ Access denied</b>", MAIN_MENU); return
    await send_or_edit(q, "<b>👑 Admin Panel</b>\n━━━━━━━━━━━━━━\nChoose action:", ADMIN_MENU)

async def cb_adm_coupon(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    if not is_admin_uid(q.from_user.id): return
    STATE[q.from_user.id] = {"step": "adm_coupon_code"}
    await send_or_edit(q, "<b>🎟 Create Coupon</b>\n\nStep 1/2: Send the <b>coupon code</b> (e.g. YAZAN-100).",
                       InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="admin_panel")]]))

async def cb_adm_credits(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    if not is_admin_uid(q.from_user.id): return
    STATE[q.from_user.id] = {"step": "adm_credits_uid"}
    await send_or_edit(q, "<b>💎 Credits to User</b>\n\nStep 1/2: Send the <b>user ID</b>.",
                       InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="admin_panel")]]))

async def cb_adm_squad(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    if not is_admin_uid(q.from_user.id): return
    STATE[q.from_user.id] = {"step": "adm_squad_region"}
    await send_or_edit(q, "<b>🚀 Create Squad (Admin)</b>\n\nSelect region:", REGION_KB)

async def cb_adm_all_squads(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    if not is_admin_uid(q.from_user.id): return
    teams = app.list_all_groups()
    if not teams:
        await send_or_edit(q, "<b>📋 No squads yet</b>", ADMIN_MENU); return
    kb = []
    for t in teams:
        gid = str(t.get("group_id")); cid = str(t.get("clan_id", "")); reg = str(t.get("region", "BD")); owner = t.get("owner_id", 0)
        kb.append([InlineKeyboardButton(f"🆔 {cid} · {reg} · owner {owner}", callback_data=f"squad_{gid}")])
    kb.append([InlineKeyboardButton("🔙 Back", callback_data="admin_panel")])
    await send_or_edit(q, "<b>📋 All Squads</b>", InlineKeyboardMarkup(kb))

async def cb_adm_add_admin(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    if not is_admin_uid(q.from_user.id): return
    STATE[q.from_user.id] = {"step": "adm_add_admin"}
    await send_or_edit(q, "<b>👤 Add Admin</b>\n\nSend the <b>user ID</b> to promote.",
                       InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="admin_panel")]]))

async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    text = (update.message.text or "").strip()
    st = STATE.get(uid, {})
    step = st.get("step")

    if step == "choose_clan":
        if not text.isdigit() or len(text) < 6:
            await update.message.reply_text("❌ Invalid clan ID. Must be digits (min 6)."); return
        STATE[uid]["clan_id"] = text; STATE[uid]["step"] = "choose_teamname"
        await update.message.reply_text("<b>📛 Bot Name Style</b>\n\nSend the <b>team name</b> (shown in squad header).", parse_mode=ParseMode.HTML); return

    if step == "choose_teamname":
        STATE[uid]["team_name"] = text[:40] or "Yazan E-Sports"; STATE[uid]["step"] = "choose_nickstyle"
        await update.message.reply_text("<b>🏷️ Bot Nickname Prefix</b>\n\nSend the nickname prefix for bots (e.g. <code>Yazan</code>).", parse_mode=ParseMode.HTML); return

    if step == "choose_nickstyle":
        STATE[uid]["nickname_style"] = text[:20] or "Yazan"
        await start_squad_creation(update, ctx, uid, STATE[uid]); return

    if step == "await_redeem":
        added = redeem_coupon(text.strip().upper(), uid)
        if not added:
            await update.message.reply_text("❌ Invalid or already-used coupon."); return
        await update.message.reply_text(f"✅ <b>Redeemed!</b>\n+{fmt(added)} credits added.", parse_mode=ParseMode.HTML, reply_markup=MAIN_MENU)
        STATE.pop(uid, None); return

    if step == "adm_coupon_code":
        code = text.strip().upper()
        if len(code) < 3:
            await update.message.reply_text("❌ Code too short."); return
        STATE[uid]["code"] = code; STATE[uid]["step"] = "adm_coupon_credits"
        await update.message.reply_text("Step 2/2: Send the <b>credits</b> amount.", parse_mode=ParseMode.HTML); return

    if step == "adm_coupon_credits":
        try: cr = int(text)
        except Exception:
            await update.message.reply_text("❌ Invalid number."); return
        ok = create_coupon(st["code"], cr, uid)
        if not ok: await update.message.reply_text("❌ Coupon already exists.")
        else: await update.message.reply_text(f"✅ Coupon created:\n<code>{st['code']}</code> → {fmt(cr)} credits", parse_mode=ParseMode.HTML, reply_markup=ADMIN_MENU)
        STATE.pop(uid, None); return

    if step == "adm_credits_uid":
        try: target = int(text.strip())
        except Exception:
            await update.message.reply_text("❌ Invalid user ID."); return
        STATE[uid]["target"] = target; STATE[uid]["step"] = "adm_credits_amount"
        await update.message.reply_text("Step 2/2: Send the <b>credits</b> amount (use negative to remove).", parse_mode=ParseMode.HTML); return

    if step == "adm_credits_amount":
        try: amt = int(text)
        except Exception:
            await update.message.reply_text("❌ Invalid number."); return
        target = st["target"]; ensure_user(target, "User"); newbal = add_credits(target, amt)
        await update.message.reply_text(f"✅ Updated user <code>{target}</code> → <b>{fmt(newbal)}</b> credits", parse_mode=ParseMode.HTML, reply_markup=ADMIN_MENU)
        STATE.pop(uid, None); return

    if step == "adm_add_admin":
        try: target = int(text.strip())
        except Exception:
            await update.message.reply_text("❌ Invalid user ID."); return
        ADMINS.add(target); add_admin(target)
        await update.message.reply_text(f"✅ User <code>{target}</code> is now admin.", parse_mode=ParseMode.HTML, reply_markup=ADMIN_MENU)
        STATE.pop(uid, None); return

    if step == "adm_squad_region":
        reg = text.strip().upper()
        if reg not in REGIONS:
            await update.message.reply_text("❌ Invalid region."); return
        STATE[uid]["region"] = reg; STATE[uid]["step"] = "adm_squad_count"
        await update.message.reply_text("How many bots? (1-4)"); return

    if step == "adm_squad_count":
        try:
            cnt = int(text)
            if not (1 <= cnt <= 4): raise Exception()
        except Exception:
            await update.message.reply_text("❌ Use 1-4."); return
        STATE[uid]["count"] = cnt; STATE[uid]["step"] = "adm_squad_clan"
        await update.message.reply_text("Send the Guild / Clan ID."); return

    if step == "adm_squad_clan":
        if not text.isdigit() or len(text) < 6:
            await update.message.reply_text("❌ Invalid clan ID."); return
        STATE[uid]["clan_id"] = text; STATE[uid]["step"] = "adm_squad_teamname"
        await update.message.reply_text("Send the team name (shown in squad header)."); return

    if step == "adm_squad_teamname":
        STATE[uid]["team_name"] = text[:40] or "Yazan E-Sports"; STATE[uid]["step"] = "adm_squad_nickstyle"
        await update.message.reply_text("Send the bot nickname prefix."); return

    if step == "adm_squad_nickstyle":
        STATE[uid]["nickname_style"] = text[:20] or "Yazan"
        await start_squad_creation(update, ctx, uid, STATE[uid], is_admin_flow=True); return

    await update.message.reply_text("Use /start to begin.")

async def start_squad_creation(update, ctx, uid, st, is_admin_flow=False):
    region = st.get("region", "BD"); count = st.get("count", 4)
    clan_id = st.get("clan_id", ""); team_name = st.get("team_name", "Yazan E-Sports")
    nickname = st.get("nickname_style", "Yazan")
    user = ensure_user(uid, "User")

    if not is_admin_flow:
        if int(user.get("credits", 0)) < count:
            await update.message.reply_text(f"❌ <b>Insufficient credits</b>\nNeed: {count}💎\nHave: {fmt(user.get('credits', 0))}💎",
                                            parse_mode=ParseMode.HTML, reply_markup=MAIN_MENU)
            STATE.pop(uid, None); return
        if not deduct_credits(uid, count):
            await update.message.reply_text("❌ Credit deduction failed."); STATE.pop(uid, None); return

    status_msg = await update.message.reply_text(f"⏳ <b>Creating squad...</b>\nRegion: {region}\nBots: {count}\nGuild: {clan_id}", parse_mode=ParseMode.HTML)
    progress_lines = []; last_edit = [0.0]

    async def progress_cb(line):
        progress_lines.append(line); now = time.time()
        if now - last_edit[0] >= 1.2:
            last_edit[0] = now
            txt = "⏳ <b>Generating accounts...</b>\n\n" + "\n".join(esc(x) for x in progress_lines[-10:])
            try: await status_msg.edit_text(txt, parse_mode=ParseMode.HTML)
            except Exception: pass

    accounts = await app.create_four_accounts(region=region, clan_id=clan_id, count=count,
                                             owner_id=uid, nickname_style=nickname, progress_cb=progress_cb)
    try: await status_msg.delete()
    except Exception: pass

    if not accounts:
        await update.message.reply_text("❌ Failed to create squad. No charge applied." if not is_admin_flow else "❌ Failed to create squad.")
        if not is_admin_flow: add_credits(uid, count)
        STATE.pop(uid, None); return

    teams = [t for t in list_teams() if int(t.get("owner_id") or 0) == uid]
    if teams:
        latest = max(teams, key=lambda x: x.get("created_at", 0))
        gid = str(latest.get("group_id"))
        latest["clan_name"] = team_name
        from storage import _w, TEAMS_DIR
        path = os.path.join(TEAMS_DIR, f"group_{gid}.json")
        _w(path, latest)
        stats = app.get_group_stats(gid)
        await update.message.reply_text(format_squad_message(stats), parse_mode=ParseMode.HTML, reply_markup=squad_kb(gid))
    STATE.pop(uid, None)

async def cb_back_main(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    user = ensure_user(q.from_user.id, "User")
    STATE.pop(q.from_user.id, None)
    await send_or_edit(q, main_menu_text(user), MAIN_MENU)

async def cb_router(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; d = q.data
    if d == "back_main": return await cb_back_main(update, ctx)
    if d == "buy_squad": return await cb_buy(update, ctx)
    if d.startswith("reg_"): return await cb_region(update, ctx)
    if d.startswith("cnt_"): return await cb_count(update, ctx)
    if d == "my_squads": return await cb_my_squads(update, ctx)
    if d.startswith("squad_"): return await cb_squad_view(update, ctx)
    if d.startswith("pause_"): return await cb_squad_pause(update, ctx)
    if d == "redeem": return await cb_redeem(update, ctx)
    if d == "credits": return await cb_credits(update, ctx)
    if d == "admin_panel": return await cb_admin_panel(update, ctx)
    if d == "adm_coupon": return await cb_adm_coupon(update, ctx)
    if d == "adm_credits": return await cb_adm_credits(update, ctx)
    if d == "adm_squad": return await cb_adm_squad(update, ctx)
    if d == "adm_all_squads": return await cb_adm_all_squads(update, ctx)
    if d == "adm_add_admin": return await cb_adm_add_admin(update, ctx)
    await q.answer()

def run_bot():
    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start_cmd))
    application.add_handler(CallbackQueryHandler(cb_router))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    application.add_handler(MessageHandler(filters.COMMAND, lambda u, c: c.bot.send_message(u.message.chat_id, "Use /start")))
    print("[Yazan Bot] Starting Telegram bot...")
    application.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)