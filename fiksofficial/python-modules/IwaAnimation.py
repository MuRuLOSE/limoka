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
# requires: toml

import asyncio
import io
import math
import re

import toml
from herokutl.errors import MessageNotModifiedError
from herokutl.tl.types import Message

from .. import loader, utils


@loader.tds
class IwaAnimation(loader.Module):
    """Frame-by-frame text animations loaded from .anim TOML files"""

    strings = {
        "name": "IwaAnimation",
        "err_no_reply":    "<b>{e} Reply to a .anim file.</b>",
        "err_not_anim":    "<b>{e} File must have .anim extension.</b>",
        "err_bad_format":  "<b>{e} Invalid animation format. Check name, cmd, time and frames.</b>",
        "err_no_frames":   "<b>{e} No frames found in the file.</b>",
        "err_size":        "<b>{e} The .anim file must not exceed 1 MiB.</b>",
        "err_not_found":   "<b>{e} Animation not found.</b>",
        "err_no_cmd":      "<b>{e} Specify a command name.</b>",
        "err_generic":     "<b>{e} Error:</b>\n\n{exc}",
        "ok_loaded":       "<b>{s} Loaded: {name}\nCommand: <code>{prefix}anim {cmd}</code></b>",
        "ok_deleted":      "<b>{s} Deleted.</b>",
        "list_header":     "<blockquote><b>Animations:</b></blockquote>\n\n<blockquote expandable><b>",
        "list_row":        "• <code>{cmd}</code> — {name} ({n} frames)\n",
        "list_footer":     "</b></blockquote>",
        "list_empty":      "<b>{e} No animations.</b>",
    }

    strings_ru = {
        "name": "IwaAnimation",
        "err_no_reply":    "<b>{e} Ответьте на .anim файл.</b>",
        "err_not_anim":    "<b>{e} Файл должен быть формата .anim</b>",
        "err_bad_format":  "<b>{e} Неверный формат анимации. Проверьте name, cmd, time и кадры.</b>",
        "err_no_frames":   "<b>{e} В файле нет кадров.</b>",
        "err_size":        "<b>{e} Размер файла .anim не должен превышать 1 МиБ.</b>",
        "err_not_found":   "<b>{e} Анимация не найдена.</b>",
        "err_no_cmd":      "<b>{e} Укажи команду.</b>",
        "err_generic":     "<b>{e} Ошибка:</b>\n\n{exc}",
        "ok_loaded":       "<b>{s} Загружено: {name}\nКоманда: <code>{prefix}anim {cmd}</code></b>",
        "ok_deleted":      "<b>{s} Удалено.</b>",
        "list_header":     "<blockquote><b>Анимации:</b></blockquote>\n\n<blockquote expandable><b>",
        "list_row":        "• <code>{cmd}</code> — {name} ({n} кадров)\n",
        "list_footer":     "</b></blockquote>",
        "list_empty":      "<b>{e} Нет анимаций.</b>",
    }

    _E = "<emoji document_id=5774077015388852135>❌</emoji>"
    _S = "<emoji document_id=5774022692642492953>✅</emoji>"

    @staticmethod
    def _parse_animation(raw: bytes):
        data = toml.loads(raw.decode("utf-8-sig"))
        name, cmd = data.get("name"), data.get("cmd")
        if not all(isinstance(v, str) and v.strip() for v in (name, cmd)):
            raise ValueError

        if isinstance(data.get("time"), bool):
            raise ValueError
        delay = float(data.get("time", 0.5))
        if not math.isfinite(delay) or delay < 0:
            raise ValueError

        frames = []
        for key in sorted((k for k in data if k.isdecimal()), key=int):
            frame = data[key]
            if isinstance(frame, list):
                frame = "\n".join(frame)
            elif isinstance(frame, (int, float)):
                frame = str(frame)
            if not isinstance(frame, str) or not frame.strip() or len(frame) >= 4096:
                raise ValueError
            frames.append(frame)

        return cmd.strip(), {"name": name.strip(), "frames": frames, "delay": delay}

    @loader.command(ru_doc="- Загрузить анимацию из полученного .anim файла")
    async def lanimcmd(self, message: Message):
        """- Load animation from a replied .anim file"""
        reply = await message.get_reply_message()
        if not reply or not reply.document:
            return await utils.answer(
                message, self.strings["err_no_reply"].format(e=self._E)
            )

        filename = reply.file.name or ""
        if not filename.lower().endswith(".anim"):
            return await utils.answer(
                message, self.strings["err_not_anim"].format(e=self._E)
            )

        if reply.document.size > 1024 * 1024:
            return await utils.answer(message, self.strings["err_size"].format(e=self._E))

        try:
            raw = await reply.download_media(file=bytes)
            cmd, anim = await asyncio.to_thread(self._parse_animation, raw or b"")
        except (TypeError, ValueError, OverflowError):
            return await utils.answer(
                message, self.strings["err_bad_format"].format(e=self._E)
            )
        except Exception as exc:
            return await utils.answer(
                message,
                self.strings["err_generic"].format(e=self._E, exc=utils.escape_html(exc)),
            )

        if not anim["frames"]:
            return await utils.answer(
                message, self.strings["err_no_frames"].format(e=self._E)
            )

        anims = self.db.get("IwaAnimations", "anims", {})
        anims[cmd] = anim
        self.db.set("IwaAnimations", "anims", anims)
        await utils.answer(
            message,
            self.strings["ok_loaded"].format(
                s=self._S,
                name=utils.escape_html(anim["name"]),
                prefix=utils.escape_html(self.get_prefix(message.sender_id)),
                cmd=utils.escape_html(cmd),
            ),
        )

    @loader.command(ru_doc="<cmd> - Воспроизвести загруженную анимацию")
    async def animcmd(self, message: Message):
        """<cmd> - Play a loaded animation"""
        cmd = (utils.get_args_raw(message) or "").strip()
        if not cmd:
            return await utils.answer(
                message, self.strings["err_no_cmd"].format(e=self._E)
            )

        anims = self.db.get("IwaAnimations", "anims", {})
        if cmd not in anims:
            return await utils.answer(
                message, self.strings["err_not_found"].format(e=self._E)
            )

        anim = anims[cmd]
        frames = iter(anim["frames"])
        previous = next(frames)
        msg = await utils.answer(message, previous)
        delay = max(0.1, anim["delay"])
        for frame in frames:
            await asyncio.sleep(delay)
            if frame == previous:
                continue
            try:
                await msg.edit(frame, link_preview=False)
            except MessageNotModifiedError:
                # Different markup can produce the same Telegram message.
                pass
            previous = frame

    @loader.command(ru_doc="- Отобразить список всех загруженных анимаций")
    async def animscmd(self, message: Message):
        """- List all loaded animations"""
        anims = self.db.get("IwaAnimations", "anims", {})
        if not anims:
            return await utils.answer(
                message, self.strings["list_empty"].format(e=self._E)
            )

        text = self.strings["list_header"]
        for cmd, data in anims.items():
            text += self.strings["list_row"].format(
                cmd=utils.escape_html(cmd),
                name=utils.escape_html(data["name"]),
                n=len(data["frames"]),
            )
        text += self.strings["list_footer"]
        await utils.answer(message, text)

    @loader.command(ru_doc="<cmd> - Удалить анимацию")
    async def delanimcmd(self, message: Message):
        """<cmd> - Delete an animation"""
        cmd = (utils.get_args_raw(message) or "").strip()
        if not cmd:
            return await utils.answer(
                message, self.strings["err_no_cmd"].format(e=self._E)
            )
        anims = self.db.get("IwaAnimations", "anims", {})

        if cmd not in anims:
            return await utils.answer(
                message, self.strings["err_not_found"].format(e=self._E)
            )

        anims.pop(cmd)
        self.db.set("IwaAnimations", "anims", anims)
        await utils.answer(message, self.strings["ok_deleted"].format(s=self._S))

    @loader.command(ru_doc="<cmd> - Экспорт анимации в файл .anim")
    async def dumpanimcmd(self, message: Message):
        """<cmd> - Export an animation to a .anim file"""
        cmd = (utils.get_args_raw(message) or "").strip()
        if not cmd:
            return await utils.answer(
                message, self.strings["err_no_cmd"].format(e=self._E)
            )
        anims = self.db.get("IwaAnimations", "anims", {})

        if cmd not in anims:
            return await utils.answer(
                message, self.strings["err_not_found"].format(e=self._E)
            )

        anim = anims[cmd]
        data = {"name": anim["name"], "cmd": cmd, "time": str(anim["delay"])}
        for i, frame in enumerate(anim["frames"], start=1):
            data[str(i)] = frame.split("\n")

        with io.BytesIO(toml.dumps(data).encode("utf-8")) as file:
            file.name = re.sub(r"[^\w-]", "_", cmd)[:60] + ".anim"
            await utils.answer_file(message, file, force_document=True)