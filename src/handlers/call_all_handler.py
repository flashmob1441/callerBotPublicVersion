import asyncio
import logging
import random

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import Message, ReplyParameters
from pyrogram import Client

from utils.get_chat_members import get_chat_members
from utils.throttle import allow
from utils.variables import EMOJI_LIST

logger = logging.getLogger(__name__)

router = Router(name=__name__)

CHUNK_SIZE = 5
PAUSE_SECONDS = 0.5
ALL_COOLDOWN = 30  # seconds per chat


async def send_mentions(
    message: Message, user_ids: list[int], reply_to_message_id: int | None = None
) -> None:
    mentions = [
        f"[{random.choice(EMOJI_LIST)}](tg://user?id={user_id})" for user_id in user_ids
    ]
    reply = (
        ReplyParameters(
            message_id=reply_to_message_id, allow_sending_without_reply=True
        )
        if reply_to_message_id
        else None
    )

    for i in range(0, len(mentions), CHUNK_SIZE):
        text = "".join(mentions[i : i + CHUNK_SIZE])
        try:
            try:
                await message.answer(
                    text=text, parse_mode=ParseMode.MARKDOWN_V2, reply_parameters=reply
                )
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
                await message.answer(
                    text=text, parse_mode=ParseMode.MARKDOWN_V2, reply_parameters=reply
                )
        except TelegramAPIError:
            logger.exception("Failed to send mentions to chat %s", message.chat.id)
            return
        reply = None  # реплаим только первым чанком
        await asyncio.sleep(PAUSE_SECONDS)


@router.message(
    Command("all", "list", "team"), F.chat.type.in_({"group", "supergroup"})
)
async def call_all_handler(message: Message, pyro_client: Client) -> None:
    if not allow(("all", message.chat.id), ALL_COOLDOWN):
        return
    members_id = await get_chat_members(pyro_client, message.chat.id)
    await send_mentions(message, members_id)
