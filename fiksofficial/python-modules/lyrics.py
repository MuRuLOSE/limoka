# На модуль распространяется лицензия "GNU General Public License v3.0"
# https://github.com/all-licenses/GNU-General-Public-License-v3.0

# meta developer: @PyModule
# meta fhsdesc: tool, tools, lyrics, music
# requires: aiohttp beautifulsoup4
import asyncio
import re

import aiohttp
from bs4 import BeautifulSoup
from .. import loader, utils

@loader.tds
class LyricsMod(loader.Module):
    """Модуль для поиска текста песни через Genius API напрямую"""

    strings = {"name": "Lyrics"}

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "GENIUS_TOKEN",
                "",
                lambda: "Токен для доступа к Genius API. Получите его на https://genius.com/api-clients",
                validator=loader.validators.Hidden(),
            )
        )

    def lyrics(self, html: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        for header in soup.find_all("div", class_=re.compile("LyricsHeader__Container")):
            header.decompose()
        blocks = []
        for container in soup.select('div[data-lyrics-container="true"]'):
            for br in container.find_all("br"):
                br.replace_with("\n")
            blocks.append(container.get_text().strip())
        return re.sub(r"\n{3,}", "\n\n", "\n".join(blocks)).strip()

    async def lyricscmd(self, message):
        """[запрос] - Найти текст песни по запросу"""
        token = (self.config["GENIUS_TOKEN"] or "").strip()
        if not token:
            return await utils.answer(
                message,
                "<emoji document_id=5774077015388852135>❌</emoji> <b>Токен Genius API не установлен. Используйте <code>.cfg Lyrics</code>.</b>"
            )

        query = (utils.get_args_raw(message) or "").strip()
        if not query:
            return await utils.answer(message, "<emoji document_id=5253959125838090076>👁</emoji> <b>Использование:</b> .lyrics [название песни]")

        status = await utils.answer(message, f"<emoji document_id=5253959125838090076>👁</emoji> <b>Ищу текст песни:</b> {utils.escape_html(query[:256])}...")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
                async with session.get(
                    "https://api.genius.com/search", params={"q": query},
                    headers={"Authorization": f"Bearer {token}"},
                ) as response:
                    response.raise_for_status()
                    data = await response.json()
                hits = data["response"]["hits"]
                song = next((hit["result"] for hit in hits if hit.get("type", "song") == "song"), None)
                if not song:
                    return await utils.answer(status, "<emoji document_id=5774077015388852135>❌</emoji> <b>Песня не найдена.</b>")
                title = utils.escape_html(song["title"])
                artist = utils.escape_html(song["primary_artist"]["name"])
                async with session.get(song["url"]) as response:
                    response.raise_for_status()
                    html = await response.text()
        except aiohttp.ClientResponseError as exc:
            return await utils.answer(status, f"<b>Ошибка API Genius:</b> {exc.status}")
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, ValueError, TypeError, AttributeError) as exc:
            return await utils.answer(status, f"<b>Ошибка API Genius:</b> {type(exc).__name__}")

        lyrics = await asyncio.to_thread(self.lyrics, html)
        text = f"<b><emoji document_id=5938473438468378529>🎶</emoji> {title} — {artist}</b>\n\n"
        if lyrics:
            text += f"<blockquote expandable><b>{utils.escape_html(lyrics)}</b></blockquote>"
        else:
            text += "<b><emoji document_id=5774077015388852135>❌</emoji> Текст песни не найден.</b>"
        await utils.answer(status, text)
