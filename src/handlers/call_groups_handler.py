import html
import logging
import re

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery,
    EphemeralMessageParameters,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyParameters,
)
from pyrogram import Client

from handlers.call_all_handler import send_mentions
from utils import storage
from utils.get_chat_members import get_chat_members, get_chat_users
from utils.throttle import allow

logger = logging.getLogger(__name__)

router = Router(name=__name__)
router.message.filter(F.chat.type.in_({"group", "supergroup"}))

NAME_RE = re.compile(r"[a-z0-9_-]{1,32}")
DEFAULT_EMOJI = "👥"
MAX_EMOJI = 8
CALL_COOLDOWN = 30  # seconds per (chat, group)
PAGE_SIZE = 20
ERR_ADMIN = "Только админы чата"


class GrpCb(CallbackData, prefix="grp"):
    # Действия: t - вступить/выйти, c - закрытая, m - состав, tm - участник в составе,
    # pb - public/closed, d/dd - удаление (спросить/подтвердить), b - к списку,
    # x - закрыть панель, pg - пинг из /call.
    a: str
    n: str = ""
    u: int = 0
    p: int = 0


def _cb(a: str, n: str = "", u: int = 0, p: int = 0) -> str:
    return GrpCb(a=a, n=n, u=u, p=p).pack()


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


async def _is_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    member = await bot.get_chat_member(chat_id, user_id)
    return member.status in (ChatMemberStatus.CREATOR, ChatMemberStatus.ADMINISTRATOR)


async def _say(
    bot: Bot,
    chat_id: int,
    user_id: int,
    text: str,
    kb: InlineKeyboardMarkup | None = None,
) -> None:
    """Эфемерное сообщение: видно только user_id."""
    await bot.send_message(
        chat_id,
        text,
        reply_markup=kb,
        ephemeral_message_parameters=EphemeralMessageParameters(
            receiver_user_id=user_id
        ),
    )


async def _edit_panel(
    bot: Bot, callback: CallbackQuery, text: str, kb: InlineKeyboardMarkup
) -> None:
    """Правит эфемерную панель, из которой пришёл callback."""
    await bot.edit_ephemeral_message_text(
        chat_id=callback.message.chat.id,
        receiver_user_id=callback.from_user.id,
        ephemeral_message_id=callback.message.ephemeral_message_id,
        text=text,
        reply_markup=kb,
    )


def _groups_view(
    chat_id: int, user_id: int, is_admin: bool, confirm: str | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    groups = storage.get_groups(chat_id)
    if not groups:
        text = "Групп пока нет. Админ: /newgroup name 🎮"
        return text, InlineKeyboardMarkup(
            inline_keyboard=[[_btn("✖️ Закрыть", _cb("x"))]]
        )
    mine = storage.get_user_groups(chat_id, user_id)
    lines, rows = [], []
    for name, emoji, public, count in groups:
        lines.append(
            f"{html.escape(emoji)} {name} ({count}) {'🔓' if public else '🔒'}"
        )
        if public:
            joined = name in mine
            rows.append([_btn(f"{'✅' if joined else '➕'} {name}", _cb("t", name))])
        else:
            rows.append([_btn(f"🔒 {name}", _cb("c", name))])
        if is_admin:
            rows.append(
                [
                    _btn("👥 Состав", _cb("m", name)),
                    _btn("🔓" if public else "🔒", _cb("pb", name)),
                    _btn(
                        "❓ Точно удалить?" if name == confirm else "🗑",
                        _cb("dd" if name == confirm else "d", name),
                    ),
                ]
            )
    rows.append([_btn("✖️ Закрыть", _cb("x"))])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _roster_view(
    pyro_client: Client, chat_id: int, name: str, page: int
) -> tuple[str, InlineKeyboardMarkup]:
    emoji, _ = storage.get_group(chat_id, name) or (DEFAULT_EMOJI, True)
    users = sorted(
        await get_chat_users(pyro_client, chat_id), key=lambda x: x[1].lower()
    )
    pages = max(1, -(-len(users) // PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    members = set(storage.get_members(chat_id, name))
    rows = [
        [
            _btn(
                f"{'✅' if uid in members else '➕'} {first_name}",
                _cb("tm", name, uid, page),
            )
        ]
        for uid, first_name in users[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    ]
    nav = []
    if page > 0:
        nav.append(_btn("◀️", _cb("m", name, p=page - 1)))
    if page < pages - 1:
        nav.append(_btn("▶️", _cb("m", name, p=page + 1)))
    if nav:
        rows.append(nav)
    rows.append([_btn("⬅️ Назад", _cb("b"))])
    text = (
        f"{html.escape(emoji)} <b>{name}</b>: состав ({len(members)}), "
        f"стр. {page + 1}/{pages}"
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def _ping(
    bot: Bot,
    pyro_client: Client,
    message: Message,
    name: str,
    text: str = "",
    reply_to: int | None = None,
) -> str | None:
    """Пингует группу. Возвращает текст ошибки для пользователя или None."""
    chat_id = message.chat.id
    group = storage.get_group(chat_id, name)
    if group is None:
        return f"Группы «{name}» нет"
    if not allow(("call", chat_id, name), CALL_COOLDOWN):
        return "Подожди немного"
    chat_members = set(await get_chat_members(pyro_client, chat_id))
    ids = [u for u in storage.get_members(chat_id, name) if u in chat_members]
    if not ids:
        return "В группе никого"
    header = f"{html.escape(group[0])} <b>{name}</b>"
    if text:
        header += f": {html.escape(text)}"
    # message.answer, а не bot.send_message: сохраняет топик форума, как send_mentions
    await message.answer(
        header,
        reply_parameters=ReplyParameters(
            message_id=reply_to, allow_sending_without_reply=True
        )
        if reply_to
        else None,
    )
    await send_mentions(message, ids)
    return None


@router.message(Command("newgroup"))
async def newgroup_handler(message: Message, command: CommandObject, bot: Bot) -> None:
    if message.from_user is None:
        return
    chat_id, uid = message.chat.id, message.from_user.id
    try:
        if not await _is_admin(bot, chat_id, uid):
            await _say(bot, chat_id, uid, ERR_ADMIN)
            return
        parts = (command.args or "").split()
        name = parts[0].lower() if parts else ""
        emoji = parts[1] if len(parts) > 1 else DEFAULT_EMOJI
        if not NAME_RE.fullmatch(name):
            err = "Имя: a-z, 0-9, _ и -, до 32 символов. Пример: /newgroup gamers 🎮"
        elif len(emoji) > MAX_EMOJI:
            err = f"Эмодзи не длиннее {MAX_EMOJI} символов"
        elif not storage.create_group(chat_id, name, emoji):
            err = f"Группа «{name}» уже есть"
        else:
            err = None
        await _say(
            bot,
            chat_id,
            uid,
            err
            or f"Группа {html.escape(emoji)} <b>{name}</b> создана. Панель: /groups",
        )
    except TelegramAPIError:
        logger.exception("newgroup failed in chat %s", chat_id)


@router.message(Command("groups"))
async def groups_handler(message: Message, bot: Bot) -> None:
    if message.from_user is None:
        return
    chat_id, uid = message.chat.id, message.from_user.id
    try:
        text, kb = _groups_view(chat_id, uid, await _is_admin(bot, chat_id, uid))
        await _say(bot, chat_id, uid, text, kb)
    except TelegramAPIError:
        logger.exception("groups failed in chat %s", chat_id)


@router.message(Command("call"))
async def call_handler(
    message: Message, command: CommandObject, bot: Bot, pyro_client: Client
) -> None:
    if message.from_user is None:
        return
    chat_id, uid = message.chat.id, message.from_user.id
    try:
        args = (command.args or "").split(maxsplit=1)
        if not args:
            groups = storage.get_groups(chat_id)
            if not groups:
                await _say(
                    bot, chat_id, uid, "Групп пока нет. Админ: /newgroup name 🎮"
                )
                return
            rows = [
                [_btn(f"{emoji} {name} ({count})", _cb("pg", name))]
                for name, emoji, _, count in groups
            ]
            rows.append([_btn("✖️ Закрыть", _cb("x"))])
            await _say(
                bot,
                chat_id,
                uid,
                "Кого позвать?",
                InlineKeyboardMarkup(inline_keyboard=rows),
            )
            return
        reply_to = (
            message.reply_to_message.message_id if message.reply_to_message else None
        )
        err = await _ping(
            bot,
            pyro_client,
            message,
            args[0].lower(),
            args[1] if len(args) > 1 else "",
            reply_to,
        )
        if err:
            await _say(bot, chat_id, uid, err)
    except TelegramAPIError:
        logger.exception("call failed in chat %s", chat_id)


@router.callback_query(GrpCb.filter())
async def grp_callback(
    callback: CallbackQuery,
    callback_data: GrpCb,
    bot: Bot,
    pyro_client: Client,
) -> None:
    msg = callback.message
    if not isinstance(msg, Message) or msg.ephemeral_message_id is None:
        await callback.answer("Панель устарела, вызови команду заново")
        return
    chat_id, uid = msg.chat.id, callback.from_user.id
    a, name = callback_data.a, callback_data.n
    notice: str | None = None
    try:
        if a == "x":
            await bot.delete_ephemeral_message(
                chat_id=chat_id,
                receiver_user_id=uid,
                ephemeral_message_id=msg.ephemeral_message_id,
            )
        elif a == "b":
            text, kb = _groups_view(chat_id, uid, await _is_admin(bot, chat_id, uid))
            await _edit_panel(bot, callback, text, kb)
        elif a == "c":
            notice = "Группа закрытая, состав задаёт админ"
        elif a == "pg":
            err = await _ping(bot, pyro_client, msg, name)
            if err:
                notice = err
            else:
                await bot.delete_ephemeral_message(
                    chat_id=chat_id,
                    receiver_user_id=uid,
                    ephemeral_message_id=msg.ephemeral_message_id,
                )
        elif a == "t":
            group = storage.get_group(chat_id, name)
            if group is None:
                notice = f"Группы «{name}» нет"
            elif not group[1]:
                notice = "Группа закрытая, состав задаёт админ"
            else:
                storage.toggle_member(chat_id, name, uid)
            if group is not None and group[1]:
                is_admin = await _is_admin(bot, chat_id, uid)
                await _edit_panel(bot, callback, *_groups_view(chat_id, uid, is_admin))
        else:
            # Остальные действия только для админов: проверяем заново.
            if not await _is_admin(bot, chat_id, uid):
                await callback.answer(ERR_ADMIN, show_alert=True)
                return
            if storage.get_group(chat_id, name) is None:
                notice = f"Группы «{name}» нет"
            elif a in ("m", "tm"):
                if a == "tm":
                    storage.toggle_member(chat_id, name, callback_data.u)
                text, kb = await _roster_view(
                    pyro_client, chat_id, name, callback_data.p
                )
                await _edit_panel(bot, callback, text, kb)
            else:
                confirm = None
                if a == "pb":
                    group = storage.get_group(chat_id, name)
                    storage.set_public(chat_id, name, not group[1])
                elif a == "d":
                    confirm = name
                elif a == "dd":
                    storage.delete_group(chat_id, name)
                await _edit_panel(
                    bot, callback, *_groups_view(chat_id, uid, True, confirm)
                )
    except TelegramAPIError:
        logger.exception("Group callback %s failed in chat %s", a, chat_id)
        notice = "Ошибка Telegram, попробуй ещё раз"
    await callback.answer(notice)


if __name__ == "__main__":
    # Лимит callback_data Telegram - 64 байта: "grp:" + a(2) + ":" + n(32) + ":" + u(13) + ":" + p(2)
    packed = _cb("dd", "a" * 32, 9_999_999_999_999, 99)
    assert len(packed.encode()) <= 64, len(packed.encode())
    assert NAME_RE.fullmatch("gamers") and not NAME_RE.fullmatch("Gamers")
    print("ok", len(packed))
