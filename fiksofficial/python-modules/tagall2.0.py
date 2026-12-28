#         ______     ___  ___          _       _      
#    ____ | ___ \    |  \/  |         | |     | |     
#   / __ \| |_/ /   _| .  . | ___   __| |_   _| | ___ 
#  / / _` |  __/ | | | |\/| |/ _ \ / _` | | | | |/ _ \
# | | (_| | |  | |_| | |  | | (_) | (_| | |_| | |  __/
#  \ \__,_\_|   \__, \_|  |_/\___/ \__,_|\__,_|_|\___|
#   \____/       __/ |                                
#               |___/                                  

# На модуль распространяется лицензия "GNU General Public License v3.0"
# https://github.com/all-licenses/GNU-General-Public-License-v3.0

# meta developer: @pymodule
# meta fhsdesc: tool, tools, admin, tag, alltag, tagall

from .. import loader, utils
from herokutl.tl.types import ChannelParticipantsAdmins, UserStatusOnline, Message
from herokutl.errors import RPCError
import asyncio
import logging

logger = logging.getLogger(__name__)

@loader.tds
class TagAllMod(loader.Module):
    """TagAll 2.0 — smart mention of chat participants: .tagall {all/admins/online/active} {text}"""

    strings = {
        "name": "TagAll 2.0",
        "done": "✅ <b>{}</b> users mentioned",
        "no_users": "⚠️ No users found matching this filter",
        "failed": "Could not complete mentions. Users already mentioned: {}.",
        "invalid_args": "❌ Invalid command format. Use: .tagall {all/admins/online/active} {text}",
    }

    strings_ru = {
        "_cls_doc": "TagAll 2.0 — умное упоминание участников чата: .tagall {all/admins/online/active} {текст}",
        "done": "✅ Упомянуто <b>{}</b> пользователей",
        "no_users": "⚠️ Не найдено пользователей по данному фильтру",
        "failed": "Не удалось завершить упоминания. Уже упомянуто: {}.",
        "invalid_args": "❌ Неверный формат команды. Используйте: .tagall {all/admins/online/active} {текст}",
    }

    async def client_ready(self, client, db):
        self.client = client

    @loader.command(ru_doc="Упомянуть участников: .tagall {all/admins/online/active} {текст}")
    async def tagallcmd(self, message: Message):
        """Mention members: .tagall {all/admins/online/active} {text}"""
        args = utils.get_args_raw(message).split(maxsplit=1)
        mode = args[0].lower() if args else None
        text = args[1] if len(args) > 1 else "Срочное собрание!"

        valid_modes = {"all", "admins", "online", "active"}

        if mode not in valid_modes:
            await utils.answer(message, self.strings["invalid_args"])
            return

        tagged = 0
        try:
            chat = await message.get_chat()
            users = await self._participants(chat, mode)
            if not users:
                return await utils.answer(message, self.strings["no_users"])

            title = utils.escape_html(text)
            for i in range(0, len(users), 5):
                batch = users[i:i + 5]
                mentions = " ".join(
                    f"<span class='tg-spoiler'><a href='tg://user?id={u.id}'>{utils.escape_html(u.first_name or 'User')}</a></span>"
                    for u in batch
                )
                await self.client.send_message(chat, f"<b>{title}</b>\n{mentions}", link_preview=False, parse_mode="html")
                tagged += len(batch)
                if tagged < len(users):
                    await asyncio.sleep(2)
        except (RPCError, ValueError, OSError):
            logger.exception("Could not complete mentions")
            return await utils.answer(message, self.strings["failed"].format(tagged))
        await utils.answer(message, self.strings["done"].format(tagged))

    async def _participants(self, chat, mode):
        if mode == "active":
            users = {}
            async for msg in self.client.iter_messages(chat, limit=50):
                if not msg.sender_id or msg.sender_id < 0 or msg.sender_id in users:
                    continue
                sender = await msg.get_sender()
                if sender and not sender.bot and not sender.deleted:
                    users[sender.id] = sender
            return list(users.values())

        admins = ChannelParticipantsAdmins() if mode == "admins" else None
        return [
            user async for user in self.client.iter_participants(chat, filter=admins)
            if not user.bot and not user.deleted
            and (mode != "online" or isinstance(user.status, UserStatusOnline))
        ]