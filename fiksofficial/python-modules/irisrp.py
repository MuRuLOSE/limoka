# На модуль распространяется лицензия "GNU General Public License v3.0"
# https://github.com/all-licenses/GNU-General-Public-License-v3.0

# meta developer: @PyModule
# meta fhsdesc: fun, rp, rpgame
# requires: toml
import io
import re

import toml
from herokutl.errors import RPCError
from herokutl.tl.types import MessageEntityCustomEmoji, User
from herokutl.utils import get_display_name

from .. import loader, utils


_STYLES = {
    "bold": "b",
    "italic": "i",
    "underlined": "u",
    "strikethrough": "s",
    "spoiler": "tg-spoiler",
}
_MAX_BACKUP_SIZE = 1024 * 1024


def _command_name(text):
    return " ".join(text.casefold().split())


def _decorate(text, decoration):
    tag = _STYLES.get(decoration.partition(" ")[0])
    text = utils.escape_html(text)
    return f"<{tag}>{text}</{tag}>" if tag else text


def _emoji_html(emoji):
    # Preserve Telegram custom emoji from earlier backups, but not arbitrary HTML.
    match = re.fullmatch(
        r'<(tg-emoji|emoji) (?:emoji-id|document_id)="?([0-9]{1,19})"?>([^<>]+)</\1>', emoji
    )
    if match and 0 < int(match[2]) < 2**63:
        return f'<tg-emoji emoji-id="{match[2]}">{match[3]}</tg-emoji>'
    return utils.escape_html(emoji)


def _mention(entity):
    name = utils.escape_html(getattr(entity, "first_name", None) or get_display_name(entity) or entity.id)
    if isinstance(entity, User):
        return f'<a href="tg://user?id={entity.id}">{name}</a>'
    return name


# noinspection PyCallingNonCallable
@loader.tds
class IrisRP(loader.Module):
    """РП команды как в боте Ирис."""

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "action_decoration",
                'normal | без стилей',
                lambda: "Декорация для действия РП-команды",
                validator=loader.validators.Choice(
                    [
                        "normal | без стилей",
                        "bold | полужирный",
                        "italic | курсив",
                        "underlined | подчёркнутый",
                        "strikethrough | зачёркнутый",
                        "spoiler | скрытый",
                    ]
                ),
            ),

            loader.ConfigValue(
                "replica_decoration",
                'normal | без стилей',
                lambda: "Декорация для реплики РП-команды",
                validator=loader.validators.Choice(
                    [
                        "normal | без стилей",
                        "bold | полужирный",
                        "italic | курсив",
                        "underlined | подчёркнутый",
                        "strikethrough | зачёркнутый",
                        "spoiler | скрытый",
                    ]
                ),
            ),

            loader.ConfigValue(
                "speech_bubble",
                '💬',
                lambda: "Эмодзи речевого пузыря для «с репликой»",
                validator=loader.validators.String()
            )
        )

    strings = {'name': 'IrisRP'}

    async def client_ready(self, client, db):
        if db.get("RPMod", "status") is None:
            db.set("RPMod", "status", 1)

        commands = db.get("RPMod", "nrpcommands")
        if commands is None:
            old = db.get("RPMod", "rpcomands", {})
            emoji = db.get("RPMod", "rpemoji", {})
            commands = {_command_name(k): [v, emoji.get(k, "")] for k, v in old.items()}
            db.set("RPMod", "nrpcommands", commands)
        elif any(key != _command_name(key) for key in commands):
            commands = {_command_name(key): value for key, value in commands.items()}
            db.set("RPMod", "nrpcommands", commands)
        self._commands = commands

        access = db.get("RPMod", "useraccept")
        if not access or isinstance(access, list):
            db.set("RPMod", "useraccept", {"chats": [], "users": access or []})

    def _save_commands(self):
        self.db.set("RPMod", "nrpcommands", self._commands)

    async def addrpcmd(self, message):
        """[команда (1-3 слова)] / [действие] / (эмодзи) - Создать РП команду."""
        args = utils.get_args_raw(message).strip()
        if not args:
            return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Вы не указали никаких данных.</b>")

        parts = [part.strip() for part in args.split("/", maxsplit=2)]
        if len(parts) < 2:
            return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Неверный формат. Используйте: команда / действие / эмодзи</b>")

        key = _command_name(parts[0])
        if not 1 <= len(key.split()) <= 3:
            return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Команда должна содержать от 1 до 3 слов.</b>")
        if not parts[1]:
            return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Вы не указали действие команды.</b>")
        if key == "all":
            return await utils.answer(message, '<emoji document_id=5774077015388852135>❌</emoji> <b>РП-команды не могут называться "all"</b>')

        emoji = ""
        if len(parts) == 3:
            emoji = parts[2]
            if not emoji:
                return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Вы не указали эмодзи.</b>")
            for entity, glyph in message.get_entities_text(MessageEntityCustomEmoji):
                if glyph == emoji:
                    emoji = f'<tg-emoji emoji-id="{entity.document_id}">{utils.escape_html(glyph)}</tg-emoji>'
                    break

        self._commands[key] = [parts[1], emoji]
        self._save_commands()
        response = f"<emoji document_id=5774022692642492953>✅</emoji> <b>Команда <code>{utils.escape_html(key)}</code> успешно добавлена"
        if emoji:
            response += f" с эмодзи {_emoji_html(emoji)}"
        await utils.answer(message, response + ".</b>")

    async def delrpcmd(self, message):
        """[команда / all] - Удалить РП команду."""
        key = _command_name(utils.get_args_raw(message))
        if key == "all":
            self._commands.clear()
            response = "<emoji document_id=5774022692642492953>✅</emoji> <b>Все РП команды успешно очищены.</b>"
        elif not key:
            return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Вы не указали команду для удаления.</b>")
        elif key not in self._commands:
            return await utils.answer(message, f"<emoji document_id=5774077015388852135>❌</emoji> <b>Команда <code>{utils.escape_html(key)}</code> не найдена.</b>")
        else:
            del self._commands[key]
            response = f"<emoji document_id=5774022692642492953>✅</emoji> <b>Команда <code>{utils.escape_html(key)}</code> успешно удалена.</b>"
        self._save_commands()
        await utils.answer(message, response)

    async def rptogglecmd(self, message):
        """- Включить/Выключить РП команды."""
        if self.db.get("RPMod", "status") == 1:
            self.db.set("RPMod", "status", 2)
            await utils.answer(message, "<emoji document_id=5253959125838090076>👁</emoji> <b>РП команды теперь выключены.</b>")
        else:
            self.db.set("RPMod", "status", 1)
            await utils.answer(message, "<emoji document_id=5253959125838090076>👁</emoji> <b>РП команды теперь включены.</b>")

    async def rplistcmd(self, message):
        """- Список всех ваших команд."""
        lines = [f"<emoji document_id=5253959125838090076>👁</emoji> <b>У вас {len(self._commands)} команд.</b>"]
        for key, (action, emoji) in self._commands.items():
            suffix = f" | {_emoji_html(emoji)}" if emoji else ""
            lines.append(f"•   <b><code>{utils.escape_html(key)}</code> - {utils.escape_html(action)}</b>{suffix}")
        await utils.answer(message, "\n".join(lines))

    async def rpbackcmd(self, message):
        """(all) - Сохранить или загрузить список РП команд. All используется для замены всех команд."""
        reply = await message.get_reply_message()
        if not reply:
            if not self._commands:
                return await self.rplistcmd(message)
            try:
                data = toml.dumps(self._commands).encode("utf-8")
                if len(data) > _MAX_BACKUP_SIZE:
                    return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Размер бэкапа превышает 1 МБ.</b>")
                backup = io.BytesIO(data)
                backup.name = f"IrisRP_{self.tg_id}.toml"
                await message.client.send_file(message.peer_id, backup)
            except (RPCError, OSError, ValueError) as e:
                return await utils.answer(message, f"<emoji document_id=5774077015388852135>❌</emoji> <b>Ошибка при создании бэкапа:</b>\n<code>{utils.escape_html(e)}</code>")
            if message.out:
                await message.delete()
            return

        if not reply.document:
            return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>В ответе нет файла.</b>")
        if reply.document.size > _MAX_BACKUP_SIZE:
            return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Размер бэкапа превышает 1 МБ.</b>")
        try:
            raw = await reply.download_media(bytes)
        except (RPCError, OSError, ValueError) as e:
            return await utils.answer(message, f"<emoji document_id=5774077015388852135>❌</emoji> <b>Ошибка при загрузке бэкапа:</b>\n<code>{utils.escape_html(e)}</code>")
        try:
            data = toml.loads(raw.decode("utf-8-sig")) if raw else None
        except (ValueError, IndexError, RecursionError):
            data = None
        if not data:
            return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Файл поврежден или не является бэкапом.</b>")

        commands = {}
        for name, value in data.items():
            key = _command_name(name)
            if (
                not 1 <= len(key.split()) <= 3 or key == "all" or key in commands
                or not isinstance(value, list) or len(value) != 2
                or not all(isinstance(item, str) for item in value) or not value[0].strip()
            ):
                return await utils.answer(message, "<emoji document_id=5774077015388852135>❌</emoji> <b>Неверный формат бэкапа.</b>")
            commands[key] = value

        if utils.get_args_raw(message).strip().casefold() == "all":
            self._commands = commands
            response = "<emoji document_id=5774022692642492953>✅</emoji> <b>РП команды успешно заменены из бэкапа.</b>"
        else:
            self._commands.update(commands)
            response = "<emoji document_id=5774022692642492953>✅</emoji> <b>РП команды успешно добавлены из бэкапа.</b>"
        self._save_commands()
        await utils.answer(message, response)

    async def _list_access(self, message):
        access = self.db.get("RPMod", "useraccept")
        if not access["chats"] and not access["users"]:
            return await utils.answer(message, "<emoji document_id=6028435952299413210>ℹ</emoji> <b>Нет ни пользователей, ни чатов с доступом к РП-командам</b>")
        lines = ["<b><emoji document_id=5253959125838090076>👁</emoji> Список доступов к РП командам:</b>"]
        for kind, heading, empty in (
            ("chats", "<emoji document_id=6037421444789440735>💬</emoji> <b>Чаты с доступом:</b>", "Нет чатов с доступом"),
            ("users", "<emoji document_id=6035084557378654059>👤</emoji> <b>Пользователи с доступом:</b>", "Нет пользователей с доступом"),
        ):
            lines.append("")
            if not access[kind]:
                lines.append(f"<emoji document_id=6028435952299413210>ℹ</emoji> <b>{empty}</b>")
                continue
            lines.append(heading)
            for target_id in access[kind]:
                try:
                    entity = await message.client.get_entity(int(target_id))
                    name = utils.escape_html(get_display_name(entity))
                    lines.append(f"• <b>{name}</b> (<code>{target_id}</code>)")
                except (RPCError, ValueError, TypeError):
                    lines.append(f"• <code>{utils.escape_html(target_id)}</code>")
        await utils.answer(message, "\n".join(lines))

    async def rpacmd(self, message):
        """(ID/Reply) - Разрешить или запретить доступ к РП командам. Для подробностей напишите .rpa"""
        args = utils.get_args_raw(message).strip().lower()
        if args in ("-l", "л", "list", "список"):
            return await self._list_access(message)
        try:
            if re.fullmatch(r"-?[1-9][0-9]{0,12}", args):
                entity = await message.client.get_entity(int(args))
            elif not args and message.is_reply:
                reply = await message.get_reply_message()
                entity = await reply.get_sender() if reply else None
            elif not args and message.is_group:
                entity = await message.get_chat()
            else:
                entity = None
        except (ValueError, TypeError, RPCError) as e:
            return await utils.answer(message, f"<emoji document_id=5774077015388852135>❌</emoji> <b>Ошибка:</b> {utils.escape_html(e)}")

        if not entity:
            return await utils.answer(
                message,
                "<blockquote><emoji document_id=6028435952299413210>ℹ</emoji> <b>Используйте:</b></blockquote>\n"
                "<code>.rpa</code> <b>в чате - для управления доступом чата.</b>\n"
                "<code>.rpa [ID]</code> <b>- для управления по ID.</b>\n"
                "<code>.rpa</code> <b>в ответ на сообщение - для управления пользователем.</b>\n"
                "<code>.rpa -l</code> <b>- чтобы показать список доступов.</b>"
            )

        access = self.db.get("RPMod", "useraccept")
        is_user = isinstance(entity, User)
        ids = access["users" if is_user else "chats"]
        marked_id = utils.get_entity_id(entity)
        # Older versions used unmarked chat IDs.
        if marked_id in ids or entity.id in ids:
            ids[:] = [i for i in ids if i not in (marked_id, entity.id)]
            status = "отключен"
        else:
            ids.append(marked_id)
            status = "включен"
        self.db.set("RPMod", "useraccept", access)
        kind = "пользователя" if is_user else "чата"
        name = utils.escape_html(get_display_name(entity) or marked_id)
        await utils.answer(message, f"<emoji document_id=5774022692642492953>✅</emoji> <b>Доступ к РП-командам {status} для {kind} {name}</b>")

    @loader.watcher("only_messages", "no_forwards", "no_inline")
    async def watcher(self, message):
        if not self._commands or not message.raw_text or self.db.get("RPMod", "status") != 1:
            return
        lines = message.raw_text.splitlines()
        words = lines[0].split()
        for count in range(min(3, len(words)), 0, -1):
            key = " ".join(words[:count]).casefold()
            if key in self._commands:
                action, emoji = self._commands[key]
                break
        else:
            return

        if message.sender_id != self.tg_id:
            access = self.db.get("RPMod", "useraccept")
            if message.sender_id not in access["users"] and not (
                message.chat_id < 0 and (
                    message.chat_id in access["chats"] or utils.get_chat_id(message) in access["chats"]
                )
            ):
                return

        target = None
        if len(words) > count and re.fullmatch(r"@(?:[A-Za-z][A-Za-z0-9_]{0,31}|[0-9]{1,12})", words[-1]):
            mention = words[-1][1:]
            try:
                target = await message.client.get_entity(int(mention) if mention.isdecimal() else words[-1])
            except (ValueError, TypeError, RPCError):
                if not message.is_reply:
                    return
            else:
                words.pop()
        if not target and message.is_reply:
            reply = await message.get_reply_message()
            target = await reply.get_sender() if reply else None
        if not target:
            return
        sender = await message.get_sender()
        if not sender:
            return

        prefix = f"{_emoji_html(emoji)} | " if emoji else ""
        action = _decorate(action, self.config["action_decoration"])
        result = f"{prefix}{_mention(sender)} {action} {_mention(target)}"
        if len(words) > count:
            result += " " + utils.escape_html(" ".join(words[count:]))
        if len(lines) > 1:
            replica = _decorate("\n".join(lines[1:]), self.config["replica_decoration"])
            bubble = _emoji_html(self.config["speech_bubble"])
            result += f"\n{bubble} <b>С репликой:</b> {replica}"
        await utils.answer(message, result)
