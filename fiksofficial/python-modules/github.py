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
import logging
import re
from datetime import datetime, timezone
from html import escape
from time import monotonic

import aiohttp
from herokutl.errors import RPCError, UserAlreadyParticipantError, UserNotParticipantError
from herokutl.extensions import html
from herokutl.tl.functions.channels import EditAdminRequest, InviteToChannelRequest
from herokutl.tl.functions.messages import AddChatUserRequest, EditChatAdminRequest
from herokutl.tl.types import Channel, Chat, ChatAdminRights, Message

from .. import loader, utils

logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
HEADERS_BASE = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

E = {
    "push":        "🔨",
    "issue_open":  "🟢",
    "issue_close": "🔴",
    "pr_open":     "🟢",
    "pr_merge":    "🟣",
    "pr_close":    "🔴",
    "release":     "🚀",
    "prerelease":  "⚠️",
}

EVENT_LABELS = {
    "push":         "🔨 Push",
    "issues":       "🐛 Issues",
    "pull_request": "🔀 Pull Requests",
    "release":      "🚀 Releases",
    "star":         "⭐ Stars",
}


def _sanitize_body(text: str, max_len: int = 300) -> str:
    if not text:
        return ""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    text = re.sub(r"<details[^>]*>.*?</details>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<summary[^>]*>.*?</summary>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<img[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"</?[a-zA-Z][^>]*>", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_len:
        text = text[:max_len].rstrip() + "…"
    return escape(text)


@loader.tds
class GitHubMod(loader.Module):
    """GitHub repository monitor — commits, issues, PRs, releases and stars"""

    strings = {
        "name": "GitHubMonitor",
        "setup_welcome": (
            "🐙 <b>GitHub Monitor</b>\n\n"
            "Choose a destination to configure.\n"
            "Each channel/group has its own repository list and settings.\n"
            "Notifications are sent on behalf of the bot."
        ),
        "enter_dest": (
            "{icon} <b>{label} setup</b>\n\n"
            "Enter the <b>@username or ID</b> of the {label_lc}.\n"
            "The bot will be added as admin automatically."
        ),
        "dest_not_found": (
            "❌ <b>Chat not found.</b>\n\n"
            "Check the @username or ID and try again.\n"
            "Make sure you are an admin of that chat."
        ),
        "dest_configured": (
            "✅ <b>{label}</b> configured: <b>{title}</b>\n\n"
            "Now add the first repository to track\n"
            "in <code>owner/repo</code> format:"
        ),
        "bot_invite_fail": (
            "⚠️ Could not add the bot automatically.\n"
            "Please add <code>{bot}</code> as admin with <b>Post Messages</b> right manually,\n"
            "then open <code>.github</code> again."
        ),
        "dest_removed": "🗑 <b>{title}</b> removed.",
        "repo_already": "⚠️ <code>{repo}</code> is already tracked in <b>{title}</b>.",
        "repo_not_tracked": "⚠️ <code>{repo}</code> is not tracked in <b>{title}</b>.",
        "repo_not_found": "❌ Repository <code>{repo}</code> not found or inaccessible.",
        "repo_added": "✅ Added <code>{repo}</code> to <b>{title}</b>.",
        "repo_removed": "✅ Removed <code>{repo}</code> from <b>{title}</b>.",
        "no_dests": (
            "❌ <b>No destinations configured.</b>\n\n"
            "Run <code>.github</code> to set up a channel or group."
        ),
        "setup_canceled": "❌ Setup canceled.",
        "panel_title": (
            "{icon} <b>{title}</b>\n\n"
            "📦 <b>Repositories:</b> {repos}\n"
            "📣 <b>Events:</b> {events}\n"
            "⏱ <b>Interval:</b> {interval}s\n"
            "🔑 <b>Token:</b> {token}"
        ),
        "panel_repos_empty": "none",
        "interval_invalid": "❌ Enter a number between 60 and 3600.",
        "rate_limit": (
            "⚠️ <b>GitHub API rate limit.</b>\n"
            "Resets at <code>{reset}</code>.\n"
            "Set a personal token in the destination panel."
        ),
        "dests_list": "📋 <b>Configured destinations:</b>\n\n{list}",
        "notify_push_header": (
            "<b>📏 On </b>"
            "<a href='https://github.com/{repo}'><b>{repo}:{branch}</b></a>"
            "<b> new commits!</b>\n"
            "{count} commits pushed.\n"
            "<a href='{compare}'>Compare changes</a>"
        ),
        "notify_push_commit": (
            "\n<blockquote expandable><b>Commit </b>"
            "<a href='{url}'><b>#{sha}</b></a>"
            "<b> by <i>{name} (</i></b>"
            "<a href='https://github.com/{login}'><b><i>@{login}</i></b></a>"
            "<b><i>)</i></b>\n"
            "<i>{msg}</i>\n\n"
            "{files_section}"
            "{diff_section}"
            "</blockquote>"
        ),
        "notify_push_footer": "",
        "notify_push_created": "<b>🔧 Created files:</b>\n<code>{files}</code>\n\n",
        "notify_push_removed": "<b>🗑 Removed files:</b>\n<code>{files}</code>\n\n",
        "notify_push_modified": "<b>🖊 Modified files:</b>\n<code>{files}</code>\n\n",
        "notify_push_diff": "<b>⌨️ Diff:</b>\n➕ {added}\n➖ {removed}\n",
        "notify_push_empty": (
            "<b>📏 On </b>"
            "<a href='https://github.com/{repo}'><b>{repo}:{branch}</b></a>"
            "<b> new empty push</b>"
        ),
        "notify_issue": (
            "<b>{e} On </b><a href='{url}'><b>{repo}</b></a>"
            "<b> {action} issue!</b>\n\n"
            "<i>{title}</i>\n"
            "<a href='{url}'>#{num}</a> by "
            "<a href='https://github.com/{author}'><i>@{author}</i></a>"
        ),
        "notify_pr": (
            "<b>{e} On </b><a href='https://github.com/{repo}'><b>{repo}</b></a>"
            "<b> {action} pull request!</b>\n\n"
            "<i>{title}</i>\n"
            "<blockquote expandable>{body}</blockquote>\n\n"
            "User: <a href='https://github.com/{author}'><i>@{author}</i></a>\n\n"
            "<a href='{url}'>#{num}</a>"
        ),
        "notify_release": (
            "<b>{e} On </b><a href='https://github.com/{repo}'><b>{repo}</b></a>"
            "<b> {action} release!</b>\n\n"
            "🏷 <code>{tag}</code> · <b>{name}</b>\n"
            "👤 <a href='https://github.com/{author}'><i>@{author}</i></a>\n"
            "<a href='{url}'>Open release</a>"
        ),
        "notify_star_added": (
            "<b>⭐️ On </b><a href='https://github.com/{repo}'><b>{repo}</b></a>"
            "<b> added star!</b>\n\n"
            "Total stars: <i>{stars}</i>\n"
            "User: <a href='https://github.com/{user}'><i>@{user}</i></a>"
        ),
        "notify_star_removed": (
            "<b>💔 On </b><a href='https://github.com/{repo}'><b>{repo}</b></a>"
            "<b> removed star!</b>\n\n"
            "Total stars: <i>{stars}</i>\n"
            "User: <a href='https://github.com/{user}'><i>@{user}</i></a>"
        ),
        "_cfg_interval": "Default polling interval in seconds (60–3600). Overridden per destination.",
        "star_label": "⭐ Stars",
        "_cfg_token": (
            "Default GitHub token for destinations without a personal token.\n"

            "Without token: 60 req/h. With token: 5000 req/h.\n"
            "Create at: github.com/settings/tokens"
        ),
        "push_label": "🔨 Push",
        "issues_label": "🐛 Issues",
        "pull_request_label": "🔀 Pull Requests",
        "release_label": "🚀 Releases",
        "token_set": "✅ set",
        "token_not_set": "❌ not set",
        "btn_channel": "➕ Channel",
        "btn_group": "➕ Group",
        "btn_close": "✖️ Close",
        "btn_back": "◀️ Back",
        "btn_skip": "⏩ Skip",
        "btn_add_repo": "➕ Add repository",
        "btn_set_interval": "⏱ Set interval",
        "btn_set_token": "🔑 Set token",
        "btn_clear_token": "🔑 Clear token",
        "btn_remove": "🗑 Remove",
        "btn_enter_dest": "✏️ Enter {label} username / ID",
        "btn_add_repo_confirm": "✏️ Add repository",
        "input_dest": "@username or ID of the {label}",
        "input_repo": "owner/repo  (e.g. torvalds/linux)",
        "input_interval": "Interval in seconds  (60 – 3600)",
        "input_token": "GitHub Personal Access Token",
        "repo_invalid_format": "❌ Invalid format. Use <code>owner/repo</code>.",
        "checking_repo": "🔍 Checking repository...",
        "issue_opened": "opened",
        "issue_closed": "closed",
        "pr_merged": "merged",
        "pr_closed": "closed",
        "pr_opened": "opened",
        "release_prerelease": "pre-release",
        "release_published": "published",
        "dest_label_channel": "Channel",
        "dest_label_group": "Group",
    }

    strings_ru = {
        "name": "GitHubMonitor",
        "_cls_doc": "Мониторинг GitHub репозиториев — коммиты, issues, PR, релизы и звёзды",

        "setup_welcome": (
            "🐙 <b>GitHub Monitor</b>\n\n"
            "Выберите назначение для настройки.\n"
            "У каждого канала/группы свой список репозиториев и настройки.\n"
            "Уведомления отправляются от имени бота."
        ),
        "enter_dest": (
            "{icon} <b>Настройка: {label}</b>\n\n"
            "Введите <b>@username или ID</b>.\n"
            "Бот будет добавлен администратором автоматически."
        ),
        "dest_not_found": (
            "❌ <b>Чат не найден.</b>\n\n"
            "Проверьте @username или ID.\n"
            "Убедитесь, что вы администратор этого чата."
        ),
        "dest_configured": (
            "✅ <b>{label}</b> настроен: <b>{title}</b>\n\n"
            "Теперь добавьте первый репозиторий для отслеживания\n"
            "в формате <code>owner/repo</code>:"
        ),
        "bot_invite_fail": (
            "⚠️ Не удалось добавить бота автоматически.\n"
            "Добавьте <code>{bot}</code> вручную как администратора с правом <b>Публикация сообщений</b>,\n"
            "затем откройте <code>.github</code> снова."
        ),
        "dest_removed": "🗑 <b>{title}</b> удалён.",
        "repo_already": "⚠️ <code>{repo}</code> уже отслеживается в <b>{title}</b>.",
        "repo_not_tracked": "⚠️ <code>{repo}</code> не отслеживается в <b>{title}</b>.",
        "repo_not_found": "❌ Репозиторий <code>{repo}</code> не найден или недоступен.",
        "repo_added": "✅ Репозиторий <code>{repo}</code> добавлен в <b>{title}</b>.",
        "repo_removed": "✅ Репозиторий <code>{repo}</code> удалён из <b>{title}</b>.",
        "no_dests": (
            "❌ <b>Нет настроенных назначений.</b>\n\n"
            "Запустите <code>.github</code> чтобы добавить канал или группу."
        ),
        "setup_canceled": "❌ Настройка отменена.",
        "panel_title": (
            "{icon} <b>{title}</b>\n\n"
            "📦 <b>Репозитории:</b> {repos}\n"
            "📣 <b>События:</b> {events}\n"
            "⏱ <b>Интервал:</b> {interval} сек\n"
            "🔑 <b>Токен:</b> {token}"
        ),
        "panel_repos_empty": "нет",
        "interval_invalid": "❌ Введите число от 60 до 3600.",
        "rate_limit": (
            "⚠️ <b>GitHub API rate limit.</b>\n"
            "Сброс в <code>{reset}</code>.\n"
            "Установите токен в панели назначения."
        ),
        "dests_list": "📋 <b>Настроенные назначения:</b>\n\n{list}",
        "notify_push_header": (
            "<b>📏 На </b>"
            "<a href='https://github.com/{repo}'><b>{repo}:{branch}</b></a>"
            "<b> новые коммиты!</b>\n"
            "{count} коммитов отправлено.\n"
            "<a href='{compare}'>Сравнить изменения</a>"
        ),
        "notify_push_commit": (
            "\n<blockquote expandable><b>Коммит </b>"
            "<a href='{url}'><b>#{sha}</b></a>"
            "<b> от <i>{name} (</i></b>"
            "<a href='https://github.com/{login}'><b><i>@{login}</i></b></a>"
            "<b><i>)</i></b>\n"
            "<i>{msg}</i>\n\n"
            "{files_section}"
            "{diff_section}"
            "</blockquote>"
        ),
        "notify_push_footer": "",
        "notify_push_created": "<b>🔧 Созданные файлы:</b>\n<code>{files}</code>\n\n",
        "notify_push_removed": "<b>🗑 Удалённые файлы:</b>\n<code>{files}</code>\n\n",
        "notify_push_modified": "<b>🖊 Изменённые файлы:</b>\n<code>{files}</code>\n\n",
        "notify_push_diff": "<b>⌨️ Diff:</b>\n➕ {added}\n➖ {removed}\n",
        "notify_push_empty": (
            "<b>📏 На </b>"
            "<a href='https://github.com/{repo}'><b>{repo}:{branch}</b></a>"
            "<b> пустой push</b>"
        ),
        "notify_issue": (
            "<b>{e} На </b><a href='{url}'><b>{repo}</b></a>"
            "<b> {action} issue!</b>\n\n"
            "<i>{title}</i>\n"
            "<a href='{url}'>#{num}</a> от "
            "<a href='https://github.com/{author}'><i>@{author}</i></a>"
        ),
        "notify_pr": (
            "<b>{e} На </b><a href='https://github.com/{repo}'><b>{repo}</b></a>"
            "<b> {action} pull request!</b>\n\n"
            "<i>{title}</i>\n"
            "<blockquote expandable>{body}</blockquote>\n\n"
            "Пользователь: <a href='https://github.com/{author}'><i>@{author}</i></a>\n\n"
            "<a href='{url}'>#{num}</a>"
        ),
        "notify_release": (
            "<b>{e} На </b><a href='https://github.com/{repo}'><b>{repo}</b></a>"
            "<b> {action} релиз!</b>\n\n"
            "🏷 <code>{tag}</code> · <b>{name}</b>\n"
            "👤 <a href='https://github.com/{author}'><i>@{author}</i></a>\n"
            "<a href='{url}'>Открыть релиз</a>"
        ),
        "notify_star_added": (
            "<b>⭐️ На </b><a href='https://github.com/{repo}'><b>{repo}</b></a>"
            "<b> добавлена звезда!</b>\n\n"
            "Всего звёзд: <i>{stars}</i>\n"
            "Пользователь: <a href='https://github.com/{user}'><i>@{user}</i></a>"
        ),
        "notify_star_removed": (
            "<b>💔 На </b><a href='https://github.com/{repo}'><b>{repo}</b></a>"
            "<b> убрана звезда!</b>\n\n"
            "Всего звёзд: <i>{stars}</i>\n"
            "Пользователь: <a href='https://github.com/{user}'><i>@{user}</i></a>"
        ),
        "_cfg_interval": "Интервал опроса по умолчанию (60–3600 сек). Переопределяется в настройках назначения.",
        "star_label": "⭐ Звёзды",
        "_cfg_token": (
            "Глобальный GitHub-токен для назначений без персонального токена.\n"

            "Без токена: 60 запросов/час. С токеном: 5000.\n"
            "Создать: github.com/settings/tokens"
        ),
        "push_label": "🔨 Push",
        "issues_label": "🐛 Issues",
        "pull_request_label": "🔀 Pull Requests",
        "release_label": "🚀 Релизы",
        "token_set": "✅ установлен",
        "token_not_set": "❌ не установлен",
        "btn_channel": "➕ Канал",
        "btn_group": "➕ Группа",
        "btn_close": "✖️ Закрыть",
        "btn_back": "◀️ Назад",
        "btn_skip": "⏩ Пропустить",
        "btn_add_repo": "➕ Добавить репозиторий",
        "btn_set_interval": "⏱ Установить интервал",
        "btn_set_token": "🔑 Установить токен",
        "btn_clear_token": "🔑 Очистить токен",
        "btn_remove": "🗑 Удалить",
        "btn_enter_dest": "✏️ Ввести {label} username / ID",
        "btn_add_repo_confirm": "✏️ Добавить репозиторий",
        "input_dest": "{label}: @username или ID",
        "input_repo": "owner/repo  (например: torvalds/linux)",
        "input_interval": "Интервал в секундах  (60 – 3600)",
        "input_token": "GitHub Personal Access Token",
        "repo_invalid_format": "❌ Неверный формат. Используйте <code>owner/repo</code>.",
        "checking_repo": "🔍 Проверяю репозиторий...",
        "issue_opened": "открыт",
        "issue_closed": "закрыт",
        "pr_merged": "смёрджен",
        "pr_closed": "закрыт",
        "pr_opened": "открыт",
        "release_prerelease": "пре-релиз",
        "release_published": "опубликован",
        "dest_label_channel": "Канал",
        "dest_label_group": "Группа",
    }

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "interval",
                300,
                lambda: self.strings["_cfg_interval"],
                validator=loader.validators.Integer(minimum=60, maximum=3600),
            ),
            loader.ConfigValue(
                "github_token",
                None,
                lambda: self.strings["_cfg_token"],
                validator=loader.validators.Hidden(
                    loader.validators.Union(
                        loader.validators.String(),
                        loader.validators.NoneType(),
                    )
                ),
            ),
        )
        self._session = None
        self._seen = {}
        self._last_poll = {}

    async def client_ready(self):
        raw = self.db.get("GitHubMod", "dests", {})
        self._dests = {}
        if isinstance(raw, dict):
            for cid, dest in raw.items():
                if not isinstance(dest, dict) or not re.fullmatch(r"-\d+", str(cid)):
                    continue
                if not isinstance(dest.get("repos"), dict):
                    dest["repos"] = {}
                else:
                    dest["repos"] = {
                        repo: state for repo, state in dest["repos"].items()
                        if isinstance(state, dict) and self._valid_repo(repo)
                    }
                if not isinstance(dest.get("events"), list):
                    dest["events"] = list(EVENT_LABELS)
                else:
                    dest["events"] = [event for event in EVENT_LABELS if event in dest["events"]]
                interval = dest.get("interval")
                if not isinstance(interval, int) or not 60 <= interval <= 3600:
                    dest.pop("interval", None)
                self._dests[str(cid)] = dest

    async def on_unload(self):
        if self._session is not None:
            await self._session.close()

    def _save_dests(self):
        self.db.set("GitHubMod", "dests", self._dests)

    async def _resolve_peer(self, peer_str: str):
        peer_str = peer_str.strip()
        try:
            ident = int(peer_str) if peer_str.lstrip("-").isdigit() else peer_str
            return await self._client.get_entity(ident)
        except (ValueError, RPCError, OSError, asyncio.TimeoutError):
            return None

    async def _invite_bot(self, peer) -> bool:
        bot = self.inline.bot_username
        broadcast = isinstance(peer, Channel) and peer.broadcast
        try:
            try:
                permissions = await self._client.get_permissions(peer, bot)
                if permissions.is_admin and (not broadcast or permissions.post_messages):
                    return True
            except UserNotParticipantError:
                try:
                    if isinstance(peer, Chat):
                        await self._client(AddChatUserRequest(peer.id, bot, fwd_limit=0))
                    else:
                        await self._client(InviteToChannelRequest(peer, [bot]))
                except UserAlreadyParticipantError:
                    pass

            if isinstance(peer, Chat):
                return await self._client(EditChatAdminRequest(peer.id, bot, is_admin=True))
            rights = ChatAdminRights(post_messages=True) if broadcast else ChatAdminRights(other=True)
            await self._client(EditAdminRequest(peer, bot, rights, rank="GitHub"))
            return True
        except (RPCError, ValueError, OSError, asyncio.TimeoutError) as e:
            logger.warning("GitHubMod: bot setup failed in %s: %s", peer.id, e)
            return False

    async def _api_get(self, path, chat_id_str, extra_headers=None, *, pagination=None):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers=HEADERS_BASE, timeout=aiohttp.ClientTimeout(total=20))
        dest = self._dests.get(chat_id_str)
        if dest is None:
            return None, None
        token = dest.get("token") or self.config["github_token"]
        headers = dict(extra_headers or {})
        if token:
            headers["Authorization"] = f"Bearer {token.strip()}"
        try:
            async with self._session.get(f"{GITHUB_API}{path}", headers=headers) as resp:
                if resp.status == 429 or (resp.status == 403 and (
                    resp.headers.get("X-RateLimit-Remaining") == "0" or "Retry-After" in resp.headers
                )):
                    reset = resp.headers.get("X-RateLimit-Reset")
                    dt = datetime.fromtimestamp(int(reset), timezone.utc).strftime("%H:%M:%S UTC") if reset else "—"
                    logger.warning("GitHubMod: rate limited (%s), resets %s", chat_id_str, dt)
                    return None, dt
                if resp.status != 200:
                    logger.warning("GitHubMod: %s → %s", path, resp.status)
                    return None, None
                if pagination is not None:
                    for rel in ("next", "last"):
                        if rel in resp.links:
                            pagination[rel] = int(resp.links[rel]["url"].query["page"])
                return await resp.json(), None
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            logger.warning("GitHubMod: request failed %s: %s", path, type(e).__name__)
            return None, None

    @staticmethod
    def _valid_repo(repo):
        return re.fullmatch(r"[a-zA-Z0-9-]+/(?!\.{1,2}$)[a-zA-Z0-9_.-]+", repo)

    async def _check_repo(self, repo: str, chat_id_str: str) -> tuple[bool, str | None]:
        data, rl = await self._api_get(f"/repos/{repo}", chat_id_str)
        return data is not None, rl

    async def _fetch_pages(self, path, cid, since=None, timestamp=None):
        items = []
        page = 1
        while True:
            pages = {}
            data, _ = await self._api_get(f"{path}&page={page}", cid, pagination=pages)
            if not isinstance(data, list):
                return None
            for item in data:
                if timestamp and (item.get(timestamp) or "") < since:
                    return items
                items.append(item)
            if not data or pages.get("next", 0) <= page:
                return items
            page = pages["next"]

    async def _fetch_commits(self, repo: str, since: str, cid: str):
        data = await self._fetch_pages(f"/repos/{repo}/commits?since={since}&per_page=100", cid)
        if data:
            data.reverse()
        return data

    async def _format_commits(self, repo, commits, cid):
        # GitHub lists the default branch newest first. Enrich only unseen commits.
        info, _ = await self._api_get(f"/repos/{repo}", cid)
        branch = info.get("default_branch") if info else None
        for i in range(max(0, len(commits) - 5), len(commits)):
            sha = commits[i]["sha"]
            detail, _ = await self._api_get(f"/repos/{repo}/commits/{sha}", cid)
            if isinstance(detail, dict):
                commits[i] = detail
        return self._fmt_push(repo, commits, branch=branch or "?")

    async def _fetch_issues(self, repo: str, since: str, cid: str):
        data = await self._fetch_pages(
            f"/repos/{repo}/issues?state=all&since={since}&per_page=100&sort=updated", cid
        )
        if not isinstance(data, list):
            return None
        return [i for i in data if "pull_request" not in i]

    async def _fetch_prs(self, repo: str, since: str, cid: str):
        return await self._fetch_pages(
            f"/repos/{repo}/pulls?state=all&per_page=100&sort=updated&direction=desc", cid,
            since=since, timestamp="updated_at",
        )

    async def _fetch_releases(self, repo: str, since: str, cid: str):
        data, _ = await self._api_get(f"/repos/{repo}/releases?per_page=100", cid)
        if not isinstance(data, list):
            return None
        return [r for r in data if (r.get("published_at") or "") >= since]

    async def _fetch_stargazers(self, repo: str, since: str, cid: str):
        path = f"/repos/{repo}/stargazers?per_page=100"
        headers = {"Accept": "application/vnd.github.star+json"}
        pages = {}
        first, _ = await self._api_get(path, cid, headers, pagination=pages)
        if not isinstance(first, list):
            return None
        # The first page is the oldest, not the most recent.
        result = []
        total = None
        for page in range(pages.get("last", 1), 0, -1):
            data = first
            if page != 1:
                data, _ = await self._api_get(f"{path}&page={page}", cid, headers)
                if not isinstance(data, list):
                    return None
            if total is None:
                total = (page - 1) * 100 + len(data)
            for item in reversed(data):
                starred_at = item.get("starred_at") or ""
                if starred_at < since:
                    result.reverse()
                    return result
                result.append({
                    "action": "created", "sender": item.get("user"), "starred_at": starred_at,
                    "repository": {"stargazers_count": total},
                })
        result.reverse()
        return result

    def _fmt_push(self, repo: str, commits: list, branch: str = "main", compare_url: str = "") -> list[str]:
        branch = escape(branch)
        if not commits:
            return [self.strings("notify_push_empty").format(repo=repo, branch=branch)]

        commit_blocks = []
        for c in commits:
            commit = c.get("commit", {})
            login = (c.get("author") or {}).get("login", "")
            name = escape((commit.get("author") or {}).get("name") or login or "unknown")
            sha = c.get("sha", "")[:7]
            msg = escape(commit.get("message", "").partition("\n")[0][:120])

            files_section = ""
            diff_section = ""
            stats = c.get("stats", {})
            files = c.get("files", [])
            if files:
                for status, label in (("added", "created"), ("removed", "removed"), ("modified", "modified"), ("renamed", "modified")):
                    names = "\n".join(f["filename"] for f in files if f.get("status") == status)
                    if names:
                        if len(names) > 1000:
                            names = names[:1000] + "…"
                        files_section += self.strings("notify_push_" + label).format(files=escape(names))
            if stats.get("additions") or stats.get("deletions"):
                diff_section = self.strings("notify_push_diff").format(
                    added=stats.get("additions", 0),
                    removed=stats.get("deletions", 0),
                )
            commit_blocks.append(self.strings("notify_push_commit").format(
                url=escape(c.get("html_url", "#")),
                sha=sha, name=name, login=escape(login or "unknown"),
                msg=msg, files_section=files_section, diff_section=diff_section,
            ))

        pusher = (commits[-1].get("author") or {}).get("login", "") if commits else ""
        # Build compare URL: oldest_sha...newest_sha (GitHub shows diff between them)
        if not compare_url and len(commits) >= 2:
            parents = commits[0].get("parents") or [commits[0]]
            old_sha = parents[0]["sha"][:12]
            new_sha = commits[-1].get("sha", "")[:12]
            compare_url = f"https://github.com/{repo}/compare/{old_sha}...{new_sha}"
        elif not compare_url:
            compare_url = commits[-1].get("html_url", f"https://github.com/{repo}")

        msg = self.strings("notify_push_header").format(
            repo=repo, branch=branch,
            count=len(commits), compare=escape(compare_url),
        )
        msg += "".join(commit_blocks)
        msg += self.strings("notify_push_footer").format(login=pusher)
        return [msg]

    def _fmt_issues(self, repo: str, issues: list) -> list[str]:
        return [
            self.strings("notify_issue").format(
                e=E["issue_open" if i.get("state") == "open" else "issue_close"],
                action=self.strings("issue_opened") if i.get("state") == "open" else self.strings("issue_closed"),
                repo=repo,
                url=i.get("html_url", "#"),
                num=i.get("number", "?"),
                title=escape(i.get("title", "")[:100]),
                author=(i.get("user") or {}).get("login", "unknown"),
            )
            for i in reversed(issues)
        ]

    def _fmt_prs(self, repo: str, prs: list) -> list[str]:
        msgs = []
        for pr in reversed(prs):
            merged = pr.get("merged_at") is not None
            state = pr.get("state", "open")
            if merged:
                e_key, action = "pr_merge", self.strings("pr_merged")
            elif state == "closed":
                e_key, action = "pr_close", self.strings("pr_closed")
            else:
                e_key, action = "pr_open", self.strings("pr_opened")
            raw_body = pr.get("body") or ""
            body = _sanitize_body(raw_body, max_len=300)
            msgs.append(self.strings("notify_pr").format(
                e=E[e_key], action=action, repo=repo,
                url=pr.get("html_url", "#"),
                num=pr.get("number", "?"),
                title=escape(pr.get("title", "")[:100]),
                body=body,
                author=(pr.get("user") or {}).get("login", "unknown"),
            ))
        return msgs

    def _fmt_releases(self, repo: str, releases: list) -> list[str]:
        return [
            self.strings("notify_release").format(
                e=E["prerelease" if r.get("prerelease") else "release"],
                action=self.strings("release_prerelease") if r.get("prerelease") else self.strings("release_published"),
                repo=repo,
                tag=escape(r.get("tag_name", "")[:300]),
                name=escape((r.get("name") or r.get("tag_name", ""))[:300]),
                author=(r.get("author") or {}).get("login", "unknown"),
                url=escape(r.get("html_url", "#")),
            )
            for r in reversed(releases)
        ]


    def _fmt_star(self, repo: str, stars_data: list) -> list[str]:
        msgs = []
        for s in stars_data:
            action = s.get("action", "created")
            user = (s.get("sender") or {}).get("login", "unknown")
            stars = (s.get("repository") or {}).get("stargazers_count", "?")
            key = "notify_star_added" if action == "created" else "notify_star_removed"
            msgs.append(self.strings(key).format(repo=repo, stars=stars, user=user))
        return msgs

    @loader.loop(interval=5, autostart=True, wait_before=True)
    async def poller(self):
        for cid, dest in list(self._dests.items()):
            now = monotonic()
            interval = dest.get("interval", self.config["interval"])
            if cid in self._last_poll and now - self._last_poll[cid] < interval:
                continue
            if not dest["repos"] or self._dests.get(cid) is not dest:
                continue
            self._last_poll[cid] = now
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            try:
                await self._poll_dest(cid, dest, now_iso)
            except Exception:
                logger.exception("GitHubMod: error polling %s", cid)
            self._save_dests()

    @staticmethod
    def _identity(event, item):
        if event == "push":
            return item["sha"], True
        if event in ("issues", "pull_request"):
            return item["number"], "merged" if item.get("merged_at") else item["state"]
        if event == "release":
            return item.get("id", item.get("tag_name")), True
        return (item.get("sender") or {}).get("login"), item["starred_at"]

    async def _poll_dest(self, cid_str: str, dest: dict, now_iso: str):
        handlers = {
            "push": (self._fetch_commits, self._format_commits),
            "issues": (self._fetch_issues, self._fmt_issues),
            "pull_request": (self._fetch_prs, self._fmt_prs),
            "release": (self._fetch_releases, self._fmt_releases),
            "star": (self._fetch_stargazers, self._fmt_star),
        }
        for repo, state in list(dest["repos"].items()):
            checked = state.setdefault("checked", {})
            for event, (fetch, render) in handlers.items():
                if self._dests.get(cid_str) is not dest or dest["repos"].get(repo) is not state:
                    break
                if event not in dest.get("events", EVENT_LABELS):
                    checked[event] = now_iso
                    continue
                since = checked.get(event) or state.get("last_checked") or now_iso
                items = await fetch(repo, since, cid_str)
                if items is None:
                    continue  # Keep the old cursor on HTTP failures and rate limits.
                pending = []
                updates = {}
                for item in items:
                    identity, phase = self._identity(event, item)
                    key = (cid_str, repo, event, identity)
                    if self._seen.get(key) == phase:
                        continue
                    if event in ("issues", "pull_request") and key not in self._seen:
                        # Comments and title edits also change updated_at.
                        changed = item.get("closed_at") or item.get("created_at")
                        if changed and changed < since:
                            self._seen[key] = phase
                            continue
                    pending.append(item)
                    if event == "push":
                        updates[key] = phase
                if pending:
                    if event == "push":
                        messages = await render(repo, pending, cid_str)
                    else:
                        messages = render(repo, pending)
                        # Issue, PR and release formatters emit oldest first.
                        if event != "star":
                            pending.reverse()
                    for index, text in enumerate(messages):
                        if self._dests.get(cid_str) is not dest or dest["repos"].get(repo) is not state:
                            return
                        if event not in dest.get("events", EVENT_LABELS):
                            break
                        parts = utils.smart_split(*html.parse(text)) if len(text) > 2048 else (text,)
                        for part in parts:
                            await self.inline.bot.send_message(
                                int(cid_str), part, parse_mode="HTML", disable_web_page_preview=True
                            )
                        if event == "push":
                            self._seen.update(updates)
                        else:
                            identity, phase = self._identity(event, pending[index])
                            self._seen[cid_str, repo, event, identity] = phase
                checked[event] = now_iso
            if len(checked) == len(handlers):
                state["last_checked"] = min(checked.values())
            if len(self._seen) > 2000:
                self._seen = dict(list(self._seen.items())[-1000:])

    def _panel_text(self, dest: dict) -> str:
        repos = dest.get("repos", {})
        events = dest.get("events", list(EVENT_LABELS.keys()))
        token = dest.get("token") or self.config["github_token"]
        return self.strings("panel_title").format(
            icon="📢" if dest.get("type") == "channel" else "👥",
            title=escape(dest.get("title", "?")),
            repos=", ".join(f"<code>{escape(r)}</code>" for r in repos)
            or self.strings("panel_repos_empty"),
            events=" · ".join(self.strings(e + "_label") for e in events),
            interval=dest.get("interval", self.config["interval"]),
            token=self.strings("token_set") if token else self.strings("token_not_set"),
        )

    def _panel_markup(self, cid_str: str, dest: dict) -> list:
        events = dest.get("events", list(EVENT_LABELS.keys()))
        repos = dest.get("repos", {})
        markup = []

        for e_key in EVENT_LABELS:
            markup.append([{
                "text": ("✅ " if e_key in events else "☑️ ") + self.strings(e_key + "_label"),
                "callback": self._cb_toggle_event,
                "args": (cid_str, e_key),
            }])

        markup.append([{
            "text": self.strings("btn_add_repo"),
            "input": self.strings("input_repo"),
            "handler": self._cb_add_repo,
            "kwargs": {"cid_str": cid_str},
        }])

        for repo in repos:
            markup.append([{
                "text": self.strings("btn_remove") + f" {repo}",
                "callback": self._cb_remove_repo,
                "args": (cid_str, repo),
            }])

        markup.append([{
            "text": self.strings("btn_set_interval"),
            "input": self.strings("input_interval"),
            "handler": self._cb_set_interval,
            "kwargs": {"cid_str": cid_str},
        }])
        markup.append([{
            "text": self.strings("btn_set_token"),
            "input": self.strings("input_token"),
            "handler": self._cb_set_token,
            "kwargs": {"cid_str": cid_str},
        }])
        markup.append([
            {"text": self.strings("btn_clear_token"), "callback": self._cb_clear_token, "args": (cid_str,)},
            {"text": self.strings("btn_remove"), "callback": self._cb_remove_dest, "args": (cid_str,)},
        ])
        markup.append([{"text": self.strings("btn_back"), "callback": self._cb_main_menu}])
        return markup

    async def _render_main_menu(self, call_or_msg):
        dests = self._dests
        text = self.strings("setup_welcome")
        markup = []
        for cid_str, dest in dests.items():
            if not isinstance(dest, dict):
                continue
            icon = "📢" if dest.get("type") == "channel" else "👥"
            markup.append([{
                "text": icon + " " + dest.get("title", cid_str),
                "callback": self._cb_open_panel,
                "args": (cid_str,),
            }])
        markup.append([
            {"text": self.strings("btn_channel"), "callback": self._cb_add_dest, "args": ("channel",)},
            {"text": self.strings("btn_group"), "callback": self._cb_add_dest, "args": ("group",)},
        ])
        markup.append([{"text": self.strings("btn_close"), "action": "close"}])

        if isinstance(call_or_msg, Message):
            await self.inline.form(message=call_or_msg, text=text, reply_markup=markup, force_me=True)
        else:
            await call_or_msg.edit(text, reply_markup=markup)


    async def _cb_main_menu(self, call):
        await self._render_main_menu(call)

    async def _cb_open_panel(self, call, cid_str: str):
        dest = self._dests.get(cid_str)
        if dest is None:
            return await self._render_main_menu(call)
        await call.edit(self._panel_text(dest), reply_markup=self._panel_markup(cid_str, dest))

    async def _cb_toggle_event(self, call, cid_str: str, event: str):
        dests = self._dests
        if cid_str not in dests:
            return await self._render_main_menu(call)
        events = dests[cid_str]["events"]
        if event in events:
            events.remove(event)
        else:
            events.append(event)
        self._save_dests()
        dest = dests[cid_str]
        await call.edit(self._panel_text(dest), reply_markup=self._panel_markup(cid_str, dest))

    async def _cb_remove_repo(self, call, cid_str: str, repo: str):
        dests = self._dests
        if cid_str not in dests:
            return await self._render_main_menu(call)
        dests[cid_str]["repos"].pop(repo, None)
        self._save_dests()
        dest = dests[cid_str]
        await call.edit(self._panel_text(dest), reply_markup=self._panel_markup(cid_str, dest))

    async def _cb_clear_token(self, call, cid_str: str):
        dests = self._dests
        if cid_str not in dests:
            return await self._render_main_menu(call)
        dests[cid_str].pop("token", None)
        self._save_dests()
        dest = dests[cid_str]
        await call.edit(self._panel_text(dest), reply_markup=self._panel_markup(cid_str, dest))

    async def _cb_remove_dest(self, call, cid_str: str):
        dests = self._dests
        title = dests.get(cid_str, {}).get("title", cid_str)
        dests.pop(cid_str, None)
        self._save_dests()
        self._last_poll.pop(cid_str, None)
        await call.edit(self.strings("dest_removed").format(title=escape(title)))

    async def _cb_add_dest(self, call, dest_type: str):
        icon = "📢" if dest_type == "channel" else "👥"
        label = self.strings("dest_label_channel") if dest_type == "channel" else self.strings("dest_label_group")
        await call.edit(
            self.strings("enter_dest").format(icon=icon, label=label, label_lc=label.lower()),
            reply_markup=[
                [{
                    "text": self.strings("btn_enter_dest").format(label=label.lower()),
                    "input": self.strings("input_dest").format(label=label.lower()),
                    "handler": self._cb_got_dest,
                    "kwargs": {"dest_type": dest_type},
                }],
                [{"text": self.strings("btn_back"), "callback": self._cb_main_menu}],
            ],
        )

    async def _cb_got_dest(self, call, peer_str: str, dest_type: str):
        entity = await self._resolve_peer(peer_str)
        if not isinstance(entity, (Chat, Channel)) or bool(getattr(entity, "broadcast", False)) != (dest_type == "channel"):
            await call.edit(
                self.strings("dest_not_found"),
                reply_markup=[[{"text": self.strings("btn_back"), "callback": self._cb_main_menu}]],
            )
            return

        if not await self._invite_bot(entity):
            await call.edit(
                self.strings("bot_invite_fail").format(bot=self.inline.bot_username),
                reply_markup=[[{"text": self.strings("btn_back"), "callback": self._cb_main_menu}]],
            )
            return

        bot_api_id = utils.get_entity_id(entity)
        cid_str = str(bot_api_id)
        title = getattr(entity, "title", cid_str)
        label = self.strings("dest_label_channel") if dest_type == "channel" else self.strings("dest_label_group")

        dests = self._dests
        if cid_str not in dests:
            dests[cid_str] = {
                "id": bot_api_id,
                "title": title,
                "type": dest_type,
                "repos": {},
                "events": list(EVENT_LABELS.keys()),
            }
            self._save_dests()

        await call.edit(
            self.strings("dest_configured").format(label=label, title=escape(title)),
            reply_markup=[
                [{
                    "text": self.strings("btn_add_repo_confirm"),
                    "input": self.strings("input_repo"),
                    "handler": self._cb_add_repo,
                    "kwargs": {"cid_str": cid_str},
                }],
                [{"text": self.strings("btn_skip"), "callback": self._cb_open_panel, "args": (cid_str,)}],
            ],
        )

    async def _cb_add_repo(self, call, repo: str, cid_str: str):
        repo = repo.strip().strip("/")
        dests = self._dests
        dest = dests.get(cid_str)
        if dest is None:
            return await self._render_main_menu(call)
        title = escape(dest.get("title", cid_str))

        if not self._valid_repo(repo):
            await call.edit(
                self.strings("repo_invalid_format"),
                reply_markup=[[{"text": self.strings("btn_back"), "callback": self._cb_open_panel, "args": (cid_str,)}]],
            )
            return
        if any(repo.lower() == name.lower() for name in dest.get("repos", {})):
            await call.edit(
                self.strings("repo_already").format(repo=repo, title=title),
                reply_markup=[[{"text": self.strings("btn_back"), "callback": self._cb_open_panel, "args": (cid_str,)}]],
            )
            return

        await call.edit(self.strings("checking_repo"))
        exists, rl = await self._check_repo(repo, cid_str)
        if rl:
            await call.edit(self.strings("rate_limit").format(reset=rl), reply_markup=[[
                {"text": self.strings("btn_back"), "callback": self._cb_open_panel, "args": (cid_str,)}
            ]])
            return
        if not exists:
            await call.edit(
                self.strings("repo_not_found").format(repo=repo),
                reply_markup=[[{"text": self.strings("btn_back"), "callback": self._cb_open_panel, "args": (cid_str,)}]],
            )
            return

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if dests.get(cid_str) is not dest:
            return await self._render_main_menu(call)
        dest["repos"].setdefault(repo, {"last_checked": now_iso})
        self._save_dests()
        dest = dests[cid_str]
        await call.edit(self._panel_text(dest), reply_markup=self._panel_markup(cid_str, dest))

    async def _cb_set_interval(self, call, val: str, cid_str: str):
        try:
            secs = int(val.strip())
        except ValueError:
            secs = 0
        if not 60 <= secs <= 3600:
            await call.edit(self.strings("interval_invalid"), reply_markup=[[
                {"text": self.strings("btn_back"), "callback": self._cb_open_panel, "args": (cid_str,)}
            ]])
            return
        dests = self._dests
        if cid_str not in dests:
            return await self._render_main_menu(call)
        dests[cid_str]["interval"] = secs
        self._save_dests()
        dest = dests[cid_str]
        await call.edit(self._panel_text(dest), reply_markup=self._panel_markup(cid_str, dest))

    async def _cb_set_token(self, call, token: str, cid_str: str):
        token = token.strip()
        dests = self._dests
        if cid_str not in dests:
            return await self._render_main_menu(call)
        dests[cid_str]["token"] = token or None
        self._save_dests()
        dest = dests[cid_str]
        await call.edit(self._panel_text(dest), reply_markup=self._panel_markup(cid_str, dest))


    @loader.command(ru_doc="- Открыть панель управления GitHub Monitor")
    async def githubcmd(self, message: Message):
        """- Open GitHub Monitor control panel"""
        await self._render_main_menu(message)

    