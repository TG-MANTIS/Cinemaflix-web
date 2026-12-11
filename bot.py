import asyncio
import logging
from aiohttp import web
from pyrogram import Client, filters
from pyrogram.enums import ChatMemberStatus, ChatType
from pyrogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton
)
from pyrogram.errors import UserNotParticipant, FloodWait

from config import (
    API_ID, API_HASH, BOT_TOKEN, DB_CHANNEL, LOG_CHANNEL,
    TARGET_CHANNEL, ADMINS, FSUB_CHANNEL, DEFAULT_CAPTION, PORT
)
from database import (
    add_user, get_all_users, get_settings,
    update_setting, save_file_batch, get_file_batch,
    set_filter, get_filter, list_filters, delete_filter, delete_all_filters
)
from helpers import build_custom_caption, extract_buttons_and_text

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("AdvFileStoreBot")

app = Client(
    "AdvFileStoreBot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    in_memory=True,
)

BATCH_SESSIONS: dict[int, list[int]] = {}
AWAITING_CAPTION: set[int] = set()
COMPOSING_POST: set[int] = set()
DRAFT_POSTS: dict[int, dict] = {}


def is_bot_admin(user_id: int) -> bool:
    return user_id in ADMINS


async def get_target_channel() -> int:
    cfg = await get_settings()
    return int(cfg.get("target_channel") or TARGET_CHANNEL or 0)


async def can_manage_filters(client: Client, message: Message) -> bool:
    user = message.from_user
    if not user:
        return False
    if is_bot_admin(user.id):
        return True
    if message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        try:
            member = await client.get_chat_member(message.chat.id, user.id)
            return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
        except Exception:
            return False
    return False


def settings_keyboard(cfg: dict) -> InlineKeyboardMarkup:
    cap_status = "ON ✅" if cfg.get("use_custom_caption", True) else "OFF ❌"
    prot_status = "ON 🔒" if cfg.get("protect_content", False) else "OFF 🔓"
    auto_del = int(cfg.get("auto_delete", 0))
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"📝 Custom Caption: {cap_status}", callback_data="toggle_cap"),
        ],
        [
            InlineKeyboardButton(f"🛡️ Protect: {prot_status}", callback_data="toggle_prot"),
            InlineKeyboardButton(f"⏳ Auto-Del: {auto_del}s", callback_data="cycle_del"),
        ],
        [
            InlineKeyboardButton("✏️ Set New Caption", callback_data="ask_caption"),
            InlineKeyboardButton("🔄 Reset Default", callback_data="reset_caption"),
        ],
    ])


def format_settings_text(cfg: dict) -> str:
    cap_tpl = cfg.get("custom_caption") or DEFAULT_CAPTION
    ch = cfg.get("target_channel") or TARGET_CHANNEL or "Not Set"
    return (
        "⚙️ **Bot Settings Panel**\n\n"
        f"• **Target Channel:** `{ch}`\n"
        f"• **Custom Caption:** `{'Enabled' if cfg.get('use_custom_caption', True) else 'Disabled'}`\n"
        f"• **Protect Content:** `{'Enabled' if cfg.get('protect_content', False) else 'Disabled'}`\n"
        f"• **Auto-Delete Timer:** `{cfg.get('auto_delete', 0)}s`\n\n"
        f"**Active Caption Template:**\n`{cap_tpl}`\n\n"
        "**Placeholders:** `{filename}`, `{filesize}`, `{caption}`"
    )


async def check_fsub(client: Client, message: Message) -> bool:
    if not FSUB_CHANNEL:
        return True
    try:
        member = await client.get_chat_member(FSUB_CHANNEL, message.from_user.id)
        if member.status.name in ("BANNED", "LEFT"):
            raise UserNotParticipant
        return True
    except UserNotParticipant:
        try:
            chat = await client.get_chat(FSUB_CHANNEL)
            invite_link = chat.invite_link or f"https://t.me/{chat.username}"
        except Exception:
            invite_link = "https://t.me/"
        start_arg = message.command[1] if len(message.command) > 1 else ""
        retry_url = (
            f"https://t.me/{client.me.username}?start={start_arg}"
            if start_arg
            else f"https://t.me/{client.me.username}"
        )
        await message.reply_text(
            "🔒 **Please join our channel first to access files.**",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📢 Join Channel", url=invite_link)],
                [InlineKeyboardButton("🔄 Try Again", url=retry_url)],
            ]),
        )
        return False


async def schedule_auto_delete(messages: list[Message], delay: int):
    if delay <= 0:
        return
    await asyncio.sleep(delay)
    for msg in messages:
        try:
            await msg.delete()
        except Exception:
            pass


# --- PM Button Composer & Channel Poster ---

@app.on_message(filters.command(["post", "buttonpost"]) & filters.private)
async def start_post_composer(client: Client, message: Message):
    if not is_bot_admin(message.from_user.id):
        return
    COMPOSING_POST.add(message.from_user.id)
    target = await get_target_channel()
    await message.reply_text(
        "🎨 **PM Button Post Composer**\n\n"
        f"Target Channel: `{target or 'Set via /setchannel <id>'}`\n\n"
        "Send the text, photo, or video you want to post.\n"
        "Add buttons using this format:\n"
        "`[Download](https://t.me/YourBot?start=xyz) | [Channel](https://t.me/YourChannel)`\n\n"
        "Send `/cancel` to abort."
    )


@app.on_message(filters.command("setchannel") & filters.private)
async def set_target_channel_cmd(client: Client, message: Message):
    if not is_bot_admin(message.from_user.id):
        return
    if len(message.command) < 2:
        cur = await get_target_channel()
        await message.reply_text(
            f"📢 Current Target Channel: `{cur or 'None'}`\n"
            "Usage: `/setchannel -1001234567890`"
        )
        return
    try:
        ch_id = int(message.command[1].strip())
        await update_setting("target_channel", ch_id)
        await message.reply_text(f"✅ Target Channel updated to `{ch_id}`.")
    except ValueError:
        await message.reply_text("❌ Please enter a valid numeric Channel ID (e.g. `-1001234567890`).")


@app.on_message(filters.command("cancel") & filters.private)
async def cancel_action_cmd(client: Client, message: Message):
    uid = message.from_user.id
    COMPOSING_POST.discard(uid)
    AWAITING_CAPTION.discard(uid)
    BATCH_SESSIONS.pop(uid, None)
    DRAFT_POSTS.pop(uid, None)
    await message.reply_text("🛑 Current operation cancelled.")


async def send_draft_preview(client: Client, chat_id: int, uid: int, draft: dict):
    cleaned_text, btn_markup = extract_buttons_and_text(draft.get("raw_text", ""))
    db_msg_id = draft.get("db_msg_id")

    preview_controls = InlineKeyboardMarkup([
        [InlineKeyboardButton("📤 Send to Channel Now", callback_data="send_draft_channel")],
        [InlineKeyboardButton("🗑️ Discard Draft", callback_data="discard_draft")],
    ])

    if db_msg_id:
        src_msg = await client.get_messages(DB_CHANNEL, db_msg_id)
        if src_msg and not src_msg.empty and not src_msg.text:
            await src_msg.copy(
                chat_id=chat_id,
                caption=cleaned_text if cleaned_text else None,
                reply_markup=btn_markup,
            )
            await client.send_message(
                chat_id,
                "👆 **Media Preview.** Post this to the target channel?",
                reply_markup=preview_controls,
            )
            return

    await client.send_message(
        chat_id,
        cleaned_text if cleaned_text else "👇",
        reply_markup=btn_markup,
        disable_web_page_preview=True,
    )
    await client.send_message(
        chat_id,
        "👆 **Message & Button Preview.** Post this to the target channel?",
        reply_markup=preview_controls,
    )


# --- Filter Commands (Group & Private) ---

@app.on_message(filters.command("addfilter"))
async def addfilter_handler(client: Client, message: Message):
    if not await can_manage_filters(client, message):
        return
    if len(message.command) < 2 or not message.reply_to_message:
        await message.reply_text(
            "⚠️ **Usage:** Reply to a message or media with:\n"
            "`/addfilter keyword`\n\n"
            "Button syntax:\n"
            "`[Get File](https://t.me/YourBot?start=xyz) | [Channel](https://t.me/YourChannel)`"
        )
        return
    keyword = " ".join(message.command[1:]).strip().lower()
    src = message.reply_to_message
    stored = await src.copy(DB_CHANNEL)
    raw_content = src.text.html if src.text else (src.caption.html if src.caption else "")
    await set_filter(
        chat_id=message.chat.id,
        keyword=keyword,
        db_msg_id=stored.id,
        raw_text=raw_content,
        created_by=message.from_user.id,
    )
    await message.reply_text(f"✅ Filter added for **`{keyword}`**.")


@app.on_message(filters.command("filters"))
async def list_filters_handler(client: Client, message: Message):
    if not await can_manage_filters(client, message):
        return
    kws = await list_filters(message.chat.id)
    if not kws:
        await message.reply_text("ℹ️ No filters configured in this chat.")
        return
    formatted = "\n".join(f"• `{k}`" for k in kws)
    await message.reply_text(f"📌 **Active Filters ({len(kws)}):**\n\n{formatted}")


@app.on_message(filters.command("delfilter"))
async def delfilter_handler(client: Client, message: Message):
    if not await can_manage_filters(client, message):
        return
    if len(message.command) < 2:
        await message.reply_text("Usage: `/delfilter <keyword>`")
        return
    keyword = " ".join(message.command[1:]).strip().lower()
    deleted = await delete_filter(message.chat.id, keyword)
    await message.reply_text(
        f"🗑️ Filter **`{keyword}`** deleted." if deleted else f"⚠️ Filter **`{keyword}`** not found."
    )


@app.on_message(filters.command("delallfilters"))
async def delallfilters_handler(client: Client, message: Message):
    if not await can_manage_filters(client, message):
        return
    count = await delete_all_filters(message.chat.id)
    await message.reply_text(f"🧹 Deleted **{count}** filter(s).")


# --- Start & File Delivery ---

@app.on_message(filters.command("start") & filters.private)
async def start_handler(client: Client, message: Message):
    user = message.from_user
    await add_user(user.id)

    if len(message.command) == 1:
        await message.reply_text(
            f"👋 Hello **{user.first_name}**!\n\n"
            "Welcome to **Advanced File Store Bot**."
        )
        return

    if not await check_fsub(client, message):
        return

    token = message.command[1]
    batch = await get_file_batch(token)
    if not batch:
        await message.reply_text("❌ Invalid or expired file link.")
        return

    cfg = await get_settings()
    protect = cfg.get("protect_content", False)
    auto_del = int(cfg.get("auto_delete", 0))
    use_custom = cfg.get("use_custom_caption", True)
    caption_tpl = cfg.get("custom_caption") if use_custom else None

    sent_msgs: list[Message] = []
    for src_msg_id in batch.get("msg_ids", []):
        try:
            src_msg = await client.get_messages(DB_CHANNEL, src_msg_id)
            if not src_msg or src_msg.empty:
                continue
            final_caption = build_custom_caption(src_msg, caption_tpl)
            copied = await src_msg.copy(
                chat_id=message.chat.id,
                caption=final_caption,
                protect_content=protect,
            )
            sent_msgs.append(copied)
            await asyncio.sleep(0.3)
        except FloodWait as e:
            await asyncio.sleep(e.value + 1)
        except Exception as e:
            logger.error(f"Error copying msg {src_msg_id}: {e}")

    if sent_msgs and auto_del > 0:
        mins = round(auto_del / 60, 1)
        notice = await message.reply_text(
            f"⏳ **Notice:** These files will be auto-deleted in **{mins} minute(s)**. Please save them."
        )
        sent_msgs.append(notice)
        asyncio.create_task(schedule_auto_delete(sent_msgs, auto_del))


# --- Caption, Link, Batch & Settings ---

@app.on_message(filters.command("setcaption") & filters.private)
async def setcaption_handler(client: Client, message: Message):
    if not is_bot_admin(message.from_user.id):
        return
    raw_text = message.text.split(None, 1)
    if len(raw_text) == 1:
        AWAITING_CAPTION.add(message.from_user.id)
        await message.reply_text(
            "✏️ Send the new caption template.\n"
            "Available placeholders: `{filename}`, `{filesize}`, `{caption}`"
        )
        return
    new_tpl = raw_text[1].strip()
    await update_setting("custom_caption", new_tpl)
    await update_setting("use_custom_caption", True)
    await message.reply_text(f"✅ **Custom caption updated!**\n\n`{new_tpl}`")


@app.on_message(filters.command("resetcaption") & filters.private)
async def resetcaption_handler(client: Client, message: Message):
    if not is_bot_admin(message.from_user.id):
        return
    await update_setting("custom_caption", DEFAULT_CAPTION)
    await update_setting("use_custom_caption", True)
    await message.reply_text("🔄 **Caption reset to default template.**")


@app.on_message(filters.command("caption") & filters.private)
async def view_caption_handler(client: Client, message: Message):
    if not is_bot_admin(message.from_user.id):
        return
    cfg = await get_settings()
    tpl = cfg.get("custom_caption") or DEFAULT_CAPTION
    sample_preview = tpl.format(
        filename="Sample_Video_1080p.mkv",
        filesize="1.85 GB",
        caption="HQ Release",
    )
    await message.reply_text(
        f"📝 **Current Template:**\n`{tpl}`\n\n"
        f"👀 **Sample Preview:**\n{sample_preview}"
    )


@app.on_message(filters.command("genlink") & filters.private)
async def genlink_handler(client: Client, message: Message):
    if not is_bot_admin(message.from_user.id):
        return
    if not message.reply_to_message:
        await message.reply_text("⚠️ Reply to a file or message with `/genlink`.")
        return
    stored = await message.reply_to_message.copy(DB_CHANNEL)
    token = await save_file_batch([stored.id], message.from_user.id)
    link = f"https://t.me/{client.me.username}?start={token}"
    await message.reply_text(
        f"✅ **File Link Generated:**\n\n`{link}`",
        disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📢 Create Channel Post with Link", callback_data=f"quickpost:{token}")]
        ]),
    )
    if LOG_CHANNEL:
        try:
            await client.send_message(LOG_CHANNEL, f"🔗 **New Link** by `{message.from_user.id}`:\n{link}")
        except Exception:
            pass


@app.on_message(filters.command("batch") & filters.private)
async def batch_handler(client: Client, message: Message):
    uid = message.from_user.id
    if not is_bot_admin(uid):
        return
    sub = message.command[1].lower() if len(message.command) > 1 else ""
    if sub == "start":
        BATCH_SESSIONS[uid] = []
        await message.reply_text("📦 **Batch Mode Started.** Send files one by one, then send `/batch done`.")
    elif sub == "done":
        msg_ids = BATCH_SESSIONS.pop(uid, None)
        if not msg_ids:
            await message.reply_text("⚠️ No active batch session.")
            return
        token = await save_file_batch(msg_ids, uid)
        link = f"https://t.me/{client.me.username}?start={token}"
        await message.reply_text(
            f"✅ **Batch Link Ready ({len(msg_ids)} files):**\n\n`{link}`",
            disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📢 Create Channel Post with Link", callback_data=f"quickpost:{token}")]
            ]),
        )
    elif sub == "cancel":
        BATCH_SESSIONS.pop(uid, None)
        await message.reply_text("🛑 Batch cancelled.")
    else:
        await message.reply_text("Usage: `/batch start` | `/batch done` | `/batch cancel`")


@app.on_message(filters.command("settings") & filters.private)
async def settings_handler(client: Client, message: Message):
    if not is_bot_admin(message.from_user.id):
        return
    cfg = await get_settings()
    await message.reply_text(format_settings_text(cfg), reply_markup=settings_keyboard(cfg))


@app.on_message(filters.command("stats") & filters.private)
async def stats_handler(client: Client, message: Message):
    if not is_bot_admin(message.from_user.id):
        return
    users = await get_all_users()
    await message.reply_text(f"📊 **Total Users:** `{len(users)}`")


@app.on_callback_query()
async def callback_handler(client: Client, query: CallbackQuery):
    uid = query.from_user.id
    if not is_bot_admin(uid):
        await query.answer("Admin only!", show_alert=True)
        return

    data = query.data
    cfg = await get_settings()

    if data == "toggle_cap":
        await update_setting("use_custom_caption", not cfg.get("use_custom_caption", True))
    elif data == "toggle_prot":
        await update_setting("protect_content", not cfg.get("protect_content", False))
    elif data == "cycle_del":
        steps = [0, 300, 600, 900, 1800]
        cur = int(cfg.get("auto_delete", 0))
        nxt = steps[(steps.index(cur) + 1) % len(steps)] if cur in steps else 600
        await update_setting("auto_delete", nxt)
    elif data == "ask_caption":
        AWAITING_CAPTION.add(uid)
        await query.message.reply_text("✏️ Send new caption template (`{filename}`, `{filesize}`, `{caption}`):")
        await query.answer()
        return
    elif data == "reset_caption":
        await update_setting("custom_caption", DEFAULT_CAPTION)
        await update_setting("use_custom_caption", True)
    elif data.startswith("quickpost:"):
        token = data.split(":", 1)[1]
        link = f"https://t.me/{client.me.username}?start={token}"
        DRAFT_POSTS[uid] = {
            "db_msg_id": None,
            "raw_text": f"<b>📁 Files Ready</b>\nTap below to download:\n\n[📥 Get Files]({link})",
        }
        await send_draft_preview(client, query.message.chat.id, uid, DRAFT_POSTS[uid])
        await query.answer()
        return
    elif data == "send_draft_channel":
        draft = DRAFT_POSTS.get(uid)
        target_ch = await get_target_channel()
        if not draft:
            await query.answer("Draft expired!", show_alert=True)
            return
        if not target_ch:
            await query.answer("Set Target Channel first via /setchannel <id>!", show_alert=True)
            return

        cleaned_text, btn_markup = extract_buttons_and_text(draft.get("raw_text", ""))
        db_msg_id = draft.get("db_msg_id")

        try:
            if db_msg_id:
                src_msg = await client.get_messages(DB_CHANNEL, db_msg_id)
                if src_msg and not src_msg.empty and not src_msg.text:
                    await src_msg.copy(
                        chat_id=target_ch,
                        caption=cleaned_text if cleaned_text else None,
                        reply_markup=btn_markup,
                    )
                else:
                    await client.send_message(
                        target_ch,
                        cleaned_text if cleaned_text else "👇",
                        reply_markup=btn_markup,
                        disable_web_page_preview=True,
                    )
            else:
                await client.send_message(
                    target_ch,
                    cleaned_text if cleaned_text else "👇",
                    reply_markup=btn_markup,
                    disable_web_page_preview=True,
                )
            DRAFT_POSTS.pop(uid, None)
            await query.message.edit_text(f"✅ Posted successfully to channel `{target_ch}`.")
            await query.answer("Posted!")
            return
        except Exception as e:
            logger.error(f"Channel post error: {e}")
            await query.answer(f"Error: {e}", show_alert=True)
            return
    elif data == "discard_draft":
        DRAFT_POSTS.pop(uid, None)
        await query.message.edit_text("🗑️ Draft discarded.")
        await query.answer("Discarded")
        return

    updated_cfg = await get_settings()
    await query.message.edit_text(format_settings_text(updated_cfg), reply_markup=settings_keyboard(updated_cfg))
    await query.answer("Updated!")


@app.on_message(filters.private & ~filters.command([]))
async def private_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    if not is_bot_admin(uid):
        return

    if uid in COMPOSING_POST:
        COMPOSING_POST.remove(uid)
        raw_content = message.text.html if message.text else (message.caption.html if message.caption else "")
        db_msg_id = None
        if not message.text:
            stored = await message.copy(DB_CHANNEL)
            db_msg_id = stored.id

        DRAFT_POSTS[uid] = {
            "db_msg_id": db_msg_id,
            "raw_text": raw_content,
        }
        await send_draft_preview(client, message.chat.id, uid, DRAFT_POSTS[uid])
        return

    if uid in AWAITING_CAPTION and message.text:
        AWAITING_CAPTION.remove(uid)
        new_tpl = message.text.strip()
        await update_setting("custom_caption", new_tpl)
        await update_setting("use_custom_caption", True)
        await message.reply_text(f"✅ **Custom caption saved!**\n\n`{new_tpl}`")
        return

    if uid in BATCH_SESSIONS:
        stored = await message.copy(DB_CHANNEL)
        BATCH_SESSIONS[uid].append(stored.id)
        count = len(BATCH_SESSIONS[uid])
        await message.reply_text(f"➕ Added to batch (Total: **{count}**). Continue or send `/batch done`.")


# --- Group / General Text Filter Matcher ---

@app.on_message(filters.text & ~filters.command([]))
async def filter_matcher_handler(client: Client, message: Message):
    if not message.text or message.from_user is None:
        return

    text_lower = message.text.strip().lower()
    flt = await get_filter(message.chat.id, text_lower)

    if not flt:
        for token in text_lower.split():
            flt = await get_filter(message.chat.id, token)
            if flt:
                break

    if not flt:
        return

    raw_text = flt.get("raw_text", "")
    cleaned_text, btn_markup = extract_buttons_and_text(raw_text)
    db_msg_id = flt.get("db_msg_id")

    try:
        if db_msg_id:
            src_msg = await client.get_messages(DB_CHANNEL, db_msg_id)
            if src_msg and not src_msg.empty and not src_msg.text:
                await src_msg.copy(
                    chat_id=message.chat.id,
                    caption=cleaned_text if cleaned_text else None,
                    reply_markup=btn_markup,
                    reply_to_message_id=message.id,
                )
                return
    except Exception as e:
        logger.error(f"Filter media error: {e}")

    if cleaned_text or btn_markup:
        await message.reply_text(
            cleaned_text if cleaned_text else "👇",
            reply_markup=btn_markup,
            disable_web_page_preview=True,
        )


async def start_web_server():
    async def health(request):
        return web.Response(text="Bot is running!")

    web_app = web.Application()
    web_app.router.add_get("/", health)
    web_app.router.add_get("/health", health)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"HTTP server listening on port {PORT}")


async def main():
    await start_web_server()
    await app.start()
    logger.info("Pyrogram Advanced File Store Bot started!")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())

