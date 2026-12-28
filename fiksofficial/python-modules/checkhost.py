# meta fhsdesc: tool, tools, server, admin
from .. import loader, utils
import aiohttp
import asyncio


@loader.tds
class CheckHostMod(loader.Module):
    """Check host via check-host.net"""

    strings = {
        "name": "CheckHost",
        "no_target": "❗ Please specify a host (IP or domain).",
        "checking": "🔍 Checking <code>{}</code> using <b>{}</b>...",
        "result": "📡 <b>{}</b> results for <code>{}</code>:\n\n{}",
        "error": "❌ Error: <code>{}</code>",
        "inline_select": "☑️ Choose check type for <b>{}</b>:",
        "btn_ping": "🏓 Ping",
        "btn_http": "🌐 HTTP",
        "btn_tcp": "🔌 TCP",
        "btn_dns": "🧬 DNS",
        "no_response": "❌ No response",
        "ok_response": "✅ {}",
        "unknown_format": "⚠ Unknown format",
    }

    strings_ru = {
        "name": "CheckHost",
        "no_target": "❗ Укажи хост (IP или домен).",
        "checking": "🔍 Проверка <code>{}</code> через <b>{}</b>...",
        "result": "📡 <b>Результаты {}</b> для <code>{}</code>:\n\n{}",
        "error": "❌ Ошибка: <code>{}</code>",
        "inline_select": "☑️ Выбери тип проверки для <b>{}</b>:",
        "btn_ping": "🏓 Пинг",
        "btn_http": "🌐 HTTP",
        "btn_tcp": "🔌 TCP",
        "btn_dns": "🧬 DNS",
        "no_response": "❌ Нет ответа",
        "ok_response": "✅ {}",
        "unknown_format": "⚠ Неизвестный формат",
    }

    @loader.command(doc="[host] — check host", ru_doc="[хост] — проверить хост")
    async def checkhost(self, message):
        host = utils.get_args_raw(message).strip()
        if not host:
            return await utils.answer(message, self.strings("no_target"))

        await self.inline.form(
            text=self.strings("inline_select").format(utils.escape_html(host)),
            message=message,
            reply_markup=[
                [
                    {"text": self.strings("btn_ping"), "callback": self._callback("ping", host)},
                    {"text": self.strings("btn_http"), "callback": self._callback("http", host)}
                ],
                [
                    {"text": self.strings("btn_tcp"), "callback": self._callback("tcp", host)},
                    {"text": self.strings("btn_dns"), "callback": self._callback("dns", host)}
                ]
            ],
            force_me=True,
            silent=True
        )

    def _callback(self, check_type: str, host: str):
        async def wrapped(call):
            try:
                label = utils.escape_html(host)
                await call.edit(self.strings("checking").format(label, check_type.upper()))
                result = await self._run_check(check_type, host)
                await call.edit(self.strings("result").format(check_type.upper(), label, result))
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                await call.edit(self.strings("error").format(utils.escape_html(str(e))))
        return wrapped

    async def _run_check(self, check_type, target):
        async with aiohttp.ClientSession(
            headers={"Accept": "application/json"}, timeout=aiohttp.ClientTimeout(total=15),
            raise_for_status=True,
        ) as session:
            params = {"host": target, "max_nodes": 3}
            start_url = f"https://check-host.net/check-{check_type}"
            async with session.get(start_url, params=params) as resp:
                data = await resp.json()

            request_id = data.get("request_id") if isinstance(data, dict) else None
            if not request_id:
                raise ValueError("API error: no request_id")

            await asyncio.sleep(3)
            result_url = f"https://check-host.net/check-result/{request_id}"
            async with session.get(result_url, params={"accept": "application/json"}) as resp:
                data = await resp.json()

        return self._parse_results(data)

    def _parse_results(self, data):
        if not isinstance(data, dict):
            return self.strings("error").format("Invalid API response")

        lines = []
        for node, result in data.items():
            location = utils.escape_html(node.split(".")[0])
            value = result[0] if isinstance(result, list) and result else result
            if not value:
                status = self.strings("no_response")
            elif isinstance(value, dict):
                if value.get("error"):
                    status = self.strings("error").format(utils.escape_html(value["error"]))
                else:
                    status = utils.escape_html(", ".join(f"{k}: {v}" for k, v in value.items()))
            elif isinstance(value, list) and isinstance(value[0], list):
                status = utils.escape_html("; ".join(" ".join(map(str, row)) for row in value if isinstance(row, list)))
            elif isinstance(value, list) and len(value) >= 3:
                key = "ok_response" if value[0] else "error"
                status = self.strings(key).format(utils.escape_html(value[2]))
            elif isinstance(value, str):
                status = utils.escape_html(value)
            else:
                status = self.strings("unknown_format")
            lines.append(f"🌐 {location}: {status}")
        return "\n".join(lines) or self.strings("no_response")