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
# meta fhsdesc: tool, tools, point, auto

from herokutl.helpers import add_surrogate, del_surrogate
from herokutl.tl import types

from .. import loader, utils


@loader.tds
class PointSentenceCaseMod(loader.Module):
    """Automatically capitalizes the first letter of each sentence and adds a period at the end of the message (if there isn't one)."""

    strings = {
        "name": "PointSentenceCase",
        "enabled": "<b>The module is activated ✅</b>",
        "disabled": "<b>The module is deactivated ❌</b>",
        "status": "Current status: {status}\nIgnore channels: {ignore_channels}\n\nUsage:\n<code>.pointcase on|off</code>\n<code>.pointcaseignore on|off</code>",
        "status_on": "✅ Enabled",
        "status_off": "❌ Off",
        "ignore_on": "✅ Ignoring channels",
        "ignore_off": "❌ Not ignoring channels",
    }

    strings_ru = {
        "_cls_doc": "Автоматически делает первую букву каждого предложения заглавной и добавляет точку в конце сообщения (если её нет).",
        "enabled": "<b>Модуль активирован ✅</b>",
        "disabled": "<b>Модуль деактивирован ❌</b>",
        "status": "Текущий статус: {status}\nИгнорировать каналы: {ignore_channels}\n\nИспользование:\n<code>.pointcase on|off</code>\n<code>.pointcaseignore on|off</code>",
        "status_on": "✅ Включен",
        "status_off": "❌ Выключен",
        "ignore_on": "✅ Каналы игнорируются",
        "ignore_off": "❌ Каналы не игнорируются",
    }

    async def client_ready(self, client, db):
        self.client = client
        self.db = db
        if self.db.get("PointSentenceCase", "enabled") is None:
            self.db.set("PointSentenceCase", "enabled", True)
        if self.db.get("PointSentenceCase", "ignore_channels") is None:
            self.db.set("PointSentenceCase", "ignore_channels", True)

    @loader.command(ru_doc="{on/off} — включает/выключает модуль")
    async def pointcase(self, message):
        """{on/off} - enables/disables the module"""
        args = utils.get_args_raw(message).strip().lower()

        if args == "on":
            self.db.set("PointSentenceCase", "enabled", True)
            await utils.answer(message, self.strings("enabled"))
        elif args == "off":
            self.db.set("PointSentenceCase", "enabled", False)
            await utils.answer(message, self.strings("disabled"))
        else:
            status = self.db.get("PointSentenceCase", "enabled", True)
            ignore = self.db.get("PointSentenceCase", "ignore_channels", True)
            await utils.answer(
                message,
                self.strings("status").format(
                    status=self.strings("status_on") if status else self.strings("status_off"),
                    ignore_channels=self.strings("ignore_on") if ignore else self.strings("ignore_off"),
                ),
            )

    @loader.command(ru_doc="{on/off} — включает/выключает игнорирование каналов")
    async def pointcaseignore(self, message):
        """{on/off} - enables/disables ignoring channels"""
        args = utils.get_args_raw(message).strip().lower()

        if args == "on":
            self.db.set("PointSentenceCase", "ignore_channels", True)
            await utils.answer(message, self.strings("ignore_on"))
        elif args == "off":
            self.db.set("PointSentenceCase", "ignore_channels", False)
            await utils.answer(message, self.strings("ignore_off"))
        else:
            ignore = self.db.get("PointSentenceCase", "ignore_channels", True)
            await utils.answer(
                message,
                self.strings("ignore_on") if ignore else self.strings("ignore_off"),
            )

    @loader.watcher("only_messages", "out", "no_forwards", "no_inline")
    async def watcher(self, message):
        if not message.out or not message.raw_text or not self.db.get("PointSentenceCase", "enabled", True):
            return
        if message.is_channel and not message.is_group and self.db.get("PointSentenceCase", "ignore_channels", True):
            return

        text = message.raw_text
        if text.lstrip().startswith(tuple(self.get_prefixes())):
            return

        # Telegram measures entity offsets in UTF-16 code units. Keep those spans intact.
        entities = message.entities
        source = add_surrogate(text) if entities else text
        protected = set()
        for entity in entities or ():
            if isinstance(entity, (
                types.MessageEntityCode, types.MessageEntityPre, types.MessageEntityUrl,
                types.MessageEntityEmail, types.MessageEntityMention, types.MessageEntityMentionName,
                types.MessageEntityHashtag, types.MessageEntityBotCommand, types.MessageEntityCashtag,
                types.MessageEntityPhone, types.MessageEntityCustomEmoji,
            )):
                protected.update(range(entity.offset, entity.offset + entity.length))

        result = list(source)
        capitalize_next = True
        for i, char in enumerate(source):
            if i in protected:
                capitalize_next = False
            elif char in ".!?…":
                capitalize_next = True
            elif capitalize_next and char.isalpha():
                upper = char.upper()
                if not entities or len(upper) == 1:
                    result[i] = upper
                capitalize_next = False
            elif char in ",:-#/":
                capitalize_next = False

        end = len(source.rstrip())
        if end and end - 1 not in protected and source[end - 1].isalnum() and len(text) < 4096:
            result.insert(end, ".")

        updated = "".join(result)
        if updated != source:
            await message.edit(
                del_surrogate(updated) if entities else updated,
                parse_mode=(lambda t: (t, entities.copy())) if entities else None,
            )