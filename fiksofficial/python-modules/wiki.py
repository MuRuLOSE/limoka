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
# requires: aiohttp
# meta fhsdesc: tool, tools, wiki, wikipedia, info, wikiinfo

from .. import loader, utils
from ..inline.types import InlineQuery
import asyncio
from html import escape

import aiohttp


@loader.tds
class WikiSearchMod(loader.Module):
    """Search Wikipedia articles"""

    strings = {
        "name": "WikiSearch",
        "no_query": "❗ Please provide a search term.",
        "searching": "🔎 Searching Wikipedia for: <b>{query}</b>",
        "not_found": "🚫 No results found for: <code>{query}</code>",
        "error": "🚫 Error: <code>{error}</code>",
        "article": "<b>{title}</b>\n\n{summary}\n\n🌐 <a href='{url}'>Read more…</a>",
        "inline_title": "📚 {title}",
        "inline_description": "🔍 {summary}",
    }

    strings_ru = {
        "name": "WikiSearch",
        "no_query": "❗ Укажи термин для поиска.",
        "searching": "🔎 Поиск в Википедии по запросу: <b>{query}</b>",
        "not_found": "🚫 Ничего не найдено по запросу: <code>{query}</code>",
        "error": "🚫 Ошибка: <code>{error}</code>",
        "article": "<b>{title}</b>\n\n{summary}\n\n🌐 <a href='{url}'>Читать далее…</a>",
        "inline_title": "📚 {title}",
        "inline_description": "🔍 {summary}",
    }

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "lang",
                "en",
                lambda: "Language for Wikipedia search (e.g. en, ru, fr)",
                validator=loader.validators.RegExp(r"^[a-z]{2}$"),
            )
        )

    @loader.command(ru_doc="[термин] - Поиск статьи в Википедии по запросу")
    async def wiki(self, message):
        """[term] - Search Wikipedia for a term"""
        query = (utils.get_args_raw(message) or "").strip()
        if not query:
            return await utils.answer(message, self.strings("no_query"))

        label = escape(query[:256])
        status = await utils.answer(message, self.strings("searching").format(query=label))
        article = await self._get_article_async(query)
        if isinstance(article, str):
            text = self.strings("error").format(error=escape(article))
        elif article is None:
            text = self.strings("not_found").format(query=label)
        else:
            text = self._article_text(article)
        await utils.answer(status, text)

    def _article_text(self, article):
        return self.strings("article").format(
            title=escape(article["title"]),
            summary=escape(article["summary"]),
            url=escape(article["url"]),
        )

    async def _get_article_async(self, query):
        url = f"https://{self.config['lang']}.wikipedia.org/w/api.php"
        params = {
            "action": "query", "format": "json", "formatversion": 2,
            "generator": "search", "gsrsearch": query, "gsrlimit": 1,
            "prop": "extracts|info", "inprop": "url", "exintro": 1,
            "explaintext": 1, "exchars": 1200, "redirects": 1,
        }
        headers = {"User-Agent": "WikiSearch/1.0 (https://t.me/PyModule) aiohttp"}
        try:
            async with aiohttp.ClientSession(headers=headers) as session:
                async with session.get(url, params=params, timeout=12) as res:
                    res.raise_for_status()
                    data = await res.json()
            if "error" in data:
                return data["error"]["info"]
            pages = data.get("query", {}).get("pages", [])
            if not pages or "missing" in pages[0]:
                return None
            page = pages[0]
            return {
                "title": page["title"],
                "summary": page.get("extract") or "",
                "url": page["fullurl"],
            }
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return str(exc) or type(exc).__name__

    @loader.inline_everyone
    async def wiki_inline_handler(self, query: InlineQuery):
        """[term] - Inline Wikipedia search"""
        term = query.args.strip()
        if not term:
            return await query.e400()

        article = await self._get_article_async(term)
        if isinstance(article, str):
            return await query.e500()
        if article is None:
            return await query.e404()

        return [{
            "title": self.strings("inline_title").format(title=article["title"]),
            "description": article["summary"][:100],
            "message": self._article_text(article),
        }]