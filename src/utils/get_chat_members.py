from pyrogram import Client


async def get_chat_members(client: Client, chat_id: int) -> list[int]:
    return [
        m.user.id async for m in client.get_chat_members(chat_id) if not m.user.is_bot
    ]


async def get_chat_users(client: Client, chat_id: int) -> list[tuple[int, str]]:
    return [
        (m.user.id, m.user.first_name or "?")
        async for m in client.get_chat_members(chat_id)
        if not m.user.is_bot
    ]
