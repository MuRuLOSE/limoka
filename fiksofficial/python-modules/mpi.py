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
# meta fhsdesc: tool, tools, minecraft, game

import asyncio
import re
from uuid import UUID

import aiohttp
from herokutl.errors import RPCError
import base64
import json
from datetime import datetime
from .. import loader, utils

async def download_image(session: aiohttp.ClientSession, url: str):
    try:
        async with session.get(url, timeout=6) as resp:
            if resp.status == 200:
                image = await resp.read()
                if image.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                    return image
    except (aiohttp.ClientError, asyncio.TimeoutError):
        pass
    return None

@loader.tds
class MinecraftPlayerInfo(loader.Module):
    """A module for obtaining information about a Minecraft player by nickname"""
    strings = {
        "name": "MinecraftPlayerInfo",
        "no_args": "<b>❌ Specify the player's nickname</b>",
        "not_found": "<b>❌ Player with this nickname not found</b>",
        "loading": "<b>🔄 Loading information...</b>",
        "no_media": "<b>❌ Failed to load any images</b>",
        "partial_media": "<i>⚠️ Some images failed to load</i>\n\n",
        "no_history": "No nickname history",
        "error": "<b>Failed to load the Minecraft profile. Try again later.</b>",
        "unknown": "Unknown",
        "model_steve": "Classic (Steve)",
        "model_alex": "Slim (Alex)",
        "cape_yes": "Yes ✅",
        "cape_no": "No ❌",
        "cape_failed": " (render failed to load)",
        "history_current": "— current",
        "history_changed": "— changed {}",
        "history_original": "— original",
        "info": (
            "<b>🔍 Minecraft Player Information</b>\n\n"
            "<b>Nickname:</b> <code>{name}</code>\n"
            "<b>UUID:</b> <code>{uuid_dashed}</code>\n"
            "<b>Skin Model:</b> {model}\n"
            "<b>Cape:</b> {cape}\n\n"
            "<b>Nickname History:</b>\n{history}\n\n"
            "<a href=\"https://namemc.com/profile/{uuid_raw}\">🔗 Full profile on NameMC</a>"
        )
    }

    strings_ru = {
        "_cls_doc": "Модуль для получения информации о игроке Minecraft по никнейму",
        "no_args": "<b>❌ Укажите никнейм игрока</b>",
        "not_found": "<b>❌ Игрок с таким никнеймом не найден</b>",
        "loading": "<b>🔄 Загружаю информацию...</b>",
        "no_media": "<b>❌ Не удалось загрузить ни одного изображения</b>",
        "partial_media": "<i>⚠️ Некоторые изображения не загрузились</i>\n\n",
        "no_history": "Нет истории изменений",
        "error": "<b>Не удалось загрузить профиль Minecraft. Попробуйте позже.</b>",
        "unknown": "Неизвестно",
        "model_steve": "Classic (Steve)",
        "model_alex": "Slim (Alex)",
        "cape_yes": "Есть ✅",
        "cape_no": "Нет ❌",
        "cape_failed": " (рендер не загрузился)",
        "history_current": "— текущий",
        "history_changed": "— изменён {}",
        "history_original": "— оригинальный",
        "info": (
            "<b>🔍 Информация о игроке Minecraft</b>\n\n"
            "<b>Никнейм:</b> <code>{name}</code>\n"
            "<b>UUID:</b> <code>{uuid_dashed}</code>\n"
            "<b>Модель скина:</b> {model}\n"
            "<b>Плащ:</b> {cape}\n\n"
            "<b>История никнеймов:</b>\n{history}\n\n"
            "<a href=\"https://namemc.com/profile/{uuid_raw}\">🔗 Полный профиль на NameMC</a>"
        )
    }

    async def _history(self, session, uuid, name):
        # Mojang retired its public name history endpoint in 2022.
        try:
            async with session.get(f"https://laby.net/api/v3/user/{uuid}/names") as resp:
                resp.raise_for_status()
                names = await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return self.strings("no_history")
        if not isinstance(names, list) or not names:
            return self.strings("no_history")

        lines = []
        for i, entry in enumerate(names):
            if not isinstance(entry, dict) or not entry.get("name"):
                continue
            username = utils.escape_html(entry["name"])
            if i == len(names) - 1 and entry["name"] == name:
                continue
            label = self.strings("history_original") if i == 0 else ""
            if entry.get("changed_at"):
                try:
                    changed = datetime.fromisoformat(entry["changed_at"].replace("Z", "+00:00"))
                except (ValueError, AttributeError):
                    continue
                label = self.strings("history_changed").format(changed.strftime("%d.%m.%Y"))
            lines.append(f"• {username} {label}")
        lines.append(f"• <b>{utils.escape_html(name)}</b> {self.strings('history_current')}")
        return "\n".join(lines)

    async def _textures(self, session, uuid):
        try:
            async with session.get(f"https://sessionserver.mojang.com/session/minecraft/profile/{uuid}") as resp:
                resp.raise_for_status()
                profile = await resp.json()
            for prop in profile["properties"]:
                if prop.get("name") == "textures":
                    textures = json.loads(base64.b64decode(prop["value"]))["textures"]
                    slim = textures.get("SKIN", {}).get("metadata", {}).get("model") == "slim"
                    cape = textures.get("CAPE", {}).get("url")
                    return self.strings("model_alex" if slim else "model_steve"), cape
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError, AttributeError):
            pass
        return None, None

    @loader.command(ru_doc="<никнейм> — отображает информацию об игроке Minecraft (3D-рендеринг, история, плащ)")
    async def mcplayer(self, message):
        """<nickname> — show Minecraft player info (3D renders, history, cape)"""
        nick = (utils.get_args_raw(message) or "").strip()
        if not nick:
            return await utils.answer(message, self.strings("no_args"))
        if not re.fullmatch(r"[a-zA-Z0-9_]{1,16}", nick):
            return await utils.answer(message, self.strings("not_found"))

        loading_msg = await utils.answer(message, self.strings("loading"))
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            try:
                async with session.get(f"https://api.mojang.com/users/profiles/minecraft/{nick}") as resp:
                    if resp.status in (204, 404):
                        return await utils.answer(loading_msg, self.strings("not_found"))
                    resp.raise_for_status()
                    data = await resp.json()
                name = data["name"]
                player_id = UUID(data["id"])
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError, AttributeError):
                return await utils.answer(loading_msg, self.strings("error"))

            uuid = player_id.hex
            uuid_dashed = str(player_id)
            history, (model, cape_url) = await asyncio.gather(
                self._history(session, uuid_dashed, name), self._textures(session, uuid)
            )
            if model is None:
                model = cape_text = self.strings("unknown")
            else:
                cape_text = self.strings("cape_yes" if cape_url else "cape_no")

            body_urls = [
                f"https://crafthead.net/body/{uuid}.png",
                f"https://api.mineatar.io/body/{uuid}?scale=12",
                f"https://mc-heads.net/body/{uuid}/500",
                f"https://cravatar.eu/helmbody/{uuid}/500.png",
                f"https://minotar.net/body/{uuid}/500.png",
            ]

            head_urls = [
                f"https://crafthead.net/avatar/{uuid}.png",
                f"https://api.mineatar.io/head/{uuid}?scale=12",
                f"https://mc-heads.net/avatar/{uuid}/500",
                f"https://cravatar.eu/head/{uuid}/500.png",
                f"https://minotar.net/avatar/{uuid}/500.png",
            ]

            cape_urls = []
            if cape_url:
                cape_urls = [
                    cape_url.replace("http://textures.minecraft.net/", "https://textures.minecraft.net/"),
                    f"https://crafthead.net/cape/{uuid}.png",
                    f"https://api.mineatar.io/cape/{uuid}.png",
                    f"https://mc-heads.net/cape/{uuid}",
                ]

            async def first_image(urls):
                for url in urls:
                    image = await download_image(session, url)
                    if image:
                        return image

            body, head, cape = await asyncio.gather(
                first_image(body_urls), first_image(head_urls), first_image(cape_urls)
            )

        if cape_url and not cape:
            cape_text += self.strings("cape_failed")
        caption = self.strings("info").format(
            name=utils.escape_html(name), uuid_dashed=uuid_dashed, uuid_raw=uuid,
            model=model, cape=cape_text, history=history,
        )
        if not (body or head or cape):
            return await utils.answer(loading_msg, self.strings("no_media") + "\n\n" + caption)
        if not (body and head):
            caption = self.strings("partial_media") + caption

        separate_text = len(caption.encode("utf-16le")) > 2048
        try:
            media = []
            for kind, image in (("body", body), ("head", head), ("cape", cape)):
                if image:
                    media.append(await self.client.upload_file(image, file_name=f"{name}_{kind}.png"))
            await self.client.send_file(
                message.peer_id, file=media if len(media) > 1 else media[0],
                caption="" if separate_text else caption, parse_mode="html",
                reply_to=message.reply_to_msg_id or (None if message.out else message.id),
            )
        except RPCError:
            return await utils.answer(loading_msg, self.strings("no_media") + "\n\n" + caption)
        if separate_text:
            return await utils.answer(loading_msg, caption)
        await loading_msg.delete()