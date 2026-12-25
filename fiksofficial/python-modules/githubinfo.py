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
# meta fhsdesc: tool, tools, github, info, inline

from .. import loader, utils
from ..inline.types import InlineCall
import asyncio
import re
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

import aiohttp
from herokutl.extensions import html

@loader.tds
class GitHubInfoMod(loader.Module):
    """GitHub user information"""
    strings = {
        "name": "GitHubInfo",

        "no_username": "❗ Provide a GitHub username.",
        "user_not_found": "🚫 User not found: <b>{}</b>",
        "api_error": "⚠ GitHub API error: <b>{msg}</b>",
        "no_activity": "🕸 No recent activity from <b>{}</b>",
        "no_contrib": "📭 No contribution data.",
        "no_repos": "📭 No public repositories.",
        "no_orgs": "📭 Not a member of any organizations.",
        "no_title": "No title",
        "no_desc": "No description",
        "not_specified": "Not specified",
        "more_commits": "  ... and {} more\n",
        "hireable_yes": "Yes",
        "hireable_no": "No",

        "menu_text": "Choose a section:",

        "btn_activity": "🔥 Activity",
        "btn_contrib": "📊 Contributions",
        "btn_repos": "📦 Repositories",
        "btn_orgs": "🏛 Organizations",
        "btn_back": "← Back to profile",

        "profile_header": "<b>Profile</b> <a href=\"{url}\">{username}</a>\n\n",
        "profile_text": (
            "👤 Name: <b>{name}</b>\n"
            "🏷 Login: <code>{login}</code>\n"
            "📝 Bio: {bio}\n"
            "🏢 Company: {company}\n"
            "📍 Location: {location}\n"
            "📧 Email: {email}\n"
            "🔗 Website: {blog}\n"
            "🐦 Twitter: {twitter}\n"
            "💼 Hireable: {hireable}\n"
            "📊 Type: {type}\n"
            "📦 Public repos: <b>{repos}</b>\n"
            "⭐ Public gists: <b>{gists}</b>\n"
            "👥 Followers: <b>{followers}</b>\n"
            "👣 Following: <b>{following}</b>\n"
            "🕐 Created: <code>{created}</code>\n"
            "🕐 Updated: <code>{updated}</code>"
        ),

        "activity_header": "<b>Recent activity</b> <a href=\"https://github.com/{username}\">{username}</a>\n\n",

        "push_header": "🔨 Pushed to <code>{branch}</code> → <a href=\"https://github.com/{repo}\">{repo}</a>\n",
        "push_no_commits": "🔨 Pushed (no details) to <code>{branch}</code> → <a href=\"https://github.com/{repo}\">{repo}</a>\n",
        "commit_line": "• <a href=\"{url}\"><code>{sha}</code></a>: {message}\n",

        "create_branch": "✨ Created branch <code>{ref}</code> in <a href=\"https://github.com/{repo}\">{repo}</a>\n",
        "create_tag": "✨ Created tag <code>{ref}</code> in <a href=\"https://github.com/{repo}/releases/tag/{tag}\">{repo}</a>\n",
        "create_repo": "✨ Created repository <a href=\"https://github.com/{repo}\">{repo}</a>\n",

        "pr_opened": "🔄 Opened PR <a href=\"{url}\">#{} {title}</a>\n",
        "pr_closed": "🔄 Closed PR <a href=\"{url}\">#{} {title}</a>\n",
        "pr_merged": "🔄 Merged PR <a href=\"{url}\">#{} {title}</a>\n",

        "issue_opened": "❗ Opened issue <a href=\"{url}\">#{} {title}</a>\n",
        "issue_closed": "❗ Closed issue <a href=\"{url}\">#{} {title}</a>\n",

        "star": "⭐ Starred <a href=\"https://github.com/{repo}\">{repo}</a>\n",
        "fork": "⑂ Forked <a href=\"https://github.com/{fork}\">{fork}</a>\n",

        "other": "⚡ {event} in <a href=\"https://github.com/{repo}\">{repo}</a>\n",

        "repos_header": "<b>Top repositories by stars</b> <a href=\"https://github.com/{username}\">{username}</a>\n\n",
        "repo_line": "⭐ <b>{stars}</b> | <a href=\"{url}\">{name}</a> — {desc}\nLanguage: {lang} | Forks: {forks}\n\n",

        "orgs_header": "<b>Organizations</b> <a href=\"https://github.com/{username}\">{username}</a>\n\n",
        "org_line": "• <a href=\"{url}\">{login}</a> — {desc}\n",

        "contrib_header": "<b>Contribution graph (last year)</b> <a href=\"https://github.com/{username}\">{username}</a>\n",
        "contrib_footer": "\n⬛ = 0, 🟩 = 1+ contributions",
    }

    strings_ru = {
        "_cls_doc": "Информация о GitHub-пользователе",

        "no_username": "❗ Укажи GitHub username.",
        "user_not_found": "🚫 Пользователь не найден: <b>{}</b>",
        "api_error": "⚠ Ошибка GitHub API: <b>{msg}</b>",
        "no_activity": "🕸 Нет недавней активности у <b>{}</b>",
        "no_contrib": "📭 Нет данных о контрибуциях.",
        "no_repos": "📭 Нет публичных репозиториев.",
        "no_orgs": "📭 Не состоит в организациях.",
        "no_title": "Без названия",
        "no_desc": "Без описания",
        "not_specified": "Не указано",
        "more_commits": "  ... и ещё {}\n",
        "hireable_yes": "Да",
        "hireable_no": "Нет",

        "menu_text": "Выбери раздел:",

        "btn_activity": "🔥 Активность",
        "btn_contrib": "📊 Контрибы",
        "btn_repos": "📦 Репозитории",
        "btn_orgs": "🏛 Организации",
        "btn_back": "← Назад к профилю",

        "profile_header": "<b>Профиль</b> <a href=\"{url}\">{username}</a>\n\n",
        "profile_text": (
            "👤 Имя: <b>{name}</b>\n"
            "🏷 Логин: <code>{login}</code>\n"
            "📝 Био: {bio}\n"
            "🏢 Компания: {company}\n"
            "📍 Локация: {location}\n"
            "📧 Email: {email}\n"
            "🔗 Сайт: {blog}\n"
            "🐦 Twitter: {twitter}\n"
            "💼 Доступен для найма: {hireable}\n"
            "📊 Тип аккаунта: {type}\n"
            "📦 Публичные репозитории: <b>{repos}</b>\n"
            "⭐ Публичные гисты: <b>{gists}</b>\n"
            "👥 Подписчики: <b>{followers}</b>\n"
            "👣 Подписки: <b>{following}</b>\n"
            "🕐 Создан: <code>{created}</code>\n"
            "🕐 Обновлён: <code>{updated}</code>"
        ),

        "activity_header": "<b>Последняя активность</b> <a href=\"https://github.com/{username}\">{username}</a>\n\n",

        "push_header": "🔨 Запушил в <code>{branch}</code> → <a href=\"https://github.com/{repo}\">{repo}</a>\n",
        "push_no_commits": "🔨 Запушил (без деталей) в <code>{branch}</code> → <a href=\"https://github.com/{repo}\">{repo}</a>\n",
        "commit_line": "• <a href=\"{url}\"><code>{sha}</code></a>: {message}\n",

        "create_branch": "✨ Создал ветку <code>{ref}</code> в <a href=\"https://github.com/{repo}\">{repo}</a>\n",
        "create_tag": "✨ Создал тег <code>{ref}</code> в <a href=\"https://github.com/{repo}/releases/tag/{tag}\">{repo}</a>\n",
        "create_repo": "✨ Создал репозиторий <a href=\"https://github.com/{repo}\">{repo}</a>\n",

        "pr_opened": "🔄 Открыл PR <a href=\"{url}\">#{} {title}</a>\n",
        "pr_closed": "🔄 Закрыл PR <a href=\"{url}\">#{} {title}</a>\n",
        "pr_merged": "🔄 Замержил PR <a href=\"{url}\">#{} {title}</a>\n",

        "issue_opened": "❗ Открыл issue <a href=\"{url}\">#{} {title}</a>\n",
        "issue_closed": "❗ Закрыл issue <a href=\"{url}\">#{} {title}</a>\n",

        "star": "⭐ Добавил в избранное <a href=\"https://github.com/{repo}\">{repo}</a>\n",
        "fork": "⑂ Форкнул <a href=\"https://github.com/{fork}\">{fork}</a>\n",

        "other": "⚡ {event} в <a href=\"https://github.com/{repo}\">{repo}</a>\n",

        "repos_header": "<b>Топ репозитории по звёздам</b> <a href=\"https://github.com/{username}\">{username}</a>\n\n",
        "repo_line": "⭐ <b>{stars}</b> | <a href=\"{url}\">{name}</a> — {desc}\nЯзык: {lang} | Форков: {forks}\n\n",

        "orgs_header": "<b>Организации</b> <a href=\"https://github.com/{username}\">{username}</a>\n\n",
        "org_line": "• <a href=\"{url}\">{login}</a> — {desc}\n",

        "contrib_header": "<b>График контрибуций (последний год)</b> <a href=\"https://github.com/{username}\">{username}</a>\n",
        "contrib_footer": "\n⬛ = 0, 🟩 = 1+ контрибуций",
    }

    async def github_fetch(self, url, github_api=True):
        headers = {"User-Agent": "GitHubInfo/1.0"}
        if github_api:
            headers.update({"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        try:
            async with aiohttp.ClientSession(headers=headers) as session:
                async with session.get(url, timeout=15) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
            if isinstance(data, (dict, list)):
                return data
            return {"message": "Invalid API response"}
        except aiohttp.ClientResponseError as exc:
            return {"message": f"HTTP {exc.status}", "status": exc.status}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            return {"message": type(exc).__name__}

    def _error(self, data):
        msg = data.get("message") if isinstance(data, dict) else None
        return self.strings("api_error").format(msg=escape(msg or "Invalid API response"))

    @loader.command(alias="github", ru_doc="{username без @} — Информация о GitHub пользователе")
    async def githubinfo(self, message):
        """{username without @} — GitHub user information"""
        username = (utils.get_args_raw(message) or "").strip().removeprefix("@")
        if not username:
            return await utils.answer(message, self.strings("no_username"))
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,39}", username):
            return await utils.answer(message, self.strings("user_not_found").format(escape(username[:80])))
        await self._profile(message, username, initial=True)

    async def _profile(self, call, username: str, initial=False):
        data = await self.github_fetch(f"https://api.github.com/users/{username}")
        if not isinstance(data, dict) or not data.get("html_url"):
            error = self._error(data)
            if isinstance(data, dict) and data.get("status") == 404:
                error = self.strings("user_not_found").format(username)
            if initial:
                return await utils.answer(call, error)
            return await call.edit(error)

        def field(key, default="not_specified"):
            return escape(data.get(key) or self.strings(default))

        profile_text = (
            self.strings("profile_header").format(url=field("html_url"), username=username)
            + self.strings("profile_text").format(
                name=field("name"), login=username, bio=field("bio", "no_desc"),
                company=field("company"), location=field("location"), email=field("email"),
                blog=field("blog"), twitter=field("twitter_username"),
                hireable=self.strings("hireable_yes" if data.get("hireable") else "hireable_no"),
                type=field("type"), repos=data.get("public_repos", 0), gists=data.get("public_gists", 0),
                followers=data.get("followers", 0), following=data.get("following", 0),
                created=(data.get("created_at") or "")[:10], updated=(data.get("updated_at") or "")[:10],
            ) + "\n" + self.strings("menu_text")
        )
        buttons = [
            [{"text": self.strings("btn_activity"), "callback": self._activity, "args": (username,)}],
            [{"text": self.strings("btn_contrib"), "callback": self._contrib, "args": (username,)},
             {"text": self.strings("btn_repos"), "callback": self._repos, "args": (username,)}],
            [{"text": self.strings("btn_orgs"), "callback": self._orgs, "args": (username,)}],
        ]
        if initial:
            return await self.inline.form(message=call, text=profile_text, reply_markup=buttons, ttl=600)
        await call.edit(text=profile_text, reply_markup=buttons)

    async def _section(self, call, username, text):
        if len(text.encode("utf-16le")) > 8192:
            text = next(utils.smart_split(*html.parse(text), length=4096))
        back = {"text": self.strings("btn_back"), "callback": self._profile, "args": (username,)}
        await call.edit(text=text, reply_markup=[[back]])

    async def _activity(self, call: InlineCall, username: str):
        events = await self.github_fetch(f"https://api.github.com/users/{username}/events?per_page=25")
        if not isinstance(events, list):
            return await self._section(call, username, self._error(events))
        if not events:
            return await self._section(call, username, self.strings("no_activity").format(username))

        lines = [self.strings("activity_header").format(username=username)]
        seen_repos = set()

        for event in events[:25]:
            etype = event["type"]
            repo = escape(event["repo"]["name"])
            if repo in seen_repos and len(lines) > 20:
                continue

            payload = event.get("payload", {})

            if etype == "PushEvent":
                branch = escape((payload.get("ref") or "?").removeprefix("refs/heads/"))
                commits = payload.get("commits", [])

                if commits:
                    lines.append(self.strings("push_header").format(branch=branch, repo=repo))
                    for commit in commits[:5]:
                        sha = commit["sha"][:7]
                        message = commit["message"].split("\n")[0][:100]
                        if len(commit["message"].split("\n")[0]) > 100:
                            message += "..."
                        url = f"https://github.com/{repo}/commit/{commit['sha']}"
                        lines.append(self.strings("commit_line").format(url=url, sha=sha, message=escape(message)))
                    if len(commits) > 5:
                        lines.append(self.strings("more_commits").format(len(commits)-5))
                else:
                    lines.append(self.strings("push_no_commits").format(branch=branch, repo=repo))

                seen_repos.add(repo)

            elif etype == "CreateEvent":
                ref_type = payload.get("ref_type")
                ref = payload.get("ref") or ""
                if ref_type == "branch":
                    lines.append(self.strings("create_branch").format(ref=escape(ref), repo=repo))
                elif ref_type == "tag":
                    lines.append(self.strings("create_tag").format(ref=escape(ref), tag=quote(ref), repo=repo))
                elif ref_type == "repository":
                    lines.append(self.strings("create_repo").format(repo=repo))

            elif etype in ("PullRequestEvent", "IssuesEvent"):
                is_pr = etype == "PullRequestEvent"
                item = payload.get("pull_request" if is_pr else "issue") or {}
                number = item.get("number") or payload.get("number", "?")
                title = escape(item.get("title") or self.strings("no_title"))
                path = "pull" if is_pr else "issues"
                url = escape(item.get("html_url") or f"https://github.com/{repo}/{path}/{number}")
                action = payload.get("action")
                if action in ("opened", "closed"):
                    if is_pr and action == "closed" and item.get("merged"):
                        action = "merged"
                    key = ("pr_" if is_pr else "issue_") + action
                    lines.append(self.strings(key).format(number, url=url, title=title))
                else:
                    lines.append(self.strings("other").format(event=etype.removesuffix("Event"), repo=repo))

            elif etype == "WatchEvent":
                lines.append(self.strings("star").format(repo=repo))

            elif etype == "ForkEvent":
                fork = payload.get("forkee", {}).get("full_name", "unknown")
                lines.append(self.strings("fork").format(fork=escape(fork)))

            else:
                event_name = etype.replace("Event", "")
                lines.append(self.strings("other").format(event=escape(event_name), repo=repo))

        await self._section(call, username, "".join(lines))

    async def _repos(self, call: InlineCall, username: str):
        data = await self.github_fetch(
            f"https://api.github.com/search/repositories?q=user:{username}+fork:true&sort=stars&order=desc&per_page=10"
        )
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return await self._section(call, username, self._error(data))
        if not data["items"]:
            return await self._section(call, username, self.strings("no_repos"))

        lines = [self.strings("repos_header").format(username=username)]
        for repo in data["items"]:
            lines.append(self.strings("repo_line").format(
                stars=repo.get("stargazers_count", 0),
                url=escape(repo["html_url"]), name=escape(repo["name"]),
                desc=escape(repo.get("description") or self.strings("no_desc")),
                lang=escape(repo.get("language") or self.strings("not_specified")),
                forks=repo.get("forks_count", 0),
            ))
        await self._section(call, username, "".join(lines))

    async def _orgs(self, call: InlineCall, username: str):
        orgs = await self.github_fetch(f"https://api.github.com/users/{username}/orgs")
        if not isinstance(orgs, list):
            return await self._section(call, username, self._error(orgs))
        if not orgs:
            return await self._section(call, username, self.strings("no_orgs"))

        lines = [self.strings("orgs_header").format(username=username)]
        for org in orgs:
            login = escape(org["login"])
            lines.append(self.strings("org_line").format(
                url=f"https://github.com/{login}", login=login,
                desc=escape(org.get("description") or self.strings("no_desc")),
            ))
        await self._section(call, username, "".join(lines))

    async def _contrib(self, call: InlineCall, username: str):
        data = await self.github_fetch(f"https://github-contributions-api.jogruber.de/v4/{username}?y=last", github_api=False)
        if not isinstance(data, dict) or "message" in data:
            return await self._section(call, username, self._error(data))
        if not data.get("contributions"):
            return await self._section(call, username, self.strings("no_contrib"))

        today = datetime.now(timezone.utc).date()
        start = today - timedelta(weeks=52, days=(today.weekday() + 1) % 7)
        matrix = [["⬛"] * 53 for _ in range(7)]
        for entry in data["contributions"]:
            try:
                date = datetime.strptime(entry["date"], "%Y-%m-%d").date()
                count = int(entry["count"])
            except (KeyError, ValueError, TypeError):
                continue
            if start <= date <= today and count > 0:
                week, day = divmod((date - start).days, 7)
                matrix[day][week] = "🟩"

        labels = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
        graph = "\n".join(f"{label} {''.join(row)}" for label, row in zip(labels, matrix))
        await self._section(call, username, self.strings("contrib_header").format(username=username)
                            + f"<pre>{graph}</pre>" + self.strings("contrib_footer"))