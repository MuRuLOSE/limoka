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
# meta fhsdesc: tool, tools, fun, packs
# requires: pillow

import asyncio
import io
import logging
import secrets

from PIL import Image
from herokutl import utils as tl_utils
from herokutl.errors import FloodWaitError, PackShortNameOccupiedError, RPCError
from herokutl.tl.functions.messages import UploadMediaRequest
from herokutl.tl.functions.stickers import CreateStickerSetRequest
from herokutl.tl.types import (
    DocumentAttributeFilename,
    DocumentAttributeImageSize,
    InputMediaUploadedDocument,
    InputPeerSelf,
    InputStickerSetItem,
    InputUserSelf,
)

from .. import loader, utils

logger = logging.getLogger(__name__)

STATIC_STICKER_LIMIT = 120
EMOJI_LIMIT = 200


def _convert_avatar(raw: bytes, size: int, extension: str) -> io.BytesIO:
    with Image.open(io.BytesIO(raw)) as source:
        image = source.convert("RGBA")
    image.thumbnail((size, size), Image.LANCZOS)
    if image.size != (size, size):
        canvas = Image.new("RGBA", (size, size))
        canvas.paste(image, ((size - image.width) // 2, (size - image.height) // 2))
        image = canvas

    output = io.BytesIO()
    output.name = f"avatar.{extension}"
    image.save(output, extension, quality=95)
    if output.tell() > 512 * 1024:
        output.seek(0)
        output.truncate()
        image.save(output, extension, quality=80)
        if output.tell() > 512 * 1024:
            raise ValueError("Avatar exceeds the sticker file size limit")
    output.seek(0)
    return output


@loader.tds
class CreatePacks(loader.Module):
    """Creates sticker packs and emoji packs from the avatars of chat participants"""
    
    strings = {
        "name": "CreatePacks",
        "processing": "<b>[CreatePacks]</b> Collecting avatars of participants...",
        "no_avatars": "<b>[CreatePacks]</b> No members with avatars",
        "no_valid": "<b>[CreatePacks]</b> Could not process any avatars",
        "done_pack": "<b>[CreatePacks]</b> Sticker pack is ready:\n<b>[CreatePacks]</b> Open: <a href='{}'>here</a>",
        "done_packs": "<b>[CreatePacks]</b> Sticker packs are ready:\n{}",
        "done_emoji_pack": "<b>[CreatePacks]</b> Emoji pack is ready:\n<b>[CreatePacks]</b> Open: <a href='{}'>here</a>",
        "failed": "<b>[CreatePacks]</b> Failed to create pack: {}",
        "invalid_emoji": "<b>[CreatePacks]</b> Specify a valid emoji.",
        "done_emoji_packs": "<b>[CreatePacks]</b> Emoji packs are ready:\n{}",
        "already": "<b>[CreatePacks]</b> A sticker pack with this name already exists.",
        "emoji_processing": "<b>[CreatePacks]</b> Creating emoji pack from avatars...",
        "emoji_no_emoji": "<b>[CreatePacks]</b> No emoji specified — using",
    }

    strings_ru = {
        "_cls_doc": "Создаёт стикерпаки и эмодзи-паки из аватаров участников чата",
        "processing": "<b>[CreatePacks]</b> Собираю аватарки участников...",
        "no_avatars": "<b>[CreatePacks]</b> Нет участников с аватарками",
        "no_valid": "<b>[CreatePacks]</b> Не удалось обработать ни одну аватарку",
        "done_pack": "<b>[CreatePacks]</b> Стикерпак готов:\n<b>[CreatePacks]</b> Открыть: <a href='{}'>здесь</a>",
        "done_packs": "<b>[CreatePacks]</b> Стикерпаки готовы:\n{}",
        "done_emoji_pack": "<b>[CreatePacks]</b> Эмодзи-пак готов:\n<b>[CreatePacks]</b> Открыть: <a href='{}'>здесь</a>",
        "failed": "<b>[CreatePacks]</b> Не удалось создать пак: {}",
        "invalid_emoji": "<b>[CreatePacks]</b> Укажите корректный эмодзи.",
        "done_emoji_packs": "<b>[CreatePacks]</b> Эмодзи-паки готовы:\n{}",
        "already": "<b>[CreatePacks]</b> Стикерпак с таким именем уже существует",
        "emoji_processing": "<b>[CreatePacks]</b> Создаю эмодзи-пак из аватаров...",
        "emoji_no_emoji": "<b>[CreatePacks]</b> Эмодзи не указан — используется",
    }

    async def _upload_avatar(self, user, is_emoji, emoji):
        # Telegram provides a static preview even for video profile photos.
        raw = await self._client.download_profile_photo(user, file=bytes)
        if not raw:
            return None
        size, extension = (100, "png") if is_emoji else (512, "webp")
        image = await asyncio.to_thread(_convert_avatar, raw, size, extension)
        with image:
            media = InputMediaUploadedDocument(
                file=await self._client.upload_file(image),
                mime_type=f"image/{extension}",
                attributes=[
                    DocumentAttributeFilename(image.name),
                    DocumentAttributeImageSize(size, size),
                ],
            )
        uploaded = await self._client(UploadMediaRequest(InputPeerSelf(), media))
        return InputStickerSetItem(tl_utils.get_input_document(uploaded), emoji)

    async def _create_sticker_pack(self, chat, stickers, is_emoji, number):
        suffix = f" {'Emoji' if is_emoji else 'Ava'} #{number}"
        title = (chat.title or "Chat")[:64 - len(suffix)] + suffix
        route = "addemoji" if is_emoji else "addstickers"
        for attempt in range(2):
            short_name = f"pack_{secrets.token_hex(6)}_by_fcreate"
            try:
                await self._client(CreateStickerSetRequest(
                    user_id=InputUserSelf(),
                    title=title,
                    short_name=short_name,
                    stickers=stickers,
                    emojis=is_emoji,
                ))
                return f"https://t.me/{route}/{short_name}", title
            except PackShortNameOccupiedError:
                if attempt:
                    raise

    async def _create_packs(self, message, is_emoji, emoji):
        chat = await message.get_chat()
        status = await utils.answer(
            message, self.strings("emoji_processing" if is_emoji else "processing")
        )
        limit = EMOJI_LIMIT if is_emoji else STATIC_STICKER_LIMIT
        stickers = []
        packs = []
        found = False
        error = None
        try:
            async for user in self._client.iter_participants(chat):
                if not user.photo:
                    continue
                found = True
                try:
                    item = await self._upload_avatar(user, is_emoji, emoji)
                except FloodWaitError:
                    raise
                except (OSError, ValueError, RPCError) as exc:
                    logger.warning("Cannot process avatar %s: %s", user.id, exc)
                    continue
                if item is None:
                    continue
                stickers.append(item)
                if len(stickers) == limit:
                    packs.append(await self._create_sticker_pack(chat, stickers, is_emoji, len(packs) + 1))
                    stickers = []
                await asyncio.sleep(0.3)
            if stickers:
                packs.append(await self._create_sticker_pack(chat, stickers, is_emoji, len(packs) + 1))
        except PackShortNameOccupiedError:
            error = self.strings("already")
        except (RPCError, OSError) as exc:
            error = self.strings("failed").format(utils.escape_html(exc))

        if not packs:
            return await utils.answer(status, error or self.strings("no_valid" if found else "no_avatars"))
        if len(packs) == 1:
            result = self.strings("done_emoji_pack" if is_emoji else "done_pack").format(packs[0][0])
        else:
            links = "\n".join(f"<a href='{url}'>{utils.escape_html(title)}</a>" for url, title in packs)
            result = self.strings("done_emoji_packs" if is_emoji else "done_packs").format(links)
        await utils.answer(status, f"{result}\n{error}" if error else result)

    @loader.command(ru_doc="- Создать стикерпак из аватаров в группе", only_groups=True)
    async def createavatars(self, message):
        """- Create a sticker pack from avatars in a group"""
        await self._create_packs(message, False, "🖼️")

    @loader.command(ru_doc="[эмодзи] - Создать эмодзи-пак из всех аватаров", only_groups=True)
    async def createemojis(self, message):
        """[emoji] - Create an emoji pack from all avatars"""
        emoji = (utils.get_args_raw(message) or "").strip()
        if not emoji:
            emoji = "🖼️"
            message = await utils.answer(message, self.strings("emoji_no_emoji") + f" {emoji}")
            await asyncio.sleep(1.5)
        else:
            try:
                loader.validators.Emoji().validate(emoji)
            except loader.validators.ValidationError:
                return await utils.answer(message, self.strings("invalid_emoji"))
        await self._create_packs(message, True, emoji)
