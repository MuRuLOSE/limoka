# На модуль распространяется лицензия "GNU General Public License v3.0"
# https://github.com/all-licenses/GNU-General-Public-License-v3.0

# meta developer: @pymodule
# meta fhsdesc: tool, tools, user, profile

import asyncio
import logging
import random

from herokutl.errors import FloodWaitError, RPCError
from herokutl.tl.functions.account import UpdateProfileRequest
from herokutl.tl.types import Message

from .. import loader, utils


_MAX_INTERVAL = 2**31 - 1


@loader.tds
class AutoProfileMod(loader.Module):
    """Automatically update your profile description"""

    strings = {
        "name": "AutoProfile",
        "no_desc": "<b>[AutoProfile] No saved descriptions!</b>",
        "error": "<b>[AutoProfile] Auto bio update error:</b> {}",
        "enabled": "<b>[AutoProfile] Auto bio enabled!</b>",
        "disabled": "<b>[AutoProfile] Auto bio disabled!</b>",
        "usage": "<b>[AutoProfile] Usage:</b> .autodesc on/off",
        "desc_added": "<b>[AutoProfile] Description added:</b> {}",
        "desc_removed": "<b>[AutoProfile] Description removed:</b> {}",
        "invalid_number": "<b>[AutoProfile] Invalid number!</b>",
        "enter_number": "<b>[AutoProfile] Enter a description number to delete!</b>",
        "desc_list": "<b>[AutoProfile] Description list:</b>\n{}",
        "desc_empty": "<b>[AutoProfile] No descriptions saved!</b>",
        "enter_text": "<b>[AutoProfile] Enter text to add!</b>",
        "set_interval": "<b>[AutoProfile] Update interval set:</b> {} sec.",
        "enter_interval": "<b>[AutoProfile] Enter interval in seconds!</b>",
    }

    strings_ru = {
        "no_desc": "<b>[AutoProfile] Нет сохранённых описаний!</b>",
        "error": "<b>[AutoProfile] Ошибка автообновления описания:</b> {}",
        "enabled": "<b>[AutoProfile] Автоописание включено!</b>",
        "disabled": "<b>[AutoProfile] Автоописание отключено!</b>",
        "usage": "<b>[AutoProfile] Использование:</b> .autodesc on/off",
        "desc_added": "<b>[AutoProfile] Описание добавлено:</b> {}",
        "desc_removed": "<b>[AutoProfile] Описание удалено:</b> {}",
        "invalid_number": "<b>[AutoProfile] Некорректный номер!</b>",
        "enter_number": "<b>[AutoProfile] Введите номер описания для удаления!</b>",
        "desc_list": "<b>[AutoProfile] Список описаний:</b>\n{}",
        "desc_empty": "<b>[AutoProfile] Список описаний пуст!</b>",
        "enter_text": "<b>[AutoProfile] Введите текст для добавления!</b>",
        "set_interval": "<b>[AutoProfile] Интервал смены установлен:</b> {} сек.",
        "enter_interval": "<b>[AutoProfile] Введите интервал в секундах!</b>",
    }

    def __init__(self):
        self._task = None
        self._ready = False
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "enabled", False, "Auto bio enabled",
                validator=loader.validators.Boolean(), on_change=self._sync_task,
            ),
            loader.ConfigValue(
                "interval", 3600, "Interval in seconds",
                validator=loader.validators.Integer(minimum=1, maximum=_MAX_INTERVAL),
                on_change=self._reschedule,
            ),
            loader.ConfigValue(
                "descriptions", [], "List of descriptions",
                validator=loader.validators.Series(loader.validators.String()),
                on_change=self._sync_task,
            ),
        )

    async def client_ready(self, client, db):
        self._ready = True
        self._sync_task()

    def _reschedule(self):
        self._sync_task(reset_timer=True)

    def _sync_task(self, reset_timer=False):
        if not self._ready:
            return
        active = self.config["enabled"] and self.config["descriptions"] and self.config["interval"]
        if self._task and not self._task.done():
            if active and not reset_timer:
                return
            self._task.cancel()
            self._task = None
        if active:
            self._task = self.create_task(self._update_bio(reset_timer))

    async def _update_bio(self, reset_timer):
        if reset_timer:
            await asyncio.sleep(self.config["interval"])
        while self.config["enabled"] and self.config["descriptions"]:
            delay = self.config["interval"]
            new_bio = random.choice(self.config["descriptions"])
            try:
                await self.client(UpdateProfileRequest(about=new_bio[:70]))
            except FloodWaitError as e:
                delay = max(delay, e.seconds)
            except (RPCError, OSError) as e:
                try:
                    await self.client.send_message("me", self.strings("error").format(utils.escape_html(e)))
                except (RPCError, OSError):
                    logging.exception("AutoProfile: could not report update error")
            await asyncio.sleep(delay)

    @loader.command(
        ru_doc="Включить или отключить автоописание",
        en_doc="Enable or disable auto bio updates"
    )
    async def autodesccmd(self, message: Message):
        """Toggle auto bio"""
        arg = utils.get_args_raw(message).strip().lower()
        if arg not in ["on", "off"]:
            await utils.answer(message, self.strings("usage"))
            return

        enabled = arg == "on"
        if enabled and not self.config["descriptions"]:
            return await utils.answer(message, self.strings("no_desc"))
        self.config["enabled"] = enabled
        await utils.answer(message, self.strings("enabled" if enabled else "disabled"))

    @loader.command(
        ru_doc="Добавить описание: .adddesc <текст>",
        en_doc="Add a description: .adddesc <text>"
    )
    async def adddesccmd(self, message: Message):
        """Add description"""
        text = utils.get_args_raw(message).strip()
        if not text:
            await utils.answer(message, self.strings("enter_text"))
            return

        self.config["descriptions"] = [*self.config["descriptions"], text]
        await utils.answer(message, self.strings("desc_added").format(utils.escape_html(text)))

    @loader.command(
        ru_doc="Удалить описание по номеру: .deldesc <номер>",
        en_doc="Delete description by number: .deldesc <number>"
    )
    async def deldesccmd(self, message: Message):
        """Delete description"""
        args = utils.get_args_raw(message).strip()
        if not args.isdecimal() or len(args) > 10:
            await utils.answer(message, self.strings("enter_number"))
            return

        index = int(args) - 1
        descs = self.config["descriptions"]
        if 0 <= index < len(descs):
            removed = descs.pop(index)
            self.config["descriptions"] = descs
            await utils.answer(message, self.strings("desc_removed").format(utils.escape_html(removed)))
        else:
            await utils.answer(message, self.strings("invalid_number"))

    @loader.command(
        ru_doc="Показать список описаний",
        en_doc="Show list of descriptions"
    )
    async def listdesccmd(self, message: Message):
        """List descriptions"""
        descs = self.config["descriptions"]
        if not descs:
            await utils.answer(message, self.strings("desc_empty"))
            return

        text = "\n".join(f"{i}. {utils.escape_html(d)}" for i, d in enumerate(descs, 1))
        await utils.answer(message, self.strings("desc_list").format(text))

    @loader.command(
        ru_doc="Установить интервал обновления: .setinterval <сек>",
        en_doc="Set update interval: .setinterval <seconds>"
    )
    async def setintervalcmd(self, message: Message):
        """Set update interval"""
        args = utils.get_args_raw(message).strip()
        if not args.isdecimal() or len(args) > 10 or not 1 <= int(args) <= _MAX_INTERVAL:
            await utils.answer(message, self.strings("enter_interval"))
            return

        self.config["interval"] = int(args)
        await utils.answer(message, self.strings("set_interval").format(args))