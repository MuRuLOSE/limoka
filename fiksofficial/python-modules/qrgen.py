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
# meta fhsdesc: tool, tools, qr

import asyncio
import io

from PIL import Image

from .. import loader, utils
from ..qr import DataOverflowError, QRCode


def _make_qr(text: str) -> io.BytesIO:
    code = QRCode()
    code.add_data(text)
    matrix = code.get_matrix()
    width = len(matrix)
    pixels = bytes(0 if dark else 255 for row in matrix for dark in row)
    image = Image.frombytes("L", (width, width), pixels)
    # Use whole pixels per module and keep the quiet zone on all sides.
    side = 512 // width * width
    offset = (512 - side) // 2
    canvas = Image.new("L", (512, 512), 255)
    canvas.paste(image.resize((side, side), Image.NEAREST), (offset, offset))
    output = io.BytesIO()
    output.name = "qr.png"
    canvas.save(output, "PNG")
    output.seek(0)
    return output


@loader.tds
class QRGenMod(loader.Module):
    """Generate QR codes from text or links"""

    strings = {
        "name": "QRGen",
        "generating": "📡 Generating QR for:\n<code>{text}</code>",
        "no_text": "❗ Please provide text or a link to encode",
        "too_long": "🚫 Too much data for a single QR code",
        "ok": "✅ QR code successfully generated",
        "error_with_details": "🚫 Error:\n<code>{error}</code>"
    }

    strings_ru = {
        "name": "QRGen",
        "generating": "📡 Генерация QR для:\n<code>{text}</code>",
        "no_text": "❗ Укажи текст или ссылку для кодирования",
        "too_long": "🚫 Слишком много данных для одного QR-кода",
        "ok": "✅ QR-код успешно сгенерирован",
        "error_with_details": "🚫 Ошибка:\n<code>{error}</code>"
    }

    @loader.command(doc="Generate a QR code from text or link", ru_doc="Сгенерировать QR-код из текста или ссылки")
    async def qr(self, message):
        """<text or URL> — generate QR code"""
        text = utils.get_args_raw(message)
        if not text:
            return await utils.answer(message, self.strings("no_text"))

        preview = text if len(text) <= 200 else text[:200] + "…"
        status = await utils.answer(
            message, self.strings("generating").format(text=utils.escape_html(preview))
        )
        try:
            image = await asyncio.to_thread(_make_qr, text)
        except (DataOverflowError, ValueError):
            return await utils.answer(status, self.strings("too_long"))

        try:
            with image:
                await utils.answer(status, image, caption=self.strings("ok"))
        except Exception as exc:
            await utils.answer(
                status,
                self.strings("error_with_details").format(error=utils.escape_html(exc)),
            )