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
# meta fhsdesc: tool, tools, phone, info
# requires: aiohttp cachetools

import asyncio
import logging
from urllib.parse import quote
from herokutl.extensions import html
import aiohttp
from cachetools import TTLCache

from .. import loader, utils
from ..inline.types import InlineMessage

logger = logging.getLogger(__name__)

@loader.tds
class DeviceInfo(loader.Module):
    """A module for obtaining information about smartphones"""

    strings_ru = {
        "name": "DeviceInfo",
        "_cls_doc": "Модуль для получения информации о смартфонах",
        "searching": "🔍 Ищу устройства по запросу: <b>{}</b>...",
        "no_query": "❌ Укажи название устройства! Пример: <code>.di iPhone 15</code>",
        "no_results": "📭 Устройства не найдены для запросу: <b>{}</b>",
        "device_list": "📱 Найдено {} устройств по запросу <b>{}</b>:",
        "device_info": "📱 <b>{}</b>\n\n{}",
        "error": "❌ Ошибка: {}. Попробуй позже или проверь API.",
        "network": "📡 <b>Сеть</b>: {}\n",
        "launched": "📅 <b>Дата выпуска</b>:\n  Анонс: {}\n  Статус: {}\n",
        "body": "📏 <b>Корпус</b>:\n  Размеры: {}\n  Вес: {}\n  SIM: {}\n  Прочее: {}\n",
        "display": "🖥️ <b>Дисплей</b>:\n  Тип: {}\n  Размер: {}\n  Разрешение: {}\n  Защита: {}\n",
        "platform": "⚙️ <b>Платформа</b>:\n  ОС: {}\n  Чипсет: {}\n  CPU: {}\n  GPU: {}\n",
        "memory": "💾 <b>Память</b>:\n  Карта памяти: {}\n  Внутренняя: {}\n  Прочее: {}\n",
        "main_camera": "📷 <b>Основная камера</b>:\n  Модули: {}\n  Функции: {}\n  Видео: {}\n",
        "selfie_camera": "🤳 <b>Фронтальная камера</b>:\n  Модули: {}\n  Функции: {}\n  Видео: {}\n",
        "sound": "🔊 <b>Звук</b>:\n  Динамик: {}\n  Аудиоразъём: {}\n  Прочее: {}\n",
        "comms": "🌐 <b>Связь</b>:\n  Wi-Fi: {}\n  Bluetooth: {}\n  GPS: {}\n  NFC: {}\n  Инфракрасный порт: {}\n  Радио: {}\n  USB: {}\n",
        "sensors": "🛠️ <b>Датчики</b>: {}\n",
        "battery": "🔋 <b>Батарея</b>:\n  Тип: {}\n  Зарядка: {}\n",
        "misc": "🎨 <b>Разное</b>:\n  Цвета: {}\n  Модели: {}\n",
        "show_body": "📏 Корпус",
        "show_memory": "💾 Память",
        "show_cameras": "📷 Камеры",
        "show_sound": "🔊 Звук",
        "show_comms": "🌐 Связь",
        "show_sensors": "🛠️ Датчики",
        "show_misc": "🎨 Разное",
        "next_photo": "▶️ След. фото",
        "prev_photo": "◀️ Пред. фото",
        "back": "🔙 Назад",
        "back_to_device": "🔙 К устройству",
        "config_saved": "✅ Конфигурация сохранена!",
        "retrying": "🔄 Повторяю запрос... (попытка {}/{} )"
    }

    strings = {
        "name": "DeviceInfo",
        "searching": "🔍 Searching devices for: <b>{}</b>...",
        "no_query": "❌ Specify a device name! Example: <code>.di iPhone 15</code>",
        "no_results": "📭 No devices found for query: <b>{}</b>",
        "device_list": "📱 Found {} devices for query <b>{}</b>:",
        "device_info": "📱 <b>{}</b>\n\n{}",
        "error": "❌ Error: {}. Try again later or check the API.",
        "network": "📡 <b>Network</b>: {}\n",
        "launched": "📅 <b>Launch</b>:\n  Announced: {}\n  Status: {}\n",
        "body": "📏 <b>Body</b>:\n  Dimensions: {}\n  Weight: {}\n  SIM: {}\n  Other: {}\n",
        "display": "🖥️ <b>Display</b>:\n  Type: {}\n  Size: {}\n  Resolution: {}\n  Protection: {}\n",
        "platform": "⚙️ <b>Platform</b>:\n  OS: {}\n  Chipset: {}\n  CPU: {}\n  GPU: {}\n",
        "memory": "💾 <b>Memory</b>:\n  Card slot: {}\n  Internal: {}\n  Other: {}\n",
        "main_camera": "📷 <b>Main Camera</b>:\n  Modules: {}\n  Features: {}\n  Video: {}\n",
        "selfie_camera": "🤳 <b>Selfie Camera</b>:\n  Modules: {}\n  Features: {}\n  Video: {}\n",
        "sound": "🔊 <b>Sound</b>:\n  Loudspeaker: {}\n  Audio Jack: {}\n  Other: {}\n",
        "comms": "🌐 <b>Comms</b>:\n  Wi-Fi: {}\n  Bluetooth: {}\n  GPS: {}\n  NFC: {}\n  Infrared: {}\n  Radio: {}\n  USB: {}\n",
        "sensors": "🛠️ <b>Sensors</b>: {}\n",
        "battery": "🔋 <b>Battery</b>:\n  Type: {}\n  Charging: {}\n",
        "misc": "🎨 <b>Misc</b>:\n  Colors: {}\n  Models: {}\n",
        "show_body": "📏 Body",
        "show_memory": "💾 Memory",
        "show_cameras": "📷 Cameras",
        "show_sound": "🔊 Sound",
        "show_comms": "🌐 Comms",
        "show_sensors": "🛠️ Sensors",
        "show_misc": "🎨 Misc",
        "next_photo": "▶️ Next Photo",
        "prev_photo": "◀️ Prev Photo",
        "back": "🔙 Back",
        "back_to_device": "🔙 To Device",
        "config_saved": "✅ Configuration saved!",
        "retrying": "🔄 Retrying request... (attempt {}/{})"
    }

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "api_base_url",
                "https://gmsarena.vercel.app/",
                lambda: "API Url",
                validator=loader.validators.String()
            ),
            loader.ConfigValue(
                "max_results",
                20,
                lambda: "Maximum search results to display",
                validator=loader.validators.Integer(minimum=1, maximum=50)
            ),
            loader.ConfigValue(
                "timeout",
                10,
                lambda: "Timeout for API requests (seconds)",
                validator=loader.validators.Integer(minimum=5, maximum=30)
            ),
            loader.ConfigValue(
                "retry_attempts",
                3,
                lambda: "Number of retry attempts for API requests",
                validator=loader.validators.Integer(minimum=1, maximum=5)
            )
        )
        self.cache = TTLCache(maxsize=100, ttl=300)
        self.session: aiohttp.ClientSession = None

    async def client_ready(self, client, db):
        """Initialize aiohttp session on client ready"""
        self.session = aiohttp.ClientSession()

    async def on_unload(self):
        """Close aiohttp session on module unload"""
        if self.session:
            await self.session.close()
            logger.info("DeviceInfo: aiohttp session closed")

    async def _fetch_json(self, endpoint, params=None, *, status=None):
        url = f"{self.config['api_base_url'].rstrip('/')}/gsm/{endpoint}"
        key = (url, tuple((params or {}).items()))
        if key in self.cache:
            return self.cache[key]

        attempts = self.config["retry_attempts"]
        for attempt in range(1, attempts + 1):
            try:
                async with self.session.get(url, params=params, timeout=self.config["timeout"]) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
                if data is None and endpoint == "search":
                    data = []
                if not isinstance(data, list if endpoint == "search" else dict):
                    raise ValueError("Invalid API response")
                self.cache[key] = data
                return data
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                if attempt == attempts or (isinstance(exc, aiohttp.ClientResponseError) and 400 <= exc.status < 500):
                    raise
                if status is not None:
                    await utils.answer(status, self.strings["retrying"].format(attempt, attempts))
                await asyncio.sleep(2 * attempt)

    def _error(self, exc):
        detail = f"HTTP {exc.status}" if isinstance(exc, aiohttp.ClientResponseError) else type(exc).__name__
        return self.strings["error"].format(detail)

    def _format_section(self, section, device):
        if section == "cameras":
            return self._format_section("mainCamera", device) + self._format_section("selfieCamera", device)
        values = device.get(section)
        if section == "launched" and not values:
            values = device.get("launced")
        if not values:
            return ""
        if section in ("network", "sensors"):
            return self.strings[section].format(utils.escape_html(values))
        if section == "memory" and isinstance(values, list):
            values = {item.get("label"): item.get("value") for item in values if isinstance(item, dict)}
        if not isinstance(values, dict):
            return ""
        label, fields = self._sections[section]
        return self.strings[label].format(*(utils.escape_html(values.get(field) or "N/A") for field in fields))

    _sections = {
        "launched": ("launched", ("announced", "status")),
        "display": ("display", ("type", "size", "resolution", "protection")),
        "platform": ("platform", ("os", "chipset", "cpu", "gpu")),
        "battery": ("battery", ("battType", "charging")),
        "body": ("body", ("dimension", "weight", "sim", "other")),
        "memory": ("memory", ("card", "internal", "otherMemory")),
        "mainCamera": ("main_camera", ("mainModules", "mainFeatures", "mainVideo")),
        "selfieCamera": ("selfie_camera", ("selfieModules", "selfieFeatures", "selfieVideo")),
        "sound": ("sound", ("loudSpeaker", "audioJack", "otherSound")),
        "comms": ("comms", ("wlan", "bluetooth", "gps", "nfc", "infrared", "radio", "usb")),
        "misc": ("misc", ("colors", "models")),
    }

    def _caption(self, device, info):
        text = self.strings["device_info"].format(utils.escape_html(device.get("name") or "N/A"), info or "N/A")
        if len(text.encode("utf-16le")) <= 2048:
            return text
        plain, entities = html.parse(text)
        if len(plain.encode("utf-16le")) <= 2048:
            return text
        return next(utils.smart_split(plain, entities, length=1023, split_on=())) + "…"

    @loader.command(ru_doc="(.di) <название устройства> - Получить информацию о смартфоне", alias="di")
    async def deviceinfo(self, message):
        """(.di) <device name> - Get smartphone info by name"""
        query = (utils.get_args_raw(message) or "").strip()
        if not query:
            return await utils.answer(message, self.strings["no_query"])

        label = utils.escape_html(query[:256])
        status = await utils.answer(message, self.strings["searching"].format(label))
        try:
            devices = await self._fetch_json("search", {"q": query}, status=status)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            return await utils.answer(status, self._error(exc))
        results = []
        for item in devices:
            if isinstance(item, dict) and item.get("name") and item.get("id"):
                results.append((str(item["name"]), quote(str(item["id"]), safe="")))
                if len(results) == self.config["max_results"]:
                    break
        if not results:
            return await utils.answer(status, self.strings["no_results"].format(label))
        text = self.strings["device_list"].format(len(results), label)
        await self.inline.form(message=status, text=text, reply_markup=self._buttons(text, results),
                               ttl=300, force_me=True, silent=True)

    def _buttons(self, text, results):
        return [[{"text": name, "callback": self.show_device_info, "args": (device_id, text, results)}]
                for name, device_id in results]

    async def back_to_search(self, call: InlineMessage, text, results):
        await call.edit(text, reply_markup=self._buttons(text, results))

    async def show_device_info(self, call: InlineMessage, device_id, text, results, photo_idx=0):
        try:
            device = await self._fetch_json(f"info/{device_id}")
            if not device:
                raise ValueError("No device info returned")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            return await call.edit(self._error(exc), reply_markup=self._buttons(text, results))
        try:
            data = await self._fetch_json(f"images/{device_id}")
            images = [url for url in data.get("images") or [] if isinstance(url, str) and url.startswith(("https://", "http://"))]
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            images = []
        if photo_idx >= len(images):
            photo_idx = 0

        info = "".join(self._format_section(key, device) for key in ("network", "launched", "display", "platform", "battery"))
        caption = self._caption(device, info)
        args = (device_id, text, results)
        sections = (("body", "memory"), ("cameras", "sound"), ("comms", "sensors"), ("misc",))
        buttons = [[{"text": self.strings[f"show_{key}"], "callback": self.show_section,
                     "args": (key, device, *args, photo_idx)} for key in row] for row in sections]
        navigation = []
        for key, index in (("prev_photo", photo_idx - 1), ("next_photo", photo_idx + 1)):
            if 0 <= index < len(images):
                navigation.append({"text": self.strings[key], "callback": self.show_device_info, "args": (*args, index)})
        navigation.append({"text": self.strings["back"], "callback": self.back_to_search, "args": (text, results)})
        buttons.append(navigation)
        if images and await call.edit(caption, reply_markup=buttons, photo=images[photo_idx]):
            return
        await call.edit(caption, reply_markup=buttons)

    async def show_section(self, call: InlineMessage, section, device, *args):
        caption = self._caption(device, self._format_section(section, device))
        back = {"text": self.strings["back_to_device"], "callback": self.show_device_info, "args": args}
        await call.edit(caption, reply_markup=[[back]])