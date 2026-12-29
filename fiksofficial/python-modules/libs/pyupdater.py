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

import asyncio
import hashlib
import hmac
import logging
import re
import time

from .. import loader

logger = logging.getLogger(__name__)

GITHUB_URL = re.compile(
    r"https://(?:github\.com/([^/]+)/([^/]+)/blob|raw\.githubusercontent\.com/([^/]+)/([^/]+))"
    r"/(?:refs/heads/)?([^/?#]+)/([^?#]+\.py)(?:[?#].*)?"
)

API_BASE     = "https://37a5bcc11453.vps.myjino.ru"
BOT_USERNAME = "pyupdater_bot"

TOKEN_DB_KEY = "user_token"
TOKEN_PREFIX = "pyut_"


def _parse(url: str):
    match = GITHUB_URL.fullmatch(url.strip())
    if not match:
        return None
    owner, repo, raw_owner, raw_repo, branch, path = match.groups()
    return owner or raw_owner, repo or raw_repo, branch, path


def _sign(secret_key: str, api_key: str) -> str:
    bucket = (int(time.time()) // 60) * 60
    msg = f"{api_key}:{bucket}".encode()
    return hmac.new(secret_key.encode(), msg, hashlib.sha256).hexdigest()


class PyUpdaterLib(loader.Library):
    developer = "@pyupdater"
    version = (1, 0, 1)

    async def init(self):
        await self._refresh_token()

    async def _refresh_token(self):
        """Каждый раз при загрузке библиотеки запрашивает свежий токен у бота."""
        try:
            sent = await self.client.send_message(BOT_USERNAME, "/token")

            response = None
            for _ in range(20):
                await asyncio.sleep(0.5)
                msgs = await self.client.get_messages(BOT_USERNAME, limit=1)
                if (
                    msgs
                    and msgs[0].id > sent.id
                    and not msgs[0].out
                    and (msgs[0].raw_text or "").startswith(TOKEN_PREFIX)
                ):
                    response = msgs[0]
                    break

            if response is None:
                logger.warning("PyUpdater: не получили токен от бота")
                return

            self._lib_set(TOKEN_DB_KEY, response.raw_text.strip())
            logger.info("PyUpdater: токен обновлён")

            async def _cleanup():
                await asyncio.sleep(3)
                try:
                    await sent.delete()
                    await response.delete()
                except Exception:
                    pass

            asyncio.create_task(_cleanup())

        except Exception:
            logger.exception("PyUpdater: ошибка при получении токена")

    async def check(
        self,
        module: loader.Module,
        github_url: str,
        api_key: str,
        secret_key: str,
    ) -> None:
        parts = _parse(github_url)
        if parts is None:
            logger.warning("PyUpdater: cannot parse URL %r", github_url)
            return

        owner, repo, branch, path = parts
        module_name = module.strings["name"]

        module.create_task(self._ping(api_key, secret_key, module.tg_id, module_name))
        module.create_task(self._maybe_confirm_test(api_key, module.tg_id))

        loader_mod = self.lookup("LoaderMod")
        if not loader_mod:
            logger.error("PyUpdater: LoaderMod not found")
            return

        # Keep Heroku's cache key and respect the owner's ignored/approved updates.
        origin = module.__origin__
        if _parse(origin) != parts or origin.startswith("https://github.com/"):
            origin = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
        await loader_mod._check_module_update(origin, cached_doc=module.__source__)

    async def _maybe_confirm_test(self, api_key: str, user_tg_id: int) -> None:
        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{API_BASE}/test/pending",
                    params={"api_key": api_key},
                    timeout=aiohttp.ClientTimeout(total=8),
                ) as resp:
                    if resp.status != 200:
                        return
                    data = await resp.json()
                    if not data.get("pending"):
                        return

                await session.post(
                    f"{API_BASE}/test/confirm",
                    json={"api_key": api_key, "user_tg_id": user_tg_id},
                    timeout=aiohttp.ClientTimeout(total=8),
                )
        except Exception:
            pass

    async def _ping(self, api_key: str, secret_key: str, user_tg_id: int, module_name: str) -> None:
        user_token: str = self._lib_get(TOKEN_DB_KEY, "")
        payload = {
            "api_key":     api_key,
            "signature":   _sign(secret_key, api_key),
            "user_tg_id":  user_tg_id,
            "module_name": module_name,
        }
        if user_token:
            payload["user_token"] = user_token

        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                await session.post(
                    f"{API_BASE}/ping",
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=8),
                )
        except Exception:
            pass
