"""AI Telegram Bot —— 支持对话列表、开启新对话、切换/重命名/删除/清空对话。"""
from __future__ import annotations

import logging
import math
import re
import sys
from functools import wraps
from typing import Awaitable, Callable

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    MenuButtonCommands,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import Config
from deepseek import DeepSeekClient, DeepSeekError
from storage import Store

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("ai-tg-bot")

PAGE_SIZE = 8
HISTORY_PAGE_SIZE = 6  # 每页显示的消息条数
HISTORY_MSG_LIMIT = 800  # 单条消息展示时截断长度
HOME_LABEL = "主菜单"  # 常驻键盘：主菜单在左，返回在右
BACK_LABEL = "返回"
BACK_KEYBOARD = ReplyKeyboardMarkup(
    [[KeyboardButton(HOME_LABEL), KeyboardButton(BACK_LABEL)]],
    resize_keyboard=True,
    is_persistent=True,
)
NAV_MAX = 40  # 界面浏览栈最大长度

# 只记录「机器人信息界面」，AI 回答和确认提示一律不入栈
VIEW_SCREENS = {
    "menu", "list", "hist", "chat", "model", "users",
    "udel", "askrevoke", "uadd", "askdel", "help",
}


def history_markup(conv_id: int, page: int, total_pages: int) -> InlineKeyboardMarkup:
    """历史记录翻页按钮。"""
    nav: list[tuple[str, str]] = []
    if page > 0:
        nav.append(("⬅️ 上一页", f"hist:{conv_id}:{page - 1}"))
    nav.append(("💬 继续对话", f"chat:{conv_id}"))
    if page < total_pages - 1:
        nav.append(("下一页 ➡️", f"hist:{conv_id}:{page + 1}"))
    return keyboard(
        [
            nav,
            [("✏️ 重命名", f"rename:{conv_id}"), ("🗑 删除", f"askdel:{conv_id}")],
            [("📜 对话列表", "list:0"), ("🏠 主菜单", "menu")],
        ]
    )


def history_parts(
    store: Store, user_id: int, conv_id: int, page: int
) -> tuple[str, int, int]:
    """返回 (文本, 当前页, 总页数)。"""
    conv = store.get_conversation(user_id, conv_id)
    if not conv:
        return "⚠️ 这个对话不存在或已被删除。", 0, 0
    msgs = store.get_all_messages(conv_id)
    total = max(1, math.ceil(len(msgs) / HISTORY_PAGE_SIZE))
    page = max(0, min(page, total - 1))
    chunk = msgs[page * HISTORY_PAGE_SIZE : (page + 1) * HISTORY_PAGE_SIZE]
    lines = [
        f"📜 **{conv['title']}**",
        f"共 {len(msgs)} 条消息 · 第 {page + 1}/{total} 页\n",
    ]
    if not chunk:
        lines.append("（这个对话还没有消息，直接发消息开始聊天吧。）")
    for m in chunk:
        who = "🧑 你" if m["role"] == "user" else "🤖 AI"
        content = " ".join(m["content"].split("\n"))
        if len(content) > HISTORY_MSG_LIMIT:
            content = content[:HISTORY_MSG_LIMIT] + " …"
        lines.append(f"**{who}：** {content}\n")
    return "\n".join(lines), page, total


def model_markup(config: Config) -> InlineKeyboardMarkup:
    """模型选择按钮，模型列表来自配置（MODELS）。"""
    return keyboard(
        [[(name, f"model:{idx}") for idx, name in enumerate(config.models)]]
    )


def model_text(config: Config) -> str:
    lines = "🤖 选择要使用的模型：\n\n"
    lines += "\n".join(f"• `{name}`" for name in config.models)
    return lines


def keyboard(rows: list[list[tuple[str, str]]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(text=text, callback_data=data) for text, data in row] for row in rows]
    )


def make_title(text: str) -> str:
    title = " ".join(text.split())[:24]
    return title or "新对话"


def split_text(text: str, limit: int = 3800) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    buffer = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if buffer:
                chunks.append(buffer.rstrip())
                buffer = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{buffer}\n{line}" if buffer else line
        if len(candidate) > limit:
            chunks.append(buffer.rstrip())
            buffer = line
        else:
            buffer = candidate
    if buffer.strip():
        chunks.append(buffer.rstrip())
    return chunks or [text[:limit]]


def get_store(context: ContextTypes.DEFAULT_TYPE) -> Store:
    return context.application.bot_data["store"]


def get_client(context: ContextTypes.DEFAULT_TYPE) -> DeepSeekClient:
    return context.application.bot_data["deepseek"]


def get_config(context: ContextTypes.DEFAULT_TYPE) -> Config:
    return context.application.bot_data["config"]


def is_allowed(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """主人永远放行，其他用户必须在授权白名单中。"""
    config = get_config(context)
    if config.is_owner(user_id):
        return True
    return get_store(context).is_authorized(user_id)


async def deny_access(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    text = (
        "⛔ 你没有被授权使用这个机器人。\n\n"
        f"你的 Telegram ID：`{uid}`\n"
        "请联系主人授权，或发送 /myid 查看自己的 ID。"
    )
    query = update.callback_query
    if query:
        await query.answer("未授权", show_alert=True)
        await show(query, text, parse_mode="Markdown")
        return
    if update.message:
        await reply_panel(update, text, parse_mode="Markdown")


def requires_auth(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        # 记录本次收到的消息位置：命令文本也会把面板挤离最下面
        if update.effective_chat and update.effective_user:
            msg = update.effective_message
            note_seen(
                update.effective_chat.id,
                update.effective_user.id,
                msg.message_id if msg else None,
            )
        if not is_allowed(update.effective_user.id, context):
            await deny_access(update, context)
            return
        return await func(update, context)

    return wrapper


def owner_only(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not get_config(context).is_owner(update.effective_user.id):
            if update.message:
                await reply_panel(update, "⛔ 只有主人可以使用这个功能。")
            elif update.callback_query:
                await show(update.callback_query, "⛔ 只有主人可以使用这个功能。")
            return
        return await func(update, context)

    return wrapper


# ---------- 单条机器人信息面板 ----------

PANELS: dict[str, int] = {}  # "chat:user:panel" -> 唯一一条机器人信息的 message_id
LAST_MSG: dict[str, int] = {}  # "chat:user:last" -> 观测到的最新消息 ID，用于判断面板是否置底
# 编辑消息时不传 reply_markup 会保留旧按钮，必须显式给空键盘才能清掉
NO_BUTTONS = {"inline_keyboard": []}
_STORE: Store | None = None  # 由 main() 注入，用于把面板 ID 持久化到 SQLite


def note_seen(chat_id: int, user_id: int, message_id: int | None) -> None:
    """记录聊天里出现过的最新消息，用来判断面板是否还在最下面。"""
    if not message_id:
        return
    key = ui_key(chat_id, user_id, "last")
    if message_id > LAST_MSG.get(key, 0):
        LAST_MSG[key] = message_id


def ui_key(chat_id: int, user_id: int, kind: str) -> str:
    return f"{chat_id}:{user_id}:{kind}"


def ui_get(key: str) -> int | None:
    return _STORE.get_ui_id(key) if _STORE else None


def ui_set(key: str, message_id: int) -> None:
    if _STORE:
        _STORE.set_ui_id(key, message_id)


def ui_clear(chat_id: int, user_id: int) -> None:
    if _STORE:
        _STORE.clear_ui_ids(f"{chat_id}:{user_id}:")


async def safe_delete(bot, chat_id: int, message_id: int) -> None:
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except BadRequest:
        pass


async def present(
    bot,
    chat_id: int,
    user_id: int,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
    parse_mode: str | None = None,
    source=None,
) -> None:
    """把内容更新到唯一那条面板上（原地改文字），并让面板保持在聊天最下面。

    Telegram 的 editMessageText 不会改变消息位置，所以：
    - 面板已是最后一条 -> 直接编辑，内容原地变更，不发新消息；
    - 面板后面又出现新消息 -> 先删掉旧面板再发新的，把它落回最下面。
    两种情况聊天里都只会有一条机器人信息面板。
    """
    key = ui_key(chat_id, user_id, "panel")
    panel_id = PANELS.get(key) or ui_get(key)  # 重启后从 SQLite 找回
    src_id = source.message_id if source else None
    stale = {m for m in (src_id,) if m and m != panel_id}  # 遗留的旧面板
    effective = markup if markup is not None else NO_BUTTONS  # 无按钮时显式清空旧按钮

    if panel_id and LAST_MSG.get(ui_key(chat_id, user_id, "last"), 0) <= panel_id:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=panel_id,
                text=text,
                reply_markup=effective,
                parse_mode=parse_mode,
            )
        except BadRequest as exc:
            if "Message is not modified" in str(exc):
                pass  # 内容没变，等同成功
            else:
                try:  # Markdown 解析失败时降级纯文本
                    await bot.edit_message_text(
                        chat_id=chat_id, message_id=panel_id, text=text,
                        reply_markup=effective,
                    )
                except BadRequest:
                    panel_id = None  # 旧面板已不可编辑，改成替换一条新的
        if panel_id:
            for mid in stale:
                await safe_delete(bot, chat_id, mid)
            return

    # 需要把面板移到最下面：先移除旧面板，再发送替换它的那一条
    for mid in {m for m in (panel_id, src_id) if m}:
        await safe_delete(bot, chat_id, mid)
    try:
        msg = await bot.send_message(
            chat_id=chat_id, text=text, reply_markup=effective, parse_mode=parse_mode
        )
    except BadRequest:  # Markdown 解析失败时降级纯文本
        msg = await bot.send_message(chat_id=chat_id, text=text, reply_markup=effective)
    PANELS[key] = msg.message_id
    ui_set(key, msg.message_id)
    note_seen(chat_id, user_id, msg.message_id)


async def show(
    query,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
    parse_mode: str | None = None,
) -> None:
    """按钮触发的界面更新：直接改当前面板的内容。"""
    if not query.message:
        return
    await present(
        query.get_bot(), query.message.chat_id, query.from_user.id,
        text, markup, parse_mode, source=query.message,
    )


async def reply_panel(
    update: Update,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    parse_mode: str | None = None,
) -> None:
    """命令触发的界面：与按钮共用同一个面板。"""
    await present(
        update.get_bot(), update.effective_chat.id, update.effective_user.id,
        text, reply_markup, parse_mode,
    )


# ---------- 界面导航栈（供「返回」按钮使用） ----------

def screen_family(screen: str) -> str:
    """同族界面只占栈里一层：翻页不产生新的返回层级。"""
    parts = screen.split(":")
    action = parts[0]
    if action in {"hist", "chat", "askdel", "askrevoke"}:
        return f"{action}:{parts[1] if len(parts) > 1 else ''}"
    return action


def push_screen(context: ContextTypes.DEFAULT_TYPE, screen: str | None) -> None:
    """记录当前显示的机器人界面。"""
    if not screen:
        context.user_data["at_screen"] = False
        return
    stack: list[str] = context.user_data.setdefault("nav", [])
    if stack and screen_family(stack[-1]) == screen_family(screen):
        stack[-1] = screen
    else:
        stack.append(screen)
        if len(stack) > NAV_MAX:
            del stack[: len(stack) - NAV_MAX]
    context.user_data["at_screen"] = True


def screen_for_callback(parts: list[str]) -> str | None:
    """把回调动作映射成将要显示的界面；返回 None 表示是一条临时提示。"""
    action = parts[0]
    arg = parts[1] if len(parts) > 1 else ""
    if action in VIEW_SCREENS:
        if action == "model" and arg:  # 选中模型后落到主菜单
            return "menu"
        return ":".join(parts)
    if action == "open":  # 点进对话实际显示的是历史记录第一页
        return f"hist:{arg}:0"
    if action in {"del", "cleanup"}:
        return "list:0"
    if action == "revoke":
        return "udel"
    return None


def render_screen(
    screen: str, user_id: int, store: Store, config: Config
) -> tuple[str, InlineKeyboardMarkup | None, str | None]:
    """无副作用地重建某个机器人界面，返回 (文本, 内联按钮, parse_mode)。"""
    parts = screen.split(":")
    action = parts[0]
    arg = parts[1] if len(parts) > 1 else ""
    md = "Markdown"

    if action == "menu":
        return menu_text(user_id, store, config), main_menu_markup(user_id, store, config), md
    if action == "list":
        try:
            page = int(arg)
        except ValueError:
            page = 0
        return list_text(user_id, store, page), list_markup(user_id, store, page), md
    if action == "hist":
        try:
            conv_id = int(arg)
            page = int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            conv_id, page = 0, 0
        if not store.get_conversation(user_id, conv_id):
            return list_text(user_id, store), list_markup(user_id, store), md
        text, page, total = history_parts(store, user_id, conv_id, page)
        return text, history_markup(conv_id, page, total), md
    if action == "chat":
        try:
            conv_id = int(arg)
        except ValueError:
            conv_id = 0
        conv = store.get_conversation(user_id, conv_id)
        if not conv:
            return list_text(user_id, store), list_markup(user_id, store), md
        return (
            f"💬 **对话「{conv['title']}」**\n\n"
            "直接发送消息即可继续聊天，AI 会记住之前的对话内容。",
            keyboard(
                [
                    [("💬 切换到此对话", f"chat:{conv_id}")],
                    [("📜 查看记录", f"hist:{conv_id}:0"), ("📜 对话列表", "list:0")],
                    [("🏠 主菜单", "menu")],
                ]
            ),
            md,
        )
    if action == "model":
        return model_text(config), model_markup(config), md
    if action == "users":
        return users_text(config, store), users_markup(), md
    if action == "udel":
        return "🗑 点击要撤销的用户：", revoke_markup(store), None
    if action == "askrevoke":
        return (
            f"🗑 确定撤销 `{arg}` 的使用权吗？",
            keyboard([[("✅ 确认撤销", f"revoke:{arg}"), ("❌ 取消", "udel")]]),
            md,
        )
    if action == "uadd":
        return (
            "请发送要授权的 Telegram ID，多个用空格或逗号分隔。\n"
            "单个 ID 时可附带备注，例如：`12345678 张三`\n\n发送 /cancel 取消。",
            keyboard([[("❌ 取消", "users")]]),
            md,
        )
    if action == "askdel":
        return (
            "🗑 确定删除这个对话及其全部消息吗？此操作不可恢复。",
            keyboard([[("✅ 确认删除", f"del:{arg}"), ("❌ 取消", "list:0")]]),
            None,
        )
    if action == "help":
        return HELP_TEXT, keyboard([[("🏠 主菜单", "menu")]]), md
    return menu_text(user_id, store, config), main_menu_markup(user_id, store, config), md


async def go_back(update: Update, context: ContextTypes.DEFAULT_TYPE, home: bool = False) -> None:
    """常驻键盘：「返回」回退一层，「主菜单」直接回到顶层。"""
    store, config = get_store(context), get_config(context)
    user_id = update.effective_user.id
    stack: list[str] = context.user_data.setdefault("nav", [])
    if home:
        stack[:] = ["menu"]
    elif context.user_data.get("at_screen") and len(stack) > 1:
        stack.pop()
    screen = stack[-1] if stack else "menu"
    if screen.split(":")[0] in {"users", "udel", "askrevoke", "uadd"} and not config.is_owner(user_id):
        screen = "menu"
        stack[:] = ["menu"]
    if not stack:
        stack.append("menu")
    text, markup, parse_mode = render_screen(screen, user_id, store, config)
    await present(
        update.get_bot(), update.effective_chat.id, user_id, text, markup, parse_mode
    )
    context.user_data["at_screen"] = True


async def ensure_keyboard(update: Update) -> None:
    """保留一条携带常驻键盘的短提示消息，键盘才不会在客户端消失。"""
    bot, chat_id = update.get_bot(), update.effective_chat.id
    user_id = update.effective_user.id
    key = ui_key(chat_id, user_id, "keyboard")
    if ui_get(key):
        return  # 已有提示消息，is_persistent 键盘仍在，不重复发送
    msg = await bot.send_message(
        chat_id=chat_id,
        text="👇 主菜单 / 返回",
        reply_markup=BACK_KEYBOARD,
    )
    ui_set(key, msg.message_id)
    note_seen(chat_id, user_id, msg.message_id)


# ---------- 输入框命令菜单 ----------

BOT_COMMANDS = [
    BotCommand("start", "打开主菜单 / 开始使用"),
    BotCommand("new", "开启新对话"),
    BotCommand("list", "对话列表"),
    BotCommand("model", "切换模型"),
    BotCommand("rename", "重命名当前对话"),
    BotCommand("clear", "清空当前对话"),
    BotCommand("delete", "删除当前对话"),
    BotCommand("cleanup", "清理空对话"),
    BotCommand("clean", "清空聊天窗口显示（不动记录）"),
    BotCommand("users", "用户管理（仅主人）"),
    BotCommand("myid", "查看我的 ID"),
    BotCommand("cancel", "取消当前输入"),
    BotCommand("help", "使用说明"),
]


async def on_startup(application: Application) -> None:
    """把命令注册到聊天输入框的菜单按钮里（首次启动 / 每次重启都刷新）。"""
    try:
        await application.bot.set_my_commands(BOT_COMMANDS)
        await application.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
        logger.info("已设置输入框命令菜单，共 %d 条命令", len(BOT_COMMANDS))
    except Exception as exc:  # 菜单设置失败不应阻断机器人本体
        logger.warning("设置输入框命令菜单失败：%s", exc)


def main_menu_markup(user_id: int, store: Store, config: Config) -> InlineKeyboardMarkup:
    model = store.get_model(user_id, config.deepseek_model)
    rows = [
        [("➕ 开启新对话", "new"), ("📜 对话列表", "list:0")],
        [(f"🤖 模型：{model}", "model"), ("❓ 帮助", "help")],
    ]
    if config.is_owner(user_id):
        rows.append([("👥 用户管理", "users")])
    return keyboard(rows)


def menu_text(user_id: int, store: Store, config: Config) -> str:
    active = store.get_active_id(user_id)
    title = "无"
    if active:
        conv = store.get_conversation(user_id, active)
        if conv:
            title = conv["title"]
    model = store.get_model(user_id, config.deepseek_model)
    return (
        "🤖 **AI 助手机器人**\n\n"
        "在任意对话中直接发消息即可聊天；同一对话内会保留上下文。\n\n"
        f"当前对话：{title}\n"
        f"当前模型：`{model}`\n\n"
        "选择下方操作："
    )


def list_markup(user_id: int, store: Store, page: int = 0) -> InlineKeyboardMarkup:
    convs = store.list_conversations(user_id)
    total_pages = max(1, math.ceil(len(convs) / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    rows: list[list[tuple[str, str]]] = []
    for idx, conv in enumerate(convs[page * PAGE_SIZE : (page + 1) * PAGE_SIZE], start=1):
        title = " ".join(conv["title"].split())[:20]
        when = conv["updated_at"][5:16]
        count = conv.get("msg_count") or 0
        label = f"{page * PAGE_SIZE + idx}. {title} · {when} · {count}条"
        rows.append([(label, f"open:{conv['id']}")])
    nav: list[tuple[str, str]] = []
    if page > 0:
        nav.append(("⬅️ 上一页", f"list:{page - 1}"))
    nav.append(("➕ 新对话", "new"))
    if page < total_pages - 1:
        nav.append(("下一页 ➡️", f"list:{page + 1}"))
    rows.append(nav)
    rows.append([("🧹 清理空对话", "cleanup"), ("🏠 主菜单", "menu")])
    return keyboard(rows)


def list_text(user_id: int, store: Store, page: int = 0) -> str:
    convs = store.list_conversations(user_id)
    total_pages = max(1, math.ceil(len(convs) / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    return f"📜 **对话列表**（共 {len(convs)} 个，第 {page + 1}/{total_pages} 页）\n\n点击一个对话进入："

HELP_TEXT = (
    "❓ **使用说明**\n\n"
    "• 直接发消息：与当前对话的 AI 聊天（保留上下文）\n"
    "• /new：开启新对话，旧记录会保留在列表中\n"
    "• /list：查看并切换历史对话\n"
    "• /rename：给当前对话重命名\n"
    "• /clear：清空当前对话上下文（保留标题）\n"
    "• /delete：删除当前对话\n"
    "• /cleanup：一键清理所有 0 条消息的空对话\n"
    "• /clean：清空聊天窗口显示（只清屏幕，不删数据库里的对话记录）\n"
    "• /model：切换可用模型（在 .env 的 MODELS 配置）\n"
    "• /users：用户管理，添加/删除授权 ID（仅主人）\n"
    "• /myid：查看自己的 Telegram ID\n"
    "• /cancel：取消当前输入状态\n"
    "• /help：显示本说明\n\n"
    "输入框旁的菜单按钮可展开全部命令；聊天框下方常驻「主菜单」和「返回」，"
    "分别直达主菜单、回退上一层机器人界面（不翻 AI 回答记录）。\n"
    "机器人信息始终只保留最后一条，不会与旧界面共存。\n"
    "所有按钮也可以直接点击使用。"
)


# ---------- 命令 ----------

@requires_auth
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store, config = get_store(context), get_config(context)
    user_id = update.effective_user.id
    store.ensure_active(user_id)
    push_screen(context, "menu")
    await ensure_keyboard(update)
    await reply_panel(
        update,
        menu_text(user_id, store, config),
        reply_markup=main_menu_markup(user_id, store, config),
        parse_mode="Markdown",
    )


async def cmd_myid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    push_screen(context, None)
    await reply_panel(update,
        f"🆔 你的 Telegram ID：`{uid}`\n\n把这个 ID 发给主人即可申请授权。",
        parse_mode="Markdown",
    )


def users_text(config: Config, store: Store) -> str:
    users = store.list_authorized()
    owners = "、".join(f"`{uid}`" for uid in sorted(config.owner_ids))
    lines = [
        "👥 **用户管理**\n",
        f"👑 主人：{owners}（固定，不可删除）\n",
    ]
    if users:
        lines.append(f"已授权用户（{len(users)}）：")
        for idx, user in enumerate(users, 1):
            note = f" · {user['note']}" if user["note"] else ""
            lines.append(f"{idx}. `{user['user_id']}`{note} · {user['added_at'][5:16]}")
    else:
        lines.append("暂无其他授权用户。")
    lines.append("\n点击下方按钮管理：")
    return "\n".join(lines)


def users_markup() -> InlineKeyboardMarkup:
    return keyboard(
        [
            [("➕ 添加授权 ID", "uadd"), ("🗑 删除授权 ID", "udel")],
            [("🏠 主菜单", "menu")],
        ]
    )


def revoke_markup(store: Store) -> InlineKeyboardMarkup:
    rows = []
    for user in store.list_authorized():
        label = f"🗑 {user['user_id']}"
        if user["note"]:
            label += f" · {user['note']}"
        rows.append([(label, f"askrevoke:{user['user_id']}")])
    rows.append([("⬅️ 返回", "users")])
    return keyboard(rows)


@requires_auth
@owner_only
async def cmd_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store, config = get_store(context), get_config(context)
    push_screen(context, "users")
    await reply_panel(update,
        users_text(config, store),
        reply_markup=users_markup(),
        parse_mode="Markdown",
    )


@requires_auth
async def cmd_new(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store(context)
    user_id = update.effective_user.id
    conv_id = store.start_new_conversation(user_id)
    push_screen(context, None)
    await reply_panel(update,
        f"✅ 已开启新对话（ID: {conv_id}）。直接发送消息开始聊天。",
        reply_markup=keyboard(
            [[("📜 对话列表", "list:0"), ("🏠 主菜单", "menu")]]
        ),
    )


@requires_auth
async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store(context)
    user_id = update.effective_user.id
    push_screen(context, "list:0")
    await reply_panel(update,
        list_text(user_id, store),
        reply_markup=list_markup(user_id, store),
        parse_mode="Markdown",
    )


@requires_auth
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    push_screen(context, "help")
    await reply_panel(update, HELP_TEXT, parse_mode="Markdown")


@requires_auth
async def cmd_rename(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store(context)
    user_id = update.effective_user.id
    conv_id = store.ensure_active(user_id)
    push_screen(context, None)
    parts = (update.message.text or "").split(maxsplit=1)
    if len(parts) == 2:
        store.rename_conversation(user_id, conv_id, parts[1])
        await reply_panel(update, f"✏️ 已重命名为「{parts[1].strip()[:60]}」")
        return
    context.user_data["renaming"] = conv_id
    await reply_panel(update, "请发送新的对话标题（发送 /cancel 取消）：")


@requires_auth
async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store(context)
    user_id = update.effective_user.id
    conv_id = store.ensure_active(user_id)
    store.clear_messages(user_id, conv_id)
    push_screen(context, None)
    await reply_panel(update, "🧹 当前对话的消息记录已清空。")


@requires_auth
async def cmd_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store(context)
    user_id = update.effective_user.id
    conv_id = store.get_active_id(user_id)
    if not conv_id:
        await reply_panel(update, "当前没有可删除的对话。")
        return
    push_screen(context, f"askdel:{conv_id}")
    await reply_panel(update,
        "🗑 确定删除当前对话及其全部消息吗？此操作不可恢复。",
        reply_markup=keyboard(
            [[("✅ 确认删除", f"del:{conv_id}"), ("❌ 取消", "menu")]]
        ),
    )


@requires_auth
async def cmd_clean(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """一次性清空聊天窗口的显示（包括旧版本遗留的重复面板），不动数据库历史。"""
    bot = update.get_bot()
    chat_id, user_id = update.effective_chat.id, update.effective_user.id
    cur = update.message.message_id
    for kind in ("panel", "keyboard"):
        saved = ui_get(ui_key(chat_id, user_id, kind))
        if saved:
            await safe_delete(bot, chat_id, saved)
    ids = list(range(max(1, cur - 150), cur))
    for i in range(0, len(ids), 100):
        try:
            await bot.delete_messages(chat_id, ids[i : i + 100])
        except BadRequest:
            pass
    ui_clear(chat_id, user_id)
    PANELS.pop(ui_key(chat_id, user_id, "panel"), None)
    LAST_MSG.pop(ui_key(chat_id, user_id, "last"), None)
    context.user_data["nav"] = ["menu"]
    context.user_data["at_screen"] = True
    store, config = get_store(context), get_config(context)
    await ensure_keyboard(update)
    await reply_panel(
        update,
        menu_text(user_id, store, config),
        reply_markup=main_menu_markup(user_id, store, config),
        parse_mode="Markdown",
    )


@requires_auth
async def cmd_cleanup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store(context)
    n = store.delete_empty_conversations(update.effective_user.id)
    push_screen(context, None)
    text = f"🧹 已清理 {n} 个空对话。" if n else "✅ 没有需要清理的空对话。"
    await reply_panel(update, text, reply_markup=keyboard([[("📜 对话列表", "list:0")]]))


@requires_auth
async def cmd_model(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = get_config(context)
    push_screen(context, "model")
    await reply_panel(update,
        model_text(config),
        reply_markup=model_markup(config),
        parse_mode="Markdown",
    )


@requires_auth
async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    push_screen(context, None)
    cleared = []
    if context.user_data.pop("renaming", None):
        cleared.append("重命名")
    if context.user_data.pop("managing", None):
        cleared.append("授权添加")
    await reply_panel(update,
        f"已取消：{'、'.join(cleared)}" if cleared else "没有需要取消的操作。"
    )


# ---------- 回调按钮 ----------

@requires_auth
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    store, config = get_store(context), get_config(context)
    user_id = query.from_user.id
    parts = (query.data or "").split(":")
    action = parts[0]
    arg = parts[1] if len(parts) > 1 else ""

    if action in {"users", "uadd", "udel", "askrevoke", "revoke"} and not config.is_owner(user_id):
        await show(query, "⛔ 只有主人可以管理用户。")
        return

    push_screen(context, screen_for_callback(parts))

    if action == "menu":
        await show(
            query,
            menu_text(user_id, store, config),
            main_menu_markup(user_id, store, config),
            parse_mode="Markdown",
        )
    elif action == "list":
        try:
            page = int(arg)
        except ValueError:
            page = 0
        await show(query, list_text(user_id, store, page), list_markup(user_id, store, page), parse_mode="Markdown")
    elif action == "new":
        conv_id = store.start_new_conversation(user_id)
        await show(
            query,
            f"✅ 已开启新对话（ID: {conv_id}）。直接发送消息开始聊天。",
            keyboard([[("📜 对话列表", "list:0"), ("🏠 主菜单", "menu")]]),
        )
    elif action == "cleanup":
        n = store.delete_empty_conversations(user_id)
        await show(
            query,
            f"🧹 已清理 {n} 个空对话。" if n else "✅ 没有需要清理的空对话。",
            list_markup(user_id, store),
        )
    elif action == "open":
        try:
            conv_id = int(arg)
        except ValueError:
            conv_id = 0
        conv = store.get_conversation(user_id, conv_id)
        if not conv:
            await show(query, "⚠️ 这个对话不存在或已被删除。", list_markup(user_id, store))
            return
        store.set_active(user_id, conv_id)
        text, page, total = history_parts(store, user_id, conv_id, 0)
        await show(query, text, history_markup(conv_id, page, total), parse_mode="Markdown")
    elif action == "hist":
        try:
            conv_id = int(arg)
            page = int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            conv_id, page = 0, 0
        text, page, total = history_parts(store, user_id, conv_id, page)
        await show(query, text, history_markup(conv_id, page, total), parse_mode="Markdown")
    elif action == "chat":
        try:
            conv_id = int(arg)
        except ValueError:
            conv_id = 0
        conv = store.get_conversation(user_id, conv_id)
        if not conv:
            await show(query, "⚠️ 这个对话不存在或已被删除。", list_markup(user_id, store))
            return
        store.set_active(user_id, conv_id)
        await show(
            query,
            f"💬 已切换到对话「{conv['title']}」。\n\n直接发送消息即可继续聊天，AI 会记住之前的对话内容。",
            keyboard([[("📜 查看记录", f"hist:{conv_id}:0"), ("📜 对话列表", "list:0")], [("🏠 主菜单", "menu")]]),
        )
    elif action == "rename":
        try:
            conv_id = int(arg)
        except ValueError:
            conv_id = store.ensure_active(user_id)
        store.set_active(user_id, conv_id)
        context.user_data["renaming"] = conv_id
        await show(query, "请发送新的对话标题（发送 /cancel 取消）：", keyboard([[("❌ 取消", "menu")]]))
    elif action == "clear":
        try:
            conv_id = int(arg)
        except ValueError:
            conv_id = store.ensure_active(user_id)
        store.clear_messages(user_id, conv_id)
        await show(query, "🧹 该对话的消息记录已清空。", keyboard([[("📜 对话列表", "list:0"), ("🏠 主菜单", "menu")]]))
    elif action == "askdel":
        await show(
            query,
            "🗑 确定删除这个对话及其全部消息吗？此操作不可恢复。",
            keyboard([[("✅ 确认删除", f"del:{arg}"), ("❌ 取消", "list:0")]]),
        )
    elif action == "del":
        try:
            conv_id = int(arg)
        except ValueError:
            conv_id = 0
        store.delete_conversation(user_id, conv_id)
        # 不调用 ensure_active：否则会立刻新建一个空对话，看起来像"删不掉"
        await show(query, "🗑 对话已删除。", list_markup(user_id, store))
    elif action == "model":
        if not arg:
            await show(query, model_text(config), model_markup(config), parse_mode="Markdown")
            return
        try:
            idx = int(arg)
            name = config.models[idx]
        except (ValueError, IndexError):
            name = ""
        if not name:
            await show(query, "⚠️ 未知模型。", main_menu_markup(user_id, store, config))
            return
        store.set_model(user_id, name)
        await show(
            query,
            f"✅ 已切换模型为 `{name}`。",
            main_menu_markup(user_id, store, config),
            parse_mode="Markdown",
        )
    elif action == "users":
        await show(query, users_text(config, store), users_markup(), parse_mode="Markdown")
    elif action == "uadd":
        context.user_data["managing"] = "add"
        await show(
            query,
            "请发送要授权的 Telegram ID，多个用空格或逗号分隔。\n"
            "单个 ID 时可附带备注，例如：`12345678 张三`\n\n"
            "发送 /cancel 取消。",
            keyboard([[("❌ 取消", "users")]]),
            parse_mode="Markdown",
        )
    elif action == "udel":
        await show(query, "🗑 点击要撤销的用户：", revoke_markup(store))
    elif action == "askrevoke":
        await show(
            query,
            f"🗑 确定撤销 `{arg}` 的使用权吗？",
            keyboard([[("✅ 确认撤销", f"revoke:{arg}"), ("❌ 取消", "udel")]]),
            parse_mode="Markdown",
        )
    elif action == "revoke":
        try:
            target = int(arg)
        except ValueError:
            target = 0
        if config.is_owner(target):
            await show(query, "⛔ 主人不能被撤销。", users_markup())
            return
        store.revoke(target)
        await show(
            query,
            f"✅ 已撤销 `{target}` 的使用权。",
            revoke_markup(store),
            parse_mode="Markdown",
        )
    elif action == "help":
        await show(query, HELP_TEXT, keyboard([[("🏠 主菜单", "menu")]]), parse_mode="Markdown")
    else:
        await show(query, "未识别的操作。", main_menu_markup(user_id, store, config))


# ---------- 普通消息 ----------

async def send_answer(text: str, reply: Callable[[str], Awaitable]) -> None:
    for chunk in split_text(text):
        try:
            await reply(chunk, parse_mode="Markdown")
        except BadRequest:
            await reply(chunk)


@requires_auth
async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return
    user_id = update.effective_user.id
    store, config, client = get_store(context), get_config(context), get_client(context)
    text = update.message.text

    # 常驻键盘按钮：只作用于机器人信息界面，不碰 AI 回答
    if text.strip() in {BACK_LABEL, HOME_LABEL}:
        context.user_data.pop("managing", None)
        context.user_data.pop("renaming", None)
        await go_back(update, context, home=(text.strip() == HOME_LABEL))
        return

    if context.user_data.get("managing") == "add":
        push_screen(context, None)
        context.user_data.pop("managing", None)
        if not config.is_owner(user_id):
            await reply_panel(update, "⛔ 只有主人可以授权用户。")
            return
        ids = re.findall(r"\d{5,}", text)
        if not ids:
            await reply_panel(update,
                "⚠️ 没识别到有效的 Telegram ID（至少 5 位数字）。请重新发送，或 /cancel 取消。"
            )
            context.user_data["managing"] = "add"
            return
        note = ""
        parts = text.split()
        if len(ids) == 1 and len(parts) > 1:
            note = " ".join(part for part in parts if part != ids[0])
        added, skipped = [], []
        for raw in ids:
            target = int(raw)
            if config.is_owner(target):
                skipped.append(f"{target}（主人）")
                continue
            store.authorize(target, user_id, note if len(ids) == 1 else "")
            added.append(str(target))
        lines = []
        if added:
            lines.append("✅ 已授权：" + "、".join(added))
        if skipped:
            lines.append("⏭ 跳过：" + "、".join(skipped))
        lines.append("")
        lines.append("继续发送 ID 可添加更多，或点击下方查看列表。")
        await reply_panel(update,
            "\n".join(lines),
            reply_markup=keyboard([[("👥 用户管理", "users")]]),
        )
        return

    renaming = context.user_data.pop("renaming", None)
    if renaming:
        push_screen(context, None)
        store.rename_conversation(user_id, renaming, text)
        await reply_panel(update, f"✏️ 已重命名为「{text.strip()[:60]}」")
        return

    conv_id = store.ensure_active(user_id)
    conv = store.get_conversation(user_id, conv_id)
    if conv and conv["title"] == "新对话":
        store.rename_conversation(user_id, conv_id, make_title(text))

    store.add_message(conv_id, "user", text)
    await update.effective_chat.send_action(ChatAction.TYPING)

    history = store.get_messages(conv_id, config.max_history)
    messages = [{"role": "system", "content": config.system_prompt}] + [
        {"role": item["role"], "content": item["content"]} for item in history
    ]
    model = store.get_model(user_id, config.deepseek_model)

    try:
        answer = await client.chat(messages, model=model)
    except DeepSeekError as exc:
        answer = f"⚠️ {exc}"

    store.add_message(conv_id, "assistant", answer)
    await send_answer(answer, update.message.reply_text)
    context.user_data["at_screen"] = False  # AI 回答不入导航栈


async def on_shutdown(application: Application) -> None:
    await application.bot_data["deepseek"].close()


def main() -> None:
    global _STORE
    config = Config.load()
    if not config.ready:
        missing = []
        if not config.telegram_token:
            missing.append("TELEGRAM_BOT_TOKEN")
        if not config.deepseek_api_key:
            missing.append("DEEPSEEK_API_KEY")
        if not config.owner_ids:
            missing.append("OWNER_IDS（或旧版 OWNER_ID）")
        print(
            "缺少必要配置：" + "、".join(missing) + "。请把 .env.example 复制为 .env 并填写。",
            file=sys.stderr,
        )
        raise SystemExit(1)

    store = Store(config.db_path)
    _STORE = store  # 面板 ID 持久化，重启后仍能删掉旧面板
    client = DeepSeekClient(config)

    application = (
        ApplicationBuilder()
        .token(config.telegram_token)
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )
    application.bot_data.update({"store": store, "deepseek": client, "config": config})

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("myid", cmd_myid))
    application.add_handler(CommandHandler("users", cmd_users))
    application.add_handler(CommandHandler("new", cmd_new))
    application.add_handler(CommandHandler("list", cmd_list))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("rename", cmd_rename))
    application.add_handler(CommandHandler("clear", cmd_clear))
    application.add_handler(CommandHandler("delete", cmd_delete))
    application.add_handler(CommandHandler("cleanup", cmd_cleanup))
    application.add_handler(CommandHandler("clean", cmd_clean))
    application.add_handler(CommandHandler("model", cmd_model))
    application.add_handler(CommandHandler("cancel", cmd_cancel))
    application.add_handler(CallbackQueryHandler(on_callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))

    logger.info("Bot 启动中... 数据库：%s", config.db_path)
    application.run_polling(allowed_updates=["message", "callback_query"], drop_pending_updates=True)


if __name__ == "__main__":
    main()
