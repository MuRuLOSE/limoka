# На модуль распространяется лицензия "GNU General Public License v3.0
# https://github.com/all-licenses/GNU-General-Public-License-v3.0

# meta developer: @PyModule
# meta fhsdesc: tool, tools, channel, admintools, admin, admintool
from herokutl.errors import RPCError
from herokutl.extensions import html
from herokutl.helpers import add_surrogate
from herokutl.tl.types import Message

from .. import loader, utils


@loader.tds
class ChannelAdapterMod(loader.Module):
    """Модуль для добавления переходника в сообщения каналов"""
    strings = {"name": "ChannelAdapter"}

    async def client_ready(self, client, db):
        # Older versions used a loader-generated module name, which changes on reload.
        if self.get("adapters") is None:
            adapters = {}
            for owner in ("heroku.modules.channeladapter", f"heroku.modules.ChannelAdapterMod_{self.tg_id}", __name__):
                for key, value in db.get(owner, "adapters", {}).items():
                    if chat_id := self._channel_id(key):
                        adapters[chat_id] = value
            self.save_adapters(adapters)

    @staticmethod
    def _channel_id(value):
        if value.startswith("-100"):
            value = value[4:]
        if value.isdecimal() and len(value) <= 10 and int(value):
            return str(int(value))

    def get_adapters(self):
        """Получает адаптеры из базы данных"""
        return self.get("adapters", {})

    def save_adapters(self, adapters):
        """Сохраняет адаптеры в базу данных"""
        self.set("adapters", adapters)

    @loader.command()
    async def addadaptercmd(self, message: Message):
        """[CHANNEL ID] [Текст] - Добавить канал и переходник."""
        args = utils.get_args_raw(message).split(maxsplit=1)
        if not args or not (chat_id := self._channel_id(args[0])):
            await message.edit("<emoji document_id=6030563507299160824>❗️</emoji> <b>Укажите ID канала.</b>")
            return

        adapter_text = args[1].strip() if len(args) == 2 else ""
        try:
            suffix, _ = html.parse(adapter_text)
        except (ValueError, TypeError, AttributeError):
            suffix = ""
        if not suffix:
            await message.edit("<emoji document_id=6030563507299160824>❗️</emoji> <b>Укажите текст переходника.</b>")
            return

        adapters = self.get_adapters()
        adapters[chat_id] = adapter_text
        self.save_adapters(adapters)

        await message.edit(f"<emoji document_id=5774022692642492953>✅</emoji> <b>Переходник добавлен для канала:</b> <code>{chat_id}</code> - {adapter_text}")

    @loader.command()
    async def deladaptercmd(self, message: Message):
        """[CHANNEL ID] - Удалить переходник для канала."""
        chat_id = self._channel_id(utils.get_args_raw(message).strip())
        if not chat_id:
            await message.edit("<emoji document_id=6030563507299160824>❗️</emoji> <b>Укажите ID канала.</b>")
            return

        adapters = self.get_adapters()

        if chat_id not in adapters:
            await message.edit("<emoji document_id=5774077015388852135>❌</emoji> <b>Этот канал не найден в списке.</b>")
            return

        del adapters[chat_id]
        self.save_adapters(adapters)

        await message.edit(f"<emoji document_id=5774022692642492953>✅</emoji> <b>Переходник для канала <code>{chat_id}</code> удалён.</b>")

    @loader.command()
    async def listadapterscmd(self, message: Message):
        """- Показать список всех переходников."""
        adapters = self.get_adapters()
        if not adapters:
            await message.edit("<emoji document_id=5774077015388852135>❌</emoji> <b>Нет сохранённых переходников.</b>")
            return

        text = "<blockquote><emoji document_id=5253959125838090076>👁</emoji> <b>Список сохранённых переходников</b></blockquote>\n\n\n"
        for chat_id, adapter_text in adapters.items():
            text += f"<emoji document_id=6032924188828767321>➕</emoji> <b><code>{chat_id}</code>:</b> {adapter_text}\n\n"

        await utils.answer(message, text)

    @loader.command()
    async def clearadapterscmd(self, message: Message):
        """- Удалить все переходники."""
        adapters = self.get_adapters()
        if not adapters:
            await message.edit("<emoji document_id=5774077015388852135>❌</emoji> <b>Нет переходников для удаления.</b>")
            return

        self.save_adapters({})
        await message.edit("<emoji document_id=5774022692642492953>✅</emoji> <b>Все адаптеры были удалены.</b>")

    @loader.watcher("only_messages", "out", "only_channels", "no_forwards", "no_inline", "no_stickers")
    async def watcher(self, message: Message):
        """Автоматически добавляет переходник в сообщения каналов"""
        if not message.out or not message.is_channel or message.is_group:
            return
        text = message.raw_text or ""
        if text.lstrip().startswith(tuple(self.get_prefixes())):
            return
        if not text and not (message.photo or message.document):
            return

        adapter = self.get_adapters().get(self._channel_id(str(message.chat_id)))
        if not adapter:
            return
        try:
            suffix, entities = html.parse(adapter)
        except (ValueError, TypeError, AttributeError):
            return
        if not suffix or text == suffix or text.endswith("\n\n" + suffix):
            return
        prefix = text + "\n\n" if text else ""
        if entities:
            utils.relocate_entities(entities, len(add_surrogate(prefix)))
        try:
            await message.edit(
                prefix + suffix,
                parse_mode=lambda t: (t, [*(message.entities or ()), *entities]),
            )
        except RPCError as e:
            await self.client.send_message("me", f"<emoji document_id=6030563507299160824>❗️</emoji> <b>Ошибка в ChannelAdapter:</b>\n<code>{utils.escape_html(e)}</code>")
