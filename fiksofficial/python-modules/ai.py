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
# meta fhsdesc: tool, tools, ai, assistant

import asyncio
import re

import aiohttp
from herokutl.errors import RPCError
from herokutl.extensions import html
from herokutl.tl.types import Message

from .. import loader, utils
from ..inline.types import InlineCall

API_URL = "https://api.intelligence.io.solutions/api/v1/chat/completions"
TG_MSG_LIMIT = 4096
MAX_INPUT_LENGTH = 8000

@loader.tds
class AIModule(loader.Module):
    """Module for interacting with AI"""
    strings = {
        "name": "AI",
        "no_question": "❌ <b>Error:</b> Please provide a question.",
        "no_api_key": "❌ <b>Error:</b> API key is not set. Configure it using <code>{prefix}config AI</code>.",
        "empty_file": "❌ <b>Error:</b> The file is empty.",
        "file_error": "❌ <b>Error:</b> Unable to read file as UTF-8.",
        "file_too_large": "❌ File too large. Maximum: {max_length} characters.",
        "timeout": "Request timed out after 30 seconds.",
        "empty_response": "❌ <b>Error:</b> Empty response from API.",
        "request_error": "❌ <b>Request error:</b> <code>{error}</code>",
        "no_txt_file": "❌ <b>Error:</b> Reply to a <code>.txt</code>, <code>.md</code>, or <code>.json</code> file.",
        "reading_file": "🔄 <b>Reading file...</b>",
        "request_sent": "🔍 <b>Sending request...</b>",
        "history_cleared": "✔️ <b>Query history cleared.</b>",
        "input_too_long": "⚠️ <b>Error:</b> Input is too long ({length} characters). Maximum: {max_length}.",
        "config_view": "<b>🔧 Current settings:</b>\n\n- <b>API_KEY:</b> {api_key}\n- <b>Model:</b> {model}\n- <b>Save history:</b> {save_history}\n- <b>History limit:</b> {history_limit}\n- <b>System prompt:</b> {system_prompt}",
        "cfg_api_key": "IO Intelligence API key (https://ai.io.net/ai/api-keys).",
        "cfg_model": "Model (e.g., deepseek-ai/DeepSeek-R1).",
        "cfg_save_history": "Save query history to the database.",
        "cfg_history_limit": "Maximum number of question/answer pairs in history (0 = no limit).",
        "cfg_system_prompt": "System prompt to set the model's context.",
        "invalid_api_key": "❌ <b>Error:</b> Invalid or expired API key.",
        "rate_limit_exceeded": "❌ <b>Error:</b> Rate limit exceeded. Check limits: https://docs.io.net/reference/get-started-with-io-intelligence-api.",
        "test_success": "✅ <b>Success:</b> API key is valid.",
        "test_failed": "❌ <b>Error:</b> Failed to validate API key: <code>{error}</code>",
        "think_header": "<b>📝 AI Thoughts:</b>",
        "response_header": "<b>💬 Response:</b>",
        "clear_history": "🧹 Clear History",
        "close": "❌ Close",
    }

    strings_ru = {
        "name": "AI",
        "no_question": "❌ Ошибка: Укажите вопрос.",
        "no_api_key": "❌ Ошибка: API-ключ не установлен. Настройте через <code>{prefix}config AI</code>.",
        "empty_file": "❌ Ошибка: Файл пустой.",
        "file_error": "❌ Ошибка: Не удалось прочитать файл в UTF-8.",
        "file_too_large": "❌ Файл слишком большой. Максимум: {max_length} символов.",
        "timeout": "Время ожидания ответа истекло (30 секунд).",
        "empty_response": "❌ Ошибка: Пустой ответ от API.",
        "request_error": "❌ Ошибка запроса: <code>{error}</code>",
        "no_txt_file": "❌ Ошибка: Ответьте на файл <code>.txt</code>, <code>.md</code> или <code>.json</code>.",
        "reading_file": "🔄 Чтение файла...",
        "request_sent": "🔍 Отправка запроса...",
        "history_cleared": "✔️ История запросов очищена.",
        "input_too_long": "⚠️ Ошибка: Текст слишком длинный ({length} символов). Максимум: {max_length}.",
        "config_view": "🔧 Текущие настройки:\n\n- API_KEY: {api_key}\n- Модель: {model}\n- Сохранять историю: {save_history}\n- Лимит истории: {history_limit}\n- Системный промпт: {system_prompt}",
        "cfg_api_key": "API-ключ IO Intelligence (https://ai.io.net/ai/api-keys).",
        "cfg_model": "Модель (например, deepseek-ai/DeepSeek-R1).",
        "cfg_save_history": "Сохранять историю запросов в базе данных.",
        "cfg_history_limit": "Максимальное количество пар вопрос/ответ в истории (0 = без лимита).",
        "cfg_system_prompt": "Системный промпт для настройки контекста модели.",
        "invalid_api_key": "❌ Ошибка: Неверный или истёкший API-ключ.",
        "rate_limit_exceeded": "❌ Ошибка: Превышен лимит запросов. Проверьте лимиты: https://docs.io.net/reference/get-started-with-io-intelligence-api.",
        "test_success": "✅ Успех: API-ключ валиден.",
        "test_failed": "❌ Ошибка: Не удалось проверить API-ключ: <code>{error}</code>",
        "think_header": "<b>📝 Размышления ИИ:</b>",
        "response_header": "<b>💬 Ответ:</b>",
        "clear_history": "🧹 Очистить историю",
        "close": "❌ Закрыть",
    }

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "API_KEY",
                "",
                lambda: self.strings["cfg_api_key"],
                validator=loader.validators.Hidden()
            ),
            loader.ConfigValue(
                "MODEL",
                "deepseek-ai/DeepSeek-R1",
                lambda: self.strings["cfg_model"],
                validator=loader.validators.Choice([
                    "meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8",
                    "deepseek-ai/DeepSeek-R1-0528",
                    "Qwen/Qwen3-235B-A22B-FP8",
                    "meta-llama/Llama-3.3-70B-Instruct",
                    "google/gemma-3-27b-it",
                    "mistralai/Magistral-Small-2506",
                    "mistralai/Devstral-Small-2505",
                    "deepseek-ai/DeepSeek-R1-Distill-Llama-70B",
                    "deepseek-ai/DeepSeek-R1",
                    "deepseek-ai/DeepSeek-R1-Distill-Qwen-32B",
                    "mistralai/Mistral-Large-Instruct-2411",
                    "mistralai/Ministral-8B-Instruct-2410"
                ])
            ),
            loader.ConfigValue(
                "SAVE_HISTORY",
                True,
                lambda: self.strings["cfg_save_history"],
                validator=loader.validators.Boolean()
            ),
            loader.ConfigValue(
                "HISTORY_LIMIT",
                10,
                lambda: self.strings["cfg_history_limit"],
                validator=loader.validators.Integer(minimum=0)
            ),
            loader.ConfigValue(
                "SYSTEM_PROMPT",
                "You are a helpful assistant.",
                lambda: self.strings["cfg_system_prompt"],
                validator=loader.validators.String()
            )
        )
        self.history = []

    async def client_ready(self, client, db):
        self._client = client
        self._db = db
        self.history = self._db.get(self.strings["name"], "history", [])

    def _truncate_history(self):
        limit = self.config["HISTORY_LIMIT"]
        if limit and len(self.history) > limit * 2:
            del self.history[:-limit * 2]
        self._db.set(self.strings["name"], "history", self.history)

    async def _send_request(self, payload, api_key):
        headers = {"Authorization": f"Bearer {api_key}"}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                async with session.post(API_URL, headers=headers, json=payload) as response:
                    if response.status in (401, 403):
                        raise ValueError(self.strings["invalid_api_key"])
                    if response.status == 429:
                        raise ValueError(self.strings["rate_limit_exceeded"])
                    response.raise_for_status()
                    data = await response.json()
        except asyncio.TimeoutError as e:
            raise ValueError(self.strings["timeout"]) from e
        except aiohttp.ClientError as e:
            raise ValueError(str(e)) from e

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            return None
        return content.strip() if isinstance(content, str) else None

    async def _send_long_message(self, message: Message, text: str, reply_markup=None):
        think_pattern = r"<\u200b?think>(.*?)<\u200b?/think>"
        thoughts = re.findall(think_pattern, text, re.DOTALL)
        text = re.sub(think_pattern, "", text, flags=re.DOTALL).strip()
        text = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', utils.escape_html(text))
        full_text = f"{self.strings['response_header']}\n{text}"
        if thoughts:
            think_text = "\n\n".join(f"<i>{utils.escape_html(t.strip())}</i>" for t in thoughts)
            full_text = f"{self.strings['think_header']}\n{think_text}\n\n{full_text}"

        if self.inline.init_complete:
            if len(full_text) > TG_MSG_LIMIT // 2 and len(full_text.encode("utf-16-le")) > TG_MSG_LIMIT * 2:
                pages = list(utils.smart_split(*html.parse(full_text), TG_MSG_LIMIT))
                if await self.inline.list(message, pages, custom_buttons=reply_markup):
                    return
            elif await utils.answer(message, full_text, reply_markup=reply_markup):
                return
        await utils.answer(message, full_text, parse_mode="html")

    async def clear_history_callback(self, call: InlineCall):
        self.history = []
        self._db.set(self.strings["name"], "history", [])
        await call.edit(self.strings["history_cleared"])

    async def close_message_callback(self, call: InlineCall):
        await call.delete()

    @loader.command(ru_doc="Отправить вопрос к AI. Использование: .ai [--no-history] <вопрос>")
    async def ai(self, message: Message):
        """Send a question to AI. Usage: .ai [--no-history] <question>"""
        args = (utils.get_args_raw(message) or "").strip()
        no_history = args.split(maxsplit=1)[:1] == ["--no-history"]
        if no_history:
            args = args.removeprefix("--no-history").strip()
        if not args:
            return await utils.answer(message, self.strings["no_question"])
        await self._ask(message, args, no_history)

    @loader.command(ru_doc="Отправить содержимое файла к AI. Использование: .txtai [--no-history] (ответ на файл)")
    async def txtai(self, message: Message):
        """Send file contents to AI. Usage: .txtai [--no-history] (file reply)"""
        reply = await message.get_reply_message()
        if not reply or not reply.file or not (reply.file.name or "").lower().endswith((".txt", ".md", ".json")):
            return await utils.answer(message, self.strings["no_txt_file"])
        if not (self.config["API_KEY"] or "").strip():
            return await utils.answer(message, self.strings["no_api_key"].format(prefix=self.get_prefix()))
        if (reply.file.size or 0) > MAX_INPUT_LENGTH * 4 + 3:
            return await utils.answer(message, self.strings["file_too_large"].format(max_length=MAX_INPUT_LENGTH))
        no_history = (utils.get_args_raw(message) or "").split(maxsplit=1)[:1] == ["--no-history"]
        await utils.answer(message, self.strings["reading_file"])
        try:
            file_bytes = await reply.download_media(bytes)
            if file_bytes is None:
                return await utils.answer(message, self.strings["file_error"])
            file_text = file_bytes.decode("utf-8-sig").strip()
        except (UnicodeDecodeError, RPCError, OSError, asyncio.TimeoutError):
            return await utils.answer(message, self.strings["file_error"])
        if not file_text:
            return await utils.answer(message, self.strings["empty_file"])
        await self._ask(message, file_text, no_history)

    async def _ask(self, message, prompt, no_history):
        api_key = (self.config["API_KEY"] or "").strip()
        if not api_key:
            return await utils.answer(message, self.strings["no_api_key"].format(prefix=self.get_prefix()))
        if len(prompt) > MAX_INPUT_LENGTH:
            return await utils.answer(message, self.strings["input_too_long"].format(
                length=len(prompt), max_length=MAX_INPUT_LENGTH
            ))
        await utils.answer(message, self.strings["request_sent"])
        messages = []
        if self.config["SYSTEM_PROMPT"]:
            messages.append({"role": "system", "content": self.config["SYSTEM_PROMPT"]})
        save = self.config["SAVE_HISTORY"] and not no_history
        history = self.history
        if save:
            limit = self.config["HISTORY_LIMIT"]
            messages.extend(history[-2 * limit:] if limit and len(history) > 2 * limit else history)
        question = {"role": "user", "content": prompt}
        messages.append(question)
        payload = {
            "model": self.config["MODEL"],
            "messages": messages,
            "temperature": 0.7,
            "max_completion_tokens": 1000,
        }
        try:
            reply = await self._send_request(payload, api_key)
        except ValueError as e:
            return await utils.answer(message, self.strings["request_error"].format(error=utils.escape_html(str(e))))
        if not reply:
            return await utils.answer(message, self.strings["empty_response"])
        if save and history is self.history and self.config["SAVE_HISTORY"]:
            history.extend((question, {"role": "assistant", "content": reply}))
            self._truncate_history()
        await self._send_long_message(message, reply, [[
            {"text": self.strings["clear_history"], "callback": self.clear_history_callback},
            {"text": self.strings["close"], "callback": self.close_message_callback},
        ]])

    @loader.command(ru_doc="Очистить историю запросов. Использование: .clearai")
    async def clearai(self, message: Message):
        """Clear query history. Usage: .clearai"""
        self.history = []
        self._db.set(self.strings["name"], "history", [])
        await utils.answer(message, self.strings["history_cleared"], parse_mode="html")

    @loader.command(ru_doc="Просмотреть или изменить настройки. Использование: .aiconfig [--edit]")
    async def aiconfig(self, message: Message):
        """View or change settings. Usage: .aiconfig [--edit]"""
        args = utils.get_args_raw(message)
        if args == "--edit":
            await self.invoke("config", "AI", peer=message.peer_id)
            return
        api_key = (self.config["API_KEY"] or "").strip()
        masked_key = "********" if api_key else "&lt;not set&gt;"
        save_history = "Enabled" if self.config["SAVE_HISTORY"] else "Disabled"
        system_prompt = self.config["SYSTEM_PROMPT"][:50] + "..." if len(self.config["SYSTEM_PROMPT"]) > 50 else self.config["SYSTEM_PROMPT"]
        await utils.answer(
            message,
            self.strings["config_view"].format(
                api_key=masked_key,
                model=self.config["MODEL"],
                save_history=save_history,
                history_limit=self.config["HISTORY_LIMIT"],
                system_prompt=utils.escape_html(system_prompt or "<not set>")
            ),
            parse_mode="html"
        )

    @loader.command(ru_doc="Проверить валидность API-ключа. Использование: .aitest")
    async def aitest(self, message: Message):
        """Check the validity of the API key. Usage: .aitest"""
        api_key = (self.config["API_KEY"] or "").strip()
        if not api_key:
            await utils.answer(message, self.strings["no_api_key"].format(prefix=self.get_prefix()), parse_mode="html")
            return
        await utils.answer(message, self.strings["request_sent"], parse_mode="html")
        payload = {
            "model": self.config["MODEL"],
            "messages": [{"role": "user", "content": "Test"}],
            "temperature": 0.7,
            "max_completion_tokens": 10
        }
        try:
            reply = await self._send_request(payload, api_key)
            await utils.answer(message, self.strings["test_success" if reply else "empty_response"], parse_mode="html")
        except ValueError as e:
            await utils.answer(message, self.strings["test_failed"].format(error=utils.escape_html(str(e))), parse_mode="html")
