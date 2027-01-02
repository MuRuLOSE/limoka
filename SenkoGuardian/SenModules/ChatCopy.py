#  This file is part of SenkoGuardianModules
#  Copyright (c) 2025-2026 Senko
#  This software is released under the MIT License.
#  https://opensource.org/licenses/MIT

# scope: heroku_min 2.0.0
# scope: inline
# meta banner: https://raw.githubusercontent.com/SenkoGuardian/SenkoGuardian.github.io/main/OfficialSenkoGuardianBanner.png
# meta pic: https://raw.githubusercontent.com/SenkoGuardian/SenkoGuardian.github.io/main/OfficialSenkoGuardianBanner.png
__version__=("2","1","2")
# meta developer: @SenkoGuardianModules

#  .------. .------. .------. .------. .------. .------.
#  |S.--. | |E.--. | |N.--. | |M.--. | |O.--. | |D.--. |
#  | :/\: | | :/\: | | :(): | | :/\: | | :/\: | | :/\: |
#  | :\/: | | :\/: | | ()() | | :\/: | | :\/: | | :\/: |
#  | '--'S| | '--'E| | '--'N| | '--'M| | '--'O| | '--'D|
#  `------' `------' `------' `------' `------' `------'

import asyncio
import contextlib
import heapq
import html
import io
import json
import logging
import math
import os
import random
import resource
import shlex
import shutil
import sys
import tempfile
import time
from copy import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import wraps
from itertools import pairwise
from urllib.parse import parse_qs, urlsplit
from herokutl import errors, functions, types
from herokutl import utils as tl_utils
from herokutl.sessions import MemorySession, SQLiteSession
from herokutl.tl.types import Channel, Message
from .. import loader, main, utils
from .._internal import register_secret
from ..tl_cache import CustomTelegramClient
msk=timezone(timedelta(hours=3), name="MSK")
cc_help_telegraph_url=""
cc_album_limit=10
cc_album_read_errors=3
cc_root_tries=12
cc_root_pause=1
cc_unit_pace=1
cc_file_gap=0.5
cc_workers=2
cc_queue_max=4
cc_watch_c_delays = (60, 900, 3600)
cc_watch_c_grace = 600
cc_watch_c_keep_posts = 300

def _worker_task(func):
    @wraps(func)
    def start(module):
        tasks = module.__dict__.setdefault("_worker_tasks", {})
        task = tasks.get(func.__name__)
        if task is None or task.done():
            tasks[func.__name__] = task = module.create_task(func(module), name=func.__name__)
        return task
    return start

def _profile_required(func):
    @wraps(func)
    async def wrapped(module, call, num, *args, **kwargs):
        if isinstance(num, str):
            profile_id = num
            num = module._profile_number(profile_id)
            if num is None:
                return await call.answer(module.strings("profiles_changed"), show_alert=True)
            profile = module.profiles[profile_id]
        else:
            profile_id, profile = module._profile_by_num(num)
            if profile is None:
                return await call.answer(module.strings("profiles_not_found").format(num=num))
        return await func(module, call, num, profile_id, profile, *args, **kwargs)
    return wrapped

def _album_key(msg):
    gid = getattr(msg, "grouped_id", None)
    if gid is not None:
        return (getattr(msg, "chat_id", None), gid)
    return None

def _ready_batches(buf, cap, *, error_template, finish=False):
    reserve = 0 if finish else cc_album_limit - 1
    while buf and (finish or len(buf) >= cap + reserve):
        last = {key: i for i, m in enumerate(buf, 1) if (key := _album_key(m)) is not None}
        cut = end = 0
        for i, m in enumerate(buf, 1):
            end = max(end, last.get(_album_key(m), i))
            if i < end:
                continue
            if i > cap and cut:
                break
            cut = i
            if i >= cap:
                break
        if cut > 100:
            raise ValueError(error_template.format(message_id=buf[0].id))
        if cut + reserve > len(buf):
            return
        batch = buf[:cut]
        del buf[:cut]
        yield batch

@dataclass(slots=True)

class _WatchState:
    pending: dict = field(default_factory=dict)
    updated: dict = field(default_factory=dict)
    queued: set = field(default_factory=set)
    waiting: dict = field(default_factory=dict)
    recent: dict = field(default_factory=dict)
    done: set = field(default_factory=set)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None

class _CCStop(Exception): pass
bypass_limit_premium_mb = 4000
bypass_limit_free_mb = 2000
bypass_min_free_disk_mb = 800
bypass_tmp = "chatcopy_bypass"

def ram_usage_mb():
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return usage / (1024 * 1024) if sys.platform == "darwin" else usage / 1024

def _pool_cap(ram_mb):
    if not ram_mb:
        return 6
    if ram_mb <= 700:
        return 3
    if ram_mb <= 1300:
        return 6
    return 10

@dataclass(slots=True)

class _Lane:
    name: str
    cl: CustomTelegramClient
    src: types.TypeInputPeer | None
    dest: types.TypeInputPeer
    main: bool = False
    max_mb: int = bypass_limit_free_mb
    sem: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(1), init=False)
    until: float = field(default=0.0, init=False)
    next_at: float = field(default=0.0, init=False)
    dead: bool = field(default=False, init=False)
    sent: int = field(default=0, init=False)

@dataclass(slots=True)

class _Team:
    mode: str
    lanes: list
    downloads: int
    dl_sem: asyncio.Semaphore = field(init=False)

    def __post_init__(self): self.dl_sem = asyncio.Semaphore(self.downloads)

@dataclass(slots=True)

class _NoStatus:
    chat_id: int | str
    id: None = None

    async def edit(self, *args, **kwargs): return None
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
_cc_log_levels = {
    logging.INFO: "INFO",
    logging.WARNING: "WARNING",
    logging.ERROR: "ERROR",
}
_cc_client = None
_cc_log_channel = None
_cc_log_topic_id = None
_cc_loop = None

class _CCTopicHandler(logging.Handler):

    def __init__(self):
        super().__init__()
        self._buf = []
        self._flush_task = None

    def _schedule_flush(self):
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.get_running_loop().create_task(self._flush())

    def emit(self, record):
        if _cc_client is None or _cc_log_channel is None or _cc_log_topic_id is None:
            return
        try:
            self._buf.append("<code>[{}]</code> {}".format(record.levelname, self.format(record)))
            if len(self._buf) > 40:
                self._buf = self._buf[-40:]
            try:
                asyncio.get_running_loop()
                self._schedule_flush()
            except RuntimeError:
                if _cc_loop is not None and _cc_loop.is_running():
                    _cc_loop.call_soon_threadsafe(self._schedule_flush)
        except RuntimeError:
            return

    async def _flush(self):
        await asyncio.sleep(3.0)
        while self._buf and _cc_client is not None and _cc_log_channel is not None and _cc_log_topic_id is not None:
            chunk, total = [], 0
            for line in self._buf:
                if total + len(line) + 1 > 3800:
                    break
                chunk.append(line)
                total += len(line) + 1
            if not chunk:
                chunk.append(self._buf[0][:3800])
            try:
                chat_id = int(_cc_log_channel)
                if chat_id > 0:
                    chat_id = tl_utils.get_peer_id(types.PeerChannel(chat_id))
                await _cc_client.send_message(
                    chat_id,
                    "\n".join(chunk),
                    parse_mode="html",
                    reply_to=_cc_log_topic_id,
                )
            except (errors.RPCError, OSError, ValueError, TypeError):
                break
            del self._buf[:len(chunk)]
            if self._buf:
                await asyncio.sleep(2.0)
_cc_topic_handler = _CCTopicHandler()
_cc_topic_handler.setLevel(logging.WARNING)
_cc_topic_handler.setFormatter(logging.Formatter("%(message)s"))
_cc_topic_handler._chatcopy_topic_handler = True
if not any(getattr(handler, "_chatcopy_topic_handler", False) for handler in logger.handlers):
    logger.addHandler(_cc_topic_handler)
filters = ("all", "media", "photo_video", "docs", "text")

@dataclass

class _CopyRequest:
    source: str | int
    destination: str | int
    start: int = 0
    end: int = 0
    latest: bool = False
    filter_type: str = "all"
    ignored: list[str] = field(default_factory=list)
    no_author: bool = False
    no_captions: bool = False
    comments: bool = False
    flat: bool = False
    quick: bool = False
    noflood: bool = False
    solo: bool = False
    invites: list[str] = field(default_factory=list)

@dataclass

class _HistoryJob:
    task: dict
    src: Channel | types.Chat | types.User
    dest: Channel | types.Chat | types.User
    status_msg: Message | _NoStatus | None = None
    profile: dict | None = None
@loader.tds

class ChatCopy(loader.Module):
    """Модуль для копирования чатов с поддержкой топиков (форумов), фото, видео, файлов (документов).
    Копирует историю по диапазону ID и профилям, следит за новыми сообщениями и комментариями.
    """
    strings = {
        "name": "ChatCopy",
        "topic_default": "Топик {id}",
        "flood_duration_hours": "{hours}ч {minutes}м",
        "flood_duration_minutes": "{minutes}м",
        "send_exception": "{name}: {error}",
        "pool_error": "{name}: {error}",
        "pool_heroku_name": "heroku {id}",
        "premium_marker": " ⭐",
        "cad_account_line": "{mark} <b>{number}.</b> {name} <code>{phone}</code>",
        "cad_account_error": "      <i>{error}</i>",
        "cad_team_line": "\n► <code>{tid}</code>: {mode}",
        "backup_count": "{section}: {count}",
        "icon_queued": "⧗",
        "icon_running": "►",
        "icon_paused": "❚❚",
        "icon_completed": "✓",
        "icon_stopped": "⊘",
        "icon_error": "✘",
        "flood_stats": "\n⧗ <b>{count} FloodWait (~{duration})</b>",
        "filter_all": "Все сообщения",
        "filter_media": "Только медиа",
        "filter_photo_video": "Фото и видео",
        "filter_docs": "Документы",
        "filter_text": "Текст",
        "filter_unknown": "Неизвестно",
        "watch_start_hint": "Для <code>.ccwatch</code> используй <code>last</code> вместо <code>--now</code>.",
        "watch_range_error": "Укажи стартовый ID или <code>last</code> для новых сообщений.",
        "missing_invite": "После <code>--invite</code> нужна ссылка.",
        "missing_topic": "После параметра игнорирования нужна тема. Укажи название или ID темы, которую нужно пропустить.",
        "range_error": "Укажи ID или диапазон, например <code>120:350</code>.",
        "range_order": '✘ Конечный ID меньше начального.',
        "captions_restored": "Подписи включены обратно. Чтобы их убрать, нужно скрыть автора.",
        "captions_confirm": (
            '▲ <b>Чтобы убрать подписи, нужно скрыть автора.</b>\n\nВключить оба параметра?'
        ),
        "hide_both": '✓ Скрыть автора и убрать подписи',
        "keep_both": '◄ Оставить как было',
        "cfg_log_level": "Уровень логов в Telegram: 20=INFO, 30=WARNING, 40=ERROR",
        "cfg_batch": "Размер пачки сообщений (1-100)",
        "cfg_delay": "Задержка ОТПРАВКИ между пачками (сек)",
        "cfg_flood_buffer": "Дополнительное время к FloodWait (сек)",
        "cfg_timezone": "Часовой пояс для времени в статусах (UTC offset, например 3 для msk)",
        "cfg_watch_album": "Пауза после новой части альбома и между проверками состава (0.2–5 сек). Действует в слежке и при чтении свежего альбома в конце истории.",
        "copy_start": (
            (
            '»<b> ChatCopy: Запуск копирования</b>\n'
            '\n'
            '<b>Источник:</b> {src}\n'
            '⇓⇓⇓⇓\n'
            '<b>Цель:</b> {dest}\n'
            '\n'
            '⌘ <b>Режим:</b> {mode}\n'
            '№ <b>Старт с ID:</b> {start_id}\n'
            '◉ <b>Без автора:</b> {no_auth}\n'
            '❯ <b>Без подписей:</b> {no_capt}\n'
            '◆ <b>Фильтр:</b> {filter_type}\n'
            '⊘ <b>Игнор топиков:</b> {ignored_topics}\n'
            '❖ <b>Обход:</b> {bypass}\n'
            '■ <b>Всего сообщений:</b> {total_msgs}\n'
            '⧗ <b>Оценка времени:</b> {estimated_time}\n'
            '\n'
            '<i>Запуск: {position}</i>'
        )
        ),
        "status_none": 'ⓘ Сейчас нет активных копирований.',
        "status_header": '▄▆█ <b>Статус ChatCopy</b> (активных: {n})\n',
        "status_item": (
            "\n<blockquote><b>{src}</b> → <b>{dest}</b>\n├ Статус: <code>{status}</code>\n├ Прогресс: <code>{current}/{total}</code> ({progress}%)\n├ Скорость: <code>{speed}/мин</code>\n├ ETA: <code>{eta}</code>\n├ Пересылка: <code>{fwd}</code>\n├ Скачка: <code>{bypass}</code>\n├ Сейчас: <code>{working}</code>\n└ FloodWait'ов: <code>{floods}</code> (всего ~{flood_time})</blockquote>"
        ),
        "copy_done_detailed": (
            (
            '✓ <b>Задача выполнена</b>\n<blockquote>{src} → {dest}\nБез автора: {no_auth}\nБез подписей: {no_capt}\nСтарт с ID: {start_id}\nРежим: {mode}\nФильтр: {filter_type}</blockquote>\n✓ <b>Перенесено сообщений: {count}</b> ✓\n⧗  <b>Длительность:</b> {duration}\n↯ <b>Средняя скорость:</b> {avg_speed} сообщений/мин{flood_info}'
        )
        ),
        "flood_wait_notice": (
            (
            '❚❚ <b>FloodWait</b>\n■ <b>На FloodWait:</b> <code>{flood_path}</code>\n⇄ <b>Сейчас:</b> <code>{working}</code>\n⧗ <b>Задержка:</b> <code>{minutes}m {seconds}s</code>\n⧗ <b>Возобновление:</b> <code>{resume_time}</code>\n» <b>Переслано:</b> <code>{count}</code> сообщений\n⧗ <b>Осталось:</b> <code>{remaining}</code> сообщений\n↯ <b>Скорость:</b> <code>{speed}</code> сообщений/мин'
        )
        ),
        "panel_summary": (
            (
            '<b>▄▆█ ChatCopy Status</b>\n\n<b>⇄ Активная:</b> {active}\n<b>⧗ В очереди:</b> {queue_len}\n<b>◉ Слежка:</b> {watching_count}\n<b>⧗ Последний FW:</b> {last_flood}'
        )
        ),
        "panel_task_running": (
            (
            '{name}\n├ ■ {count}/{total} сообщений\n├ ↯ {speed}/мин | ▄▆█ {progress}%\n├ ⧗ Прошло: {elapsed} | Осталось: {eta}\n└ ⧗ Начало: {start_time} | Окончание: {end_time}'
        )
        ),
        "panel_task_paused": (
            '{name}\n├ ❚❚ На паузе (FW: {flood_time})\n├ ■ {count}/{total} сообщений\n├ ↯ {speed}/мин\n└ ⧗ Продолжение: {resume_time}'
        ),
        "btn_back": '◄ Назад',
        "btn_tasks": '☰ Очередь задач',
        "btn_watch": '◉ Слежка',
        "btn_settings": '⌘ Настройки',
        "btn_stats": '▄▆█ Статистика',
        "btn_profiles": '☰ Профили',
        "profiles_title": (
            '<b>☰ Профили копирования</b>\n\n'
        ),
        "profiles_empty": '<i>Нет сохранённых профилей. Нажми «✚ Создать» чтобы добавить.</i>',
        "profiles_item": "{num}. {flags} {src} → {dst}{details}\n",
        "profiles_flag_filter_all": '▪',
        "profiles_flag_filter_media": '◆',
        "profiles_flag_filter_photo_video": '▣',
        "profiles_flag_filter_docs": '■',
        "profiles_flag_filter_text": '✎',
        "profiles_flag_noauth": '◉✘',
        "profiles_flag_auth": '◉✓',
        "profiles_flag_nocapt": '❯✘',
        "profiles_flag_capt": '❯✓',
        "profiles_btn_create": '✚ Создать',
        "profiles_btn_delete": '⊘ Удалить',
        "profiles_btn_reset": '⇄ Сбросить',
        "profiles_wizard_title": (
            '<b>⌘ Создание профиля</b>\n\n'
        ),
        "profiles_wizard_ask_src": (
            (
            '<b>↴ Шаг 1/4:</b> Отправь ссылку, юзернейм или ID чата-<b>источника</b>.\n\nЕсли отправишь ссылку на сообщение, стартовый ID подтянется автоматически.\nПримеры: <code>@channel</code>, <code>-1001234567890</code>, <code>https://t.me/c/1234567890/12345</code>'
        )
        ),
        "profiles_wizard_ask_dst": (
            (
            '<b>↱ Шаг 2/4:</b> Теперь отправь чат-<b>назначения</b>.\n\nМожно отправить ссылку на топик: <code>https://t.me/c/1234567890/1234</code>\nЕсли это ссылка на сообщение в топике, например <code>.../1234/123456</code>, назначением станет топик <code>1234</code>.'
        )
        ),
        "profiles_wizard_ask_start": (
            (
            '<b>№ Шаг 3/4:</b> Откуда начинать копирование?\n\nИсточник: <b>{src}</b>\nНайдено из ссылки: <code>{detected}</code>\nСейчас выбрано: <code>{current}</code>\n\nОтправь ID сообщения/ссылку на сообщение или нажми кнопку ниже.'
        )
        ),
        "profiles_wizard_ask_flags": (
            (
            '<b>⌘ Шаг 4/4:</b> Проверь профиль и настрой флаги:\n\n↴ <b>Источник:</b> {src}\n↱ <b>Назначение:</b> {dst}\n№ <b>Старт:</b> {start}\n§ <b>Топик назначения:</b> {dest_topic}\n\n◆ <b>Фильтр:</b> {filter}\n◉ <b>Автор:</b> {auth}\n❯ <b>Подписи медиа:</b> {capt}\n⊘ <b>Игнор топиков:</b> {ignored}\n\n<i>Можно изменить любой шаг или сохранить профиль.</i>'
        )
        ),
        "profiles_created": (
            '✓ <b>Профиль #{num} сохранён!</b>\n{src} → {dst}\nСтарт: <code>{start}</code>\nКонец: <code>{end}</code>\nТопик назначения: <code>{dest_topic}</code>\nФлаги: {flags}'
        ),
        "profiles_updated": (
            '✓ <b>Профиль #{num} обновлён!</b>\n{src} → {dst}\nСтарт: <code>{start}</code>\nКонец: <code>{end}</code>\nТопик назначения: <code>{dest_topic}</code>\nФлаги: {flags}'
        ),
        "profiles_detail": (
            (
            '<b>☰ Профиль #{num}</b>\n'
            '\n'
            '↴ <b>Источник:</b> {src} (<code>{src_id}</code>)\n'
            '↱ <b>Назначение:</b> {dst} (<code>{dest_id}</code>)\n'
            '№ <b>Старт:</b> <code>{start}</code>\n'
            '→ <b>Следующий ID:</b> {next}\n'
            '⚑ <b>Конец:</b> <code>{end}</code>\n'
            '§ <b>Топик источника:</b> {src_topic}\n'
            '§ <b>Топик назначения:</b> {dest_topic}\n'
            '◆ <b>Фильтр:</b> {filter}\n'
            '◉ <b>Автор:</b> {auth}\n'
            '❯ <b>Подписи:</b> {capt}\n'
            '❯ <b>Комментарии (--c):</b> {comments}\n'
            '⊘ <b>Игнор тем:</b> {ignored}'
        )
        ),
        "profiles_range_settings": (
            (
            '<b>№ Диапазон профиля #{num}</b>\n\nСтартовая точка: <code>{start}</code>\nСледующий запуск: {next}\nКонечный ID: <code>{end}</code>\n\nСтарт нужен как базовая точка и для сброса. После запуска профиль сам запоминает последний обработанный ID и продолжает дальше.'
        )
        ),
        "profiles_range_ask_start": (
            '<b>№ Новый стартовый ID для профиля #{num}</b>\n\nОтправь ID сообщения или ссылку на сообщение.\n<code>0</code> или <code>с начала</code>: сбросить старт.'
        ),
        "profiles_range_ask_end": (
            '<b>⚑ Конечный ID для профиля #{num}</b>\n\nОтправь ID сообщения или ссылку на сообщение.\n<code>0</code> или <code>нет</code>: убрать ограничение.'
        ),
        "profiles_run_confirm": (
            '<b>► Подтвердить запуск профиля #{num}?</b>\n\n{src} → {dst}\nСледующий ID: {next}\nКонец: <code>{end}</code>\nТопик назначения: {dest_topic}'
        ),
        "profiles_deleted": '⊘ Профиль #{num} удалён.',
        "profiles_reset": '⇄ Профиль #{num} сброшен к стартовой точке.',
        "profiles_reset_ask": (
            '<b>⇄ Какой профиль сбросить к стартовой точке?</b>\n\nПри следующем запуске копирование снова начнётся с указанного стартового ID или с начала истории. Настройки профиля сохранятся.'
        ),
        "profiles_reset_busy": "Профиль #{num} сейчас выполняется. Дождись завершения или останови копирование перед сбросом.",
        "profiles_changed": "Список профилей изменился. Открой его заново и выбери профиль ещё раз.",
        "profiles_not_found": '✘ Профиль #{num} не найден.',
        "profiles_run_stopped": (
            '■ <b>Профиль #{num} остановлен</b>\nПереслано: {count} сообщений'
        ),
        "profiles_wizard_cancelled": '✘ Создание профиля отменено.',
        "profiles_wizard_bad_entity": '✘ Не удалось найти чат. Попробуй другую ссылку или ID.',
        "profiles_btn_cancel_wizard": '✘ Отмена',
        "profiles_btn_next": '► Далее',
        "profiles_btn_from_start": '« С начала',
        "profiles_btn_use_detected": '№ Использовать {id}',
        "profiles_btn_change_src": '✎ Источник',
        "profiles_btn_change_dst": '✎ Куда',
        "profiles_btn_change_start": '✎ Старт',
        "profiles_btn_run": '► Запустить',
        "profiles_btn_confirm_run": '✓ Да, запустить',
        "profiles_btn_edit": '✎ Изменить',
        "profiles_btn_range": '№ Диапазон',
        "profiles_btn_set_start": '№ Старт',
        "profiles_btn_set_end": '⚑ Конец',
        "profiles_btn_clear_end": '∞ Без конца',
        "profiles_btn_toggle_filter": '◆ Фильтр: {val}',
        "profiles_btn_toggle_auth": '◉ Автор: {val}',
        "profiles_btn_toggle_capt": '❯ Подписи: {val}',
        "profiles_btn_save": '✓ Сохранить',
        "forum_enable_failed": '✘ Не удалось включить топики в {chat}. Нужны права администратора.',
        "err_ent": '✘ Ошибка: Чат не найден или нет доступа.',
        "args_err": (
            (
            (
            '✘ Синтаксис: .chatcopy <src> <dest> [start_id:final_id] [-n] [-dmc] [--now] [--noflood] [--solo] [--invite ссылка] [--c] [--itopic 1|"Имя"] [-theme123] [--media|--photo_video|--docs|--text]\n.ccwatch <src> <dest> [start_id|last] [-n] [-dmc] [--c] [--itopic 1|"Имя"] [фильтр]'
        )
        )
        ),
        "watch_added": (
            (
            '<b>◉ Наблюдение активировано</b>\nID: <code>{src_id}</code>\n{src} -> {dest}\nРежим топиков: {topics}\nБез подписей: {no_capt}\nФильтр: {filter_type}\nИгнор топиков: {ignored}\nКомментарии: {comments}'
        )
        ),
        "stats_title": (
            '<b>▄▆█ Статистика ChatCopy</b>\n\n'
        ),
        "stats_total": "Всего задач: {total}\nЗавершено: {completed}\nОстановлено: {stopped}\nFloodWait'ов: {floods}",
        "task_list_header": (
            '<b>☰ Очередь задач ({total})</b>\n\n<i>Нажми на номер для подробностей</i>\n\n'
        ),
        "task_item_compact_running": '►{num}. <b>{src}</b> → <b>{dest}</b> ({progress}%)',
        "task_item_compact_queued": '⧗{num}. <b>{src}</b> → <b>{dest}</b> (через {wait})',
        "task_item_compact_paused": '▲{num}. <b>{src}</b> → <b>{dest}</b> (FW)',
        "task_item_compact_completed": '✓{num}. <b>{src}</b> → <b>{dest}</b>',
        "task_item_compact_stopped": '■{num}. <b>{src}</b> → <b>{dest}</b> (останавливается)',
        "task_item_compact_error": '✘{num}. <b>{src}</b> → <b>{dest}</b>',
        "task_detail_running": (
            (
            '<b>► Задача #{num}</b>\n\n<b>{src}</b> → <b>{dest}</b>\n├ Статус: <code>Выполняется</code>\n├ Прогресс: <code>{current}/{total}</code> ({progress}%)\n├ Скорость: <code>{speed}/мин</code>\n├ Прошло: <code>{elapsed}</code>\n├ Осталось: <code>{eta_left}</code>\n├ Начато: <code>{start_time}</code>\n├ Окончание: <code>{end_time}</code>\n└ Позиция: <code>{position}</code>'
        )
        ),
        "task_detail_queued": (
            (
            '<b>⧗ Задача #{num}</b>\n\n<b>{src}</b> → <b>{dest}</b>\n├ Статус: <code>В очереди</code>\n├ Позиция: <code>{position}</code>\n├ Сообщений: <code>~{total}</code>\n├ Ожидание старта: <code>{eta_start}</code>\n└ Примерное время работы: <code>{estimated_duration}</code>'
        )
        ),
        "task_detail_paused": (
            (
            "<b>▲ Задача #{num}</b>\n\n<b>{src}</b> → <b>{dest}</b>\n├ Статус: <code>Пауза</code>\n├ Прогресс: <code>{current}/{total}</code> ({progress}%)\n├ FloodWait'ов: <code>{flood_count}</code>\n├ Время ожидания: <code>{flood_time}</code>\n├ Продолжение: <code>{resume_time}</code>\n├ Скорость до паузы: <code>{speed}/мин</code>\n└ Осталось сообщений: <code>{remaining}</code>"
        )
        ),
        "task_detail_completed": (
            (
            "<b>✓ Задача #{num}</b>\n\n<b>{src}</b> → <b>{dest}</b>\n├ Статус: <code>Завершена</code>\n├ Переслано: <code>{count}</code> сообщений\n├ Длительность: <code>{duration}</code>\n├ Средняя скорость: <code>{avg_speed}/мин</code>\n├ Завершено: <code>{end_time}</code>\n└ FloodWait'ов: <code>{floods}</code>"
        )
        ),
        "task_detail_error": (
            '<b>✘ Задача #{num}</b>\n\n<b>{src}</b> → <b>{dest}</b>\n├ Статус: <code>Ошибка</code>\n└ Попробуйте перезапустить'
        ),
        "no_tasks": "<i>Нет активных задач</i>",
        "preparing": (
            '✦ <b>Подготовка к копированию. Подсчитываем (да, вручную!) кол-во медиа, это может занять время...</b>'
        ),
        "cfg_pool_max": (
            'Сколько аккаунтов пула брать в задачу. 0: по пиковому потреблению памяти процесса: до 700 МБ: 3, до 1.3 ГБ: 6, больше: 10'
        ),
        "cad_head": '♟ <b>Пул аккаунтов</b>: {n}, в работу берётся до {limit} (пик RAM процесса {ram})\n',
        "cad_usage": (
            (
            '\n'
            '<code>.cad add</code>: добавить аккаунт\n'
            '<code>.cad on N</code> / <code>.cad off N</code>: включить или выключить\n'
            '<code>.cad del N</code>: удалить и закрыть сессию\n'
            '<code>.cad check [чат]</code>: проверить аккаунты и доступ к чату\n'
            '<code>.cad join ссылка</code>: завести все аккаунты в чат\n'
            '<code>.cad heroku</code>: брать в пул ещё и аккаунты самого Heroku\n'
            '\n'
            '<i>Пул включается сам для каждой .chatcopy, без него: флаг --solo.</i>'
        )
        ),
        "cad_empty": "<i>В пуле пока пусто. Добавить: <code>.cad add</code></i>",
        "cad_add": (
            '♟ <b>Новый аккаунт для пула</b>\n\nНажми кнопку и введи номер. Код из Telegram вводится так же, через кнопку, можно с пробелами.'
        ),
        "cad_btn_phone": '▣ Ввести номер',
        "cad_in_phone": "Номер, например +79991234567",
        "cad_btn_code": '◆ Ввести код',
        "cad_in_code": "Код из Telegram",
        "cad_btn_2fa": '▣ Ввести пароль',
        "cad_in_2fa": "Облачный пароль",
        "cad_code_sent": '» Код отправлен в Telegram на этот номер.',
        "cad_need_2fa": '▣ На аккаунте стоит облачный пароль.',
        "cad_bad_phone": '✘ Номер не подошёл, попробуй ещё раз.',
        "cad_bad_code": '✘ Неверный код.',
        "cad_code_expired": "⌛ Код устарел, начни заново.",
        "cad_bad_2fa": '✘ Неверный пароль.',
        "cad_flood": '⧗ Telegram просит подождать {} с, попробуй позже.',
        "cad_is_main": '✘ Это основной аккаунт, в пул его добавлять не нужно.',
        "cad_added": '✓ <b>{name}</b> в пуле. Аккаунтов: {n}, в работу берётся до {limit}.',
        "pool_reauthorize": "Сессия больше не авторизована. Добавь аккаунт заново.",
        "profile_prepare_failed": '✘ Не удалось подготовить копирование. Проверь чаты и настройки профиля.',
        "profile_chat_not_found": '✘ Не удалось найти чат источника или цели.',
        "profile_changed": "Профиль изменён или удалён. Запусти его заново.",
        "saved_where_both": 'источник И получатель: Избранное',
        "saved_where_source": 'источник: Избранное (Saved Messages)',
        "saved_where_dest": 'получатель: Избранное (Saved Messages)',
        "saved_where_same": 'источник И получатель: ОДИН И ТОТ ЖЕ чат (само-зацикливание!)',
        "saved_where_both_private": 'источник и получатель: личные чаты (ЛС)',
        "saved_where_source_private": 'источник: личный чат (ЛС)',
        "saved_where_dest_private": 'получатель: личный чат (ЛС)',
        "saved_confirm_head": '▲ <b>ОПАСНО: возможен бесконечный цикл</b>',
        "saved_confirm_body": (
            'Сейчас <b>{where}</b>.\nКопирование в личку / Избранное / тот же чат может зациклить отправку, заспамить аккаунт и привести к заморозке сессии.\n\n<b>Источник:</b> <code>{src}</code>\n<b>Получатель:</b> <code>{dest}</code>\n\n'
        ),
        "saved_confirm_multi": "Подтверди запуск <b>{need} раза</b>. Осталось нажатий: <b>{left}</b>.",
        "saved_confirm_once": "Нажми кнопку, чтобы подтвердить запуск.",
        "saved_confirm_btn_multi": '▲ Подтвердить ({current}/{total})',
        "saved_confirm_btn_once": '▲ Подтвердить запуск',
        "saved_confirm_unavailable": (
            '\n\n<i>▲ Инлайн-бот недоступен: подтверждение кнопкой не открылось, запуск отменён.</i>'
        ),
        "saved_confirm_done": '✓ Подтверждено. Запускаю задачу…',
        "saved_confirm_canceled": '✘ Отменено: ничего не тронуто.',
        "dmc_confirm_title": '▲ <b><code>-dmc</code> без <code>-n</code> не сработает</b>',
        "dmc_confirm_text": "Телеграм режет подписи только при скрытом авторе (<code>-n</code>). Докинуть <code>-n</code> автоматически?",
        "dmc_confirm_add": '✓ Да, добавить -n и запустить',
        "dmc_confirm_remove": '❯ Нет, убрать -dmc (оставить подписи)',
        "dmc_confirm_fallback": "\n\n<i>Допиши <code>-n</code> и повтори команду.</i>",
        "dmc_confirm_done_add": '✓ Добавляю <code>-n</code> и запускаю…',
        "dmc_confirm_done_remove": '❯ Убираю <code>-dmc</code> и запускаю…',
        "btn_close": '× Закрыть',
        "btn_help_page": '≡ Полная документация',
        "btn_refresh": '⇄ Обновить',
        "btn_pause": '❚❚ Пауза',
        "btn_stop": '■ Стоп',
        "btn_resume": '► Продолжить',
        "btn_delete_queue": '⊘ Удалить из очереди',
        "btn_list": '◄ К списку',
        "btn_watch_dest": '↱ Сменить цель',
        "btn_watch_ignore": '⊘ Игнор тем',
        "btn_watch_delete": '⊘ Удалить слежку',
        "btn_backups": '⇓ К бэкапам',
        "btn_batch_add": '■ +10',
        "btn_batch_remove": '■ -10',
        "btn_delay_add": '⧗ +5с',
        "btn_delay_remove": '⧗ -5с',
        "btn_flood_add": '❖ +5с буфер',
        "btn_flood_remove": '❖ -5с буфер',
        "btn_album_add": '◉ +0.2с альбом',
        "btn_album_remove": '◉ -0.2с альбом',
        "btn_timezone_add": '⧗ UTC +1',
        "btn_timezone_remove": '⧗ UTC -1',
        "btn_export_all": '■ Выгрузить всё',
        "btn_export_config": '⌘ Конфиг',
        "btn_export_topics": '☰ Топики',
        "btn_export_queue": '☰ Очередь',
        "btn_import_merge": '↴ Импорт (слияние)',
        "btn_import_replace": '↴ Импорт (замена)',
        "btn_stats_reset": '⇄ Сбросить статистику',
        "btn_stats_reset_confirm": '✓ Да, сбросить',
        "btn_topics_clear": '⊘ Кэш топиков',
        "btn_settings_backup": '⇓ Бэкап / Импорт',
        "btn_page_prev": '◄',
        "btn_page_next": '►',
        "panel_settings_title": (
            (
            '<b>⌘ Настройки</b>\n'
            '\n'
            '<b>Batch size:</b> <code>{batch}</code>\n'
            '<b>Delay:</b> <code>{delay} сек</code>\n'
            '<b>Пул:</b> <code>{pool_count} акк., в задачу до {pool_limit}</code>\n'
            '<b>FloodWait buffer:</b> <code>{flood_buffer} сек</code>\n'
            '<b>Пауза при сборке альбома:</b> <code>{album_delay} сек</code>\n'
            '<b>Timezone:</b> <code>UTC{timezone:+d}</code>\n'
            '<b>Логи в Telegram:</b> <code>{log_level}</code>'
        )
        ),
        "settings_log": '≡ Логи: {level} ⇄',
        "send_failure_unknown": (
            'точная причина не определена (нет исключения: вероятно FloodWait вне активной задачи или пустой результат скачивания)'
        ),
        "send_failure_bypass": (
            'обход (скачивание→заливка) не отправил ни одного сообщения: см. предупреждения выше (размер файла, место на диске или доступ к медиа)'
        ),
        "send_failure_flood_retry": "FloodWait (повторный): Telegram требует подождать ещё {seconds}с после первого ожидания",
        "send_failure_flood_watch": 'FloodWait {seconds}с при пересылке вне активной задачи (слежка): пачка не отправлена',
        "watch_detail_text": (
            (
            '<b>◉ Настройка слежки</b>\n\n↴ <b>Источник:</b> {src} (<code>{src_id}</code>)\n↱ <b>Цель:</b> {dest} (<code>{dest_id}</code>)\n◆ <b>Статус:</b> <code>{status}</code>\n№ <b>Последний ID:</b> {last} | <b>Активность:</b> {activity}\n§ <b>Топики:</b> {topics}\n◆ <b>Фильтр:</b> {filter}\n◉ <b>Автор:</b> {author}\n❯ <b>Подписи:</b> {captions}\n❯ <b>Комментарии (--c):</b> {comments}\n⊘ <b>Игнор тем:</b> {ignored}'
        )
        ),
        "watch_author_off": "Без автора",
        "watch_author_on": "С автором",
        "watch_captions_off": "Без подписей",
        "watch_captions_on": "С подписями",
        "watch_comments_thread_label": "В треды",
        "watch_comments_flat_label": "Следом",
        "watch_topic_fixed": "Фикс → {topic}",
        "watch_topic_auto": "Авто (топики)",
        "watch_topic_from": "из {topic} / {label}",
        "watch_status_paused": "На паузе",
        "watch_status_active": "Активна",
        "watch_pause_user": '❚❚ Пауза по твоей команде.',
        "watch_pause_error": '▲ Ошибка.',
        "watch_pause_resume": "{reason} При возобновлении перечитаю историю с ID <code>{id}</code>.",
        "watch_btn_resume": '► Возобновить',
        "watch_btn_filter": '◆ Фильтр: {value}',
        "watch_btn_author": '◉ {value}',
        "watch_btn_captions": '❯ {value}',
        "watch_btn_comments": '❯ Комменты: {value}',
        "watch_btn_topics": '§ Топики: {value}',
        "btn_page_number": "{current}/{total}",
        "btn_task_number": "{emoji}{num}",
        "btn_watch_number": "{emoji} {num}",
        "btn_profile_delete_number": '⊘ {num}',
        "watch_list_empty": (
            '<b>◉ Слежка (0)</b>\n\n<i>Активных наблюдений нет.</i>'
        ),
        "watch_list_header": (
            '<b>◉ Слежка ({count})</b>\n<i>Нажми на номер для ID и настройки налету</i>\n\n'
        ),
        "watch_activity_tail": " • {activity}",
        "watch_item": "{mark} <b>{num}.</b> {src}{separator}{dest}\n   <i>{flags}{tail}</i>\n\n",
        "task_paused_error": (
            '\n▲ Пауза после ошибки отправки или чтения истории.'
        ),
        "task_paused_resume": "\nПродолжение с ID <code>{id}</code>.",
        "task_stopping": (
            '<b>■ Задача #{num} останавливается</b>\n\n{src} → {dest}'
        ),
        "manual_resume": "вручную",
        "panel_task_status": "{name}\n└ {status}",
        "profiles_back_one": '☰ К профилю',
        "profiles_back_many": '☰ К профилям',
        "profiles_item_wide": "{num}. {flags} {src}\n   → {dst}{details}\n",
        "copy_mode_src_topic": "из топика {value}",
        "copy_mode_dest_topic": "в топик {value}",
        "copy_mode_topics_auto": "топики (авто)",
        "copy_mode_regular": "Обычный",
        "copy_start_from": "с {value}",
        "copy_start_to": " до {value}",
        "copy_value_yes": "Да",
        "copy_value_no": "Нет",
        "copy_bypass_restricted": "Авто-скачка (запрет пересылки)",
        "copy_bypass_flood": "Скачка при FloodWait (--noflood)",
        "copy_bypass_none": "Нет (обычная пересылка)",
        "copy_total_error": "∞ (ошибка подсчёта)",
        "copy_total_fast": "~ (быстрый старт)",
        "copy_position_queue": "очередь, позиция {value}",
        "copy_position_profile": "профиль",
        "copy_comments_thread": ' • ❯ комменты → в треды под новыми постами',
        "copy_comments_flat": ' • ❯ комменты → следом за постом',
        "copy_comments_missing": ' • ❯ комментариев у источника не найдено',
        "profile_start_from_beginning": "С начала",
        "profile_topic_auto_none": "Авто/нет",
        "profile_end_unlimited": "Без ограничения",
        "profile_end_reached": "Конец достигнут",
        "profile_next_id": "след. {value}",
        "profile_end_id": "до {value}",
        "profile_source_topic": "ист.топик {value}",
        "profile_dest_topic": "топик {value}",
        "profile_comments_detail_button": '❯ Комменты (--c): {value}',
        "profile_started_never": "Не запускался",
        "profile_details_wrap": " ({value})",
        "profile_flag_no_author": "без автора",
        "profile_flag_with_author": "с автором",
        "profile_flag_no_captions": "без подписей",
        "profile_comments_thread_short": "комменты: в треды",
        "profile_comments_flat_short": "комменты: следом",
        "profile_comments_short": "комменты: {value}",
        "entity_saved_messages": "Избранное",
        "duration_seconds": "{value}с",
        "duration_minutes_seconds": "{minutes}м {seconds}с",
        "duration_hours_minutes": "{hours}ч {minutes}м",
        "remaining_hours_minutes_seconds": "{hours}ч {minutes}м {seconds}с",
        "remaining_seconds": "{seconds}с",
        "comment_files_summary": (
            '\n❯ <b>Файлов из комментариев перенесено:</b> {sent}'
        ),
        "comment_files_failed": " (не удалось: {failed})",
        "album_files_prepare_failed": "Альбом {group_id} не отправлен. Не удалось подготовить файлы с ID {message_ids}",
        "album_split_failed": "Не удалось разделить альбомы у сообщения {message_id} на пачки до 100",
        "album_reason_range_end": "конец диапазона",
        "album_reason_next_post": "следующий пост",
        "album_reason_stable": "состав стабилен",
        "album_reason_limit": "10 вложений",
        "album_reason_range_checked": "все ID в пределах диапазона проверены",
        "album_reason_bounds_known": "обе границы известны",
        "album_check_context": "проверка альбома",
        "log_empty_value": "нет",
        "log_flat_suffix": " (--cflat)",
        "team_upload_empty": "Пул не отправил ни одной группы, подробности в логах",
        "lane_invite_required": "Нужна инвайт-ссылка или @username",
        "lane_flood_status": "пул: {name}",
        "watch_started_hours": " ч",
        "watch_started_minutes": " мин",
        "backup_invalid_json": "Некорректная структура JSON",
        "backup_no_sections": "В файле нет запрошенных секций",
        "backup_no_watchlist": "В резервной копии отсутствует список слежек",
        "backup_invalid_section": "Некорректный формат раздела {section}",
        "backup_queue_missing_fields": "Нет обязательных полей задачи в очереди",
        "backup_task_id_missing": "У задачи нет идентификатора",
        "backup_profile_incomplete": "Неполный профиль в резервной копии",
        "backup_watch_invalid": "Некорректная запись слежки",
        "backup_invalid_value": "Некорректный формат {key}",
        "backup_unknown_section": "Неизвестная секция: {section}. Доступно: all, {sections}",
        "backup_mode_replace": "полная замена",
        "backup_mode_merge": "слияние",
        "backup_import_result": (
            '✓ <b>Импорт выполнен ({mode})</b>\n<code>{report}</code>'
        ),
        "pool_ram_mb": "{value} МБ",
        "pool_ram_unknown": "?",
        "pool_lane_dead": "выбыл",
        "pool_lane_flood": "флуд ещё {duration}",
        "pool_lane_working": "в работе",
        "pool_lane_summary": "   {name}: {sent} шт., {state}",
        "pool_media_too_large": 'медиа msg={id} больше {limit} МБ: пропущено',
        "pool_disk_space_low": "мало места на диске для msg={id}",
        "pool_main_lane": "основной",
        "send_invalid_message_id": "MessageIdInvalidError: сообщение не найдено или удалено",
        "send_forward_failed": 'пересылка не удалась: {error_type}: {error}: перехожу на скачивание',
        "send_failure_reason_unknown_short": "причина не определена",
        "comments_failed_suffix": ", не удалось {count}",
        "discussion_group_missing": "Группа обсуждения не найдена в ответе Telegram",
        "btn_profile_reset_number": '⇄ {num}',
        "task_queued_notice": '► Задача в очереди.',
        "task_already_running": "Задача уже запущена или удалена.",
        "bypass_too_large": 'медиа msg={id} больше лимита аккаунта ({limit} МБ): пропущено',
        "bypass_no_disk": "мало свободного места на диске для msg={id}",
        "bypass_download_failed": "не удалось скачать msg={id}: {error}: {detail}",
        "bypass_send_failed": "ошибка отправки скачанного медиа: {error}: {detail}",
        "comment_send_failed": "комментарий не отправлен: {error}: {detail}",
        "cad_check_no_chat": '✘ {name}: не видит чат',
        "cad_check_cannot_post": '▲ {name}: видит, но писать не может',
        "cad_check_access": '✓ {name}{tail}: доступ есть',
        "cad_join_requested": '⧗ {name}: заявка отправлена',
        "cad_name_ok": '✓ {name}{tail}',
        "cad_name_error": '✘ {name}: {error}',
        "watch_added_comments_off": "Выкл",
        "watch_added_comments_thread": "Вкл → файлы в треды под новыми постами",
        "watch_added_comments_flat": "Вкл → файлы следом за постом",
        "watch_added_comments_no_discussion": "Вкл, но у источника нет группы обсуждения",
        "watch_added_topics_on": '☰ Вкл (авто)',
        "toggle_off": "Выкл",
        "toggle_on": "Вкл",
        "watch_added_delay": (
            '\n❯ Проверю комментарии через {delays} после поста'
        ),
        "watch_added_latest": "\nСтарт: только новые сообщения после ID <code>{start}</code>",
        "watch_added_start": "\nСтартовый ID: <code>{start}</code>",
        "panel_export_text": (
            (
            '<b>⇓ Бэкап и импорт (.cu)</b>\n\n▪ <b>config:</b> {config} параметров\n▪ <b>profiles:</b> {profiles}\n▪ <b>watch:</b> {watch} (история ID: {ids})\n▪ <b>topics:</b> {topics}\n▪ <b>queue:</b> {queue}\n▪ <b>stats:</b> {stats}\n\n<i>Выбери секцию для выгрузки или нажми Импорт, чтобы загрузить JSON:</i>'
        )
        ),
        "cu_file_caption": (
            '⇓ <b>ChatCopy выгрузка (<code>{tag}</code>)</b>\n<code>{counts}</code>\n<i>Импорт: реплай на файл командой <code>.cu load</code> (или <code>.cu load --replace</code>)</i>'
        ),
        "panel_waiting_count": (
            '\n❚❚ Ждут запуска в разделе «Задачи»: {count}'
        ),
        "panel_failed_watch_count": (
            '\n▲ Слежек на паузе после ошибки: {count}'
        ),
        "panel_watcher_queue_count": (
            '\n↴ Очередь watcher: {count}'
        ),
        "panel_profiles_count": (
            '\n☰ Профилей: {count}'
        ),
        "unknown": '·',
        "panel_unavailable": (
            '\n\n<i>▲ Инлайн-бот недоступен в этом чате: кнопки не открылись.</i>'
        ),
        "status_label_running": "Идёт",
        "status_label_paused": "Пауза",
        "status_label_stopped": "Остановлено",
        "status_label_counting": "Подсчёт сообщений",
        "status_free": "свободна",
        "status_forward": "пересылка",
        "status_download": "скачка",
        "status_wait_both": "ожидание (оба на FW)",
        "status_wait_resume": "ожидание возобновления",
        "status_pool_mode": "пул, {alive} акк. ({mode})",
        "status_download_upload": "скачка и заливка",
        "watch_label": "слежка",
        "status_avg_speed": (
            '\n↯ <b>Средняя скорость:</b> {speed} сообщений/мин'
        ),
        "status_total_flood_time": (
            '\n⧗ <b>Общее время FW:</b> {hours}ч {mins}м'
        ),
        "watch_input_dest": (
            (
            '<b>↱ Новая цель для слежки</b>\n\nОтправь юзернейм, ID или ссылку на чат/топик назначения.\nПримеры: <code>@my_channel</code>, <code>-1001234567890</code>, <code>https://t.me/c/1234567890/12</code>'
        )
        ),
        "watch_input_ignored": (
            (
            '<b>⊘ Игнор топиков в слежке</b>\n\nСейчас: <code>{current}</code>\n\nОтправь ID или названия тем через запятую (например: <code>1, 42, Флуд</code>).\n<code>0</code> или <code>нет</code>: очистить список.'
        )
        ),
        "profile_input_ignored": (
            (
            '<b>⊘ Игнор топиков для профиля #{num}</b>\n\nСейчас: <code>{current}</code>\n\nОтправь ID или названия тем через запятую (например: <code>1, 42, Флуд</code>).\n<code>0</code> или <code>нет</code>: очистить список.'
        )
        ),
        "stats_reset_prompt": (
            (
            "<b>⇄ Сбросить статистику ChatCopy?</b>\n\nБудут очищены счётчики задач, FloodWait'ов, история скорости и последний FW.\n<i>Активные задачи, очередь, слежка и профили не затрагиваются.</i>"
        )
        ),
        "panel_import_replace": '▲ <b>Режим: полная замена</b>: текущие данные в секциях из файла будут перезаписаны.',
        "panel_import_merge": '<b>Режим: слияние</b>: данные из файла добавятся и обновятся, старые записи сохранятся.',
        "panel_import_text": (
            (
            '<b>↴ Импорт JSON-бэкапа</b>\n\n{mode}\n\nОтправь сюда файл выгрузки <code>ChatCopy_*.json</code> (как документ).\n<i>Либо используй реплаем на любой JSON команду <code>.cu load</code>.</i>'
        )
        ),
        "cad_no_such": '✘ Нет такого аккаунта, номера смотри в <code>.cad</code>',
        "cad_deleted": '⊘ {name} удалён из пула, сессия закрыта.',
        "cad_state_on": '✓ включён',
        "cad_state_off": '❚❚ выключен',
        "cad_checking": '⧗ Проверяю аккаунты...',
        "cad_join_usage": "Нужна ссылка: <code>.cad join https://t.me/+xxxx</code> или <code>.cad join @username</code>",
        "cad_heroku_on": '✓ Аккаунты Heroku тоже работают в пуле.',
        "cad_heroku_off": '❚❚ Аккаунты Heroku в пуле больше не используются.',
        "cad_heroku_line": '✚ аккаунтов Heroku: {n}',
        "clear_topics_done": '⊘ <b>Кэш топиков очищен</b>',
        "clear_topics_usage": '✘ Укажите что очистить: <code>{prefix}ccclear topics</code>',
        "backup_info": (
            (
            '<b>⇓ Хранилище ChatCopy</b>\n'
            '\n'
            '▪ <code>config</code>: {config} настроек\n'
            '▪ <code>profiles</code>: {profiles} профилей\n'
            '▪ <code>watch</code>: {watch} слежек (ID: {ids}, комменты: {comments})\n'
            '▪ <code>topics</code>: {topics} маппингов\n'
            '▪ <code>queue</code>: {queue} задач\n'
            '▪ <code>stats</code>: {stats} записей\n'
            '\n'
            '<i>Выгрузить: <code>{prefix}cu</code> (всё) или <code>{prefix}cu profiles watch</code>\n'
            'Загрузить: реплай на JSON командой <code>{prefix}cu load [--replace]</code></i>'
        )
        ),
        'log_setup_log_topic_1': 'Тема для логов ChatCopy готова (id=%s)',
        'log_setup_log_topic_2': 'Настройка темы для логов ChatCopy пропущена: %s',
        'log_on_unload_1': 'Не удалось сохранить позиции слежки при выгрузке ChatCopy',
        'log_on_unload_3': 'Завершение подключения при выгрузке: %s',
        'log_read_state_1': 'Неверный формат раздела %s, ожидался %s',
        'log_chatcopy_callback_handler_1': 'cchelp page edit: %s',
        'log_chatcopy_callback_handler_2': 'Удаление справки через InlineCall: %s',
        'log_chatcopy_callback_handler_3': 'cchelp delete_messages(%s, %s): %s',
        'log_chatcopy_callback_handler_4': 'Не удалось свернуть справку: %s',
        'log_finish_confirmation_1': 'Не удалось закрыть подтверждение: %s',
        'log_enqueue_copy_1': '[%s] Задача в очереди, но стартовое сообщение не обновилось',
        'log_get_latest_message_id_1': 'Не удалось определить id последнего сообщения: %s',
        'log_dump_worker_1': 'Не удалось обработать задачу очереди',
        'log_run_queued_job_1': '[%s] Пул недоступен, использую один аккаунт: %s',
        'log_run_queued_job_2': '[%s] Не удалось завершить копирование',
        'log_finish_queued_job_1': '[%s] %s. Перенесено: %d',
        'log_action_task_1': '[%s] Не удалось возобновить задачу',
        'log_profile_run_1': 'Профиль %s. Ошибка подготовки',
        'log_run_profile_job_1': 'Профиль %s. Копирование прервано',
        'log_prepare_history_topics_1': '[%s] Форум недоступен. Раскладка по темам отключена',
        'log_finish_recent_album_1': '[%s] Повторная проверка альбома %s после %s',
        'log_history_batches_1': '[%s] История, альбом %s, ID %s. %s',
        'log_history_dumper_1': '[%s] Прогресс: %d/%d | %.1f сооб/мин | ID %s → %s',
        'log_send_report_1': 'Не удалось отправить отчёт в чат %s',
        'log_count_messages_fast_1': 'Не удалось получить счётчик сообщений для %s: %s',
        'log_count_messages_fast_2': 'Подсчёт прерван: модуль выгружается.',
        'log_count_messages_fast_3': 'Не удалось подсчитать сообщения',
        'log_process_batch_1': '[%s] Пропускаю тему (в списке игнорируемых): %s (%s)',
        'log_process_batch_2': '[%s] Не удалось создать/найти тему получателя для темы-источника %s',
        'log_process_batch_3': '[%s] Дополнительная задержка для соблюдения интервала: %.1fс',
        'log_process_batch_4': (
            '[%s] Не удалось отправить пачку из %s сообщений. Причина: %s. Останавливаю задачу. Отметку прогресса не сдвигаю: при следующем запуске продолжу с этого же места.'
        ),
        'log_watch_id_for_message_1': 'Для поиска слежки использую chat_id сообщения',
        'log_buffer_watch_message_1': 'Слежка %s. Часть %s альбома %s пришла после начала отправки. Отправлю отдельно.',
        'log_watch_complete_album_1': 'Слежка %s, альбом %s. FloodWait, повтор через %s с',
        'log_watch_complete_album_2': 'Слежка %s. Повторная проверка альбома %s после %s',
        'log_flush_watcher_buffer_1': 'Слежка %s, альбом %s, ID %s. %s',
        'log_flush_watcher_buffer_2': 'Сбой сборки постов для слежки %s',
        'log_pause_failed_watch_1': 'Слежка %s приостановлена на ID %s. Возобновить через %sccpanel.',
        'log_worker_1': 'Слежка %s, обработаны ID %s, отправлено %s. Позиция %s → %s',
        'log_worker_2': 'Ошибка отправки в слежке %s',
        'log_topic_id_from_message_1': 'Проверяю тему по полям сообщения',
        'log_get_forum_topics_1': 'Не удалось получить список тем форума: %s',
        'log_precreate_topics_1': '[%s] Тема пропущена (в списке игнорируемых): %s (%s)',
        'log_precreate_topics_2': '[%s] Тема готова: %s (%s → %s)',
        'log_precreate_topics_3': '[%s] Подготовлено тем: %d',
        'log_get_topic_info_1': 'Запрос темы по ID %s: %s',
        'log_get_topic_info_2': 'Поиск в списке тем %s: %s',
        'log_get_topic_info_3': 'Чтение первого сообщения темы %s: %s',
        'log_create_topic_1': 'Не удалось создать топик %s: %s',
        'log_ensure_topic_mapping_1': 'Не удалось проверить сохранённую тему %s: %s',
        'log_ensure_topic_mapping_2': 'Ошибка при проверке существующих тем: %s',
        'log_auto_update_status_1': 'Ошибка автообновления модуля: %s',
        'log_record_task_speed_1': 'Не удалось сохранить замер скорости: %s',
        'log_register_flood_1': '[%s] FloodWait %sс на пути «%s»',
        'log_notify_flood_hit_1': '[%s] FloodWait «%s» ~%sс → перехожу на %s',
        'log_notify_flood_end_1': '[%s] FloodWait «%s» закончился: продолжаю',
        'log_source_has_copy_restriction_1': 'Не удалось проверить запрет копирования: %s',
        'log_raw_sender_unlocked_1': '[%s] FloodWait: ждём %sс (запрошено Telegram) + %sс буфер',
        'log_raw_sender_unlocked_2': '[%s] Задача остановлена во время ожидания FloodWait',
        'log_raw_sender_unlocked_3': '[%s] Повторный FloodWait: Telegram просит подождать ещё %sс: жду и эту пачку не отправляю',
        'log_raw_sender_unlocked_4': '[%s] FloodWait %sс при пересылке вне активной задачи (слежка): пачку пропускаю, отметку прогресса не двигаю',
        'log_raw_sender_unlocked_5': '[слежка] Пост удалили до пересылки: спасён из буфера',
        'log_raw_sender_unlocked_6': '[слежка] Не удалось отправить пост после ошибки пересылки. Прогресс сохранён до последней успешной отправки',
        'log_raw_sender_unlocked_7': '[%s] MessageIdInvalidError при отправке пачки',
        'log_raw_sender_unlocked_8': '[%s] Источник защищён запретом пересылки -> переключаюсь на скачку+заливку (bypass)',
        'log_raw_sender_unlocked_9': '[%s] Ошибка при отправке пачки',
        'log_send_group_smart_1': '[%s] Обход: пересылка не удалась ([%s] %s): перехожу на скачивание',
        'log_album_files_ready_1': '%s',
        'log_bypass_upload_group_1': '[%s] Обход: спецмедиа msg=%s не перенеслось (%s)',
        'log_bypass_upload_group_2': '[%s] Обход: пропускаю msg=%s: размер > %s МБ',
        'log_bypass_upload_group_3': '[%s] Обход: мало места на диске: пропускаю msg=%s',
        'log_bypass_upload_group_4': '[%s] Обход: не удалось скачать msg=%s: [%s] %s',
        'log_bypass_upload_group_5': '[%s] Обход: ошибка при заливке скачанного медиа',
        'log_cc_forward_1': '❯ Не удалось определить id пересланных постов: [%s] %s',
        'log_pool_connect_1': 'Пул: %s не подключился - %s',
        'log_prepare_1': '[%s] Пул: %s не вступил по %s - [%s] %s',
        'log_prepare_2': '[%s] Пул: %s не может писать в получатель, без него',
        'log_team_build_1': '[%s] Пул: %s пропущен - [%s] %s',
        'log_team_build_2': '[%s] Пул не подключён: аккаунты не видят источник (.cad join или --invite)',
        'log_team_build_3': '[%s] Пул: основной + %s акк., режим %s',
        'log_lane_flood_1': '[%s] Пул: FloodWait %sс у %s, работу берут остальные',
        'log_lane_failed_1': '[%s] Пул: %s выбыл из задачи - [%s] %s',
        'log_team_forward_1': '[%s] Пул: живых аккаунтов не осталось, дальше один основной',
        'log_run_1': '[%s] Пул: группа msg=%s не ушла через %s - [%s] %s',
        'log_team_upload_1': '[%s] Пул: аккаунты кончились, остаток (%s гр.) отправит основной',
        'log_team_group_1': '[%s] Пул: msg=%s (%s) не отправлен - %s',
        'log_team_download_1': '[%s] Пул: msg=%s больше %s МБ, пропускаю',
        'log_team_download_2': '[%s] Пул: мало места на диске для msg=%s, пропускаю',
        'log_team_download_3': '[%s] Пул: не скачался msg=%s - [%s] %s',
        'log_cad_toggle_1': 'Пул: log_out %s - %s',
        'log_cc_sink_put_1': '❯ Не удалось записать id отправленных сообщений: %s',
        'log_cc_linked_chat_id_1': '❯ Не удалось получить группу обсуждения у «%s»: [%s] %s',
        'log_cc_detect_mode_1': '❯ Группа обсуждения: источник=%s, получатель=%s%s',
        'log_cc_group_admins_1': (
            '❯ Не удалось получить админов группы обсуждения %s: [%s] %s: владельцем считаю только саму группу/канал'
        ),
        'log_cc_fetch_owner_files_1': '[%s] ❯ Пост %s: не удалось прочитать комментарии: [%s] %s',
        'log_cc_fetch_owner_files_2': (
            '[%s] ❯   пропущен msg=%s: не от владельца и не картинка-файл (sender_id=%s, out=%s, админов группы=%d)'
        ),
        'log_cc_fetch_owner_files_3': (
            '[%s] ❯ Пост %s: комментариев %d → файлов владельца %d (пропущено чужих не-картинок %d, без файлов %d)'
        ),
        'log_cc_files_flat_1': '[%s] ❯ Файлы из комментариев к посту %s не отправлены: %s',
        'log_worker_3': '[%s] ❯ Сбой при переносе комментариев к посту %s',
        'log_cc_run_thread_1': '[%s] ❯ Пост %s переслан как %s',
        'log_cc_send_thread_1': '[%s] ❯ Пост %s: не знаю id нового поста',
        'log_cc_send_thread_2': '[%s] ❯ Пост %s: тред комментариев не создан: отправляю %d файл(ов) следом за постом',
        'log_cc_post_to_thread_1': '[%s] ❯ Пост %s → новый пост %s: тред найден (корень %s), отправляю файлов: %d',
        'log_cc_post_to_thread_2': '[%s] ❯ Пост %s → новый пост %s: файлов в комментариях %d%s',
        'log_cc_resolve_thread_1': (
            '[%s] ❯ Тред комментариев у нового поста %s не открылся: [%s] %s: у получателя включены комментарии и привязана группа?'
        ),
        'log_cc_send_files_1': '[%s] ❯ Отправка по ссылке не вышла ([%s] %s): скачиваю и заливаю',
        'log_cc_send_files_2': '[%s] ❯ Файл msg=%s больше лимита %s МБ: пропущен',
        'log_cc_send_files_3': '[%s] ❯ Мало места на диске: файл msg=%s пропущен',
        'log_cc_send_files_4': '[%s] ❯ Не удалось отправить файл в комментарии',
        'log_resume_watch_comments_1': '[watch:%s] Не удалось восстановить пост %s: %s',
        'log_cc_watch_fetch_files_1': '[%s] ❯ Слежка: не удалось прочитать комментарии к посту %s: [%s] %s',
        'log_cc_watch_comments_later_1': '[%s] ❯ Слежка: сбой отправки в тред поста %s',
        'log_cc_watch_comments_later_2': '[%s] ❯ Слежка: пост %s: не знаю id копии в получателе',
        'log_cc_watch_comments_later_3': '[%s] ❯ Пост %s: добрано файлов из комментариев (проверка %d): %d',
        'log_delete_input_1': 'Не удалось удалить ввод из чата: %s',
        'log_answer_callback_1': 'Не удалось подтвердить нажатие кнопки: %s',
        'log_inline_form_1': 'Не удалось открыть инлайн-форму: [%s] %s',
        'log_edit_wizard_panel_1': 'Мастер профиля: не удалось обновить панель: %s',
        'log_save_help_messages_1': 'Не удалось сохранить привязки кнопок справки',
        'log_safe_resolve_profile_arg_1': 'Мастер профиля: не удалось распознать чат %r: %s',
        'log_raw_sender_unlocked_fallback': 'Не удалось отправить текст сообщения, пробую запасной способ',
        'log_cleanup_temp_file': 'Не удалось удалить временный файл %s',
        'log_cleanup_temp_dir': 'Не удалось прочитать временный каталог',
        'log_pool_disconnect_failed': 'Не удалось закрыть подключение аккаунта %s',
        'ui__notify_restored_1': (
            '❚❚ <b>Задача приостановлена</b>\n\n{src} → {dest}\nПосле перезапуска открой <code>{prefix}ccpanel</code> → выбери задачу → «► Продолжить».'
        ),
        'ui_cu_1': '✘ Сделай реплай на JSON-файл выгрузки командой <code>.cu load</code>.',
        'ui_cu_2': '✘ Не удалось загрузить файл: <code>{error}</code>',
        'ui_cu_3': '✘ {error}',
        'ui_cu_4': '✘ Ошибка выгрузки: <code>{error}</code>',
        'ui_chatcopy_callback_handler_1': '× <b>Справка закрыта.</b>',
        'ui__register_watch_1': '✘ Не удалось прочитать последний ID. Слежка не изменена.',
        'ui__run_queued_job_1': (
            '▲ <b>Копирование приостановлено после ошибки.</b>\n{src} → {dest}\nПродолжение с ID <code>{next_id}</code>. Открой <code>{prefix}ccpanel</code> → задачу → «Продолжить».'
        ),
        'ui__action_task_1': '✘ Не удалось возобновить: {error}',
        'ui__stop_specific_1': 'Задача остановлена',
        'ui__remove_specific_1': 'Задача удалена из очереди',
        'ui__profile_run_1': 'Этот профиль уже запущен.',
        'ui__profile_run_2': 'Запускаю...',
        'ui__stop_watch_1': 'Удалено из слежки.',
        'ui__stop_watch_2': 'Слежка уже удалена.',
        'ui__cad_toggle_1': '{name}: {state}',
        'ui__show_task_detail_1': 'Задача не найдена',
        'ui__watch_detail_1': 'Слежка не найдена.',
        'ui__watch_toggle_2': 'У источника нет группы обсуждения (комментариев)',
        'ui__watch_apply_input_1': '✘ Слежка уже удалена.',
        'ui__watch_apply_input_2': '✓ Настройки слежки обновлены.',
        'ui__cycle_log_level_1': 'Логи: {level}',
        'ui__stats_reset_ask_1': 'Статистика уже пуста.',
        'ui__stats_reset_confirm_1': 'Статистика сброшена!',
        'ui__clear_topics_cache_1': 'Кэш топиков очищен!',
        'ui__profiles_delete_ask_1': 'Нет профилей.',
        'ui__profiles_delete_ask_2': '<b>⊘ Какой профиль удалить?</b>',
        'ui__profile_ignored_apply_1': '✓ Игнор топиков профиля обновлён.',
        'ui__profile_delete_confirm_1': (
            '<b>⊘ Удалить профиль #{num}?</b>\n\n{src} → {dst}'
        ),
        'ui__profile_range_apply_1': '✘ Отправь ID сообщения числом, ссылку на сообщение или 0.',
        'ui__profile_range_apply_2': '✘ Стартовый ID не может быть больше конечного ID.',
        'ui__profile_range_apply_3': '✘ Конечный ID не может быть меньше стартового ID.',
        'ui__profiles_wizard_goto_1': 'Сессия истекла.',
        'ui__profiles_wizard_goto_2': 'Сначала укажи источник.',
        'ui__profiles_wizard_goto_3': 'Сначала укажи назначение.',
        'ui__profiles_create_start_1': 'Ошибка: не удалось определить чат.',
        'ui__wizard_handler_1': '✘ Отправь ID сообщения числом, ссылку на сообщение или нажми «С начала».',
        'ui__panel_export_run_1': 'Не удалось определить чат',
        'ui__panel_export_run_2': 'JSON отправлен в чат',
        'ui__panel_export_run_3': 'Ошибка: {error}',
        'ui__cu_panel_import_apply_1': '✘ Не удалось импортировать файл: <code>{error}</code>',
            'help_header': '❖ <b>Подробная документация ChatCopy</b>',
        'help_page_1': (
            (
            (
            '<blockquote expandable>① <b>Основные команды</b>\n'
            '▪ <code>.chatcopy &lt;откуда&gt; &lt;куда&gt; [диапазон] [флаги]</code>: копирует историю чата (дамп). Если другая задача уже идёт: ставит в очередь. С <code>--now</code> стартует сразу без ручного пересчёта.\n'
            '▪ <code>.ccwatch &lt;откуда&gt; &lt;куда&gt; [id|last] [флаги]</code>: слежка за новыми постами. Пока собирается альбом, следующие посты этого чата ждут. Пауза между проверками задаётся в <code>watch_album_delay</code>. Третий аргумент: один ID старта или <code>last</code>.\n'
            '▪ <code>.ccpanel</code>: панель: задачи (пауза/стоп), слежка с правкой на лету, профили, статистика и настройки (скорость, задержки, стиль эмодзи, бэкап).\n'
            '▪ <code>.cu [all|config|profiles|watch|topics|queue|stats|info]</code>: выгрузка настроек и БД в JSON. Реплай <code>.cu load [секции] [--replace]</code>: импорт (также есть прямо в <code>.ccpanel</code>).\n'
            '▪ <code>.ccclear topics</code>: очищает кэш топиков (если форум сломался и шлёт не в те разделы).</blockquote>\n'
            '<blockquote expandable>② <b>Источники и ID сообщений</b>\n'
            '▪ <b>Чаты:</b> <code>@username</code>, ID (<code>-100123...</code>) или прямые ссылки на сообщения/топики (<code>t.me/c/123/45</code>, <code>t.me/c/123/45/678</code>): чат, топик и стартовый ID подтянутся сами.\n'
            '▪ <b>Диапазон .chatcopy [start:end]</b> (слитно, без пробелов): <code>100:500</code>: с 100 по 500; <code>100:</code>: от 100 до свежих; <code>:500</code>: с начала до 500.\n'
            '▪ <b>Старт .ccwatch:</b> <code>.ccwatch @src @dst 62150</code>: с ID 62150; <code>.ccwatch @src @dst last</code>: пропустить историю и брать только новые.</blockquote>\n'
            '<blockquote expandable>③ <b>Флаги</b>\n'
            '▪ <code>-status</code>: текущий прогресс, скорость, ETA, остаток FloodWait по путям.\n'
            '▪ <code>--now</code>: запуск <code>.chatcopy</code> без долгого ручного подсчёта.\n'
            '▪ <b>Игнор тем</b> (равнозначны): <code>--itopic 1</code>, <code>--ignore-topic 1</code>, <code>--theme "Имя"</code>, <code>--itopic=1</code>, <code>-theme123</code> (можно несколько подряд).\n'
            '▪ <code>-n</code>: скрыть автора (без плашки «Переслано от...»).\n'
            '▪ <code>-dmc</code>: удалить подписи к медиа (работает только с <code>-n</code>; если забыть <code>-n</code>, бот предложит добавить его кнопкой).</blockquote>\n'
            '<blockquote expandable>④ <b>Фильтры контента</b> <i>(указывай один; без флага копируется всё)</i>\n'
            '▪ <code>--media</code>: фото, видео, файлы и спецмедиа.\n'
            '▪ <code>--photo_video</code>: строго фото и видео (без гифок и стикеров).\n'
            '▪ <code>--docs</code>: строго документы (файлы, архивы, apk).\n'
            '▪ <code>--text</code>: только текстовые сообщения.</blockquote>'
        )
        )
        ),
        'help_page_2': (
            (
            (
            '<blockquote expandable>⑤ <b>Профили и слежка на лету</b>\n'
            '▪ <code>.ccpanel</code> → <b>Профили</b>: сохраняет связку источник→цель, топик, диапазон, фильтр и флаги. Понимает ссылки <code>t.me/c/чат/сообщение</code> и <code>.../топик/сообщение</code>. Запуск через подтверждение, прогресс сохраняется и продолжается с последнего ID.\n'
            '▪ <code>.ccpanel</code> → <b>Слежка</b>: нажми на номер, чтобы на лету поставить паузу, сменить цель, фильтр, автора/подписи, комменты <code>--c</code>, топики или игнор тем без перезапуска.\n'
            '▪ После ошибки копирования открой «Задачи» → «Продолжить». Для слежки открой «Слежка» → «Возобновить». Модуль покажет, с какого ID продолжит. Уже доставленные сообщения незавершённой пачки могут повториться.</blockquote>\n'
            '<blockquote expandable>⑥ <b>Примеры</b>\n'
            '▪ Полная копия без автора: <code>.chatcopy @donor @my -n</code>\n'
            '▪ Слежка за топиком с новых: <code>.ccwatch t.me/c/123/4 t.me/c/321/5 last -n -dmc --photo_video</code>\n'
            '▪ Диапазон только текст: <code>.chatcopy -100111 -100222 5000:6000 --text</code>\n'
            '▪ Бэкап профилей и слежек: <code>.cu profiles watch</code> (вернуть: реплай <code>.cu load</code>)</blockquote>\n'
            '<blockquote expandable>⑦ <b>Bypass, FloodWait и комментарии (--c)</b>\n'
            '▪ Запрет пересылки обходится сам (скачка→заливка). Хранит на диске по 1 альбому, проверяет место и лимит аккаунта (4ГБ Premium / 2ГБ обычный). Сохраняет спойлеры, обложки, альбомы, подписи, кружки, голосовые, опросы, гео и контакты.\n'
            '▪ <code>--noflood</code> (только с <code>-n</code>): при FloodWait на пересылке временно уходит на скачку. Оба пути считают FW раздельно; если встали оба: ждёт тот, что освободится первым.\n'
            '▪ <code>--c</code>: переносит из комментариев файлы владельца и картинки-файлы (без сжатия). Канал→канал с обсуждением: уходят комментариями под новый пост (посты идут по одному, без плашки «Переслано»); если тред не открылся: уходят следом. <code>--cflat</code>: всегда следом за постом.\n'
            '▪ <code>.ccwatch --c</code>: пост уходит сразу, а комменты добираются через 1м / 15м / 1ч. Модуль запоминает все отправленные ID по каждому посту, даже если файлов больше 4000. После перезапуска он продолжает прерванную проверку.</blockquote>\n'
            '<blockquote expandable>⑧ <b>Пул аккаунтов (.cad)</b>\n'
            '▪ <code>.cad add</code>: вход в дополнительный аккаунт прямо из чата: номер, код и облачный пароль вводятся кнопками. Сессии лежат отдельно, номер и код в логи не попадают.\n'
            '▪ Каждая <code>.chatcopy</code> сама берёт включённые аккаунты пула: пачки уходят по очереди с разных аккаунтов, у каждого своя задержка и свой FloodWait. Скорость растёт почти пропорционально числу аккаунтов.\n'
            '▪ Источник с запретом пересылки: все аккаунты качают и заливают параллельно, а отправляют строго по порядку.\n'
            '▪ Аккаунт должен видеть источник и иметь право писать в получатель: <code>.cad join ссылка</code> или флаг <code>--invite ссылка</code> у задачи. <code>.cad check чат</code> покажет, кто готов.\n'
            '▪ Сколько аккаунтов берётся: по пиковому потреблению памяти процесса (до 700 МБ: 3, до 1.3 ГБ: 6, больше: 10), меняется параметром <code>pool_max</code> в конфиге. <code>.cad heroku</code> добавляет аккаунты, уже подключённые к Heroku.\n'
            '▪ <code>--solo</code>: задача одним аккаунтом, как раньше. Пул не работает для <code>--c</code>, слежки, профилей и копирования в личку.</blockquote>\n'
        )
        )
        ),
}

    def __init__(self):
        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "batch_size",
                100,
                lambda: self.strings('cfg_batch'),
                validator=loader.validators.Integer(minimum=1, maximum=100),
                folder="ChatCopy",
            ),
            loader.ConfigValue(
                "delay",
                10,
                lambda: self.strings('cfg_delay'),
                validator=loader.validators.Integer(minimum=1),
                folder="ChatCopy",
            ),
            loader.ConfigValue(
                "flood_buffer",
                5,
                lambda: self.strings('cfg_flood_buffer'),
                validator=loader.validators.Integer(minimum=0, maximum=60),
                folder="ChatCopy",
            ),
            loader.ConfigValue(
                "pool_max",
                0,
                lambda: self.strings('cfg_pool_max'),
                validator=loader.validators.Integer(minimum=0, maximum=20),
                folder="ChatCopy",
            ),
            loader.ConfigValue(
                "timezone_offset",
                3,
                lambda: self.strings('cfg_timezone'),
                validator=loader.validators.Integer(minimum=-12, maximum=14),
                folder="ChatCopy",
            ),
            loader.ConfigValue(
                "log_level",
                logging.WARNING,
                lambda: self.strings('cfg_log_level'),
                validator=loader.validators.Choice(list(_cc_log_levels)),
                on_change=self._apply_log_level,
                folder="ChatCopy",
            ),
            loader.ConfigValue(
                "watch_album_delay",
                1.5,
                lambda: self.strings('cfg_watch_album'),
                validator=loader.validators.Float(minimum=0.2, maximum=5.0),
                folder="ChatCopy",
            ),
        )
        self._init_runtime_state()
        self._init_watch_state()
        self._init_profile_state()
        self._init_pool_state()
        self._init_comment_state()

    def _init_runtime_state(self):
        self._unloading = False
        self._restart_resume_delay = 8
        self._pool_folder = "chatcopy_pool"
        self._pool_downloads = 2
        self._lane_errors = (
            errors.ChatWriteForbiddenError, errors.ChannelPrivateError,
            errors.ChatAdminRequiredError, errors.UserBannedInChannelError,
            errors.ChatSendMediaForbiddenError, errors.PeerIdInvalidError,
            errors.ChannelInvalidError, errors.AuthKeyUnregisteredError,
            errors.UserDeactivatedError, errors.UserDeactivatedBanError,
            errors.SessionRevokedError, ConnectionError,
        )
        self._flood_paths = {
            "forward": ("fwd_until", "status_forward"),
            "bypass": ("bypass_until", "status_download"),
        }
        aliases = {
            "all": ("все", "всё"),
            "config": ("cfg", "settings", "конфиг", "настройки"),
            "profiles": ("profile", "prof", "профили"),
            "watch": ("watchlist", "watcher", "слежка"),
            "topics": ("topic", "топики"),
            "queue": ("tasks", "очередь", "задачи"),
            "stats": ("stat", "статистика"),
        }
        self._backup_sections_order = tuple(key for key in aliases if key != "all")
        self._backup_aliases = {alias: section for section, values in aliases.items() for alias in (section, *values)}
        self.is_premium = False
        self.dump_queue = asyncio.Queue()
        self.task_queue = []
        self.active_dumps = {}
        self.current_dump_task = None
        self.task_history = []
        self.task_stats = {}
        self.task_progress_cache = {}
        self.global_speed_history = []
        self.speed_hist = {"forward": [], "bypass": []}
        self.last_flood_info = {"time": None, "duration": 0, "task": None, "resume_at": None}
        self._task_counter = 0
        self._send_lock = asyncio.Lock()
        self._last_send_error = None

    def _init_watch_state(self):
        self.watchlist = {}
        self.queue = asyncio.Queue()
        self.last_watched = {}
        self.last_processed_ids = {}
        self._watch_states = {}
        self._watch_entities = {}
        self._watch_db_timer = None

    def _init_profile_state(self):
        self.profiles = {}
        self._running_profiles = set()
        self._profile_workers = set()
        self._wizard_state = {}
        self._last_panel_cid = 0
        self._saved_confirmed = set()
        self._dmc_confirmed = {}
        self._cchelp_msgs = {}

    def _init_pool_state(self):
        self.topic_mapping = {}
        self.topic_info_cache = {}
        self._dest_topics_cache = {}
        self.pool = {}
        self._pool_live = {}
        self._teams = {}
        self._restricted_srcs = set()

    def _init_comment_state(self):
        self._cc_sink = None
        self._cc_admin_cache = {}
        self._cc_flood_until = 0
        self._cc_watch_done = {}
        self._cc_watch_tasks = {}
        self._cc_watch_pending = {}

    def _track_task(self, bucket, coroutine, *, name=None):
        task = self.create_task(coroutine, name=name) if name else self.create_task(coroutine)
        bucket.add(task)
        task.add_done_callback(bucket.discard)
        return task

    async def _finish_wizard_input(self, message, ws, text, buttons, fallback=None):
        if await self._edit_wizard_panel(ws, text, buttons):
            await self._delete_input(message)
        elif fallback:
            await utils.answer(message, fallback)

    async def client_ready(self, client, db):
        global _cc_loop
        _cc_loop = asyncio.get_running_loop()
        for handler in list(logger.handlers):
            if getattr(handler, "_chatcopy_topic_handler", False) and handler is not _cc_topic_handler:
                logger.removeHandler(handler)
        if _cc_topic_handler not in logger.handlers:
            logger.addHandler(_cc_topic_handler)
        self.client, self.db = client, db
        self._unloading = False
        self._apply_log_level()
        self._load_state()
        self._cleanup_bypass_tmp()
        self.is_premium = client.heroku_me.premium
        await self._setup_log_topic()
        self._start_workers()
        if self.task_queue:
            self._save_tasks()
            self.create_task(self._notify_restored(tuple(self.task_queue)))

    async def _setup_log_topic(self):
        global _cc_client, _cc_log_channel, _cc_log_topic_id
        try:
            asset_channel = (
                self.db.get("heroku.forums", "channel_id", 0)
                or self.db.get("heroku.forums", "forum_id", 0)
            )
            if asset_channel and hasattr(utils, "asset_forum_topic"):
                notif_topic = await utils.asset_forum_topic(
                    self.client,
                    self.db,
                    asset_channel,
                    "ChatCopy Logs",
                    description="ChatCopy module activity logs (warnings & errors).",
                    icon_emoji_id=5372917041193828849,
                )
                if notif_topic is not None:
                    _cc_client = self.client
                    _cc_log_channel = asset_channel
                    _cc_log_topic_id = getattr(notif_topic, "id", notif_topic)
                    logger.info(self.strings('log_setup_log_topic_1'), _cc_log_topic_id)
        except (errors.RPCError, OSError, AttributeError, TypeError, ValueError) as _e:
            logger.debug(self.strings('log_setup_log_topic_2'), _e)

    def _start_workers(self):
        self.worker()
        self.dump_worker()
        self._resume_watch_comments()
        for cid, cfg in self.watchlist.items():
            if not cfg.get("paused"):
                self._start_watch_recovery(cid, delay=15)

    async def _notify_restored(self, restored):
        await asyncio.sleep(self._restart_resume_delay)
        for task in restored:
            if self._find_task(task["tid"]) is not task or not task.get("paused_by_restart"):
                continue
            if task.get("status") != "paused" or not task.get("status_chat_id"):
                continue
            await self._send_report(
                task["status_chat_id"],
                self.strings('ui__notify_restored_1').format(src=html.escape(str(task.get('src', '?'))), dest=html.escape(str(task.get('dest', '?'))), prefix=html.escape(self.get_prefix())),
            )

    async def on_unload(self):
        global _cc_client, _cc_log_channel, _cc_log_topic_id, _cc_loop
        self._unloading = True
        _cc_client = None
        _cc_log_channel = None
        _cc_log_topic_id = None
        _cc_loop = None
        logger.removeHandler(_cc_topic_handler)
        if self._watch_db_timer:
            self._watch_db_timer.cancel()
            self._watch_db_timer = None
        try:
            self.set("last_processed_ids", self.last_processed_ids)
        except (OSError, ValueError, TypeError):
            logger.exception(self.strings('log_on_unload_1'))
        if _cc_topic_handler._flush_task is not None and not _cc_topic_handler._flush_task.done():
            _cc_topic_handler._flush_task.cancel()
            await asyncio.gather(_cc_topic_handler._flush_task, return_exceptions=True)
        self._watch_states.clear()
        self._profile_workers.clear()
        for live in self.active_dumps.values():
            live["status"] = "unloading"
            live["cancel"].set()
        if self.task_queue:
            self._save_tasks()
        clients = list(self._pool_live.items())
        results = await asyncio.gather(
            *(asyncio.wait_for(client.disconnect(), 5) for _, client in clients),
            return_exceptions=True,
        )
        for (uid, _), result in zip(clients, results):
            if isinstance(result, BaseException):
                logger.debug(self.strings('log_on_unload_3'), uid)
        self._pool_live.clear()

    def _apply_log_level(self):
        cfg = getattr(self, "config", None)
        try:
            level = int(cfg["log_level"]) if cfg is not None else logging.WARNING
        except (KeyError, TypeError, ValueError, OverflowError):
            level = logging.WARNING
        if level not in _cc_log_levels:
            level = logging.WARNING
        _cc_topic_handler.setLevel(level)
        return level

    def _read_state(self, key, factory=dict):
        value = self.get(key, factory())
        if not isinstance(value, factory):
            logger.warning(self.strings('log_read_state_1'), key, factory.__name__)
            return factory()
        return value

    def _load_state(self):
        self.watchlist = self._read_state("watchlist")
        self.last_processed_ids = self._read_state("last_processed_ids")
        self.topic_mapping = self._read_state("topic_mapping")
        self.profiles = self._read_state("profiles")
        self.pool = self._read_state("pool")
        self.task_stats = self._read_state("task_stats")
        self._cc_watch_done = self._read_state("cc_watch_done")
        self._cc_watch_pending = self._read_state("cc_watch_pending")
        self._cchelp_msgs = self._read_state("cchelp_msgs")
        self.speed_hist = self._read_state("speed_hist")
        for mode in ("forward", "bypass"):
            if not isinstance(self.speed_hist.get(mode), list):
                self.speed_hist[mode] = []
        self.task_queue = self._paused_tasks(self._read_state("persistent_queue", list), restart=True)
    @staticmethod
    def _paused_tasks(records, *, restart=False):
        result = []
        seen = set()
        for item in records:
            if not isinstance(item, dict) or not isinstance(item.get("tid"), str) or not item["tid"]:
                continue
            if item["tid"] in seen or item.get("status") in ("completed", "stopped"):
                continue
            seen.add(item["tid"])
            result.append(dict(item, status="paused", paused_by_restart=restart))
        return result
    @staticmethod
    def _make_serializable(obj):
        if isinstance(obj, dict):
            return {k: ChatCopy._make_serializable(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [ChatCopy._make_serializable(v) for v in obj]
        if isinstance(obj, datetime):
            return obj.timestamp()
        if isinstance(obj, (int, float, str, bool)) or obj is None:
            return obj
        return None

    def _queue_snapshot(self):
        tasks_to_save = []
        for task in self.task_queue:
            if task.get("status") in ["completed", "stopped", "error"]:
                continue
            snapshot = task.copy()
            tid = snapshot.get('tid')
            if tid and tid in self.active_dumps:
                live = self.active_dumps[tid]
                snapshot['current'] = live.get('current', snapshot.get('current', 0))
                snapshot['total_msgs'] = live.get('total_estimated', snapshot.get('total_msgs', 0))
            tasks_to_save.append(self._make_serializable(snapshot))
        return tasks_to_save

    def _save_tasks(self):
        self.set("persistent_queue", self._queue_snapshot())

    def _save_profiles(self):
        self.set("profiles", self.profiles)

    def _reset_topics(self):
        self.topic_mapping.clear()
        self.topic_info_cache.clear()
        self._dest_topics_cache.clear()
        self.set("topic_mapping", self.topic_mapping)
    @loader.command(
        ru_doc='<src> <dest> [start_id:final_id] [-n] [-dmc] [--now] [--noflood] [--solo] [--invite ссылка] [--c] [--cflat] [-status] [--itopic 1] [-theme123] [--media|--photo_video|--docs|--text]: Добавить задачу копирования в очередь',
    )

    async def chatcopy(self, message: Message):
        '<src> <dest> [start_id:final_id] [-n] [-dmc] [--now] [--noflood] [--solo] [--invite link] [--c] [--cflat] [-status] [--itopic 1] [-theme123] [--media|--photo_video|--docs|--text]: Enqueue chat copy task'
        args = self._split_args(message)
        if "-status" in args:
            return await self._show_status(message)
        await self._start_copy(message, args, watch=False)
    @loader.command(
        ru_doc='<src> <dest> [start_id|last] [-n] [-dmc] [--c] [--cflat] [--itopic 1] [-theme123] [--media|--photo_video|--docs|--text]: Наблюдение за чатом в реальном времени',
    )

    async def ccwatch(self, message: Message):
        '<src> <dest> [start_id|last] [-n] [-dmc] [--c] [--cflat] [--itopic 1] [-theme123] [--media|--photo_video|--docs|--text]: Watch chat in real time'
        await self._start_copy(message, self._split_args(message), watch=True)
    @loader.command(ru_doc="Подробная документация по модулю ChatCopy")
    async def cchelp(self, message: Message):
        """Detailed documentation for ChatCopy"""
        text, btns = self._cchelp_view(0)
        form_res = await self._inline_form(text=text, message=message, reply_markup=btns)
        if form_res:
            self._cchelp_remember(form_res, fallback_cid=getattr(message, "chat_id", 0) or 0)
            return
        pages = self._cchelp_pages()
        await utils.answer(message, pages[0])
        reply_to = self._topic_id_from_message(message)
        for extra_page in pages[1:]:
            await self.client.send_message(
                message.chat_id,
                extra_page,
                reply_to=reply_to,
            )
    @loader.command(ru_doc="Инлайн-панель управления ChatCopy")
    async def ccpanel(self, message: Message):
        """Open ChatCopy inline control panel"""
        await self._show_main_panel(message)
    @loader.command(ru_doc="Очистить кэш маппинга топиков (.ccclear topics)")
    async def ccclear(self, message: Message):
        """Clear topic mapping cache (.ccclear topics)"""
        args = utils.get_args_raw(message).strip().lower()
        if args == "topics":
            self._reset_topics()
            await utils.answer(message, self.strings('clear_topics_done'))
        else:
            await utils.answer(message, self.strings('clear_topics_usage').format(prefix=self.get_prefix()))
    @loader.command(
        ru_doc='[all|config|profiles|watch|topics|queue|stats|info] или реплай .cu load [секции] [--replace]: Выгрузка и импорт данных ChatCopy',
    )

    async def cu(self, message: Message):
        '[all|config|profiles|watch|topics|queue|stats|info] or reply .cu load [sections] [--replace]: Export/import ChatCopy data'
        raw_args = [a.lower() for a in self._split_args(message)]
        if raw_args and raw_args[0] in ("info", "list", "инфо"):
            text = self.strings('backup_info').format(
                config=len(self.config),
                profiles=len(self.profiles),
                watch=len(self.watchlist),
                ids=len(self.last_processed_ids),
                comments=len(self._cc_watch_pending),
                topics=len(self.topic_mapping),
                queue=len(self.task_queue),
                stats=len(self.task_stats),
                prefix=self.get_prefix(),
            )
            return await utils.answer(message, text)
        if raw_args and raw_args[0] in ("load", "import", "restore", "импорт"):
            reply = await message.get_reply_message()
            if not reply or not reply.document:
                return await utils.answer(message, self.strings('ui_cu_1'))
            replace = "--replace" in raw_args or "-r" in raw_args
            try:
                opts = [arg for arg in raw_args[1:] if arg not in ("--replace", "-r")]
                wanted = self._backup_sections(opts) if opts else None
                text = await self._import_file(reply, replace=replace, wanted=wanted)
            except (OSError, ValueError, TypeError, json.JSONDecodeError, errors.RPCError) as e:
                return await utils.answer(message, self.strings('ui_cu_2').format(error=html.escape(str(e))))
            return await utils.answer(message, text)
        try:
            sections = self._backup_sections(raw_args)
        except ValueError as exc:
            return await utils.answer(message, self.strings('ui_cu_3').format(error=html.escape(str(exc))))
        reply_to = self._topic_id_from_message(message)
        try:
            await self._cu_send_file(message.chat_id, sections, reply_to=reply_to)
            await self._delete_input(message)
        except (OSError, ValueError, TypeError, json.JSONDecodeError, errors.RPCError) as e:
            await utils.answer(message, self.strings('ui_cu_4').format(error=html.escape(str(e))))
    @loader.command(
        ru_doc='[add | on N | off N | del N | check [чат] | join <ссылка> | heroku]: пул аккаунтов для ускорения копирования',
    )

    async def cad(self, message: Message):
        '[add | on N | off N | del N | check [chat] | join <link> | heroku]: Manage account pool'
        args = self._split_args(message)
        sub = args[0].lower() if args else ""
        if sub == "add":
            await self._inline_form(text=self.strings('cad_add'), message=message, reply_markup=self._cad_markup("phone"))
        elif sub in ("on", "off", "del"):
            await self._cad_toggle(message, sub, args[1:])
        elif sub == "check":
            await self._cad_check(message, args[1:])
        elif sub == "join":
            await self._cad_join(message, args[1:])
        elif sub == "heroku":
            on = not self._pool_heroku_on()
            self.set("pool_heroku", on)
            await utils.answer(message, self.strings("cad_heroku_on" if on else "cad_heroku_off"))
        else:
            await utils.answer(message, self._cad_overview())
    @loader.callback_handler()
    async def chatcopy_callback_handler(self, call):
        data = getattr(call, "data", None)
        if not isinstance(data, str) or not data.startswith("cchelp:"):
            return
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        if action not in ("noop", "pg", "close"):
            return
        await self._answer_callback(call)
        if action == "pg":
            try:
                page = int(parts[2]) if len(parts) > 2 else 0
            except ValueError:
                page = 0
            text, btns = self._cchelp_view(page)
            try:
                await self._inline_edit(call, text, reply_markup=btns)
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError) as e:
                logger.debug(self.strings('log_chatcopy_callback_handler_1'), e)
            return
        if action == "close":
            try:
                if await call.delete():
                    return
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError) as exc:
                logger.debug(self.strings('log_chatcopy_callback_handler_2'), type(exc).__name__)
            imid, cid, mid = self._cchelp_extract_ids(call)
            if (not cid or not mid) and imid and imid in self._cchelp_msgs:
                saved = self._cchelp_msgs.get(imid)
                if isinstance(saved, (list, tuple)) and len(saved) == 2:
                    cid = cid or int(saved[0] or 0)
                    mid = mid or int(saved[1] or 0)
            if cid and mid:
                try:
                    await self.client.delete_messages(cid, mid)
                    if imid and imid in self._cchelp_msgs:
                        self._cchelp_msgs.pop(imid, None)
                        self._save_help_messages()
                    return
                except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError) as e:
                    logger.debug(self.strings('log_chatcopy_callback_handler_3'), cid, mid, e)
            try:
                await self._inline_edit(call, self.strings('ui_chatcopy_callback_handler_1'), reply_markup=None)
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError) as exc:
                logger.debug(self.strings('log_chatcopy_callback_handler_4'), type(exc).__name__)
    @loader.watcher(only_messages=True)
    async def watcher(self, message: Message):
        if not isinstance(message, (Message, types.Message)):
            inner = getattr(message, "message", None)
            if isinstance(inner, (Message, types.Message)):
                message = inner
            else:
                return
        if isinstance(message, types.MessageService) or not isinstance(getattr(message, "id", None), int):
            return
        wkey, ws = self._wizard_state_for_message(message)
        if ws:
            handled = await self._wizard_handler(message, ws, ws.get("cid", getattr(message, "chat_id", 0)), wkey)
            if handled:
                return
        cid = self._watch_id_for_message(message)
        if cid and not self._unloading and not self.watchlist[cid].get("paused"):
            self._buffer_watch_message(message, cid, self.watchlist[cid])

    def _split_args(self, message):
        raw = utils.get_args_raw(message)
        try:
            return shlex.split(raw)
        except ValueError:
            return raw.split()

    def _format_ignored_topics(self, ignored_topics):
        return ", ".join(ignored_topics) if ignored_topics else self.strings('copy_value_no')

    def _ignored_topics(self, topics, *, strict=False):
        names = [str(topic).strip().strip("\"'{}").strip().lower() for topic in topics]
        if strict and "" in names:
            raise ValueError(self.strings('missing_topic'))
        return list(dict.fromkeys(name for name in names if name))

    def _parse_copy_args(self, args, *, watch):
        positional, ignored, invites = [], [], []
        flags = set()
        kind = "all"
        tokens = iter(args)
        shared_flags = {"-n", "-dmc", "--c", "--cflat"}
        copy_flags = {"--now", "--solo", "--noflood"}
        topic_options = {"--itopic", "--ignore-topic", "--theme", "-theme"}
        def next_value(error_key):
            value = next(tokens, "")
            if not value or value.startswith("-"):
                raise ValueError(self.strings(error_key))
            return value
        for arg in tokens:
            if arg in shared_flags or (not watch and arg in copy_flags):
                flags.add(arg)
            elif watch and arg == "--now":
                raise ValueError(self.strings('watch_start_hint'))
            elif watch and arg == "-t":
                continue
            elif not watch and arg == "--invite":
                invites.append(next_value('missing_invite'))
            elif arg.startswith("--") and arg[2:] in filters[1:]:
                kind = arg[2:]
            elif arg in topic_options:
                ignored.append(next_value('missing_topic'))
            elif arg.startswith(("--itopic=", "--ignore-topic=", "--theme=")):
                ignored.append(arg.partition("=")[2])
            elif arg.startswith("-theme"):
                ignored.append(arg.removeprefix("-theme").lstrip("=:"))
            else:
                positional.append(arg)
        ignored = self._ignored_topics(ignored, strict=True)
        if len(positional) not in (2, 3):
            raise ValueError(self.strings('args_err'))
        request = _CopyRequest(
            source=positional[0],
            destination=positional[1],
            filter_type=kind,
            ignored=ignored,
            no_author="-n" in flags,
            no_captions="-dmc" in flags,
            comments="--c" in flags or "--cflat" in flags,
            flat="--cflat" in flags,
            quick="--now" in flags,
            noflood="--noflood" in flags,
            solo="--solo" in flags,
            invites=invites,
        )
        if len(positional) == 2:
            return request
        value = positional[2].strip()
        if watch:
            if value.lower() in ("last", "latest", "now", "new", "новые", "последний"):
                request.latest = True
            elif value.isdecimal() and int(value) > 0:
                request.start = int(value)
            else:
                raise ValueError(self.strings('watch_range_error'))
        else:
            start, _, end = value.partition(":")
            if not (start or end) or (start and not start.isdecimal()) or (end and not end.isdecimal()):
                raise ValueError(self.strings('range_error'))
            request.start = int(start or 0)
            request.end = int(end or 0)
            if request.end and request.start > request.end:
                raise ValueError(self.strings('range_order'))
        return request

    async def _start_copy(self, message, args, *, watch):
        try:
            request = self._parse_copy_args(args, watch=watch)
        except ValueError as exc:
            return await utils.answer(message, str(exc))
        command = "ccwatch" if watch else "chatcopy"
        prefix = "w" if watch else "cc"
        token = "dmc:{}:{}:{}".format(prefix, getattr(message, "chat_id", 0), getattr(message, "id", 0))
        if token in self._dmc_confirmed:
            request.no_author, request.no_captions = self._dmc_confirmed[token]
        elif request.no_captions and not request.no_author:
            return await self._ask_dmc_confirm(message, command, token)
        src, src_info = await self._resolve_arg(request.source)
        dest, dest_info = await self._resolve_arg(request.destination)
        if not src or not dest:
            return await utils.answer(message, self.strings('err_ent'))
        src_topic = src_info.get("topic")
        dest_topic = dest_info.get("topic")
        if watch:
            self._dmc_confirmed.pop(token, None)
            if not request.latest and not request.start:
                request.start = src_info.get("msg", 0)
            return await self._register_watch(message, request, src, dest, src_topic, dest_topic)
        if not request.start and src_info.get("msg"):
            request.start = src_info["msg"]
            if request.end and request.start > request.end:
                return await utils.answer(message, self.strings('range_order'))
        if await self._confirmed_destination(message, src, dest):
            self._dmc_confirmed.pop(token, None)
            await self._enqueue_copy(message, request, src, dest, src_topic, dest_topic)

    async def _confirmed_destination(self, message, src, dest):
        source, target = self._get_normalized_id(src), self._get_normalized_id(dest)
        if self._is_saved(src) or self._is_saved(dest):
            need = 3
        elif self._is_private(src) or self._is_private(dest) or source == target:
            need = 1
        else:
            return True
        token = "saved:{}:{}:{}:{}".format(source, target, getattr(message, "chat_id", 0), getattr(message, "id", 0))
        if token in self._saved_confirmed:
            self._saved_confirmed.discard(token)
            return True
        await self._ask_saved_confirm(message, src, dest, token, need)
        return False

    async def _resolve_arg(self, arg):
        value = str(arg).strip()
        target = value
        numbers = []
        try:
            parsed = urlsplit(value if "://" in value else "https://" + value)
            if parsed.scheme == "tg":
                query = parse_qs(parsed.query, keep_blank_values=True)
                if parsed.netloc == "resolve":
                    target = query.get("domain", [""])[0]
                    numbers = query.get("post", [])[:1]
                elif parsed.netloc in ("user", "openmessage"):
                    target = int(query.get("id", query.get("user_id", [0]))[0])
                    if target <= 0:
                        return None, {}
                    numbers = query.get("message_id", [])[:1]
                if not target or any(not part.isdecimal() or int(part) <= 0 for part in numbers):
                    return None, {}
            elif parsed.hostname in ("t.me", "telegram.me", "telegram.dog", "www.t.me", "www.telegram.me"):
                parts = [part for part in parsed.path.split("/") if part]
                if parts and parts[0] == "c" and len(parts) > 1 and parts[1].isdecimal():
                    target = tl_utils.get_peer_id(types.PeerChannel(int(parts[1])))
                    numbers = parts[2:4]
                elif parts:
                    username, is_invite = tl_utils.parse_username(parts[0])
                    if username and not is_invite:
                        target = username
                        numbers = parts[1:3]
            if isinstance(target, str) and target.removeprefix("-").isdecimal():
                target = int(target)
            entity = await self.client.get_entity(target)
        except (errors.RPCError, ValueError, TypeError):
            return None, {}
        ids = [int(part) for part in numbers if part.isdecimal()]
        if len(ids) == 2:
            return entity, {"topic": ids[0], "msg": ids[1]}
        if ids:
            return entity, {"topic" if parsed.scheme != "tg" and self._is_forum(entity) else "msg": ids[0]}
        return entity, {}

    def _get_normalized_id(self, entity):
        if entity is None:
            return "0"
        try:
            return str(tl_utils.get_peer_id(entity))
        except (TypeError, ValueError):
            return "0"

    def _entity_name(self, entity):
        if entity is None:
            return self.strings('filter_unknown')
        if self._is_saved(entity):
            return self.strings('entity_saved_messages')
        return tl_utils.get_display_name(entity) or str(tl_utils.get_peer_id(entity))

    def _is_saved(self, entity):
        return isinstance(entity, types.User) and entity.id == getattr(self.client.heroku_me, "id", None)

    def _is_private(self, entity):
        return isinstance(entity, types.User) and not self._is_saved(entity)

    def _saved_confirm_text(self, src, dest, left, need):
        src_saved = self._is_saved(src)
        dst_saved = self._is_saved(dest)
        same_chat = tl_utils.get_peer_id(src) == tl_utils.get_peer_id(dest)
        if src_saved and dst_saved:
            where = self.strings('saved_where_both')
        elif src_saved:
            where = self.strings('saved_where_source')
        elif dst_saved:
            where = self.strings('saved_where_dest')
        elif same_chat:
            where = self.strings('saved_where_same')
        elif self._is_private(src) and self._is_private(dest):
            where = self.strings('saved_where_both_private')
        elif self._is_private(src):
            where = self.strings('saved_where_source_private')
        else:
            where = self.strings('saved_where_dest_private')
        head = self.strings('saved_confirm_head')
        body = self.strings('saved_confirm_body').format(
            where=where, src=html.escape(self._entity_name(src)),
            dest=html.escape(self._entity_name(dest)),
        )
        if need > 1:
            tail = self.strings('saved_confirm_multi').format(need=need, left=left)
        else:
            tail = self.strings('saved_confirm_once')
        return head + "\n\n" + body + tail

    def _saved_confirm_btns(self, message, src, dest, token, stage, need):
        if need > 1:
            label = self.strings('saved_confirm_btn_multi').format(current=stage + 1, total=need)
        else:
            label = self.strings('saved_confirm_btn_once')
        return [
            [{"text": label,
              "callback": self._saved_confirm_step,
              "args": [message, src, dest, token, stage, need]}],
            [{"text": self.strings('profiles_btn_cancel_wizard'), "callback": self._saved_confirm_cancel, "args": [token]}],
        ]

    async def _finish_confirmation(self, call, text):
        try:
            await self._inline_edit(call, text)
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as exc:
            logger.debug(self.strings('log_finish_confirmation_1'), type(exc).__name__)

    async def _ask_saved_confirm(self, message, src, dest, token, need):
        text = self._saved_confirm_text(src, dest, need, need)
        btns = self._saved_confirm_btns(message, src, dest, token, 0, need)
        if not await self._inline_form(text=text, message=message, reply_markup=btns):
            await utils.answer(
                message,
                text + self.strings('saved_confirm_unavailable'),
            )

    async def _saved_confirm_step(self, call, message, src, dest, token, stage, need):
        next_stage = stage + 1
        if next_stage >= need:
            self._saved_confirmed.add(token)
            await self._finish_confirmation(call, self.strings('saved_confirm_done'))
            await self.chatcopy(message)
            return
        text = self._saved_confirm_text(src, dest, need - next_stage, need)
        btns = self._saved_confirm_btns(message, src, dest, token, next_stage, need)
        await self._inline_edit(call, text, reply_markup=btns)

    async def _saved_confirm_cancel(self, call, token):
        if token.startswith("saved:"):
            self._dmc_confirmed.pop("dmc:cc:" + ":".join(token.split(":")[-2:]), None)
        self._saved_confirmed.discard(token)
        await self._finish_confirmation(call, self.strings('saved_confirm_canceled'))

    async def _ask_dmc_confirm(self, message, cmd_name, token):
        text = (
            self.strings('dmc_confirm_title') + "\n\n" + self.strings('dmc_confirm_text')
        )
        btns = [
            [{"text": self.strings('dmc_confirm_add'), "callback": self._dmc_confirm_pick, "args": [message, cmd_name, token, True, True]}],
            [{"text": self.strings('dmc_confirm_remove'), "callback": self._dmc_confirm_pick, "args": [message, cmd_name, token, False, False]}],
            [{"text": self.strings('profiles_btn_cancel_wizard'), "callback": self._dmc_confirm_cancel, "args": [token]}],
        ]
        if not await self._inline_form(text=text, message=message, reply_markup=btns):
            await utils.answer(message, text + self.strings('dmc_confirm_fallback'))

    async def _dmc_confirm_pick(self, call, message, cmd_name, token, no_author, no_captions):
        self._dmc_confirmed[token] = (no_author, no_captions)
        label = self.strings('dmc_confirm_done_add') if no_author else self.strings('dmc_confirm_done_remove')
        await self._finish_confirmation(call, label)
        if cmd_name == "ccwatch":
            await self.ccwatch(message)
        else:
            await self.chatcopy(message)

    async def _dmc_confirm_cancel(self, call, token):
        self._dmc_confirmed.pop(token, None)
        await self._finish_confirmation(call, self.strings('saved_confirm_canceled'))

    async def _enqueue_copy(self, message, request, src, dest, src_topic, dest_topic):
        status = await utils.answer(message, self.strings('preparing'))
        self._task_counter += 1
        tid = "{}_{}_{}_{}".format(self._get_normalized_id(src), self._get_normalized_id(dest), self._task_counter, time.time_ns())
        task = await self._make_history_task(tid, request, src, dest, src_topic, dest_topic)
        task.update(status_chat_id=status.chat_id, status_msg_id=status.id, added_time=self._now().isoformat())
        if self._unloading:
            return
        job = _HistoryJob(task, src, dest, status)
        self._enqueue_job(job)
        try:
            await status.edit(self._copy_start_text(task))
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError):
            logger.warning(self.strings('log_enqueue_copy_1'), tid, exc_info=True)

    async def _make_history_task(self, tid, request, src, dest, src_topic, dest_topic):
        src_id = int(self._get_normalized_id(src))
        if await self._source_has_copy_restriction(src):
            self._restricted_srcs.add(src_id)
        mode = await self._cc_detect_mode(src, dest, request.flat) if request.comments else None
        total = await self._count_messages_fast(
            src, request.filter_type, request.start, request.end, src_topic, server_only=request.quick,
        )
        return {
            "tid": tid, "src": self._entity_name(src), "dest": self._entity_name(dest),
            "src_id": src_id, "dest_id": int(self._get_normalized_id(dest)),
            "no_author": request.no_author, "no_captions": request.no_captions, "filter_type": request.filter_type,
            "start_id": request.start, "final_id": request.end, "last_processed_id": max(0, request.start - 1),
            "current": 0, "total_msgs": max(total, 0), "count_failed": total < 0,
            "map_t": self._is_forum(src) and not dest_topic, "f_src_t": src_topic, "f_dest_t": dest_topic,
            "start_now": request.quick, "ignored_topics": request.ignored,
            "noflood": request.noflood and request.no_author, "comments_mode": mode,
            "comments_requested": request.comments, "solo": request.solo, "invites": request.invites,
        }

    async def _register_watch(self, message, request, src, dest, src_topic, dest_topic):
        cid = self._get_normalized_id(src)
        start = request.start
        if request.latest:
            start = await self._get_latest_message_id(src, src_topic)
            if start is None:
                return await utils.answer(message, self.strings('ui__register_watch_1'))
        if self._is_forum(src) and not self._is_forum(dest):
            dest = await self._forum_destination(dest)
            if not self._is_forum(dest):
                title = html.escape(self._entity_name(dest))
                return await utils.answer(message, self.strings('forum_enable_failed').format(chat=title))
        mode = await self._cc_detect_mode(src, dest, request.flat) if request.comments else None
        dest_id = int(self._get_normalized_id(dest))
        cfg = {
            "dest": dest_id, "no_author": request.no_author, "no_captions": request.no_captions,
            "map_topics": self._is_forum(src) and not dest_topic,
            "fixed_src_topic": src_topic, "fixed_dest_topic": dest_topic,
            "src_entity_id": int(cid), "dest_entity_id": dest_id,
            "src_name": self._entity_name(src), "dest_name": self._entity_name(dest),
            "filter_type": request.filter_type, "final_id": 0, "ignored_topics": request.ignored,
            "comments_mode": mode, "paused": False,
        }
        previous = self.watchlist.get(cid)
        if previous and (previous.get("dest") != dest_id or previous.get("fixed_dest_topic") != dest_topic):
            self._remove_watch(cid, keep_config=True)
        else:
            self._clear_watch_buffers(cid)
        self._watch_entities[cid] = (src, dest)
        self.watchlist[cid] = cfg
        if request.latest or start:
            self.last_processed_ids[cid] = start if request.latest else start - 1
        else:
            self.last_processed_ids.setdefault(cid, 0)
        self.set("watchlist", self.watchlist)
        self.set("last_processed_ids", self.last_processed_ids)
        text = self._watch_started_text(cid, cfg, request, start)
        await utils.answer(message, text)

    def _watch_started_text(self, cid, cfg, request, start):
        comments_mode = cfg["comments_mode"]
        comments = request.comments
        if not comments:
            comments_str = self.strings('watch_added_comments_off')
        elif comments_mode == "thread":
            comments_str = self.strings('watch_added_comments_thread')
        elif comments_mode == "flat":
            comments_str = self.strings('watch_added_comments_flat')
        else:
            comments_str = self.strings('watch_added_comments_no_discussion')
        text = self.strings('watch_added').format(
            src=html.escape(cfg["src_name"]), src_id=cid, dest=html.escape(cfg["dest_name"]),
            topics=self.strings('watch_added_topics_on') if cfg["map_topics"] else self.strings('toggle_off'),
            no_capt=self.strings('copy_value_yes') if request.no_captions else self.strings('copy_value_no'), filter_type=self._filter_name(request.filter_type),
            ignored=html.escape(self._format_ignored_topics(request.ignored)), comments=comments_str,
        )
        if comments_mode:
            delays = ", ".join(
                str(d // 3600) + self.strings('watch_started_hours') if d >= 3600
                else str(d // 60) + self.strings('watch_started_minutes')
                for d in cc_watch_c_delays
            )
            text += self.strings('watch_added_delay').format(delays=delays)
        if request.latest:
            text += self.strings('watch_added_latest').format(start=start)
        elif start:
            text += self.strings('watch_added_start').format(start=start)
        return text

    async def _get_latest_message_id(self, entity, topic_id=None):
        try:
            kwargs = {"limit": 1}
            if topic_id:
                kwargs["reply_to"] = topic_id
            latest = await self.client.get_messages(entity, **kwargs)
            latest_msg = latest[0] if latest else None
            return getattr(latest_msg, "id", 0) or 0
        except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as e:
            logger.warning(self.strings('log_get_latest_message_id_1'), e)
            return None

    async def _forum_destination(self, dest):
        if self._is_forum(dest) or not await self._ensure_forum_enabled(dest):
            return dest
        for delay in (0, 2, 3):
            if delay:
                await asyncio.sleep(delay)
            dest = await self.client.get_entity(dest.id)
            if self._is_forum(dest):
                break
        return dest

    def _find_task(self, tid):
        if not tid:
            return None
        return next((t for t in self.task_queue if t.get("tid") == tid), None)

    def _enqueue_job(self, job):
        task = job.task
        task.update(status="queued", paused_by_restart=False)
        task.pop("pause_reason", None)
        self.task_queue.append(task)
        self._update_queue_positions()
        self._save_tasks()
        self.dump_queue.put_nowait(job)

    async def _requeue_task(self, task):
        tid = task["tid"]
        if task.get("status") != "paused" or tid in self.active_dumps:
            return False
        src = await self.client.get_entity(task["src_id"])
        dest = await self.client.get_entity(task["dest_id"])
        if self._unloading or self._find_task(tid) is not task:
            return False
        if task.get("status") != "paused" or tid in self.active_dumps:
            return False
        task.setdefault("last_processed_id", max(0, int(task.get("start_id", 0)) - 1))
        self.task_queue.remove(task)
        self._enqueue_job(_HistoryJob(task, src, dest, _NoStatus(task.get("status_chat_id"))))
        return True

    def _begin_run(self, job):
        task = job.task
        now = time.time()
        gate = asyncio.Event()
        gate.set()
        task.update(status="running", start_time=now)
        live = {
            "cancel": gate, "status": "running", "start_time": now,
            "name": task["src"], "src": task["src"], "dest": task["dest"],
            "current": task.get("current", 0), "initial_count": task.get("current", 0),
            "total_estimated": task.get("total_msgs", 0),
            "last_update_time": now, "last_update_count": 0, "last_successful_send": now,
            "status_msg_id": task.get("status_msg_id"), "status_chat_id": task.get("status_chat_id"),
            "speed_samples": [], "current_speed": 0,
            "flood_count": 0, "flood_total_seconds": 0, "consecutive_floods": 0,
            "fwd_until": 0, "bypass_until": 0, "last_flood_path": None,
            "noflood": bool(task.get("noflood")), "comments_mode": task.get("comments_mode"),
            "job": job,
        }
        self.active_dumps[task["tid"]] = live
        return live
    @_worker_task
    async def dump_worker(self):
        while not self._unloading:
            job = await self.dump_queue.get()
            try:
                task = job.task
                if task.get("status") != "queued" or self._find_task(task["tid"]) is not task:
                    continue
                await self._run_queued_job(job)
            except Exception:
                logger.exception(self.strings('log_dump_worker_1'))
            finally:
                self.dump_queue.task_done()

    async def _run_queued_job(self, job):
        task = job.task
        tid = task["tid"]
        live = self._begin_run(job)
        self.current_dump_task = tid
        ticker = None
        try:
            self._update_queue_positions()
            self._save_tasks()
            try:
                team = await self._team_build(tid, dict(task, src=job.src, dest=job.dest))
                if team:
                    self._teams[tid] = team
            except Exception as exc:
                logger.warning(self.strings('log_run_queued_job_1'), tid, exc)
            if await self._wait_until_resumed(tid):
                ticker = self.create_task(self._auto_update_status(tid, job.status_msg))
                await self._history_dumper(job)
        except asyncio.CancelledError:
            if task.get("status") not in ("stopped", "completed"):
                live["status"] = "unloading"
            raise
        except Exception:
            logger.exception(self.strings('log_run_queued_job_2'), tid)
            if live["status"] not in ("completed", "stopped"):
                live["status"] = "error"
        finally:
            if ticker:
                ticker.cancel()
            self._finish_queued_job(job, live)
            if ticker:
                await asyncio.gather(ticker, return_exceptions=True)
        if live["status"] == "completed":
            await self._send_report(task.get("status_chat_id"), self._copy_done_text(task, live))
        elif task.get("pause_reason") == "error":
            last = int(task.get("last_processed_id") or 0)
            await self._send_report(
                task.get("status_chat_id"),
                self.strings('ui__run_queued_job_1').format(src=html.escape(task['src']), dest=html.escape(task['dest']), next_id=last + 1, prefix=html.escape(self.get_prefix())),
            )
        if live.get("flood_count") and not self._unloading:
            await asyncio.sleep(min(60 * live["flood_count"], 300))

    def _finish_queued_job(self, job, live):
        task = job.task
        tid = task["tid"]
        self.active_dumps.pop(tid, None)
        self._teams.pop(tid, None)
        self.task_progress_cache.pop(tid, None)
        self.current_dump_task = None
        status = live["status"]
        if task.get("status") in ("completed", "stopped"):
            status = live["status"] = task["status"]
        if status in ("completed", "stopped"):
            self.task_queue = [t for t in self.task_queue if t is not task]
            history = {k: v for k, v in live.items() if k not in ("job", "cancel")}
            self.task_history.append(dict(history, tid=tid, end_time=self._now(), avg_speed=self._run_speed(live)))
        else:
            task["status"] = "paused"
            task["pause_reason"] = "restart" if self._unloading or status == "unloading" else "error"
        self._update_queue_positions()
        self._save_tasks()
        if status in ("completed", "stopped"):
            self.task_stats[tid] = {
                "completed_at": time.time() if status == "completed" else None,
                "flood_count": live["flood_count"], "flood_time": live["flood_total_seconds"],
                "avg_speed": self._run_speed(live),
            }
            self.set("task_stats", self.task_stats)
        logger.info(self.strings('log_finish_queued_job_1'), tid, task.get("status"), live["current"])

    def _update_queue_positions(self):
        queued_tasks = [t for t in self.task_queue if t['status'] == 'queued']
        for i, task in enumerate(queued_tasks, 1):
            task['position'] = i

    def _request_dump_stop(self, tid):
        task = self._find_task(tid)
        live = self.active_dumps.get(tid)
        if live is not None:
            live["status"] = "stopped"
            live["cancel"].set()
            if task is not None:
                task["status"] = "stopped"
        elif task is not None:
            self.task_queue.remove(task)
        else:
            return False
        self._update_queue_positions()
        self._save_tasks()
        return True

    async def _action_task(self, call, tid, action):
        task = self._find_task(tid)
        live = self.active_dumps.get(tid)
        if action == "stop":
            return await self._stop_specific(call, tid)
        if not task:
            return await self._panel_tasks(call)
        if live and live["status"] in ("running", "paused"):
            if action == "pause":
                live["cancel"].clear()
                live["status"] = task["status"] = "paused"
            elif action == "resume":
                live["status"] = task["status"] = "running"
                live["cancel"].set()
            self._save_tasks()
        elif action == "resume":
            try:
                queued = await self._requeue_task(task)
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError) as exc:
                logger.exception(self.strings('log_action_task_1'), tid)
                return await call.answer(self.strings('ui__action_task_1').format(error=exc), show_alert=True)
            await call.answer(self.strings('task_queued_notice') if queued else self.strings('task_already_running'))
            return await self._panel_tasks(call)
        num = next((i for i, t in enumerate(self.task_queue, 1) if t is task), 1)
        await self._show_task_detail(call, tid, num)

    async def _stop_specific(self, call, tid):
        self._request_dump_stop(tid)
        await call.answer(self.strings('ui__stop_specific_1'))
        await self._panel_tasks(call)

    async def _remove_specific(self, call, tid):
        self._request_dump_stop(tid)
        await call.answer(self.strings('ui__remove_specific_1'))
        await self._panel_tasks(call)

    def _profile_request(self, profile):
        return _CopyRequest(
            source=profile["src_id"],
            destination=profile["dest_id"],
            start=self._profile_next_id(profile),
            end=int(profile.get("final_id") or 0),
            filter_type=profile.get("filter_type", "all"),
            ignored=profile.get("ignored_topics") or [],
            no_author=profile.get("no_author", True),
            no_captions=profile.get("no_captions", False),
            comments=bool(profile.get("comments")),
            solo=True,
        )
    @_profile_required
    async def _profile_run(self, call, num, pid, profile, cid=0):
        cid = cid or self._call_chat_id(call) or self._last_panel_cid or 0
        if pid in self._running_profiles:
            return await call.answer(self.strings('ui__profile_run_1'))
        self._running_profiles.add(pid)
        buttons = [[{"text": self.strings('btn_back'), "callback": self._profile_detail, "args": [pid, cid]}]]
        try:
            await call.answer(self.strings('ui__profile_run_2'))
            text = await self._track_task(
                self._profile_workers,
                self._run_profile_job(call, pid, profile, num, cid, buttons),
                name="profile_{}".format(pid),
            )
        except Exception:
            logger.exception(self.strings('log_profile_run_1'), pid)
            text = self.strings('profile_prepare_failed')
        finally:
            self._running_profiles.discard(pid)
        if not self._unloading:
            try:
                await self._inline_edit(call, text, reply_markup=buttons)
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError):
                await self._send_report(cid, text)

    async def _finish_profile_job(self, tid, ticker, profile):
        self.active_dumps.pop(tid, None)
        self.task_progress_cache.pop(tid, None)
        ticker.cancel()
        await asyncio.gather(ticker, return_exceptions=True)
        profile["last_used"] = time.time()
        self._save_profiles()

    def _profile_job_result(self, task, live, num):
        if live["status"] != "completed":
            return self.strings('profiles_run_stopped').format(num=num, count=live["current"])
        return self._copy_done_text(task, live)

    async def _run_profile_job(self, call, pid, profile, num, cid, buttons):
        request = self._profile_request(profile)
        src = await self._safe_resolve_profile_arg(request.source)
        dest = await self._safe_resolve_profile_arg(request.destination)
        if not src or not dest:
            return self.strings('profile_chat_not_found')
        await self._inline_edit(call, self.strings('preparing'), reply_markup=buttons)
        tid = "prf_{}".format(pid)
        task = await self._make_history_task(
            tid, request, src, dest, int(profile.get("src_topic_id") or 0) or None,
            int(profile.get("dest_topic_id") or 0) or None,
        )
        task["status_chat_id"] = cid
        await self._inline_edit(call, self._copy_start_text(task), reply_markup=buttons)
        if self._unloading or self.profiles.get(pid) is not profile:
            return self.strings('profile_changed')
        job = _HistoryJob(task, src, dest, profile=profile)
        live = self._begin_run(job)
        ticker = self.create_task(self._auto_update_status(tid, None))
        try:
            await self._history_dumper(job)
        except Exception:
            logger.exception(self.strings('log_run_profile_job_1'), pid)
            live["status"] = "error"
        finally:
            await self._finish_profile_job(tid, ticker, profile)
        return self._profile_job_result(task, live, num)

    async def _prepare_history_topics(self, job):
        task, src, dest = job.task, job.src, job.dest
        fixed = task.get("f_dest_t")
        mapping = bool(task.get("map_t")) and not fixed and self._is_forum(src)
        if mapping or fixed:
            dest = await self._forum_destination(dest)
            if not self._is_forum(dest):
                if fixed:
                    raise ValueError(self.strings('forum_enable_failed').format(chat=html.escape(task["dest"])))
                logger.warning(self.strings('log_prepare_history_topics_1'), task["tid"])
                mapping = False
        task["map_t"] = mapping
        if mapping and job.profile is None and await self._wait_until_resumed(task["tid"]):
            await self._precreate_topics(src, dest, task.get("ignored_topics") or [], task.get("f_src_t"), task["tid"])
        return dest
    @staticmethod
    def _history_params(task):
        lower = task.get("last_processed_id")
        if lower is None:
            lower = max(0, int(task.get("start_id", 0)) - 1)
        params = {"reverse": True, "min_id": int(lower)}
        if task.get("final_id"):
            params["max_id"] = int(task["final_id"]) + 1
        if task.get("f_src_t"):
            params["reply_to"] = task["f_src_t"]
        return params

    async def _finish_recent_album(self, src, params, tid, buf):
        key = _album_key(buf[-1])
        date = getattr(buf[-1], "date", None)
        if key is None or not isinstance(date, datetime) or time.time() - date.timestamp() > 15:
            return
        last = buf[-1].id
        upper = params.get("max_id")
        remaining = cc_album_limit - sum(_album_key(m) == key for m in buf)
        delay = self.config["watch_album_delay"]
        quiet = failures = 0
        while remaining > 0 and quiet < 2:
            if upper and last + 1 >= upper:
                return self.strings('album_reason_range_end')
            await asyncio.sleep(delay)
            if tid not in self.active_dumps or not await self._wait_until_resumed(tid):
                return
            previous = last
            tail = dict(params, min_id=last, limit=remaining)
            try:
                async for part in self.client.iter_messages(src, **tail):
                    if part.id <= last:
                        continue
                    if upper and part.id >= upper:
                        return self.strings('album_reason_range_end')
                    if _album_key(part) != key:
                        return self.strings('album_reason_next_post')
                    buf.append(part)
                    last = part.id
                    remaining -= 1
                    if not remaining:
                        break
            except (TimeoutError, errors.FloodWaitError, errors.RPCError, OSError) as exc:
                failures += 1
                quiet = 0
                if failures >= cc_album_read_errors:
                    raise
                if isinstance(exc, errors.FloodWaitError):
                    await self._flood_sleep(tid, exc.seconds + self.config["flood_buffer"])
                logger.warning(self.strings('log_finish_recent_album_1'), tid, key, type(exc).__name__)
                continue
            quiet = quiet + 1 if previous == last else 0
        return self.strings('album_reason_stable') if remaining else self.strings('album_reason_limit')

    async def _history_batches(self, src, params, tid):
        buf = []
        async for msg in self.client.iter_messages(src, **params):
            if tid not in self.active_dumps or not await self._wait_until_resumed(tid):
                return
            if isinstance(msg, types.MessageService) or msg.id <= params.get("min_id", 0):
                continue
            if params.get("max_id") and msg.id >= params["max_id"]:
                break
            buf.append(msg)
            for batch in _ready_batches(buf, self._get_effective_batch_size(), error_template=self.strings('album_split_failed')):
                yield batch
        if buf:
            reason = await self._finish_recent_album(src, params, tid, buf)
            if reason and _cc_topic_handler.level == logging.INFO:
                key = _album_key(buf[-1])
                ids = [m.id for m in buf if _album_key(m) == key]
                logger.info(self.strings('log_history_batches_1'), tid, key[1], ids, reason)
        if tid in self.active_dumps and await self._wait_until_resumed(tid):
            for batch in _ready_batches(buf, self._get_effective_batch_size(), error_template=self.strings('album_split_failed'), finish=True):
                yield batch

    async def _history_process_batch(self, job, batch, dest, kind, live):
        task = job.task
        tid = task["tid"]
        if not await self._wait_until_resumed(tid):
            return False
        before = live["current"]
        previous_id = task.get("last_processed_id", 0)
        sent = await self._process_batch(
            messages=batch, dest_id=task["dest_id"], no_author=task["no_author"],
            no_captions=task.get("no_captions", False), fixed_dest_topic=task.get("f_dest_t"),
            map_topics=task["map_t"], dest_entity=dest, src_entity=job.src, filter_type=kind,
            status_msg=job.status_msg, tid=tid, ignored_topics=task.get("ignored_topics") or [],
            comments_mode=task.get("comments_mode"),
        )
        if live["status"] in ("error", "stopped", "unloading"):
            return False
        if sent is None:
            live["status"] = "error"
            return False
        self._save_progress(job, batch[-1].id, before + sent)
        logger.info(self.strings('log_history_dumper_1'), tid, live["current"], task.get("total_msgs", 0),
                    live.get("current_speed", 0), previous_id, batch[-1].id)
        if sent and tid not in self._teams:
            await asyncio.sleep(self._send_delay())
        return True

    async def _history_dumper(self, job):
        task = job.task
        tid = task["tid"]
        live = self.active_dumps[tid]
        dest = await self._prepare_history_topics(job)
        if not await self._wait_until_resumed(tid):
            return
        kind = task.get("filter_type", "all")
        params = self._history_params(task)
        batches = self._history_batches(job.src, params, tid)
        try:
            async for batch in batches:
                if not await self._history_process_batch(job, batch, dest, kind, live):
                    return
        finally:
            await batches.aclose()
        if await self._wait_until_resumed(tid):
            task["status"] = live["status"] = "completed"

    def _save_progress(self, job, last_id, count):
        task = job.task
        self.active_dumps[task["tid"]]["current"] = task["current"] = count
        task["last_processed_id"] = last_id
        if job.profile is not None:
            job.profile["last_processed_id"] = last_id
            self._save_profiles()
        else:
            self._save_tasks()
    @staticmethod
    def _run_speed(live):
        elapsed = time.time() - live["start_time"] - live.get("flood_total_seconds", 0)
        sent = live["current"] - live.get("initial_count", 0)
        return round(60 * sent / max(1, elapsed), 1)

    def _copy_labels(self, task):
        parts = []
        if task.get("f_src_t"):
            parts.append(self.strings('copy_mode_src_topic').format(value=task["f_src_t"]))
        if task.get("f_dest_t"):
            parts.append(self.strings('copy_mode_dest_topic').format(value=task["f_dest_t"]))
        elif task.get("map_t"):
            parts.append(self.strings('copy_mode_topics_auto'))
        mode = '§ ' + ", ".join(parts) if parts else self.strings('copy_mode_regular')
        comments = task.get("comments_mode")
        mode += self._cc_mode_label(task.get("comments_requested", bool(comments)), comments)
        start = self.strings('copy_start_from').format(value=task["start_id"]) if task.get("start_id") else self.strings('profile_start_from_beginning')
        if task.get("final_id"):
            start += self.strings('copy_start_to').format(value=task["final_id"])
        return {
            "src": html.escape(str(task["src"])), "dest": html.escape(str(task["dest"])),
            "mode": mode, "start_id": start, "no_auth": self.strings('copy_value_yes') if task.get("no_author") else self.strings('copy_value_no'),
            "no_capt": self.strings('copy_value_yes') if task.get("no_captions") else self.strings('copy_value_no'),
            "filter_type": self._filter_name(task.get("filter_type", "all")),
        }

    def _copy_start_text(self, task):
        restricted = task["src_id"] in self._restricted_srcs
        if restricted:
            bypass = self.strings('copy_bypass_restricted')
        elif task.get("noflood"):
            bypass = self.strings('copy_bypass_flood')
        else:
            bypass = self.strings('copy_bypass_none')
        total = task["total_msgs"]
        total_display = total
        if task.get("count_failed"):
            total_display = self.strings('copy_total_error')
        elif not total and task.get("start_now"):
            total_display = self.strings('copy_total_fast')
        return self.strings('copy_start').format(
            **self._copy_labels(task), ignored_topics=html.escape(self._format_ignored_topics(task["ignored_topics"])),
            bypass=bypass, total_msgs=total_display, position=self.strings('copy_position_queue').format(value=task["position"]) if "position" in task else self.strings('copy_position_profile'),
            estimated_time=self._estimate_range(total, "bypass" if restricted else "forward"),
        )

    def _copy_done_text(self, task, live):
        speed = self._run_speed(live)
        self._record_task_speed("bypass" if task["src_id"] in self._restricted_srcs else "forward", speed)
        return self.strings('copy_done_detailed').format(
            **self._copy_labels(task), count=live["current"], avg_speed=speed,
            duration=self._format_duration(time.time() - live["start_time"]),
            flood_info=self._format_flood_stats(live) + self._cc_summary(live),
        )

    async def _send_report(self, chat_id, text):
        if chat_id:
            try:
                await self.client.send_message(chat_id, text)
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError):
                logger.warning(self.strings('log_send_report_1'), chat_id, exc_info=True)

    def _filter_name(self, kind):
        return self.strings("filter_" + kind) if kind in filters else self.strings("filter_unknown")

    async def _server_message_count(self, src, filter_type):
        if filter_type == "all":
            result = await self.client(functions.messages.GetHistoryRequest(
                peer=src, offset_id=0, offset_date=0, add_offset=0,
                limit=1, max_id=0, min_id=0, hash=0,
            ))
            return getattr(result, "count", 0) or 0
        if filter_type not in ("photo_video", "docs"):
            return None
        media_filter = (
            types.InputMessagesFilterPhotoVideo()
            if filter_type == "photo_video"
            else types.InputMessagesFilterDocument()
        )
        messages = await self.client.get_messages(src, limit=1, filter=media_filter)
        total = getattr(messages, "total", None)
        return int(total) if total is not None else None

    async def _iter_message_count(self, src, filter_type, start_id, final_id, topic):
        params = {
            "min_id": max(0, start_id - 1),
            "max_id": final_id + 1 if final_id else 0,
        }
        if topic:
            params["reply_to"] = topic
        count = 0
        async for message in self.client.iter_messages(src, **params):
            if self._unloading:
                logger.info(self.strings('log_count_messages_fast_2'))
                break
            if isinstance(message, types.MessageService):
                continue
            if self._should_include_message(message, filter_type):
                count += 1
            if count > 150000:
                break
        return count

    async def _count_messages_fast(
        self, src, filter_type="all", start_id=0, final_id=0, topic=None, server_only=False,
    ):
        if not (topic or start_id or final_id):
            try:
                count = await self._server_message_count(src, filter_type)
                if count is not None:
                    return count
            except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as error:
                logger.warning(self.strings('log_count_messages_fast_1'), filter_type, error)
        if server_only:
            return 0
        try:
            return await self._iter_message_count(src, filter_type, start_id, final_id, topic)
        except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError):
            logger.exception(self.strings('log_count_messages_fast_3'))
            return -1
    @staticmethod
    def _message_media_flags(msg):
        doc = msg.document
        photo = bool(msg.photo)
        video = bool(msg.video and not msg.sticker)
        animated = False
        if doc and not msg.sticker:
            animated = any(
                isinstance(attr, types.DocumentAttributeAnimated)
                for attr in getattr(doc, "attributes", ()) or ()
            )
            mime = getattr(doc, "mime_type", "") or ""
            if not photo:
                photo = mime.startswith("image/")
                video = video or (mime.startswith("video/") and not animated)
        document = bool(doc) and not any(
            (photo, video, animated, msg.video_note, msg.voice, msg.audio, msg.sticker)
        )
        return photo, video, animated, document
    @classmethod
    def _should_include_message(cls, msg, filter_type):
        if filter_type == "all":
            return True
        if filter_type == "text":
            return bool(msg.text) and (not msg.media or isinstance(msg.media, types.MessageMediaWebPage)) and not any(
                (msg.photo, msg.video, msg.document, msg.video_note, msg.audio, msg.voice, msg.sticker)
            )
        photo, video, animated, document = cls._message_media_flags(msg)
        if filter_type == "photo_video":
            return (photo or video) and not (msg.sticker or animated)
        if filter_type == "docs":
            return document
        if filter_type == "media":
            return photo or video or document or type(msg.media).__name__ in (
                "MessageMediaPaidMedia", "MessageMediaStory",
            )
        return True

    async def _toggle_copy_flag(self, call, record, what, *, default_no_author=True):
        if what == "filter":
            current = record.get("filter_type", "all")
            index = filters.index(current) if current in filters else -1
            record["filter_type"] = filters[(index + 1) % len(filters)]
        elif what == "auth":
            record["no_author"] = not record.get("no_author", default_no_author)
            if not record["no_author"] and record.get("no_captions"):
                record["no_captions"] = False
                await call.answer(self.strings('captions_restored'), show_alert=True)
        elif what == "capt":
            hide = not record.get("no_captions", False)
            if hide and not record.get("no_author", default_no_author):
                return False
            record["no_captions"] = hide
        elif what == "hide_both":
            record.update(no_author=True, no_captions=True)
        return True

    async def _confirm_captions(self, call, confirm, back):
        accept, accept_args = confirm
        cancel, cancel_args = back
        await self._inline_edit(
            call,
            self.strings('captions_confirm'),
            reply_markup=[
                [{"text": self.strings('hide_both'), "callback": accept, "args": accept_args}],
                [{"text": self.strings('keep_both'), "callback": cancel, "args": cancel_args}],
            ],
        )

    def _get_effective_batch_size(self):
        val = self.config.get("batch_size", 100)
        if isinstance(val, int) and 1 <= val <= 100:
            return val
        return 100
    @staticmethod
    def _group_messages(messages):
        units, albums = [], {}
        for msg in messages:
            key = _album_key(msg)
            if key is None:
                units.append([msg])
                continue
            if key not in albums:
                albums[key] = []
                units.append(albums[key])
            if not any(m.id == msg.id for m in albums[key]):
                albums[key].append(msg)
        for album in albums.values():
            album.sort(key=lambda m: m.id)
        return units

    def _unit_topic(self, unit):
        fallback = None
        for msg in unit:
            topic = self._topic_id_from_message(msg)
            if topic and topic != 1:
                return topic
            if topic == 1:
                fallback = topic
        return fallback

    async def _send_batch_group(self, comments_mode, watch, msgs, dest_id, no_author, no_captions,
                                target_topic, status_msg, tid, group_count, is_watch):
        if comments_mode in ("flat", "thread") and watch is not None:
            return await self._cc_watch_send_units(
                comments_mode, msgs, dest_id, no_author, no_captions, target_topic, watch)
        if comments_mode in ("flat", "thread"):
            track = group_count == 1 and all(a.id < b.id for a, b in pairwise(msgs))
            return await self._cc_send_units(
                comments_mode, msgs, dest_id, no_author, no_captions, target_topic,
                status_msg, tid, track=track)
        return await self._raw_sender(
            msgs, dest_id, no_author, no_captions, target_topic, status_msg, tid, is_watch=is_watch)

    async def _process_batch(self, messages, dest_id, no_author,
                             no_captions=False, fixed_dest_topic=None, map_topics=False, dest_entity=None,
                             src_entity=None, filter_type="all", status_msg=None, tid=None,
                             ignored_topics=None, comments_mode=None, watch=None, is_watch=False):
        if not messages:
            return 0
        if not await self._wait_until_resumed(tid):
            return 0
        msg_groups = {}
        for unit in self._group_messages(messages):
            topic = self._unit_topic(unit) if map_topics or ignored_topics else None
            selected = [msg for msg in unit if self._should_include_message(msg, filter_type)]
            if selected:
                msg_groups.setdefault(topic or "no_topic", []).extend(selected)
        if not msg_groups:
            return 0
        if map_topics and (not dest_entity or isinstance(dest_entity, (int, str))):
            dest_entity = await self.client.get_entity(dest_id)
        if (map_topics or ignored_topics) and not src_entity:
            src_entity = await self.client.get_entity(messages[0].chat_id)
        total_sent = 0
        delay = self._send_delay()
        group_items = list(msg_groups.items())
        for gi, (src_topic_id, msgs) in enumerate(group_items):
            if ignored_topics:
                topic_title = None
                if src_topic_id != "no_topic" and src_entity:
                    topic_title, _, _ = await self._get_topic_info(src_entity, src_topic_id)
                if self._topic_is_ignored(src_topic_id, topic_title, ignored_topics):
                    logger.info(self.strings('log_process_batch_1'), tid, topic_title or "General", src_topic_id)
                    continue
            if not await self._wait_until_resumed(tid):
                break
            target_topic = fixed_dest_topic
            if map_topics and src_topic_id != "no_topic" and int(src_topic_id) != 1:
                target_topic = await self._ensure_topic_mapping(src_entity, dest_entity, src_topic_id)
                if not target_topic:
                    logger.error(self.strings('log_process_batch_2'), tid, src_topic_id)
                    if is_watch:
                        return None
                    if tid and tid in self.active_dumps:
                        self.active_dumps[tid]["status"] = "error"
                    break
            if tid and tid in self.active_dumps and tid not in self._teams:
                last_send = self.active_dumps[tid].get("last_successful_send", 0)
                time_since_last = time.time() - last_send
                min_interval = 3
                if time_since_last < min_interval:
                    extra_wait = min_interval - time_since_last
                    logger.debug(self.strings('log_process_batch_3'), tid, extra_wait)
                    await asyncio.sleep(extra_wait)
            if not await self._wait_until_resumed(tid):
                break
            success = await self._send_batch_group(
                comments_mode, watch, msgs, dest_id, no_author, no_captions, target_topic,
                status_msg, tid, len(group_items), is_watch)
            if success:
                total_sent += len(msgs)
                if tid and tid in self.active_dumps:
                    self.active_dumps[tid]["last_successful_send"] = time.time()
            elif tid and tid in self.active_dumps and self.active_dumps[tid].get("status") in ("stopped", "error", "unloading"):
                break
            else:
                reason = self._last_send_error or self.strings('send_failure_unknown')
                logger.error(self.strings('log_process_batch_4'), (tid or self.strings('watch_label')), len(msgs), reason)
                if is_watch:
                    return None
                if tid not in self.active_dumps:
                    break
                live = self.active_dumps[tid]
                live["status"] = "error"
                failed_id = live.pop("failed_id", None)
                if not failed_id or comments_mode or len(group_items) > 1:
                    break
                if live.get("job") and all(a.id < b.id for a, b in pairwise(msgs)):
                    delivered = [m for m in msgs if m.id < failed_id]
                    if delivered:
                        self._save_progress(live["job"], delivered[-1].id, live["current"] + len(delivered))
                break
            if is_watch:
                if gi + 1 < len(group_items):
                    await asyncio.sleep(0.15)
            elif gi + 1 < len(group_items) and tid not in self._teams:
                await asyncio.sleep(delay)
        return total_sent

    def _watch_id_for_message(self, message):
        return next((cid for cid in self._chat_id_variants(message.chat_id) if cid in self.watchlist), None)

    def _buffer_watch_message(self, message, cid, cfg):
        state = self._watch_states.get(cid)
        if state is None:
            state = self._watch_states[cid] = _WatchState()
        if not self._watch_accept(message, cfg, cid, state) or message.id in state.pending:
            return
        gid = getattr(message, "grouped_id", None)
        if _album_key(message) in state.recent:
            logger.warning(
                self.strings('log_buffer_watch_message_1'),
                cid, message.id, gid,
            )
        self.last_watched[cid] = {
            "name": getattr(getattr(message, "chat", None), "title", cid),
            "time": self._format_clock()
        }
        waiting = state.waiting.get(_album_key(message))
        if waiting is not None:
            original = waiting["watch_original"]
            original.append(message)
            original.sort(key=lambda m: m.id)
            state.queued.add(message.id)
            waiting["messages"] = self._watch_filter_unit(original, cfg)
            return
        state.pending[message.id] = message
        if gid is not None:
            state.updated[gid] = time.monotonic()
            state.wake.set()
        if state.task is None:
            state.task = self.create_task(self._flush_watcher_buffer(cid, state))

    def _watch_last_id(self, cid):
        try:
            return int(self.last_processed_ids.get(cid, 0) or 0)
        except (ValueError, TypeError):
            return 0

    def _watch_active(self, cid, state):
        return (
            not getattr(self, "_unloading", False)
            and self._watch_states.get(cid) is state
            and cid in self.watchlist
            and not self.watchlist[cid].get("paused")
        )

    def _watch_ack(self, cid, state, messages):
        state.done.update(m.id for m in messages)
        high = max(state.done)
        if any(i <= high for i in state.pending) or any(i <= high for i in state.queued):
            return
        state.done.clear()
        if high > self._watch_last_id(cid):
            self.last_processed_ids[cid] = high
            cfg = self.watchlist[cid]
            if cfg.get("retry_from_id") and high >= cfg["retry_from_id"]:
                self.set("last_processed_ids", self.last_processed_ids)
                cfg.pop("retry_from_id", None)
                self.set("watchlist", self.watchlist)
            else:
                self._schedule_watch_db_save()

    def _watch_accept(self, msg, cfg, cid, state):
        if not isinstance(getattr(msg, "id", None), int) or isinstance(msg, types.MessageService):
            return False
        if msg.id in state.queued or msg.id in state.done:
            return False
        if cfg.get("final_id") and msg.id > cfg["final_id"]:
            return False
        recent = state.recent.get(_album_key(msg))
        if recent:
            first, seen = recent
            return msg.id >= first and msg.id not in seen
        return msg.id > self._watch_last_id(cid)

    def _remember_watch_albums(self, cid, state, messages):
        first = self._watch_last_id(cid) + 1
        for message in messages:
            key = _album_key(message)
            if key is None:
                continue
            if key not in state.recent:
                if len(state.recent) >= 64:
                    state.recent.pop(next(iter(state.recent)))
                state.recent[key] = (first, set())
            state.recent[key][1].add(message.id)

    def _watch_filter_unit(self, unit, cfg):
        if cfg.get("fixed_src_topic") or cfg.get("ignored_topics"):
            topic = self._unit_topic(unit)
            if cfg.get("fixed_src_topic") and topic != cfg["fixed_src_topic"]:
                return []
            if self._topic_is_ignored(topic, None, cfg.get("ignored_topics")):
                return []
        return unit

    async def _watch_get_entities(self, cid, cid_int, dest_id):
        cached = self._watch_entities.get(cid)
        if cached is not None:
            return cached
        src_entity = await self.client.get_entity(cid_int)
        dest_entity = await self.client.get_entity(dest_id)
        if self.watchlist.get(cid, {}).get("dest") == dest_id:
            self._watch_entities[cid] = (src_entity, dest_entity)
        return src_entity, dest_entity
    @staticmethod
    def _watch_album_members(state, key):
        return {message_id for message_id, message in state.pending.items() if _album_key(message) == key}
    @staticmethod
    def _watch_album_candidates(state, key, members, lo, hi, recent):
        return {
            message_id
            for member_id in members
            for message_id in range(
                max(lo, member_id - cc_album_limit),
                min(hi, member_id + cc_album_limit) + 1,
            )
            if message_id not in state.pending
            and message_id not in state.queued
            and message_id not in state.done
            and (not recent or message_id not in recent[1])
        }
    @staticmethod
    def _watch_album_closed(current, lo, hi, neighbors):
        left, right = min(current), max(current)
        return (
            (left == lo or left - 1 in neighbors)
            and (right == hi or right + 1 in neighbors)
            and right - left + 1 == len(current)
        )

    async def _watch_complete_album(self, cid, state, src, key):
        cfg = self.watchlist[cid]
        chat_id, gid = key
        delay = self.config["watch_album_delay"]
        previous = None
        quiet = failures = 0
        next_check = 0.0
        while self._watch_active(cid, state):
            members = self._watch_album_members(state, key)
            if not members:
                return None
            if len(members) >= cc_album_limit:
                return self.strings('album_reason_limit')
            remaining = max(next_check, state.updated.get(gid, 0) + delay) - time.monotonic()
            if remaining > 0:
                state.wake.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(state.wake.wait(), remaining)
                continue
            recent = state.recent.get(key)
            lo = recent[0] if recent else self._watch_last_id(cid) + 1
            hi = min(cfg.get("final_id") or 2**31 - 1, 2**31 - 1)
            candidates = self._watch_album_candidates(state, key, members, lo, hi, recent)
            if not candidates:
                return self.strings('album_reason_range_checked')
            try:
                fetched = await self.client.get_messages(src, ids=sorted(candidates))
            except (TimeoutError, errors.FloodWaitError, errors.RPCError, OSError) as exc:
                failures += 1
                if failures >= cc_album_read_errors:
                    raise
                previous = None
                quiet = 0
                if isinstance(exc, errors.FloodWaitError):
                    pause = exc.seconds + self.config["flood_buffer"]
                    logger.warning(self.strings('log_watch_complete_album_1'), cid, gid, pause)
                    await asyncio.sleep(pause)
                else:
                    logger.warning(self.strings('log_watch_complete_album_2'), cid, gid, type(exc).__name__)
                    await asyncio.sleep(delay)
                continue
            if not self._watch_active(cid, state):
                return None
            neighbors = {i for i, m in state.pending.items() if m.chat_id == chat_id and _album_key(m) != key}
            if not isinstance(fetched, (list, tuple)):
                fetched = [fetched]
            for other in fetched:
                if getattr(other, "chat_id", None) != chat_id or getattr(other, "id", None) not in candidates:
                    continue
                if _album_key(other) != key:
                    neighbors.add(other.id)
                elif self._watch_accept(other, cfg, cid, state):
                    state.pending.setdefault(other.id, other)
            current = self._watch_album_members(state, key)
            closed = self._watch_album_closed(current, lo, hi, neighbors)
            if len(current) >= cc_album_limit:
                return self.strings('album_reason_limit')
            if closed:
                return self.strings('album_reason_bounds_known')
            quiet = quiet + 1 if current == previous else 0
            if quiet >= 2:
                return self.strings('album_reason_stable')
            previous = current
            next_check = time.monotonic() + delay
        return None

    def _watch_queue(self, cid, state, messages, entities):
        if not self._watch_active(cid, state):
            return
        cfg = self.watchlist[cid]
        src, dest = entities
        accepted = []
        for unit in self._group_messages(messages):
            accepted.extend(self._watch_filter_unit(unit, cfg))
            gid = getattr(unit[0], "grouped_id", None)
            if gid is not None:
                state.updated.pop(gid, None)
        for msg in messages:
            state.pending.pop(msg.id, None)
        if not accepted:
            self._watch_ack(cid, state, messages)
            return
        state.queued.update(m.id for m in messages)
        item = {
            "messages": accepted, "dest_id": cfg["dest"], "no_author": cfg.get("no_author", False),
            "no_captions": cfg.get("no_captions", False), "fixed_dest_topic": cfg.get("fixed_dest_topic"),
            "map_topics": cfg.get("map_topics"), "dest_entity": dest, "src_entity": src,
            "filter_type": cfg.get("filter_type", "all"), "ignored_topics": cfg.get("ignored_topics", []),
            "comments_mode": cfg.get("comments_mode"), "watch_cid": cid,
            "watch_state": state, "watch_original": messages,
        }
        key = _album_key(messages[0])
        if key is not None and all(_album_key(m) == key for m in messages):
            state.waiting[key] = item
        self.queue.put_nowait(item)

    async def _flush_watcher_buffer(self, cid, state, *, restart=False, delay=15):
        try:
            if restart and delay:
                await asyncio.sleep(delay)
            if not self._watch_active(cid, state):
                return
            cfg = self.watchlist[cid]
            entities = await self._watch_get_entities(cid, int(cid), cfg["dest"])
            if restart:
                await self._catch_up_on_restart(cid, state, entities)
            while state.pending and self._watch_active(cid, state):
                first = state.pending[min(state.pending)]
                key = _album_key(first)
                if key is None:
                    self._watch_queue(cid, state, [first], entities)
                    continue
                reason = await self._watch_complete_album(cid, state, entities[0], key)
                if not reason or not self._watch_active(cid, state):
                    return
                if _album_key(state.pending[min(state.pending)]) != key:
                    continue
                unit = [m for m in state.pending.values() if _album_key(m) == key]
                unit.sort(key=lambda m: m.id)
                if _cc_topic_handler.level == logging.INFO:
                    logger.info(self.strings('log_flush_watcher_buffer_1'), cid, key[1], [m.id for m in unit], reason)
                self._watch_queue(cid, state, unit, entities)
        except Exception:
            logger.exception(self.strings('log_flush_watcher_buffer_2'), cid)
            self._pause_failed_watch(cid, state, self._watch_retry_start(cid, state, restart))
        finally:
            state.task = None

    async def _catch_up_on_restart(self, cid, state, entities):
        cfg = self.watchlist[cid]
        last = self._watch_last_id(cid)
        retry = int(cfg.get("retry_from_id") or 0)
        lower = max(last, retry - 1) if last else max(0, retry - cc_album_limit)
        preceding = []
        params = {"min_id": lower, "reverse": True}
        if cfg.get("final_id"):
            params["max_id"] = cfg["final_id"] + 1
        buf = []
        async def submit(batch, *, final=False):
            if state.pending and min(state.pending) <= batch[-1].id:
                first_live = min(state.pending)
                older = []
                for unit in self._group_messages(batch):
                    if unit[-1].id >= first_live:
                        first_live = min(first_live, unit[0].id)
                        for m in unit:
                            state.pending.setdefault(m.id, m)
                    else:
                        older.extend(unit)
                batch = older
            if batch:
                self._watch_queue(cid, state, batch, entities)
                if not final and state.queued:
                    await asyncio.sleep(self.config["delay"])
        async for msg in self.client.iter_messages(entities[0], **params):
            if not self._watch_active(cid, state):
                return
            if not self._watch_accept(msg, cfg, cid, state):
                continue
            if msg.id < retry:
                if _album_key(msg) is not None:
                    preceding.append(msg)
                continue
            if preceding:
                if msg.id == retry:
                    buf.extend(m for m in preceding if _album_key(m) == _album_key(msg))
                preceding.clear()
            buf.append(msg)
            for batch in _ready_batches(buf, self._get_effective_batch_size(), error_template=self.strings('album_split_failed')):
                await submit(batch)
        if buf and _album_key(buf[-1]) is not None:
            state.pending.setdefault(buf[-1].id, buf[-1])
        for batch in _ready_batches(buf, self._get_effective_batch_size(), error_template=self.strings('album_split_failed'), finish=True):
            await submit(batch, final=not buf)

    def _schedule_watch_db_save(self):
        if self._watch_db_timer is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.set("last_processed_ids", self.last_processed_ids)
            return
        def _flush():
            self._watch_db_timer = None
            self.set("last_processed_ids", self.last_processed_ids)
        self._watch_db_timer = loop.call_later(3.0, _flush)

    def _start_watch_recovery(self, cid, *, delay=0):
        self._clear_watch_buffers(cid)
        state = self._watch_states[cid] = _WatchState()
        state.task = self.create_task(self._flush_watcher_buffer(cid, state, restart=True, delay=delay))

    def _watch_retry_start(self, cid, state, restart=False):
        last = self._watch_last_id(cid)
        if last:
            return last + 1
        retry = self.watchlist.get(cid, {}).get("retry_from_id")
        if retry or restart:
            return int(retry or 1)
        return min(state.pending, default=min(state.queued, default=1))

    def _pause_failed_watch(self, cid, state, failed_id):
        if not self._watch_active(cid, state):
            return
        cfg = self.watchlist[cid]
        first = min(failed_id, min(state.queued, default=failed_id), min(state.pending, default=failed_id))
        cfg.update(paused=True, retry_from_id=first)
        if state.task and state.task is not asyncio.current_task():
            state.task.cancel()
        self._watch_states[cid] = _WatchState()
        self.set("watchlist", self.watchlist)
        logger.warning(self.strings('log_pause_failed_watch_1'), cid, first, self.get_prefix())
    @_worker_task
    async def worker(self):
        while True:
            item = await self.queue.get()
            cid = item.pop("watch_cid")
            state = item.pop("watch_state")
            original = item.pop("watch_original")
            try:
                if not self._watch_active(cid, state):
                    continue
                state.waiting.pop(_album_key(original[0]), None)
                previous_id = self._watch_last_id(cid)
                self._remember_watch_albums(cid, state, original)
                watch_ctx = (cid, self.watchlist[cid]) if item.get("comments_mode") in ("flat", "thread") else None
                result = await self._process_batch(watch=watch_ctx, is_watch=True, **item)
                if not self._watch_active(cid, state):
                    continue
                if result is None:
                    self._pause_failed_watch(cid, state, original[0].id)
                else:
                    state.queued.difference_update(m.id for m in original)
                    self._watch_ack(cid, state, original)
                    if _cc_topic_handler.level == logging.INFO and any(_album_key(m) for m in original):
                        logger.info(
                            self.strings('log_worker_1'),
                            cid, [m.id for m in original], result, previous_id, self._watch_last_id(cid),
                        )
            except Exception:
                logger.exception(self.strings('log_worker_2'), cid)
                self._pause_failed_watch(cid, state, original[0].id)
            finally:
                self.queue.task_done()

    def _clear_watch_buffers(self, cid):
        state = self._watch_states.pop(cid, None)
        if state and state.task is not None:
            state.task.cancel()

    def _remove_watch(self, cid, *, keep_config=False):
        if not keep_config:
            self.watchlist.pop(cid, None)
        self._clear_watch_buffers(cid)
        self._watch_entities.pop(cid, None)
        removed_p = [k for k, v in self._cc_watch_pending.items() if v.get("cid") == cid]
        if removed_p:
            for k in removed_p:
                self._cc_watch_pending.pop(k, None)
            self._save_watch_pending()
        for task in self._cc_watch_tasks.pop(cid, {}).values():
            task.cancel()
        if self._cc_watch_done.pop(cid, None) is not None:
            self.set("cc_watch_done", self._cc_watch_done)
        if not keep_config:
            self.set("watchlist", self.watchlist)

    async def _stop_watch(self, call, cid, panel_cid=0):
        if cid in self.watchlist:
            self._remove_watch(cid)
            await call.answer(self.strings('ui__stop_watch_1'))
        else:
            await call.answer(self.strings('ui__stop_watch_2'))
        await self._panel_watching(call, panel_cid)

    def _topic_id_from_message(self, msg):
        if hasattr(utils, "get_topic"):
            try:
                tid = utils.get_topic(msg)
                if isinstance(tid, int) and tid > 0:
                    return tid
            except (TypeError, ValueError, AttributeError):
                logger.debug(self.strings('log_topic_id_from_message_1'))
        topic_id = None
        if hasattr(msg, 'reply_to') and msg.reply_to:
            topic_id = getattr(msg.reply_to, 'reply_to_top_id', None) or getattr(msg.reply_to, 'reply_to_msg_id', None)
        if not topic_id and hasattr(msg, 'topic_id') and msg.topic_id:
            topic_id = msg.topic_id
        return topic_id

    def _topic_is_ignored(self, topic_id, title=None, ignored_topics=None):
        if not ignored_topics:
            return False
        topic_id = topic_id if topic_id not in (None, "no_topic") else 1
        checks = {str(topic_id).lower()}
        if title:
            checks.add(str(title).strip().lower())
        return any(item in ignored_topics for item in checks)

    async def _forum_topics_request(self, chat_entity, offsets):
        return await self.client(functions.messages.GetForumTopicsRequest(
            peer=chat_entity, offset_date=offsets["date"], offset_id=offsets["id"],
            offset_topic=offsets["topic"], limit=100,
        ))
    @staticmethod
    def _append_forum_topics(page, topics, seen):
        added = 0
        for topic in page:
            topic_id = getattr(topic, "id", None)
            if topic_id in seen:
                continue
            seen.add(topic_id)
            topics.append(topic)
            added += 1
        return added
    @staticmethod
    def _forum_topic_offsets(page, offsets):
        last = page[-1]
        return {
            "topic": getattr(last, "id", 0) or offsets["topic"],
            "id": getattr(last, "top_message", 0) or offsets["id"],
            "date": getattr(last, "date", 0) or offsets["date"],
        }

    async def _get_forum_topics(self, chat_entity, max_pages=50):
        topics = []
        seen = set()
        offsets = {"date": 0, "id": 0, "topic": 0}
        for _ in range(max_pages):
            try:
                result = await self._forum_topics_request(chat_entity, offsets)
            except errors.FloodWaitError as error:
                await asyncio.sleep(error.seconds + self.config["flood_buffer"])
                continue
            except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as error:
                logger.debug(self.strings('log_get_forum_topics_1'), error)
                break
            page = getattr(result, 'topics', None) or []
            if not page:
                break
            added = self._append_forum_topics(page, topics, seen)
            if added == 0 or len(page) < 100:
                break
            offsets = self._forum_topic_offsets(page, offsets)
        return topics

    async def _precreate_topics(self, src_entity, dest_entity, ignored_topics=None, selected_topic=None, tid=None):
        if not src_entity or not dest_entity or not self._is_forum(src_entity) or not self._is_forum(dest_entity):
            return 0
        topics = await self._get_forum_topics(src_entity)
        created = 0
        for topic in topics:
            topic_id = getattr(topic, 'id', None)
            title = getattr(topic, "title", None) or self.strings("topic_default").format(id=topic_id)
            if selected_topic and topic_id != selected_topic:
                continue
            if self._topic_is_ignored(topic_id, title, ignored_topics):
                logger.info(self.strings('log_precreate_topics_1'), tid, title, topic_id)
                continue
            if topic_id == 1:
                continue
            mapped = await self._ensure_topic_mapping(src_entity, dest_entity, topic_id)
            if mapped:
                created += 1
                logger.info(self.strings('log_precreate_topics_2'), tid, title, topic_id, mapped)
            await asyncio.sleep(0.4)
        if created:
            logger.info(self.strings('log_precreate_topics_3'), tid, created)
        return created

    def _is_forum(self, entity):
        return isinstance(entity, Channel) and bool(getattr(entity, 'forum', False))

    async def _ensure_forum_enabled(self, entity):
        if not isinstance(entity, Channel):
            return False
        if self._is_forum(entity):
            return True
        try:
            layout = {"tabs": bool(getattr(entity, "forum_tabs", False))}
            if hasattr(entity, "forum_sidebar"):
                layout["sidebar"] = bool(entity.forum_sidebar)
            result = await self.client(functions.channels.ToggleForumRequest(channel=entity, enabled=True, **layout))
            if result:
                updated_entity = await self.client.get_entity(entity.id)
                return self._is_forum(updated_entity)
            return False
        except errors.FloodWaitError as e:
            await asyncio.sleep(e.seconds + self.config["flood_buffer"])
            return await self._ensure_forum_enabled(entity)
        except errors.ChatAdminRequiredError:
            return False
        except (errors.RPCError, OSError, TypeError, ValueError):
            return False
    @staticmethod
    def _topic_info_from_result(result, topic_id):
        for topic in getattr(result, "topics", None) or []:
            if getattr(topic, "id", None) == topic_id:
                return (
                    getattr(topic, "title", None),
                    getattr(topic, "icon_emoji_id", None),
                    getattr(topic, "icon_color", None),
                )
        return None, None, None

    async def _get_topic_info(self, chat_entity, topic_id):
        if not topic_id:
            return None, None, None
        cache_key = "{}_{}".format(chat_entity.id, topic_id)
        if cache_key in self.topic_info_cache:
            return self.topic_info_cache[cache_key]
        title, icon_emoji_id, icon_color = None, None, None
        for attempt in range(3):
            try:
                result = await self.client(functions.messages.GetForumTopicsByIDRequest(peer=chat_entity, topics=[topic_id]))
                if result:
                    title, icon_emoji_id, icon_color = self._topic_info_from_result(result, topic_id)
                if title:
                    break
            except errors.FloodWaitError as e:
                await asyncio.sleep(e.seconds + self.config["flood_buffer"])
            except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as exc:
                logger.debug(self.strings('log_get_topic_info_1'), topic_id, type(exc).__name__)
        if not title:
            try:
                result = await self.client(functions.messages.GetForumTopicsRequest(peer=chat_entity, offset_date=0, offset_id=0, offset_topic=0, limit=100))
                if result:
                    title, icon_emoji_id, icon_color = self._topic_info_from_result(result, topic_id)
            except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as exc:
                logger.debug(self.strings('log_get_topic_info_2'), topic_id, type(exc).__name__)
        if not title:
            try:
                async for msg in self.client.iter_messages(chat_entity, limit=1, reply_to=topic_id):
                    if msg and hasattr(msg, 'reply_to') and msg.reply_to:
                        title = getattr(msg.reply_to, 'forum_topic_title', None)
                    if not title and msg:
                        title = msg.text[:50] if msg.text else self.strings("topic_default").format(id=topic_id)
                    break
            except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as exc:
                logger.debug(self.strings('log_get_topic_info_3'), topic_id, type(exc).__name__)
        if not title:
            title = self.strings("topic_default").format(id=topic_id)
        info = (title, icon_emoji_id, icon_color)
        self.topic_info_cache[cache_key] = info
        return info
    @staticmethod
    def _created_topic_id(result):
        for update in getattr(result, 'updates', None) or []:
            message = getattr(update, 'message', None)
            if not message:
                continue
            action = getattr(message, 'action', None)
            topic_id = getattr(action, 'topic_id', None)
            if not topic_id and getattr(message, 'id', None) and isinstance(action, types.MessageActionTopicCreate):
                topic_id = message.id
            if not topic_id and getattr(message, 'reply_to', None):
                reply = message.reply_to
                topic_id = getattr(reply, 'reply_to_top_id', None) or getattr(reply, 'reply_to_msg_id', None)
            if topic_id:
                return topic_id
        for message in getattr(result, 'messages', None) or []:
            reply = getattr(message, 'reply_to', None)
            topic_id = getattr(reply, 'reply_to_top_id', None) if reply else None
            if topic_id:
                return topic_id
        return None

    async def _create_topic(self, dest_entity, title, src_topic_id=None, icon_emoji_id=None, icon_color=None):
        if not isinstance(dest_entity, Channel) or not self._is_forum(dest_entity):
            return None
        try:
            random_id = random.randint(1, 2**63 - 1)
            kwargs = {
                "peer": dest_entity,
                "title": title[:128] if len(title) > 128 else title,
                "random_id": random_id,
            }
            if icon_emoji_id:
                kwargs["icon_emoji_id"] = icon_emoji_id
            else:
                kwargs["icon_color"] = icon_color or 0x6FB9F0
            try:
                result = await self.client(functions.messages.CreateForumTopicRequest(**kwargs))
            except errors.PremiumAccountRequiredError:
                kwargs.pop("icon_emoji_id", None)
                kwargs["icon_color"] = icon_color or 0x6FB9F0
                kwargs["random_id"] = random.randint(1, 2**63 - 1)
                result = await self.client(functions.messages.CreateForumTopicRequest(**kwargs))
            new_topic_id = self._created_topic_id(result) if result else None
            if not new_topic_id:
                await asyncio.sleep(1)
                topics_result = await self.client(functions.messages.GetForumTopicsRequest(
                    peer=dest_entity, offset_date=0, offset_id=0, offset_topic=0, limit=20
                ))
                for topic in getattr(topics_result, 'topics', None) or []:
                    if getattr(topic, 'title', '') == title:
                        new_topic_id = topic.id
                        break
            return new_topic_id
        except errors.FloodWaitError as e:
            await asyncio.sleep(e.seconds + self.config["flood_buffer"])
            return await self._create_topic(dest_entity, title, src_topic_id, icon_emoji_id, icon_color)
        except errors.TopicDeletedError:
            return None
        except (errors.RPCError, OSError, TypeError, ValueError) as e:
            logger.debug(self.strings('log_create_topic_1'), title, e)
            return None

    async def _valid_topic_mapping(self, dest_entity, topic_id):
        try:
            result = await self.client(functions.messages.GetForumTopicsByIDRequest(peer=dest_entity, topics=[topic_id]))
        except errors.TopicDeletedError:
            return False
        except (TimeoutError, errors.RPCError, OSError) as exc:
            logger.warning(self.strings('log_ensure_topic_mapping_1'), topic_id, type(exc).__name__)
            return None
        return any(
            getattr(topic, 'id', None) == topic_id
            and not isinstance(topic, types.ForumTopicDeleted)
            for topic in getattr(result, 'topics', None) or []
        )

    async def _destination_topics(self, entity):
        key = getattr(entity, "id", entity)
        cached = self._dest_topics_cache.get(key)
        if cached is not None:
            return key, cached
        topics = await self._get_forum_topics(entity)
        cached = [
            (topic.id, getattr(topic, 'title', ''), getattr(topic, 'icon_emoji_id', None))
            for topic in topics
            if not isinstance(topic, types.ForumTopicDeleted)
        ]
        self._dest_topics_cache[key] = cached
        return key, cached
    @staticmethod
    def _matching_topic(topics, title, icon_emoji_id):
        fallback = None
        for topic_id, topic_title, topic_icon in topics:
            if topic_title != title:
                continue
            if icon_emoji_id and topic_icon == icon_emoji_id:
                return topic_id
            if fallback is None:
                fallback = topic_id
                if not icon_emoji_id:
                    break
        return fallback

    async def _ensure_topic_mapping(self, src_entity, dest_entity, src_topic_id):
        if not src_topic_id:
            return None
        mapping_key = "{}_{}_{}".format(src_entity.id, dest_entity.id, src_topic_id)
        if mapping_key in self.topic_mapping:
            cached_id = self.topic_mapping[mapping_key]
            valid = await self._valid_topic_mapping(dest_entity, cached_id)
            if valid:
                return cached_id
            if valid is False:
                self.topic_mapping.pop(mapping_key, None)
            elif valid is None:
                return None
        title, icon_emoji_id, icon_color = await self._get_topic_info(src_entity, src_topic_id)
        if not title:
            title = self.strings("topic_default").format(id=src_topic_id)
        try:
            dest_key, dest_topics = await self._destination_topics(dest_entity)
            found_topic_id = self._matching_topic(dest_topics, title, icon_emoji_id)
            if found_topic_id:
                self.topic_mapping[mapping_key] = found_topic_id
                self.set("topic_mapping", self.topic_mapping)
                return found_topic_id
        except (errors.RPCError, OSError, TypeError, ValueError) as e:
            logger.error(self.strings('log_ensure_topic_mapping_2'), e)
        for _ in range(3):
            new_topic_id = await self._create_topic(dest_entity, title, src_topic_id, icon_emoji_id, icon_color)
            if new_topic_id:
                self.topic_mapping[mapping_key] = new_topic_id
                self.set("topic_mapping", self.topic_mapping)
                self._dest_topics_cache.setdefault(dest_key, []).append((new_topic_id, title, icon_emoji_id))
                return new_topic_id
            await asyncio.sleep(5)
        return None

    async def _show_status(self, message):
        if not self.active_dumps:
            return await utils.answer(message, self.strings('status_none'))
        status_map = {
            "running": self.strings('status_label_running'),
            "paused": self.strings('status_label_paused'),
            "stopped": self.strings('status_label_stopped'),
            "counting": self.strings('status_label_counting'),
        }
        text = self.strings('status_header').format(n=len(self.active_dumps))
        for tid, ad in list(self.active_dumps.items()):
            task = self._find_task(tid) or ad
            src = html.escape(str(task.get("src", ad.get("name", "?"))))
            dest = html.escape(str(task.get("dest", "?")))
            current = ad.get("current", 0)
            total = ad.get("total_estimated", 0) or task.get("total_msgs", 0) or 0
            progress = round(current / total * 100, 1) if total else 0
            speed = round(ad.get("current_speed", 0))
            remaining = max(0, total - current)
            eta = self._fmt_left(remaining / speed * 60) if speed > 0 else self.strings('unknown')
            fwd_left, bypass_left = self._flood_state(tid)
            fwd = self._fmt_left(fwd_left) if fwd_left > 0 else self.strings('status_free')
            bypass = self._fmt_left(bypass_left) if bypass_left > 0 else self.strings('status_free')
            if ad.get("noflood"):
                if fwd_left <= 0:
                    work = self.strings('status_forward')
                elif bypass_left <= 0:
                    work = self.strings('status_download')
                else:
                    work = self.strings('status_wait_both')
            else:
                work = self.strings('status_forward') if fwd_left <= 0 else self.strings('status_wait_resume')
            team = self._teams.get(tid)
            if team:
                alive = sum(1 for x in team.lanes if not x.dead)
                mode = self.strings('status_forward') if team.mode == "forward" else self.strings('status_download_upload')
                work = self.strings('status_pool_mode').format(alive=alive, mode=mode)
            status = status_map.get(ad.get("status", "running"), ad.get("status", "?"))
            text += self.strings('status_item').format(
                src=src, dest=dest, status=status, current=current, total=total,
                progress=progress, speed=speed, eta=eta, fwd=fwd, bypass=bypass, working=work,
                floods=ad.get("flood_count", 0), flood_time=self._fmt_left(ad.get("flood_total_seconds", 0)))
        await utils.answer(message, text)

    async def _auto_update_status(self, tid, status_msg):
        while True:
            try:
                await asyncio.sleep(5)
                if tid not in self.active_dumps:
                    break
                task = self.active_dumps[tid]
                status = task.get('status', 'unknown')
                if status not in ['running', 'paused']:
                    continue
                current = task.get('current', 0)
                total = task.get('total_estimated', 0)
                start_time = task.get('start_time', time.time())
                elapsed = time.time() - start_time
                now = time.time()
                last_calc_time = task.get('_last_calc_time', now - 5)
                last_calc_count = task.get('_last_calc_count', current)
                delta_t = now - last_calc_time
                delta_c = current - last_calc_count
                if status == 'running':
                    if delta_t > 0:
                        inst_speed = (delta_c / delta_t) * 60
                        task['speed_samples'].append(inst_speed)
                        if len(task['speed_samples']) > 12:
                            task['speed_samples'].pop(0)
                    task['_last_calc_time'] = now
                    task['_last_calc_count'] = current
                avg_speed = sum(task['speed_samples']) / len(task['speed_samples']) if task['speed_samples'] else 0
                task['current_speed'] = avg_speed
                if avg_speed > 0:
                    self.global_speed_history.append(avg_speed)
                    if len(self.global_speed_history) > 50:
                        self.global_speed_history.pop(0)
                self.task_progress_cache[tid] = {
                    'current': current,
                    'speed': round(avg_speed, 1),
                    'eta': self._calculate_eta(current, total, avg_speed),
                    'progress': round((current / total * 100), 1) if total > 0 else 0,
                    'elapsed': elapsed,
                    'status': status
                }
            except asyncio.CancelledError:
                break
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as e:
                logger.error(self.strings('log_auto_update_status_1'), e)

    def _get_avg_speed(self):
        if not self.global_speed_history:
            return 100
        return sum(self.global_speed_history) / len(self.global_speed_history)

    def _calculate_eta(self, current, total, speed_per_min):
        if speed_per_min <= 0 or total <= 0:
            return "∞"
        remaining = total - current
        minutes = remaining / speed_per_min
        return self._format_duration(minutes * 60)

    def _calculate_task_wait_time(self, target_position):
        avg_speed = self._get_avg_speed()
        total_seconds = 0
        for task in self.task_queue:
            if task.get("status") == "running" or (
                task.get("status") == "queued" and task.get("position", 0) < target_position
            ):
                remaining = task.get('total_msgs', 0) - task.get('current', 0)
                if remaining > 0:
                    task_seconds = (remaining / avg_speed) * 60 if avg_speed > 0 else 3600
                    total_seconds += task_seconds
        return self._format_duration(total_seconds)

    def _speed_bounds(self, mode):
        hist = [s for s in self.speed_hist.get(mode, []) if isinstance(s, (int, float)) and s > 0]
        if hist:
            return min(hist), max(hist)
        return (250.0, 380.0) if mode == "forward" else (50.0, 90.0)

    def _estimate_range(self, total_msgs, mode="forward"):
        if not total_msgs or total_msgs <= 0:
            return "∞"
        lo_speed, hi_speed = self._speed_bounds(mode)
        if lo_speed <= 0 or hi_speed <= 0:
            return "∞"
        fast = (total_msgs / hi_speed) * 60
        slow = (total_msgs / lo_speed) * 60
        if fast > slow:
            fast, slow = slow, fast
        if abs(slow - fast) < 1:
            return "~" + self._format_duration(fast)
        return "~" + self._format_duration(fast) + " – " + self._format_duration(slow)

    def _record_task_speed(self, mode, speed):
        try:
            if not speed or speed <= 0:
                return
            if mode not in ("forward", "bypass"):
                mode = "forward"
            lst = self.speed_hist.setdefault(mode, [])
            lst.append(round(float(speed), 1))
            if len(lst) > 50:
                del lst[0:len(lst) - 50]
            self.set("speed_hist", self.speed_hist)
        except (OSError, TypeError, ValueError) as e:
            logger.error(self.strings('log_record_task_speed_1'), e)

    def _estimate_duration(self, total_msgs):
        avg_speed = self._get_avg_speed()
        if avg_speed <= 0 or total_msgs <= 0:
            return "∞"
        minutes = total_msgs / avg_speed
        return self._format_duration(minutes * 60)

    def _calculate_end_time(self, start_time, total_msgs, speed_per_min=None):
        if speed_per_min is None:
            speed_per_min = self._get_avg_speed()
        if speed_per_min <= 0 or total_msgs <= 0:
            return "∞"
        minutes = total_msgs / speed_per_min
        end_time = start_time + timedelta(minutes=minutes)
        return end_time.strftime("%H:%M:%S")

    async def _send_flood_notice(self, chat_id, seconds, count,
                                 task_id, total_msgs=0, speed=0, path="forward"):
        minutes = seconds // 60
        secs = seconds % 60
        resume_time = (self._now() + timedelta(seconds=seconds + self.config["flood_buffer"])).strftime("%H:%M:%S")
        remaining = max(0, total_msgs - count)
        _ad = self.active_dumps.get(task_id, {})
        _fwd_left, _alt_left = self._flood_state(task_id)
        flood_path = self.strings(self._flood_paths[path][1])
        if _ad.get("noflood"):
            if _fwd_left <= 0:
                working = self.strings('status_forward')
            elif _alt_left <= 0:
                working = self.strings('status_download')
            else:
                working = self.strings('status_wait_both')
        else:
            working = self.strings('status_wait_resume')
        _sig = "{}|{}".format(flood_path, working)
        if _ad.get("_flood_notice_sig") == _sig:
            return
        _ad["_flood_notice_sig"] = _sig
        self.last_flood_info = {
            "time": self._format_clock(),
            "duration": seconds,
            "task": task_id,
            "resume_at": resume_time
        }
        try:
            await self.client.send_message(
                chat_id,
                self.strings('flood_wait_notice').format(
                    minutes=minutes,
                    seconds=secs,
                    resume_time=resume_time,
                    count=count,
                    remaining=remaining,
                    speed=round(speed, 1),
                    flood_path=flood_path,
                    working=working
                )
            )
        except (errors.RPCError, OSError, ValueError, TypeError):
            return

    def _format_flood_stats(self, task_data):
        floods = task_data.get('flood_count', 0)
        total_seconds = task_data.get('flood_total_seconds', 0)
        if floods == 0:
            return ""
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        if hours > 0:
            time_str = self.strings("flood_duration_hours").format(hours=hours, minutes=minutes)
        else:
            time_str = self.strings("flood_duration_minutes").format(minutes=minutes)
        return self.strings("flood_stats").format(count=floods, duration=time_str)

    def _format_duration(self, seconds):
        if seconds < 60:
            return self.strings('duration_seconds').format(value=int(seconds))
        if seconds < 3600:
            return self.strings('duration_minutes_seconds').format(minutes=int(seconds // 60), seconds=int(seconds % 60))
        hours = int(seconds // 3600)
        mins = int((seconds % 3600) // 60)
        return self.strings('duration_hours_minutes').format(hours=hours, minutes=mins)

    def _flood_state(self, tid):
        ad = self.active_dumps.get(tid, {}) if tid else {}
        now = time.time()
        return (max(0, ad.get("fwd_until", 0) - now), max(0, ad.get("bypass_until", 0) - now))

    def _register_flood(self, tid, path, seconds):
        ad = self.active_dumps.get(tid) if tid else None
        if not ad:
            return
        ad[self._flood_paths[path][0]] = time.time() + seconds + self.config["flood_buffer"]
        ad["flood_count"] = ad.get("flood_count", 0) + 1
        ad["flood_total_seconds"] = ad.get("flood_total_seconds", 0) + seconds
        ad["current_flood_wait"] = seconds
        ad["last_flood_path"] = self.strings(self._flood_paths[path][1])
        logger.warning(self.strings('log_register_flood_1'), tid, seconds, self.strings(self._flood_paths[path][1]))

    def _fmt_left(self, seconds):
        seconds = int(max(0, seconds))
        m, s = divmod(seconds, 60)
        h, m = divmod(m, 60)
        if h:
            return self.strings('remaining_hours_minutes_seconds').format(hours=h, minutes=m, seconds=s)
        if m:
            return self.strings('duration_minutes_seconds').format(minutes=m, seconds=s)
        return self.strings('remaining_seconds').format(seconds=s)

    async def _flood_sleep(self, tid, seconds):
        ad = self.active_dumps.get(tid) if tid else None
        if ad is not None:
            if ad["status"] in ("stopped", "error", "unloading"):
                return
            ad["status"] = "paused"
        total, waited = max(0, seconds), 0
        while waited < total:
            cur = self.active_dumps.get(tid) if tid else None
            if cur is not None and cur.get("status") in ("stopped", "unloading"):
                return
            pause = min(5, total - waited)
            await asyncio.sleep(pause)
            waited += pause
        cur = self.active_dumps.get(tid) if tid else None
        if cur is not None and cur.get("status") == "paused" and await self._wait_until_resumed(tid):
            cur["status"] = "running"

    async def _notify_flood_hit(self, tid, path, seconds, alt=None):
        if alt:
            logger.info(self.strings('log_notify_flood_hit_1'), tid, self.strings(self._flood_paths[path][1]), int(seconds), self.strings(self._flood_paths[alt][1]))

    async def _notify_flood_end(self, tid, path):
        logger.info(self.strings('log_notify_flood_end_1'), tid, self.strings(self._flood_paths[path][1]))
        self.active_dumps.get(tid, {}).pop("_flood_notice_sig", None)

    async def _flood_chat_notice(self, tid, path, seconds):
        ad = self.active_dumps.get(tid, {}) if tid else {}
        _t = next((t for t in self.task_queue if t.get("tid") == tid), {})
        _sc = ad.get("status_chat_id") or _t.get("status_chat_id")
        if not _sc:
            return
        cur = ad.get("current", _t.get("current", 0))
        tot = ad.get("total_estimated") or _t.get("total_msgs", 0)
        spd = ad.get("current_speed", 0)
        await self._send_flood_notice(_sc, seconds, cur, tid, tot, spd, path=path)

    def _stopped(self, tid):
        return bool(tid) and self.active_dumps.get(tid, {}).get("status") in ("stopped", "unloading")

    def _send_delay(self):
        delay = self.config["delay"]
        return delay if isinstance(delay, int) else 10

    def _mark_sent(self, tid):
        ad = self.active_dumps.get(tid)
        if ad is not None:
            ad["last_successful_send"] = time.time()
            ad["consecutive_floods"] = 0

    async def _source_has_copy_restriction(self, entity):
        if getattr(entity, 'noforwards', False):
            return True
        try:
            async for msg in self.client.iter_messages(entity, limit=5):
                if getattr(msg, 'noforwards', False):
                    return True
        except (errors.RPCError, TypeError, ValueError, AttributeError) as e:
            logger.debug(self.strings('log_source_has_copy_restriction_1'), e)
        return False

    async def _raw_sender(self, messages, dest_id, no_author, no_captions, topic_id, status_msg=None, tid=None, idmap_out=None, is_watch=False):
        async with self._send_lock:
            if self._unloading or self._stopped(tid):
                return False
            self._last_send_error = None
            self._cc_sink = idmap_out
            try:
                team = self._teams.get(tid) if tid and idmap_out is None and not is_watch else None
                if team is not None:
                    return await self._team_send(team, messages, dest_id, no_author, no_captions, topic_id, tid)
                return await self._raw_sender_unlocked(
                    messages, dest_id, no_author, no_captions, topic_id, status_msg, tid, is_watch=is_watch
                )
            finally:
                self._cc_sink = None

    async def _forward_once(self, messages, dest_id, no_author, no_captions, topic_id):
        dest_peer = await self.client.get_input_entity(dest_id)
        src_peer = await self.client.get_input_entity(messages[0].chat_id)
        await self._cc_forward(
            src_peer,
            [message.id for message in messages],
            dest_peer,
            no_author,
            no_captions,
            topic_id,
        )

    async def _mark_forward_success(self, tid):
        task = self.active_dumps.get(tid) if tid else None
        if task is None:
            return
        task["last_successful_send"] = time.time()
        task["consecutive_floods"] = 0
        if task.get("fwd_until"):
            task["fwd_until"] = 0
            await self._notify_flood_end(tid, "forward")

    async def _fallback_watch_send(self, messages, dest_id, no_author, no_captions, topic_id, tid):
        saved = False
        for unit in self._group_messages(messages):
            media = unit[0].media
            if len(unit) > 1 or (media and not isinstance(media, types.MessageMediaWebPage)):
                result = await self._bypass_upload_group(unit, dest_id, no_author, no_captions, topic_id, tid)
                if result is not True:
                    return False
                saved = True
                continue
            message = unit[0]
            text = "" if (no_captions and message.media) else (getattr(message, "message", "") or "")
            entities = None if (no_captions and message.media) else getattr(message, "entities", None)
            if not text.strip():
                return False
            try:
                sent = await self.client.send_message(
                    dest_id,
                    text,
                    formatting_entities=entities,
                    reply_to=topic_id,
                    invert_media=bool(getattr(message, "invert_media", False)),
                )
                self._cc_sink_put([message.id], sent)
                saved = True
            except (errors.RPCError, OSError, ValueError, TypeError):
                logger.debug(self.strings('log_raw_sender_unlocked_fallback'))
                return False
        return saved

    async def _retry_forward_after_flood(self, messages, dest_id, no_author, no_captions, topic_id, tid, wait_time):
        task = self.active_dumps.get(tid) if tid else None
        if task is None:
            return False
        task["consecutive_floods"] = task.get("consecutive_floods", 0) + 1
        task["flood_count"] = task.get("flood_count", 0) + 1
        task["flood_total_seconds"] = task.get("flood_total_seconds", 0) + wait_time
        task["current_flood_wait"] = wait_time
        task["status"] = "paused"
        task["flood_wait_until"] = time.time() + wait_time + self.config["flood_buffer"]
        task["fwd_until"] = task["flood_wait_until"]
        task["last_flood_path"] = self.strings("status_forward")
        status_chat = task.get("status_chat_id")
        if status_chat:
            await self._send_flood_notice(
                status_chat,
                wait_time,
                task.get("current", 0),
                tid,
                task.get("total_estimated", 0),
                task.get('current_speed', 0),
            )
        logger.warning(self.strings('log_raw_sender_unlocked_1'), tid, wait_time, self.config['flood_buffer'])
        await self._flood_sleep(tid, wait_time + self.config["flood_buffer"])
        if self._stopped(tid):
            logger.info(self.strings('log_raw_sender_unlocked_2'), tid)
            return False
        task["status"] = "running"
        task["fwd_until"] = 0
        await self._notify_flood_end(tid, "forward")
        try:
            await self._forward_once(messages, dest_id, no_author, no_captions, topic_id)
        except errors.FloodWaitError as retry:
            self._last_send_error = self.strings('send_failure_flood_retry').format(seconds=retry.seconds)
            logger.warning(self.strings('log_raw_sender_unlocked_3'), tid, retry.seconds)
            await asyncio.sleep(retry.seconds + self.config["flood_buffer"])
            return False
        await self._mark_forward_success(tid)
        return True

    async def _raw_sender_unlocked(self, messages, dest_id, no_author, no_captions, topic_id, status_msg=None, tid=None, is_watch=False):
        _src = messages[0].chat_id if messages else None
        if _src is not None and _src in self._restricted_srcs:
            return await self._bypass_sender(messages, dest_id, no_author, no_captions, topic_id, status_msg, tid)
        _ad = self.active_dumps.get(tid, {}) if tid else {}
        if _ad.get("noflood") and tid:
            fwd_left, bypass_left = self._flood_state(tid)
            if fwd_left > 0:
                if bypass_left <= 0:
                    return await self._bypass_sender(messages, dest_id, no_author, no_captions, topic_id, status_msg, tid)
                await self._flood_sleep(tid, min(fwd_left, bypass_left))
                if self._stopped(tid):
                    return False
                return await self._raw_sender_unlocked(messages, dest_id, no_author, no_captions, topic_id, status_msg, tid)
        try:
            await self._forward_once(
                messages, dest_id, no_author, no_captions, topic_id,
            )
            await self._mark_forward_success(tid)
            return True
        except errors.FloodWaitError as e:
            wait_time = e.seconds if e.seconds is not None else 60
            if tid and self.active_dumps.get(tid, {}).get("noflood"):
                self._register_flood(tid, "forward", wait_time)
                fwd_left, bypass_left = self._flood_state(tid)
                if bypass_left <= 0:
                    await self._notify_flood_hit(tid, "forward", wait_time, alt="bypass")
                    return await self._bypass_sender(messages, dest_id, no_author, no_captions, topic_id, status_msg, tid)
                await self._flood_sleep(tid, min(fwd_left, bypass_left))
                if self._stopped(tid):
                    return False
                return await self._raw_sender_unlocked(messages, dest_id, no_author, no_captions, topic_id, status_msg, tid)
            if tid and tid in self.active_dumps:
                return await self._retry_forward_after_flood(
                    messages, dest_id, no_author, no_captions, topic_id, tid, wait_time,
                )
            self._last_send_error = self.strings('send_failure_flood_watch').format(seconds=wait_time)
            logger.warning(self.strings('log_raw_sender_unlocked_4'), tid, wait_time)
            return False
        except errors.MessageIdInvalidError:
            if is_watch:
                saved = await self._fallback_watch_send(
                    messages, dest_id, no_author, no_captions, topic_id, tid,
                )
                if saved:
                    logger.info(self.strings('log_raw_sender_unlocked_5'))
                    return True
                logger.warning(self.strings('log_raw_sender_unlocked_6'))
                if not self._last_send_error:
                    self._last_send_error = self.strings('send_invalid_message_id')
                return False
            self._last_send_error = self.strings('send_invalid_message_id')
            logger.error(self.strings('log_raw_sender_unlocked_7'), tid)
            return False
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError) as e:
            if isinstance(e, errors.ChatForwardsRestrictedError):
                _rsrc = messages[0].chat_id if messages else None
                if _rsrc is not None:
                    self._restricted_srcs.add(_rsrc)
                logger.info(self.strings('log_raw_sender_unlocked_8'), tid)
                return await self._bypass_sender(messages, dest_id, no_author, no_captions, topic_id, status_msg, tid)
            self._last_send_error = self.strings("send_exception").format(name=type(e).__name__, error=e)
            logger.exception(self.strings('log_raw_sender_unlocked_9'), tid)
            return False

    def _bypass_tmp_dir(self):
        d = os.path.join(tempfile.gettempdir(), bypass_tmp)
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            d = tempfile.gettempdir()
        return d

    def _cleanup_bypass_tmp(self):
        try:
            d = os.path.join(tempfile.gettempdir(), bypass_tmp)
            if os.path.isdir(d):
                for n in os.listdir(d):
                    p = os.path.join(d, n)
                    try:
                        if os.path.isdir(p):
                            shutil.rmtree(p, ignore_errors=True)
                        else:
                            os.remove(p)
                    except OSError:
                        logger.debug(self.strings('log_cleanup_temp_file'), p)
        except OSError:
            logger.debug(self.strings('log_cleanup_temp_dir'))

    def _bypass_max_mb(self):
        return bypass_limit_premium_mb if self.is_premium else bypass_limit_free_mb
    @staticmethod
    def _media_size(m):
        f = getattr(m, "file", None)
        return (getattr(f, "size", 0) or 0) if f else 0

    def _has_free_disk(self, size):
        try:
            free = shutil.disk_usage(tempfile.gettempdir()).free
            return free > size + bypass_min_free_disk_mb * 1024 * 1024
        except (OSError, ValueError, TypeError):
            return True
    @staticmethod
    def _bypass_attrs(m):
        kw = {}
        media = getattr(m, "media", None)
        doc = getattr(media, "document", None)
        attrs = (getattr(doc, "attributes", None) or []) if doc else []
        if attrs:
            kw["attributes"] = list(attrs)
            for a in attrs:
                if isinstance(a, types.DocumentAttributeAudio) and getattr(a, "voice", False):
                    kw["voice_note"] = True
                elif isinstance(a, types.DocumentAttributeVideo):
                    if getattr(a, "round_message", False):
                        kw["video_note"] = True
                    if getattr(a, "supports_streaming", False):
                        kw["supports_streaming"] = True
        if getattr(media, "spoiler", False):
            kw["spoiler"] = True
        if getattr(m, "invert_media", False):
            kw["invert_media"] = True
        return kw

    async def _bypass_sender(self, messages, dest_id, no_author, no_captions, topic_id, status_msg=None, tid=None):
        _src = messages[0].chat_id if messages else None
        allow_forward = not (_src is not None and _src in self._restricted_srcs)
        try:
            dest_peer = await self.client.get_input_entity(dest_id)
            src_peer = await self.client.get_input_entity(_src) if _src is not None else None
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError):
            dest_peer = src_peer = None
        if src_peer is None:
            allow_forward = False
        groups = self._group_messages(messages)
        sent = False
        for grp in groups:
            if self._stopped(tid):
                return False
            sent, allow_forward = await self._send_group_smart(
                grp, src_peer, dest_peer, dest_id, no_author, no_captions, topic_id, tid, allow_forward)
            if not sent:
                if tid in self.active_dumps:
                    self.active_dumps[tid]["failed_id"] = grp[0].id
                break
        if sent and tid and tid in self.active_dumps:
            self.active_dumps[tid]["last_successful_send"] = time.time()
        if not sent and not self._last_send_error:
            self._last_send_error = self.strings('send_failure_bypass')
        return sent

    async def _try_forward_group(self, grp, src_peer, dest_peer, no_author, no_captions, topic_id, tid):
        try:
            await self._cc_forward(src_peer, [m.id for m in grp], dest_peer, no_author, no_captions, topic_id)
            if tid and self.active_dumps.get(tid, {}).get("fwd_until"):
                self.active_dumps[tid]["fwd_until"] = 0
                await self._notify_flood_end(tid, "forward")
            return "sent"
        except errors.FloodWaitError as error:
            self._register_flood(tid, "forward", error.seconds or 60)
            await self._notify_flood_hit(tid, "forward", error.seconds or 60, alt="bypass")
            await self._flood_chat_notice(tid, "forward", error.seconds or 60)
            return "retry"
        except (errors.ChatForwardsRestrictedError, errors.ChatSendMediaForbiddenError):
            if grp and getattr(grp[0], "chat_id", None) is not None:
                self._restricted_srcs.add(grp[0].chat_id)
            return "fallback"
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as error:
            self._last_send_error = self.strings('send_forward_failed').format(
                error_type=type(error).__name__, error=error,
            )
            logger.warning(self.strings('log_send_group_smart_1'), tid, type(error).__name__, error)
            return "fallback"

    async def _send_group_smart(self, grp, src_peer, dest_peer, dest_id, no_author, no_captions, topic_id, tid, allow_forward):
        while True:
            if self._stopped(tid):
                return False, allow_forward
            fwd_left, bypass_left = self._flood_state(tid) if tid else (0, 0)
            if allow_forward and fwd_left <= 0:
                result = await self._try_forward_group(
                    grp, src_peer, dest_peer, no_author, no_captions, topic_id, tid)
                if result == "sent":
                    return True, allow_forward
                if result == "fallback":
                    allow_forward = False
                elif tid not in self.active_dumps:
                    return False, allow_forward
                continue
            if bypass_left <= 0:
                res = await self._bypass_upload_group(grp, dest_id, no_author, no_captions, topic_id, tid)
                if res == "flood":
                    if tid not in self.active_dumps:
                        return False, allow_forward
                    await self._notify_flood_hit(tid, "bypass",
                        self.active_dumps.get(tid, {}).get("current_flood_wait", 0),
                        alt=("forward" if allow_forward else None))
                    await self._flood_chat_notice(tid, "bypass", self.active_dumps.get(tid, {}).get("current_flood_wait", 0))
                    continue
                return bool(res), allow_forward
            wait = min(fwd_left, bypass_left) if allow_forward else bypass_left
            await self._flood_sleep(tid, wait)
    @staticmethod
    def _is_direct_media(message):
        media = getattr(message, "media", None)
        return isinstance(media, (
            types.MessageMediaPoll,
            types.MessageMediaGeo,
            types.MessageMediaGeoLive,
            types.MessageMediaVenue,
            types.MessageMediaContact,
            types.MessageMediaDice,
        ))

    async def _bypass_send_direct_media(self, message, dest_id, topic_id, cl=None):
        client = cl or self.client
        media = tl_utils.get_input_media(message.media)
        poll = getattr(message.media, "poll", None)
        if poll is not None and getattr(media, "poll", None) is not None:
            media.poll = copy(media.poll)
            media.poll.id = random.randrange(1, 2**62)
            media.poll.closed = False
            media.poll.close_date = None
        result = await client.send_file(dest_id, media, reply_to=topic_id)
        self._cc_sink_put([message.id], result)
        return True

    async def _bypass_upload_album(self, items, dest_id, no_captions, topic_id):
        dest_peer = await self.client.get_input_entity(dest_id)
        multi = await self._bp_prepare(self.client, dest_peer, items, no_captions)
        invert = any(bool(getattr(m, "invert_media", False)) for m, _, _ in items)
        await self._bp_send(self.client, dest_peer, multi, [m.id for m, _, _ in items], topic_id, invert)
        return True

    def _album_files_ready(self, group, prepared):
        if len(group) < 2:
            return True
        have = {m.id for m in prepared}
        missing = [m.id for m in group if m.id not in have]
        if not missing:
            return True
        self._last_send_error = self.strings('album_files_prepare_failed').format(
            group_id=group[0].grouped_id, message_ids=", ".join(map(str, missing)),
        )
        logger.warning(self.strings('log_album_files_ready_1'), self._last_send_error)
        return False

    async def _bypass_prepare_item(self, message, max_mb, tid):
        size = self._media_size(message)
        if size and size > max_mb * 1024 * 1024:
            self._last_send_error = self.strings('bypass_too_large').format(id=message.id, limit=max_mb)
            logger.warning(self.strings('log_bypass_upload_group_2'), tid, message.id, max_mb)
            return None
        if not self._has_free_disk(size):
            self._last_send_error = self.strings('bypass_no_disk').format(id=message.id)
            logger.warning(self.strings('log_bypass_upload_group_3'), tid, message.id)
            return None
        msg_dir = os.path.join(self._bypass_tmp_dir(), "cc_{}_{}".format(tid, message.id))
        os.makedirs(msg_dir, exist_ok=True)
        try:
            path = await self.client.download_media(message, file=msg_dir + os.sep)
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
            self._last_send_error = self.strings('bypass_download_failed').format(
                id=message.id, error=type(exc).__name__, detail=exc,
            )
            logger.error(self.strings('log_bypass_upload_group_4'), tid, message.id, type(exc).__name__, exc)
            return None, msg_dir
        if not path:
            return None, msg_dir
        thumbnail = None
        document = getattr(getattr(message, "media", None), "document", None)
        if document and getattr(document, "thumbs", None):
            try:
                thumbnail = await self.client.download_media(
                    message, thumb=-1, file=os.path.join(msg_dir, "thumb.jpg"),
                )
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError):
                thumbnail = None
        return (message, path, thumbnail), msg_dir

    async def _bypass_send_items(self, group, items, dest_id, no_captions, topic_id, direct_sent):
        if not self._album_files_ready(group, (message for message, _, _ in items)):
            return False
        if len(items) == 1:
            message, path, thumbnail = items[0]
            caption = "" if no_captions else (getattr(message, "message", "") or "")
            entities = None if no_captions else getattr(message, "entities", None)
            kwargs = self._bypass_attrs(message)
            if thumbnail:
                kwargs["thumb"] = thumbnail
            if self._cc_is_plain_file(message):
                kwargs["force_document"] = True
            sent = await self.client.send_file(
                dest_id, path, caption=caption, formatting_entities=entities,
                reply_to=topic_id, **kwargs,
            )
            self._cc_sink_put([message.id], sent)
            return True
        if len(items) > 1:
            await self._bypass_upload_album(items, dest_id, no_captions, topic_id)
            return True
        if direct_sent:
            return True
        sent_any = False
        for message in group:
            if message.media and not isinstance(message.media, types.MessageMediaWebPage):
                return False
            text = getattr(message, "message", "") or ""
            if not text.strip():
                continue
            sent = await self.client.send_message(
                dest_id,
                text,
                formatting_entities=None if no_captions else getattr(message, "entities", None),
                reply_to=topic_id,
                link_preview=isinstance(getattr(message, "media", None), types.MessageMediaWebPage),
                invert_media=bool(getattr(message, "invert_media", False)),
            )
            self._cc_sink_put([message.id], sent)
            sent_any = True
        return sent_any

    async def _bypass_upload_group(self, grp, dest_id, no_author, no_captions, topic_id, tid):
        tmp_dirs, items = [], []
        max_mb = self._bypass_max_mb()
        direct_sent = False
        try:
            for m in grp:
                media = getattr(m, "media", None)
                if not media or isinstance(media, types.MessageMediaWebPage):
                    continue
                if self._is_direct_media(m):
                    try:
                        if await self._bypass_send_direct_media(m, dest_id, topic_id):
                            direct_sent = True
                    except errors.FloodWaitError as e:
                        self._register_flood(tid, "bypass", e.seconds or 5)
                        return "flood"
                    except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError) as de:
                        logger.warning(self.strings('log_bypass_upload_group_1'), tid, m.id, de)
                    continue
                prepared = await self._bypass_prepare_item(m, max_mb, tid)
                if prepared is None:
                    continue
                item, msg_dir = prepared
                tmp_dirs.append(msg_dir)
                if item is None:
                    continue
                items.append(item)
            try:
                result = await self._bypass_send_items(
                    grp, items, dest_id, no_captions, topic_id, direct_sent,
                )
                if result and tid and self.active_dumps.get(tid, {}).get("bypass_until"):
                    self.active_dumps[tid]["bypass_until"] = 0
                    await self._notify_flood_end(tid, "bypass")
                return result
            except errors.FloodWaitError as e:
                self._register_flood(tid, "bypass", e.seconds or 5)
                return "flood"
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError) as e:
            self._last_send_error = self.strings('bypass_send_failed').format(
                error=type(e).__name__, detail=e,
            )
            logger.exception(self.strings('log_bypass_upload_group_5'), tid)
            return False
        finally:
            for d in tmp_dirs:
                shutil.rmtree(d, ignore_errors=True)

    async def _bp_prepare(self, cl, dest_peer, items, no_captions):
        multi = []
        for m, fpath, tpath in items:
            media = getattr(m, "media", None)
            spoiler = bool(getattr(media, "spoiler", False))
            up_file = await cl.upload_file(fpath)
            if isinstance(media, types.MessageMediaPhoto):
                up_media = types.InputMediaUploadedPhoto(file=up_file, spoiler=spoiler)
            else:
                doc = getattr(media, "document", None)
                mime = (getattr(doc, "mime_type", None) or "application/octet-stream") if doc else "application/octet-stream"
                attrs = list(getattr(doc, "attributes", None) or []) if doc else []
                up_thumb = await cl.upload_file(tpath) if tpath else None
                up_media = types.InputMediaUploadedDocument(
                    file=up_file,
                    mime_type=mime,
                    attributes=attrs,
                    thumb=up_thumb,
                    force_file=self._cc_is_plain_file(m),
                    spoiler=spoiler,
                )
            uploaded = await cl(functions.messages.UploadMediaRequest(peer=dest_peer, media=up_media))
            if isinstance(uploaded, types.MessageMediaPhoto):
                in_media = types.InputMediaPhoto(id=tl_utils.get_input_photo(uploaded.photo), spoiler=spoiler)
            elif isinstance(uploaded, types.MessageMediaDocument):
                in_media = types.InputMediaDocument(id=tl_utils.get_input_document(uploaded.document), spoiler=spoiler)
            else:
                in_media = tl_utils.get_input_media(uploaded)
            cap = "" if no_captions else (getattr(m, "message", "") or "")
            ents = None if no_captions else getattr(m, "entities", None)
            multi.append(types.InputSingleMedia(
                media=in_media, random_id=random.randrange(-2 ** 63, 2 ** 63), message=cap, entities=ents,
            ))
        return multi

    async def _bp_send(self, cl, dest_peer, multi, src_ids, topic_id, invert):
        reply_to = types.InputReplyToMessage(reply_to_msg_id=topic_id) if topic_id else None
        if len(multi) == 1:
            one = multi[0]
            res = await cl(functions.messages.SendMediaRequest(
                peer=dest_peer, media=one.media, message=one.message, random_id=one.random_id,
                entities=one.entities, reply_to=reply_to, invert_media=invert,
            ))
        else:
            res = await cl(functions.messages.SendMultiMediaRequest(
                peer=dest_peer, multi_media=multi, reply_to=reply_to, invert_media=invert,
            ))
        if self._cc_sink is not None:
            self._cc_collect_ids(self._cc_sink, src_ids, [x.random_id for x in multi], res)
        return res

    async def _cc_forward(self, src_peer, ids, dest_peer, no_author, no_captions, topic_id, cl=None):
        sink = self._cc_sink
        ids = list(ids)
        kw, rids = {}, None
        if sink is not None:
            rids = [random.randrange(-2 ** 63, 2 ** 63) for _ in ids]
            kw["random_id"] = rids
        res = await (cl or self.client)(functions.messages.ForwardMessagesRequest(
            from_peer=src_peer, id=ids, to_peer=dest_peer, drop_author=no_author, top_msg_id=topic_id,
            with_my_score=False, drop_media_captions=no_captions, **kw))
        if sink is not None:
            try:
                self._cc_collect_ids(sink, ids, rids, res)
            except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as e:
                logger.warning(self.strings('log_cc_forward_1'), type(e).__name__, e)
        return res

    def _pool_path(self):
        path = os.path.join(utils.get_base_dir(), self._pool_folder)
        os.makedirs(path, mode=0o700, exist_ok=True)
        return path

    def _save_pool(self):
        self.set("pool", self.pool)

    def _pool_limit(self):
        return self.config["pool_max"] or _pool_cap(ram_usage_mb())

    def _pool_heroku_on(self):
        return bool(self.get("pool_heroku", False))

    def _pool_new_client(self, session):
        return CustomTelegramClient(
            session,
            main.heroku.api_token.ID,
            main.heroku.api_token.HASH,
            connection=main.heroku.conn,
            proxy=main.heroku.proxy,
            device_model=main.get_app_name(),
            system_version="Windows 10",
            lang_code="en",
            system_lang_code="en-US",
        )

    async def _pool_connect(self, uid):
        acc = self.pool.get(uid, {})
        cl = self._pool_new_client(SQLiteSession(os.path.join(self._pool_path(), uid)))
        try:
            await cl.connect()
            if not await cl.is_user_authorized():
                raise RuntimeError(self.strings('pool_reauthorize'))
            cl.heroku_me = await cl.get_me()
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError) as e:
            acc["error"] = self.strings("pool_error").format(name=type(e).__name__, error=e)
            self._save_pool()
            logger.warning(self.strings('log_pool_connect_1'), acc.get("name", uid), acc["error"])
            try:
                await cl.disconnect()
            except (errors.RPCError, OSError):
                logger.debug(self.strings('log_pool_disconnect_failed'), uid)
            return None
        cl.flood_sleep_threshold = 5
        if acc.pop("error", None):
            self._save_pool()
        self._pool_live[uid] = cl
        return cl

    def _heroku_clients(self):
        try:
            clients = list(self.allmodules.allclients)
        except AttributeError:
            return []
        own = set(map(id, self._pool_live.values()))
        return [c for c in clients if c is not self.client and id(c) not in own]

    async def _pool_clients(self):
        out = []
        limit = self._pool_limit()
        for uid, acc in list(self.pool.items()):
            if len(out) >= limit:
                break
            if not acc.get("on", True):
                continue
            cl = self._pool_live.get(uid)
            if cl is None or not cl.is_connected():
                cl = await self._pool_connect(uid)
            if cl is not None:
                out.append((acc.get("name") or uid, cl))
        if self._pool_heroku_on():
            out += [(self.strings("pool_heroku_name").format(id=getattr(c, "tg_id", "?")), c) for c in self._heroku_clients()]
        return out

    async def _lane_peer(self, cl, entity):
        pid = tl_utils.get_peer_id(entity)
        with contextlib.suppress(ValueError, TypeError):
            return await cl.get_input_entity(pid)
        uname = getattr(entity, "username", None)
        if not uname and getattr(entity, "usernames", None):
            uname = entity.usernames[0].username
        if uname:
            with contextlib.suppress(ValueError, errors.RPCError):
                return await cl.get_input_entity(uname)
        async for d in cl.iter_dialogs():
            if d.id == pid:
                return d.input_entity
        return None

    async def _lane_can_post(self, cl, peer):
        try:
            ent = await cl.get_entity(peer)
        except (ValueError, errors.RPCError):
            return False
        if not isinstance(ent, Channel):
            return True
        if getattr(ent, "left", False):
            return False
        if ent.creator:
            return True
        if ent.broadcast:
            return bool(ent.admin_rights and ent.admin_rights.post_messages)
        if ent.admin_rights:
            return True
        banned = ent.banned_rights or ent.default_banned_rights
        return not (banned and banned.send_messages)

    async def _lane_join(self, cl, link):
        name, is_invite = tl_utils.parse_username(link)
        if not name:
            raise ValueError(self.strings('lane_invite_required'))
        if is_invite:
            try:
                result = await cl(functions.messages.ImportChatInviteRequest(name))
                return result.chats[0] if result.chats else None
            except errors.UserAlreadyParticipantError:
                result = await cl(functions.messages.CheckChatInviteRequest(name))
                return getattr(result, "chat", None)
            except errors.InviteRequestSentError:
                return None
        entity = await cl.get_entity(name)
        if isinstance(entity, Channel) and entity.left:
            await cl(functions.channels.JoinChannelRequest(entity))
        return entity

    async def _prepare_team_lane(self, tid, name, client, src, dest, invites):
        for link in invites:
            try:
                await self._lane_join(client, link)
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError) as error:
                logger.warning(self.strings('log_prepare_1'), tid, name, link, type(error).__name__, error)
        lane_dest = await self._lane_peer(client, dest)
        if lane_dest is None or not await self._lane_can_post(client, lane_dest):
            logger.warning(self.strings('log_prepare_2'), tid, name)
            return None
        lane_src = await self._lane_peer(client, src) if isinstance(src, Channel) else None
        max_mb = bypass_limit_premium_mb if client.heroku_me.premium else bypass_limit_free_mb
        return _Lane(name, client, lane_src, lane_dest, max_mb=max_mb)

    async def _team_build(self, tid, task):
        if task.get("solo") or task.get("comments_mode"):
            return None
        if not self.pool and not self._pool_heroku_on():
            return None
        src, dest = task["src"], task["dest"]
        if not isinstance(dest, (Channel, types.Chat)):
            return None
        clients = await self._pool_clients()
        if not clients:
            return None
        restricted = int(self._get_normalized_id(src)) in self._restricted_srcs
        invites = task.get("invites") or []
        found = await asyncio.gather(
            *(self._prepare_team_lane(tid, name, client, src, dest, invites) for name, client in clients),
            return_exceptions=True,
        )
        lanes = []
        for (name, _), lane in zip(clients, found):
            if isinstance(lane, Exception):
                logger.warning(self.strings('log_team_build_1'), tid, name, type(lane).__name__, lane)
            elif lane is not None:
                lanes.append(lane)
        if restricted:
            mode = "upload"
        else:
            mode = "forward"
            lanes = [x for x in lanes if x.src is not None]
        if not lanes:
            if not restricted and found:
                logger.warning(self.strings('log_team_build_2'), tid)
            return None
        main_lane = _Lane(
            self.strings('pool_main_lane'), self.client,
            await self.client.get_input_entity(src), await self.client.get_input_entity(dest),
            main=True, max_mb=self._bypass_max_mb(),
        )
        logger.info(self.strings('log_team_build_3'), tid, len(lanes), mode)
        return _Team(mode, [main_lane] + lanes, self._pool_downloads)

    async def _team_lane(self, team, tid, need_src=False):
        while not self._stopped(tid):
            lanes = [x for x in team.lanes if not x.dead and (x.src is not None or not need_src)]
            if not lanes:
                return None
            lane = min(lanes, key=lambda x: max(x.until, x.next_at))
            wait = max(lane.until, lane.next_at) - time.time()
            if wait <= 0:
                return lane
            if lane.until > time.time():
                await self._flood_sleep(tid, wait)
            else:
                await asyncio.sleep(min(wait, 5))
        return None

    def _lane_flood(self, tid, lane, seconds):
        lane.until = time.time() + seconds + self.config["flood_buffer"]
        ad = self.active_dumps.get(tid)
        if ad is not None:
            ad["flood_count"] = ad.get("flood_count", 0) + 1
            ad["flood_total_seconds"] = ad.get("flood_total_seconds", 0) + seconds
            ad["current_flood_wait"] = seconds
            ad["last_flood_path"] = self.strings('lane_flood_status').format(name=lane.name)
        logger.warning(self.strings('log_lane_flood_1'), tid, seconds, lane.name)

    def _handle_lane_error(self, tid, lane, error):
        if isinstance(error, errors.FloodWaitError):
            self._lane_flood(tid, lane, error.seconds or 60)
            return True
        if not lane.main and isinstance(error, self._lane_errors):
            lane.dead = True
            logger.warning(self.strings('log_lane_failed_1'), tid, lane.name, type(error).__name__, error)
            return True
        return False

    async def _team_send(self, team, messages, dest_id, no_author, no_captions, topic_id, tid):
        if team.mode == "forward":
            return await self._team_forward(team, messages, dest_id, no_author, no_captions, topic_id, tid)
        return await self._team_upload(team, messages, dest_id, no_author, no_captions, topic_id, tid)

    async def _team_forward(self, team, messages, dest_id, no_author, no_captions, topic_id, tid):
        ids = [m.id for m in messages]
        while True:
            lane = await self._team_lane(team, tid, need_src=True)
            if lane is None:
                if self._stopped(tid):
                    return False
                self._teams.pop(tid, None)
                logger.warning(self.strings('log_team_forward_1'), tid)
                return await self._raw_sender_unlocked(messages, dest_id, no_author, no_captions, topic_id, tid=tid)
            try:
                await self._cc_forward(lane.src, ids, lane.dest, no_author, no_captions, topic_id, cl=lane.cl)
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as e:
                if isinstance(e, errors.ChatForwardsRestrictedError):
                    self._restricted_srcs.add(messages[0].chat_id)
                    team.mode = "upload"
                    return await self._team_upload(team, messages, dest_id, no_author, no_captions, topic_id, tid)
                if self._handle_lane_error(tid, lane, e):
                    continue
                return await self._raw_sender_unlocked(messages, dest_id, no_author, no_captions, topic_id, tid=tid)
            lane.next_at = time.time() + self._send_delay()
            lane.sent += len(ids)
            self._mark_sent(tid)
            return True

    async def _team_upload_worker(self, team, lane, groups, no_captions, topic_id, tid, pending, done, sent, failed, state, wake, turn):
        while not lane.dead and not self._stopped(tid) and not failed.is_set():
            if not pending:
                if state["in_flight"] == 0:
                    break
                wake.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), 0.5)
                continue
            if lane.until > time.time():
                await asyncio.sleep(min(1.0, lane.until - time.time()))
                continue
            i = heapq.heappop(pending)
            state["in_flight"] += 1
            try:
                result = await self._team_group(
                    team,
                    lane,
                    groups[i],
                    no_captions,
                    topic_id,
                    tid,
                    lambda index=i: turn(index),
                )
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
                if self._handle_lane_error(tid, lane, exc):
                    result = None
                else:
                    self._last_send_error = self.strings("send_exception").format(
                        name=type(exc).__name__, error=exc,
                    )
                    logger.error(
                        self.strings('log_run_1'),
                        tid, groups[i][0].id, lane.name, type(exc).__name__, exc,
                    )
                    result = False
            finally:
                state["in_flight"] -= 1
            if result is None:
                heapq.heappush(pending, i)
                wake.set()
                continue
            sent[i] = result
            if not result:
                failed.set()
            done[i].set()
            wake.set()

    async def _team_upload_turn(self, index, pending, done, failed, tid):
        while index and not done[index - 1].is_set():
            if failed.is_set() or (pending and pending[0] < index) or self._stopped(tid):
                return False
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(done[index - 1].wait(), 1)
        return not failed.is_set()

    async def _team_upload(self, team, messages, dest_id, no_author, no_captions, topic_id, tid):
        groups = self._group_messages(messages)
        pending = list(range(len(groups)))
        done = [asyncio.Event() for _ in groups]
        sent = [False] * len(groups)
        failed = asyncio.Event()
        state = {"in_flight": 0}
        wake = asyncio.Event()
        wake.set()
        await asyncio.gather(*(
            self._team_upload_worker(
                team, lane, groups, no_captions, topic_id, tid,
                pending, done, sent, failed, state, wake,
                lambda index: self._team_upload_turn(index, pending, done, failed, tid),
            )
            for lane in team.lanes if not lane.dead
        ))
        if self._stopped(tid):
            return False
        if failed.is_set():
            if tid in self.active_dumps:
                self.active_dumps[tid]["failed_id"] = groups[sent.index(False)][0].id
            return False
        left = [i for i in range(len(groups)) if not done[i].is_set()]
        if left:
            self._teams.pop(tid, None)
            logger.warning(self.strings('log_team_upload_1'), tid, len(left))
            rest = [m for i in left for m in groups[i]]
            return await self._raw_sender_unlocked(rest, dest_id, no_author, no_captions, topic_id, tid=tid)
        if sent and all(sent):
            self._mark_sent(tid)
            return True
        if not self._last_send_error:
            self._last_send_error = self.strings('team_upload_empty')
        return False

    async def _team_group(self, team, lane, grp, no_captions, topic_id, tid, turn):
        msgs, dl, sem = grp, self.client, team.dl_sem
        if not lane.main and lane.src is not None:
            try:
                fresh = await lane.cl.get_messages(lane.src, ids=[m.id for m in grp])
            except (ValueError, errors.RPCError):
                fresh = None
            if fresh and all(fresh) and [m.id for m in fresh] == [m.id for m in grp]:
                msgs, dl, sem = fresh, lane.cl, lane.sem
        tmp = os.path.join(self._bypass_tmp_dir(), "cc_{}_{}_{}".format(tid, grp[0].id, id(lane) % 10000))
        items, special, texts = [], [], []
        try:
            for message in msgs:
                media = getattr(message, "media", None)
                if not media or isinstance(media, types.MessageMediaWebPage):
                    texts.append(message)
                elif self._is_direct_media(message):
                    special.append(message)
                else:
                    got = await self._team_download(message, tmp, dl, sem, lane.max_mb, tid)
                    if got:
                        items.append((message, *got))
            if not self._album_files_ready(grp, (m for m, _, _ in items)):
                return False
            multi = await self._bp_prepare(lane.cl, lane.dest, items, no_captions) if items else None
            if not await turn():
                return None
            ok = await self._team_send_group_content(
                lane, items, special, texts, multi, no_captions, topic_id, tid,
            )
            if ok:
                lane.sent += len(grp)
            return ok
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    async def _team_download(self, m, tmp, dl, sem, max_mb, tid):
        sz = self._media_size(m)
        if sz and sz > max_mb * 1024 * 1024:
            self._last_send_error = self.strings('pool_media_too_large').format(id=m.id, limit=max_mb)
            logger.warning(self.strings('log_team_download_1'), tid, m.id, max_mb)
            return None
        if not self._has_free_disk(sz):
            self._last_send_error = self.strings('pool_disk_space_low').format(id=m.id)
            logger.warning(self.strings('log_team_download_2'), tid, m.id)
            return None
        folder = os.path.join(tmp, str(m.id))
        os.makedirs(folder, exist_ok=True)
        async with sem:
            for attempt in (1, 2):
                try:
                    path = await dl.download_media(m, file=folder + os.sep)
                    break
                except errors.FloodWaitError as e:
                    if attempt == 2:
                        raise
                    await self._flood_sleep(tid, e.seconds + self.config["flood_buffer"])
                except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as e:
                    logger.warning(self.strings('log_team_download_3'), tid, m.id, type(e).__name__, e)
                    return None
            if not path:
                return None
            thumb = None
            doc = getattr(m.media, "document", None)
            if doc is not None and getattr(doc, "thumbs", None):
                try:
                    thumb = await dl.download_media(m, thumb=-1, file=os.path.join(folder, "thumb.jpg"))
                except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError):
                    thumb = None
        return path, thumb

    async def _team_send_group_content(self, lane, items, special, texts, multi, no_captions, topic_id, tid):
        for message in special:
            try:
                await self._bypass_send_direct_media(message, lane.dest, topic_id, cl=lane.cl)
            except errors.FloodWaitError:
                raise
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as exc:
                logger.warning(
                    self.strings('log_team_group_1'),
                    tid, message.id, type(message.media).__name__, exc,
                )
                return False
        if multi:
            invert = any(bool(getattr(message, "invert_media", False)) for message, _, _ in items)
            await self._bp_send(
                lane.cl, lane.dest, multi,
                [message.id for message, _, _ in items],
                topic_id, invert,
            )
        elif not special:
            for message in texts:
                if not (message.message or "").strip():
                    continue
                await lane.cl.send_message(
                    lane.dest,
                    message.message,
                    formatting_entities=None if no_captions else message.entities,
                    reply_to=topic_id,
                    link_preview=isinstance(message.media, types.MessageMediaWebPage),
                    invert_media=bool(getattr(message, "invert_media", False)),
                )
        return bool(multi or special or any((message.message or "").strip() for message in texts))

    def _cad_overview(self):
        ram = ram_usage_mb()
        lines = [self.strings('cad_head').format(
            n=len(self.pool), limit=self._pool_limit(), ram=self.strings('pool_ram_mb').format(value=ram) if ram else self.strings('pool_ram_unknown'),
        )]
        for i, (uid, acc) in enumerate(self.pool.items(), 1):
            mark = '▲' if acc.get("error") else ('✓' if acc.get("on", True) else self.strings("icon_paused"))
            lines.append(self.strings("cad_account_line").format(mark=mark, number=i, name=html.escape(acc.get("name", uid)), phone=acc.get("phone", "")))
            if acc.get("error"):
                lines.append(self.strings("cad_account_error").format(error=html.escape(acc["error"][:150])))
        if not self.pool:
            lines.append(self.strings('cad_empty'))
        if self._pool_heroku_on():
            lines.append(self.strings('cad_heroku_line').format(n=len(self._heroku_clients())))
        now = time.time()
        for tid, team in self._teams.items():
            mode = self.strings('status_forward') if team.mode == "forward" else self.strings('status_download_upload')
            lines.append(self.strings("cad_team_line").format(tid=tid, mode=mode))
            for x in team.lanes:
                if x.dead:
                    state = self.strings('pool_lane_dead')
                elif x.until > now:
                    state = self.strings('pool_lane_flood').format(duration=self._format_duration(x.until - now))
                else:
                    state = self.strings('pool_lane_working')
                lines.append(self.strings('pool_lane_summary').format(
                    name=html.escape(x.name), sent=x.sent, state=state,
                ))
        lines.append(self.strings('cad_usage'))
        return "\n".join(lines)

    def _cad_pick(self, args):
        if not args:
            return None
        keys = list(self.pool)
        arg = args[0].lstrip("#")
        if arg.isdigit() and 1 <= int(arg) <= len(keys):
            return keys[int(arg) - 1]
        return arg if arg in self.pool else None

    async def _cad_toggle(self, message, sub, args):
        uid = self._cad_pick(args)
        if uid is None:
            return await utils.answer(message, self.strings('cad_no_such'))
        name = html.escape(self.pool[uid].get("name", uid))
        if sub == "del":
            cl = self._pool_live.pop(uid, None)
            if cl is None:
                cl = self._pool_new_client(SQLiteSession(os.path.join(self._pool_path(), uid)))
                try:
                    await cl.connect()
                except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError):
                    cl = None
            if cl is not None:
                try:
                    await cl.log_out()
                except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as e:
                    logger.debug(self.strings('log_cad_toggle_1'), uid, e)
                    await cl.disconnect()
            for ext in (".session", ".session-journal"):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(self._pool_path(), uid + ext))
            del self.pool[uid]
            self._save_pool()
            return await utils.answer(message, self.strings('cad_deleted').format(name=name))
        self.pool[uid]["on"] = sub == "on"
        if sub == "off":
            cl = self._pool_live.pop(uid, None)
            if cl is not None:
                await cl.disconnect()
        self._save_pool()
        state = self.strings("cad_state_on" if sub == "on" else "cad_state_off")
        await utils.answer(message, self.strings('ui__cad_toggle_1').format(name=name, state=state))

    async def _cad_check(self, message, args):
        target = None
        if args:
            target, _ = await self._resolve_arg(args[0])
            if not target:
                return await utils.answer(message, self.strings('err_ent'))
        msg = await utils.answer(message, self.strings('cad_checking'))
        clients = await self._pool_clients()
        if not clients:
            return await utils.answer(msg, self.strings('cad_empty'))
        rows = []
        for name, cl in clients:
            name = html.escape(name)
            try:
                tail = self.strings("premium_marker") if cl.heroku_me.premium else ""
                if target is None:
                    rows.append(self.strings('cad_name_ok').format(name=name, tail=tail))
                    continue
                peer = await self._lane_peer(cl, target)
                if peer is None:
                    rows.append(self.strings('cad_check_no_chat').format(name=name))
                elif not await self._lane_can_post(cl, peer):
                    rows.append(self.strings('cad_check_cannot_post').format(name=name))
                else:
                    rows.append(self.strings('cad_check_access').format(name=name, tail=tail))
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as e:
                rows.append(self.strings('cad_name_error').format(name=name, error=type(e).__name__))
        await utils.answer(msg, "\n".join(rows))

    async def _cad_join(self, message, args):
        if not args:
            return await utils.answer(message, self.strings('cad_join_usage'))
        msg = await utils.answer(message, self.strings('cad_checking'))
        clients = await self._pool_clients()
        if not clients:
            return await utils.answer(msg, self.strings('cad_empty'))
        rows = []
        for name, cl in clients:
            name = html.escape(name)
            try:
                ok = await self._lane_join(cl, args[0])
                rows.append(
                    self.strings('cad_name_ok').format(name=name, tail="")
                    if ok else self.strings('cad_join_requested').format(name=name)
                )
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as e:
                rows.append(self.strings('cad_name_error').format(name=name, error=type(e).__name__))
            await asyncio.sleep(1)
        await utils.answer(msg, "\n".join(rows))

    def _cad_markup(self, step, *args):
        text, prompt, handler = {
            "phone": ("cad_btn_phone", "cad_in_phone", self._cad_phone),
            "code": ("cad_btn_code", "cad_in_code", self._cad_code),
            "2fa": ("cad_btn_2fa", "cad_in_2fa", self._cad_2fa),
        }[step]
        return [[{"text": self.strings(text), "input": self.strings(prompt), "handler": handler, "args": args}]]

    async def _cad_phone(self, call, data):
        register_secret(data)
        phone = tl_utils.parse_phone(data or "")
        if not phone:
            return await self._inline_edit(call, self.strings('cad_bad_phone'), reply_markup=self._cad_markup("phone"))
        cl = self._pool_new_client(MemorySession())
        try:
            await cl.connect()
            await cl.send_code_request(phone)
        except errors.FloodWaitError as e:
            await cl.disconnect()
            return await self._inline_edit(call, self.strings('cad_flood').format(e.seconds))
        except errors.PhoneNumberInvalidError:
            await cl.disconnect()
            return await self._inline_edit(call, self.strings('cad_bad_phone'), reply_markup=self._cad_markup("phone"))
        await self._inline_edit(call, self.strings('cad_code_sent'), reply_markup=self._cad_markup("code", cl, phone))

    async def _cad_code(self, call, data, cl, phone):
        register_secret(data)
        try:
            await cl.sign_in(phone, code="".join(char for char in data if char.isdecimal()))
            cl.heroku_me = await cl.get_me()
        except errors.SessionPasswordNeededError:
            return await self._inline_edit(call, self.strings('cad_need_2fa'), reply_markup=self._cad_markup("2fa", cl, phone))
        except (errors.PhoneCodeInvalidError, errors.PhoneCodeEmptyError):
            return await self._inline_edit(call, self.strings('cad_bad_code'), reply_markup=self._cad_markup("code", cl, phone))
        except errors.PhoneCodeExpiredError:
            await cl.disconnect()
            return await self._inline_edit(call, self.strings('cad_code_expired'), reply_markup=self._cad_markup("phone"))
        except errors.FloodWaitError as e:
            await cl.disconnect()
            return await self._inline_edit(call, self.strings('cad_flood').format(e.seconds))
        await self._cad_finish(call, cl, phone)

    async def _cad_2fa(self, call, data, cl, phone):
        register_secret(data)
        try:
            await cl.sign_in(password=data or "")
            cl.heroku_me = await cl.get_me()
        except errors.PasswordHashInvalidError:
            return await self._inline_edit(call, self.strings('cad_bad_2fa'), reply_markup=self._cad_markup("2fa", cl, phone))
        except errors.FloodWaitError as e:
            await cl.disconnect()
            return await self._inline_edit(call, self.strings('cad_flood').format(e.seconds))
        await self._cad_finish(call, cl, phone)

    async def _cad_finish(self, call, cl, phone):
        me = cl.heroku_me
        if me.id == self.client.heroku_me.id:
            await cl.log_out()
            return await self._inline_edit(call, self.strings('cad_is_main'))
        uid = str(me.id)
        old = self._pool_live.pop(uid, None)
        if old is not None:
            await old.disconnect()
        session = SQLiteSession(os.path.join(self._pool_path(), uid))
        session.set_dc(cl.session.dc_id, cl.session.server_address, cl.session.port)
        session.auth_key = cl.session.auth_key
        session.save()
        session.close()
        await cl.disconnect()
        name = " ".join(x for x in (me.first_name, me.last_name) if x) or uid
        self.pool[uid] = {"name": name, "phone": "+{}***{}".format(phone[:3], phone[-2:]), "on": True}
        self._save_pool()
        await self._inline_edit(call, self.strings('cad_added').format(
            name=html.escape(name), n=len(self.pool), limit=self._pool_limit(),
        ))
    @staticmethod
    def _cc_is_plain_file(m):
        doc = getattr(m, "document", None)
        if not doc:
            return False
        for a in (getattr(doc, "attributes", None) or []):
            if isinstance(a, (types.DocumentAttributeVideo, types.DocumentAttributeAudio,
                              types.DocumentAttributeAnimated, types.DocumentAttributeSticker)):
                return False
        return True
    @staticmethod
    def _cc_post_has_comments(m):
        r = getattr(m, "replies", None)
        return bool(r is not None and getattr(r, "comments", False) and (getattr(r, "replies", 0) or 0) > 0)

    def _cc_mode_label(self, requested, mode):
        if not requested:
            return ""
        if mode == "thread":
            return self.strings('copy_comments_thread')
        if mode == "flat":
            return self.strings('copy_comments_flat')
        return self.strings('copy_comments_missing')

    def _cc_summary(self, ad):
        if not ad or not ad.get("comments_mode"):
            return ""
        sent = int(ad.get("comments_sent", 0) or 0)
        failed = int(ad.get("comments_failed", 0) or 0)
        out = self.strings('comment_files_summary').format(sent=sent)
        if failed:
            out += self.strings('comment_files_failed').format(failed=failed)
        return out

    def _cc_bump(self, tid, key, n=1):
        ad = self.active_dumps.get(tid) if tid else None
        if ad is not None:
            ad[key] = int(ad.get(key, 0) or 0) + n

    async def _wait_until_resumed(self, tid):
        ad = self.active_dumps.get(tid) if tid else None
        if ad is None:
            return True
        ev = ad.get("cancel")
        if ev is not None:
            await ev.wait()
        return ad.get("status") not in ("stopped", "error", "unloading")

    async def _cc_call(self, tid, factory):
        last = None
        for _ in range(5):
            wait = self._cc_flood_until - time.time()
            if wait > 0:
                await self._flood_sleep(tid, wait)
                if self._stopped(tid):
                    raise _CCStop()
            try:
                return await factory()
            except errors.FloodWaitError as e:
                last = e
                sec = int(e.seconds or 5)
                self._register_flood(tid, "bypass", sec)
                self._cc_flood_until = max(self._cc_flood_until, time.time() + sec + self.config["flood_buffer"])
        raise last

    def _cc_sink_put(self, src_ids, res):
        sink = self._cc_sink
        if sink is None or res is None:
            return
        try:
            lst = res if isinstance(res, (list, tuple)) else [res]
            for sid, r in zip(src_ids, lst):
                rid = getattr(r, "id", None)
                if rid is not None:
                    sink[sid] = rid
        except (TypeError, ValueError, AttributeError) as e:
            logger.debug(self.strings('log_cc_sink_put_1'), e)
    @staticmethod
    def _cc_collect_ids(sink, src_ids, rids, res):
        by_rid, news = {}, []
        for u in (getattr(res, "updates", None) or []):
            if isinstance(u, types.UpdateMessageID):
                by_rid[u.random_id] = u.id
            elif isinstance(u, (types.UpdateNewChannelMessage, types.UpdateNewMessage)):
                mid = getattr(getattr(u, "message", None), "id", None)
                if mid is not None:
                    news.append(mid)
        if rids and by_rid and all(r in by_rid for r in rids):
            for sid, rid in zip(src_ids, rids):
                sink[sid] = by_rid[rid]
        elif len(news) == len(src_ids):
            for sid, nid in zip(sorted(src_ids), sorted(news)):
                sink[sid] = nid

    async def _cc_linked_chat_id(self, entity):
        try:
            if not (isinstance(entity, Channel) and getattr(entity, "broadcast", False)):
                return 0
            full = await self.client(functions.channels.GetFullChannelRequest(entity))
            return int(getattr(full.full_chat, "linked_chat_id", 0) or 0)
        except (errors.RPCError, OSError, TypeError, ValueError, AttributeError) as e:
            logger.warning(self.strings('log_cc_linked_chat_id_1'),
                           getattr(entity, "title", entity), type(e).__name__, e)
            return 0

    async def _cc_detect_mode(self, src, dest, force_flat=False):
        src_linked = await self._cc_linked_chat_id(src)
        if not src_linked:
            return None
        dst_linked = 0 if force_flat else await self._cc_linked_chat_id(dest)
        logger.info(self.strings('log_cc_detect_mode_1'), src_linked, dst_linked or self.strings('log_empty_value'),
                    self.strings('log_flat_suffix') if force_flat else "")
        return "thread" if dst_linked else "flat"

    async def _cc_group_admins(self, gid):
        if gid in self._cc_admin_cache:
            return self._cc_admin_cache[gid]
        ids = set()
        try:
            async for u in self.client.iter_participants(gid, filter=types.ChannelParticipantsAdmins):
                if getattr(u, "id", None) is not None:
                    ids.add(int(u.id))
        except (errors.RPCError, OSError, TypeError, ValueError) as e:
            logger.warning(self.strings('log_cc_group_admins_1'),
                           gid, type(e).__name__, e)
        self._cc_admin_cache[gid] = ids
        return ids
    @staticmethod
    def _cc_is_root(c, post):
        fwd = getattr(c, "fwd_from", None)
        return fwd is not None and getattr(fwd, "channel_post", None) == post.id
    @staticmethod
    def _cc_has_file(c):
        media = getattr(c, "media", None)
        if isinstance(media, types.MessageMediaPhoto):
            return bool(getattr(c, "photo", None))
        if isinstance(media, types.MessageMediaDocument):
            return bool(getattr(c, "document", None)) and not getattr(c, "sticker", None)
        return False
    @staticmethod
    def _cc_is_image_file(c):
        doc = getattr(c, "document", None)
        if not doc or not ChatCopy._cc_is_plain_file(c):
            return False
        return (getattr(doc, "mime_type", "") or "").startswith("image/")
    @staticmethod
    def _cc_from_owner(c, post, admin_ids):
        if getattr(c, "out", False):
            return True
        sid = c.sender_id
        if sid is None:
            return True
        if sid in (post.chat_id, c.chat_id):
            return True
        return sid in admin_ids

    async def _cc_fetch_owner_files(self, post, tid):
        comments = None
        for _ in range(4):
            if not await self._wait_until_resumed(tid):
                return []
            try:
                comments = [c async for c in self.client.iter_messages(post.chat_id, reply_to=post.id)]
                break
            except errors.FloodWaitError as e:
                sec = int(e.seconds or 5)
                self._register_flood(tid, "bypass", sec)
                await self._flood_sleep(tid, sec + self.config["flood_buffer"])
            except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as e:
                logger.warning(self.strings('log_cc_fetch_owner_files_1'),
                               tid, post.id, type(e).__name__, e)
                return []
        if not comments:
            return []
        admin_ids = await self._cc_group_admins(comments[0].chat_id)
        files, foreign, nofile = [], 0, 0
        for c in comments:
            if isinstance(c, types.MessageService) or self._cc_is_root(c, post):
                continue
            if not self._cc_has_file(c):
                nofile += 1
                continue
            if self._cc_from_owner(c, post, admin_ids) or self._cc_is_image_file(c):
                files.append(c)
            else:
                foreign += 1
                if foreign <= 3:
                    logger.info(self.strings('log_cc_fetch_owner_files_2'),
                                tid, c.id, c.sender_id, getattr(c, "out", None), len(admin_ids))
        files.sort(key=lambda x: x.id)
        logger.info(self.strings('log_cc_fetch_owner_files_3'),
                    tid, post.id, len(comments), len(files), foreign, nofile)
        return files

    async def _cc_unit_files(self, unit, tid):
        files, seen = [], set()
        for m in unit:
            if not self._cc_post_has_comments(m):
                continue
            for c in await self._cc_fetch_owner_files(m, tid):
                key = (c.chat_id, c.id)
                if key not in seen:
                    seen.add(key)
                    files.append(c)
        files.sort(key=lambda x: x.id)
        return files

    async def _cc_files_flat(self, files, src_post, dest_id, no_author, no_captions, topic_id, status_msg, tid,
                             on_sent=None):
        if src_post.chat_id in self._restricted_srcs:
            self._restricted_srcs.add(files[0].chat_id)
        if files[0].chat_id in self._restricted_srcs:
            batches = self._group_messages(files)
        else:
            batches = _ready_batches(list(files), self._get_effective_batch_size(),
                                     error_template=self.strings('album_split_failed'), finish=True)
        sent = 0
        for batch in batches:
            if not await self._wait_until_resumed(tid):
                break
            ok = await self._raw_sender(batch, dest_id, no_author, no_captions, topic_id, status_msg, tid)
            if not ok and tid in self.active_dumps and await self._wait_until_resumed(tid):
                await asyncio.sleep(3)
                ok = await self._raw_sender(batch, dest_id, no_author, no_captions, topic_id, status_msg, tid)
            if ok:
                sent += len(batch)
                if on_sent is not None:
                    on_sent(batch)
            else:
                logger.warning(self.strings('log_cc_files_flat_1'), tid, src_post.id,
                               self._last_send_error or self.strings('send_failure_reason_unknown_short'))
        self._cc_bump(tid, "comments_sent", sent)
        self._cc_bump(tid, "comments_failed", len(files) - sent)
        return sent == len(files)

    async def _cc_pace(self, t0):
        left = min(int(self.config["delay"]), cc_unit_pace) - (time.monotonic() - t0)
        if left > 0:
            await asyncio.sleep(left)

    async def _cc_send_units(self, mode, msgs, dest_id, no_author, no_captions, topic_id, status_msg, tid, track=False):
        units = self._group_messages(msgs)
        job = self.active_dumps.get(tid, {}).get("job") if track else None
        if mode == "thread":
            return await self._cc_run_thread(units, dest_id, no_author, no_captions, topic_id, status_msg, tid, job)
        for i, unit in enumerate(units):
            if not await self._wait_until_resumed(tid):
                return False
            t0 = time.monotonic()
            if not await self._raw_sender(unit, dest_id, no_author, no_captions, topic_id, status_msg, tid):
                return False
            if any(self._cc_post_has_comments(m) for m in unit):
                files = await self._cc_unit_files(unit, tid)
                if files:
                    await self._cc_files_flat(files, unit[0], dest_id, no_author, no_captions, topic_id, status_msg, tid)
            if job is not None:
                self._save_progress(job, unit[-1].id, job.task["current"] + len(unit))
            if i + 1 < len(units):
                await self._cc_pace(t0)
        return True

    def _cc_advance_thread_progress(self, index, units, finished, state, job):
        finished.add(index)
        first = state["next"]
        while state["next"] in finished:
            finished.remove(state["next"])
            state["next"] += 1
        if job is not None and state["next"] > first:
            confirmed = units[first:state["next"]]
            self._save_progress(job, confirmed[-1][-1].id, job.task["current"] + sum(map(len, confirmed)))

    async def _cc_thread_worker(self, q, units, dest_id, no_author, no_captions, topic_id, status_msg, tid,
                                finished, state, job):
        while True:
            item = await q.get()
            try:
                if item is None:
                    return
                index, unit, idmap = item
                try:
                    await self._cc_send_thread(
                        unit, idmap, dest_id, no_captions, tid,
                        fallback=lambda rest, _u=unit: self._cc_files_flat(
                            rest, _u[0], dest_id, no_author, no_captions, topic_id, status_msg, tid))
                except _CCStop:
                    continue
                except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError):
                    logger.exception(self.strings('log_worker_3'), tid, unit[0].id)
                self._cc_advance_thread_progress(index, units, finished, state, job)
            finally:
                q.task_done()

    async def _cc_run_thread(self, units, dest_id, no_author, no_captions, topic_id, status_msg, tid, job):
        q = asyncio.Queue(maxsize=cc_queue_max)
        finished, state = set(), {"next": 0}
        workers = [self.create_task(self._cc_thread_worker(
            q, units, dest_id, no_author, no_captions, topic_id, status_msg, tid, finished, state, job))
            for _ in range(cc_workers)]
        ok = True
        try:
            for i, unit in enumerate(units):
                if not await self._wait_until_resumed(tid):
                    ok = False
                    break
                t0 = time.monotonic()
                idmap = {}
                if not await self._raw_sender(unit, dest_id, no_author, no_captions, topic_id, status_msg, tid,
                                              idmap_out=idmap):
                    ok = False
                    break
                if any(self._cc_post_has_comments(m) for m in unit):
                    logger.info(self.strings('log_cc_run_thread_1'), tid, [m.id for m in unit],
                                [idmap.get(m.id) for m in unit])
                    await q.put((i, unit, idmap))
                else:
                    self._cc_advance_thread_progress(i, units, finished, state, job)
                if i + 1 < len(units):
                    await self._cc_pace(t0)
        finally:
            for _ in workers:
                await q.put(None)
            await asyncio.gather(*workers, return_exceptions=True)
        return ok

    async def _cc_send_thread(self, msgs, idmap, dest_id, no_captions, tid, fallback=None):
        for unit in self._group_messages(msgs):
            if not any(self._cc_post_has_comments(m) for m in unit):
                continue
            if not await self._wait_until_resumed(tid):
                return
            files = await self._cc_unit_files(unit, tid)
            if not files:
                continue
            prio = [idmap[m.id] for m in unit if self._cc_post_has_comments(m) and m.id in idmap]
            rest = [idmap[m.id] for m in unit if m.id in idmap and idmap[m.id] not in prio]
            targets = prio + rest
            unsent = list(files)
            if targets:
                try:
                    unsent = await self._cc_post_to_thread(dest_id, targets, files, no_captions, tid, unit[0].id)
                except _CCStop:
                    return
            else:
                logger.warning(self.strings('log_cc_send_thread_1'), tid, unit[0].id)
            if unsent:
                if fallback is not None:
                    logger.warning(self.strings('log_cc_send_thread_2'),
                                   tid, unit[0].id, len(unsent))
                    await fallback(unsent)
                else:
                    self._cc_bump(tid, "comments_failed", len(unsent))

    async def _cc_post_to_thread(self, dest_id, targets, files, no_captions, tid, src_post_id, on_sent=None):
        found = await self._cc_resolve_thread(dest_id, targets, tid)
        if not found:
            return list(files)
        tgt, dpeer, dmsg = found
        logger.info(self.strings('log_cc_post_to_thread_1'),
                    tid, src_post_id, tgt, dmsg, len(files))
        sent = failed = 0
        fus = self._group_messages(files)
        for k, fu in enumerate(fus):
            if not await self._wait_until_resumed(tid):
                break
            async with self._send_lock:
                ok = await self._cc_send_files(dpeer, dmsg, fu, no_captions, tid)
            if ok:
                sent += len(fu)
                if on_sent is not None:
                    on_sent(fu)
            else:
                failed += len(fu)
            if k + 1 < len(fus):
                await asyncio.sleep(cc_file_gap)
        self._cc_bump(tid, "comments_sent", sent)
        self._cc_bump(tid, "comments_failed", failed)
        logger.info(self.strings('log_cc_post_to_thread_2'), tid, src_post_id, tgt, sent,
                    self.strings('comments_failed_suffix').format(count=failed) if failed else "")
        return []

    async def _cc_resolve_thread(self, dest_id, targets, tid):
        dest_peer = await self.client.get_input_entity(dest_id)
        last = None
        for attempt in range(cc_root_tries):
            for tgt in targets:
                try:
                    r = await self._cc_call(tid, lambda t=tgt: self.client(
                        functions.messages.GetDiscussionMessageRequest(peer=dest_peer, msg_id=t)))
                    if not r.messages:
                        raise ValueError(self.strings('discussion_group_missing'))
                    m = r.messages[0]
                    gid = getattr(getattr(m, "peer_id", None), "channel_id", None)
                    chat = next((c for c in r.chats if getattr(c, "id", None) == gid), None)
                    if chat is None:
                        raise ValueError(self.strings('discussion_group_missing'))
                    return tgt, tl_utils.get_input_peer(chat), m.id
                except _CCStop:
                    raise
                except (errors.ChannelInvalidError, errors.ChannelPrivateError,
                        errors.ChatWriteForbiddenError, errors.ChatAdminRequiredError) as e:
                    last = e
                    break
                except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as e:
                    last = e
            else:
                if attempt + 1 < cc_root_tries:
                    await asyncio.sleep(cc_root_pause)
                continue
            break
        logger.warning(self.strings('log_cc_resolve_thread_1'),
                       tid, targets, type(last).__name__, last)
        return None

    async def _cc_download_comment_files(self, funit, tid):
        paths, got = [], []
        for message in funit:
            size = self._media_size(message)
            limit = self._bypass_max_mb()
            if size and size > limit * 1024 * 1024:
                logger.warning(self.strings('log_cc_send_files_2'), tid, message.id, limit)
                continue
            if not self._has_free_disk(size):
                logger.warning(self.strings('log_cc_send_files_3'), tid, message.id)
                continue
            path = await self.client.download_media(
                message,
                file=os.path.join(self._bypass_tmp_dir(), "cc_{}_c{}".format(tid, message.id)),
            )
            if path:
                paths.append(path)
                got.append(message)
        return paths, got

    async def _cc_send_files(self, peer, reply_to, funit, no_captions, tid):
        single = len(funit) == 1
        caps = ["" if no_captions else (getattr(m, "message", "") or "") for m in funit]
        ents = None if (no_captions or not single) else getattr(funit[0], "entities", None)
        media = [m.media for m in funit]
        try:
            await self._cc_call(tid, lambda: self.client.send_file(
                peer, media[0] if single else media,
                caption=caps[0] if single else caps,
                formatting_entities=ents, reply_to=reply_to))
            return True
        except _CCStop:
            raise
        except (errors.FloodWaitError, OSError) as e:
            self._last_send_error = self.strings('comment_send_failed').format(error=type(e).__name__, detail=e)
            logger.exception(self.strings('log_cc_send_files_4'), tid)
            return False
        except (errors.RPCError, ValueError, TypeError, AttributeError, RuntimeError) as e:
            logger.info(self.strings('log_cc_send_files_1'), tid, type(e).__name__, e)
        paths = []
        try:
            paths, got = await self._cc_download_comment_files(funit, tid)
            if not got or not self._album_files_ready(funit, got):
                return False
            kw = self._bypass_attrs(got[0]) if len(got) == 1 else {}
            if all(self._cc_is_plain_file(m) for m in got):
                kw["force_document"] = True
            gcaps = ["" if no_captions else (getattr(m, "message", "") or "") for m in got]
            gents = None if (no_captions or len(got) != 1) else getattr(got[0], "entities", None)
            await self._cc_call(tid, lambda: self.client.send_file(
                peer, paths[0] if len(paths) == 1 else paths,
                caption=gcaps[0] if len(got) == 1 else gcaps,
                formatting_entities=gents, reply_to=reply_to, **kw))
            return True
        except _CCStop:
            raise
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, AttributeError, RuntimeError) as e:
            self._last_send_error = self.strings('comment_send_failed').format(
                error=type(e).__name__, detail=e,
            )
            logger.exception(self.strings('log_cc_send_files_4'), tid)
            return False
        finally:
            for p in paths:
                try:
                    if p:
                        await asyncio.to_thread(os.remove, p)
                except FileNotFoundError:
                    continue
                except OSError:
                    logger.debug(self.strings('log_cleanup_temp_file'), p)

    async def _cc_watch_send_units(self, mode, msgs, dest_id, no_author, no_captions, topic_id, watch):
        cid, cfg = watch
        _tid = "watch:{}".format(cid)
        units = self._group_messages(msgs)
        for i, unit in enumerate(units):
            if self.watchlist.get(cid) is not cfg or getattr(self, "_unloading", False):
                return False
            pending = self._cc_watch_pending.get("{}:{}".format(cid, unit[0].id))
            if pending and pending.get("dest_id") == dest_id:
                continue
            t0 = time.monotonic()
            idmap = {}
            if not await self._raw_sender(unit, dest_id, no_author, no_captions, topic_id,
                                          None, _tid, idmap_out=idmap if mode == "thread" else None):
                return False
            if self.watchlist.get(cid) is not cfg or cfg.get("dest") != dest_id:
                return False
            base_ts = time.time()
            pkey = "{}:{}".format(cid, unit[0].id)
            self._cc_watch_pending[pkey] = {
                "cid": cid,
                "src_ids": [m.id for m in unit],
                "idmap": {str(k): v for k, v in idmap.items()},
                "dest_id": dest_id,
                "no_author": no_author,
                "no_captions": no_captions,
                "topic_id": topic_id,
                "mode": mode,
                "base_ts": base_ts,
                "next_idx": 0,
            }
            self._save_watch_pending()
            self._spawn_watch_comment_task(cid, dict(cfg), unit, idmap, dest_id, no_author, no_captions, topic_id, mode, base_ts, 0, pkey)
            if i + 1 < len(units):
                await self._cc_pace(t0)
        return True

    def _save_watch_pending(self):
        self.set("cc_watch_pending", self._cc_watch_pending)

    def _spawn_watch_comment_task(self, cid, cfg, unit, idmap, dest_id, no_author, no_captions, topic_id, mode, base_ts, start_idx, pkey):
        tasks = self._cc_watch_tasks.setdefault(cid, {})
        if pkey in tasks and not tasks[pkey].done():
            return
        task = self.create_task(self._cc_watch_comments_later(
            cid, cfg, unit, idmap, dest_id, no_author, no_captions, topic_id, mode, base_ts, start_idx, pkey
        ))
        tasks[pkey] = task

        def _watch_task_done(t):
            if tasks.get(pkey) is t:
                del tasks[pkey]
            if not tasks and self._cc_watch_tasks.get(cid) is tasks:
                del self._cc_watch_tasks[cid]

        task.add_done_callback(_watch_task_done)

    async def _resume_watch_comment_job(self, pkey, job, now):
        cid = job.get("cid")
        task = self._cc_watch_tasks.get(cid, {}).get(pkey)
        if self._cc_watch_pending.get(pkey) is not job or (task is not None and not task.done()):
            return False
        cfg = self.watchlist.get(cid)
        if not cfg or cfg.get("dest") != job.get("dest_id"):
            self._cc_watch_pending.pop(pkey, None)
            return True
        base_ts = float(job.get("base_ts", 0) or 0)
        idx = int(job.get("next_idx", 0) or 0)
        deadline = max(base_ts + cc_watch_c_delays[-1], job.get("updated", 0))
        if idx >= len(cc_watch_c_delays) or now > deadline + cc_watch_c_grace:
            self._cc_watch_pending.pop(pkey, None)
            return True
        try:
            src_ids = job.get("src_ids") or []
            raw = await self._cc_call("watch:{}".format(cid), lambda: self.client.get_messages(int(cid), ids=src_ids))
            unit = [message for message in (raw if isinstance(raw, list) else [raw]) if message]
        except (errors.RPCError, OSError) as error:
            logger.debug(self.strings('log_resume_watch_comments_1'), cid, pkey, error)
            return None
        except (TypeError, ValueError) as error:
            logger.warning(self.strings('log_resume_watch_comments_1'), cid, pkey, error)
            unit = []
        if self._cc_watch_pending.get(pkey) is not job or self._unloading:
            return False
        if not unit:
            self._cc_watch_pending.pop(pkey, None)
            return True
        idmap = {int(key): value for key, value in (job.get("idmap") or {}).items()}
        self._spawn_watch_comment_task(
            cid, dict(cfg), unit, idmap, job["dest_id"], job.get("no_author", False),
            job.get("no_captions", False), job.get("topic_id"), job.get("mode", "flat"),
            base_ts, idx, pkey,
        )
        return False
    @_worker_task
    async def _resume_watch_comments(self):
        await asyncio.sleep(10)
        if not self._cc_watch_pending or getattr(self, "_unloading", False):
            return
        pending = list(self._cc_watch_pending.items())
        while pending and not self._unloading:
            retry = []
            dirty = False
            for pkey, job in pending:
                removed = await self._resume_watch_comment_job(pkey, job, time.time())
                if removed is None:
                    retry.append((pkey, job))
                elif removed:
                    dirty = True
            if dirty:
                self._save_watch_pending()
            pending = retry
            if pending:
                await asyncio.sleep(30)

    async def _cc_watch_fetch_files(self, unit, tid):
        files, seen = [], set()
        for m in unit:
            try:
                got = await self._cc_fetch_owner_files(m, tid)
            except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as e:
                logger.warning(self.strings('log_cc_watch_fetch_files_1'),
                               tid, m.id, type(e).__name__, e)
                continue
            for c in got:
                key = (c.chat_id, c.id)
                if key not in seen:
                    seen.add(key)
                    files.append(c)
        files.sort(key=lambda x: x.id)
        return files

    async def _cc_send_delayed_comments(self, fresh, unit, idmap, mode, src_post, dest_id,
                                        no_author, no_captions, topic_id, tid, on_sent):
        if mode != "thread":
            return await self._cc_files_flat(
                fresh, src_post, dest_id, no_author, no_captions, topic_id, None, tid, on_sent,
            )
        targets = [idmap[message.id] for message in unit if message.id in idmap]
        unsent = fresh
        if targets:
            try:
                unsent = await self._cc_post_to_thread(
                    dest_id, targets, fresh, no_captions, tid, src_post.id, on_sent,
                )
            except (errors.RPCError, OSError, ValueError, TypeError):
                logger.exception(self.strings('log_cc_watch_comments_later_1'), tid, src_post.id)
                return
        else:
            logger.warning(self.strings('log_cc_watch_comments_later_2'), tid, src_post.id)
        if unsent:
            await self._cc_files_flat(
                unsent, src_post, dest_id, no_author, no_captions, topic_id, None, tid, on_sent,
            )

    async def _cc_watch_comments_later(self, cid, cfg, unit, idmap, dest_id,
                                       no_author, no_captions, topic_id, mode,
                                       base_ts=None, start_idx=0, pkey=None):
        src_post = unit[0]
        _tid = "watch:{}".format(cid)
        base_ts = base_ts or time.time()
        job = self._cc_watch_pending.get(pkey)
        if pkey and job is None:
            return
        post_id = job["src_ids"][0] if job else src_post.id
        done_posts = self._cc_watch_done.setdefault(cid, {})
        seen = set(done_posts.get(str(post_id), []))

        def remember(group):
            post_done = done_posts.setdefault(str(post_id), [])
            for comment in group:
                if comment.id not in seen:
                    seen.add(comment.id)
                    post_done.append(comment.id)
            self.set("cc_watch_done", self._cc_watch_done)
            now = time.time()
            if job and now - job.get("updated", base_ts) >= 60:
                job["updated"] = now
                self._save_watch_pending()

        for idx in range(start_idx, len(cc_watch_c_delays)):
            attempt = idx + 1
            wait = (base_ts + cc_watch_c_delays[idx]) - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            cur = self.watchlist.get(cid)
            if self._unloading or (pkey and self._cc_watch_pending.get(pkey) is not job):
                return
            if not cur or cur.get("dest") != cfg.get("dest"):
                break
            fresh = [c for c in await self._cc_watch_fetch_files(unit, _tid) if c.id not in seen]
            if self._unloading or (pkey and self._cc_watch_pending.get(pkey) is not job):
                return
            if fresh:
                before = len(seen)
                await self._cc_send_delayed_comments(
                    fresh, unit, idmap, mode, src_post, dest_id,
                    no_author, no_captions, topic_id, _tid, remember,
                )
                logger.info(self.strings('log_cc_watch_comments_later_3'),
                            _tid, post_id, attempt, len(seen) - before)
                del fresh
            if job and idx + 1 < len(cc_watch_c_delays):
                job["next_idx"] = idx + 1
                self._save_watch_pending()
        if job and self._cc_watch_pending.get(pkey) is job:
            del self._cc_watch_pending[pkey]
            self._save_watch_pending()
        self._cc_watch_done_prune(cid)

    def _cc_watch_done_prune(self, cid):
        posts = self._cc_watch_done.get(cid)
        if posts and len(posts) > cc_watch_c_keep_posts:
            finished = [key for key in posts if "{}:{}".format(cid, key) not in self._cc_watch_pending]
            if len(finished) > cc_watch_c_keep_posts:
                for key in finished[:-cc_watch_c_keep_posts]:
                    del posts[key]
                self.set("cc_watch_done", self._cc_watch_done)

    def _tz(self):
        offset = self.config.get("timezone_offset", 3)
        try:
            offset = int(offset)
        except (TypeError, ValueError):
            offset = 3
        offset = max(-12, min(14, offset))
        sign = "+" if offset >= 0 else "-"
        name = "msk" if offset == 3 else "UTC{}{:02d}:00".format(sign, abs(offset))
        return timezone(timedelta(hours=offset), name=name)

    def _now(self):
        return datetime.now(self._tz())

    def _time_from_ts(self, timestamp):
        return datetime.fromtimestamp(timestamp, self._tz())

    def _format_clock(self, value=None):
        if value is None:
            value = self._now()
        if isinstance(value, (int, float)):
            value = self._time_from_ts(value)
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=msk).astimezone(self._tz())
            else:
                value = value.astimezone(self._tz())
            return value.strftime("%H:%M:%S")
        return str(value)

    async def _delete_input(self, message):
        try:
            await message.delete()
        except (TimeoutError, errors.RPCError, OSError, AttributeError) as exc:
            logger.debug(self.strings('log_delete_input_1'), type(exc).__name__)

    async def _answer_callback(self, call):
        try:
            await call.answer()
        except (errors.RPCError, TimeoutError, OSError, AttributeError) as exc:
            logger.debug(self.strings('log_answer_callback_1'), type(exc).__name__)

    async def _inline_edit(self, call, text, **kwargs):
        try:
            return await call.edit(text, **kwargs)
        except (errors.RPCError, TimeoutError, OSError, AttributeError) as e:
            err_name = type(e).__name__.lower()
            err_text = str(e).lower()
            if "notmodified" in err_name or "not modified" in err_text:
                if hasattr(call, "answer"):
                    await self._answer_callback(call)
                return True
            raise

    def _is_command_text(self, text):
        return bool(text) and text.startswith(tuple(self.get_prefixes()))

    async def _inline_form(self, text, message, **kwargs):
        try:
            return await self.inline.form(text=text, message=message, **kwargs)
        except (errors.RPCError, TimeoutError, OSError, AttributeError, TypeError, ValueError) as e:
            logger.debug(self.strings('log_inline_form_1'), type(e).__name__, e)
            return False
    @staticmethod
    def _short_title(text, limit=48):
        s = str(text or "").strip()
        if len(s) <= limit:
            return s
        return s[:limit - 1].rstrip(" ([{-") + "…"
    @staticmethod
    def _looks_like_id(val):
        if val is None:
            return True
        s = str(val).strip()
        return not s or s in ("?", "Unknown") or s.lstrip("-").isdigit()

    async def _resolve_chat_title(self, raw_id):
        if raw_id is None:
            return None
        try:
            key = int(raw_id) if str(raw_id).lstrip("-").isdigit() else raw_id
            ent = await self.client.get_entity(key)
            if ent:
                name = self._entity_name(ent)
                if name and not self._looks_like_id(name):
                    return name
        except (errors.RPCError, OSError, ValueError, TypeError):
            return None
        return None

    def _peer_to_chat_id(self, peer):
        return tl_utils.get_peer_id(peer) if peer is not None else 0

    def _chat_id_variants(self, cid):
        if cid in (None, "", 0, "0"):
            return []
        try:
            marked_id = int(cid)
        except (TypeError, ValueError):
            return [str(cid)]
        raw_id, peer_type = tl_utils.resolve_id(marked_id)
        variants = [marked_id, raw_id]
        if peer_type is types.PeerChannel:
            variants.append(tl_utils.get_peer_id(types.PeerChat(raw_id)))
        elif marked_id > 0:
            variants.append(tl_utils.get_peer_id(types.PeerChannel(raw_id)))
        return list(dict.fromkeys(str(value) for value in variants))

    def _wizard_state_for_message(self, message):
        for key in self._chat_id_variants(message.chat_id):
            if state := self._wizard_state.get(key):
                return key, state
        return None, None

    async def _edit_wizard_panel(self, ws, text, reply_markup):
        call = ws.get("call")
        if not call:
            return False
        try:
            await self._inline_edit(call, text, reply_markup=reply_markup)
            return True
        except (errors.RPCError, TimeoutError, OSError, AttributeError) as e:
            logger.debug(self.strings('log_edit_wizard_panel_1'), e)
            return False
    @staticmethod
    def _as_int(value, default=0):
        try:
            return int(value) if value else default
        except (TypeError, ValueError):
            return default

    def _chat_id_candidate(self, *values):
        for value in values:
            if value is None or isinstance(value, type):
                continue
            if isinstance(value, int) and value:
                return value
            if isinstance(value, str):
                cid = self._as_int(value)
                if cid:
                    return cid
            with contextlib.suppress(TypeError, ValueError):
                cid = self._peer_to_chat_id(value)
                if cid:
                    return cid
        return 0

    def _call_chat_id(self, call):
        cid = self._chat_id_candidate(getattr(call, "chat_id", 0))
        if cid:
            return cid
        cid = self._chat_id_candidate(
            getattr(call, "peer", None),
            getattr(call, "peer_id", None),
        )
        if cid:
            return cid
        msg = getattr(call, "message", None)
        if msg:
            chat = getattr(msg, "chat", None)
            cid = self._chat_id_candidate(
                getattr(msg, "chat_id", 0),
                getattr(chat, "id", 0) if chat else 0,
                getattr(msg, "peer_id", None),
            )
            if cid:
                return cid
        ou = getattr(call, "original_update", None)
        if ou:
            cid = self._chat_id_candidate(
                getattr(ou, "chat_id", 0),
                getattr(ou, "peer", None),
                getattr(ou, "peer_id", None),
            )
            if cid:
                return cid
        q = getattr(call, "query", None)
        if q:
            qm = getattr(q, "message", None)
            qc = getattr(qm, "chat", None) if qm else None
            cid = self._chat_id_candidate(
                getattr(qc, "id", 0) if qc else 0,
                getattr(q, "chat_id", 0),
                getattr(q, "peer", None),
                getattr(q, "peer_id", None),
            )
            if cid:
                return cid
        uid = getattr(call, "unit_id", None)
        units = getattr(getattr(self, "inline", None), "_units", None)
        if uid and isinstance(units, dict) and uid in units:
            u = units[uid]
            cid = self._chat_id_candidate(u.get("chat"), u.get("chat_id"))
            if cid:
                return cid
        return self._last_panel_cid or 0

    def _cchelp_pages(self):
        header = self.strings('help_header') + "\n\n"
        return header + self.strings('help_page_1'), header + self.strings('help_page_2')

    def _cchelp_view(self, page=0):
        pages = self._cchelp_pages()
        total = len(pages)
        page = max(0, min(int(page), total - 1))
        nav_row = []
        if page > 0:
            nav_row.append({"text": self.strings('btn_page_prev'), "data": "cchelp:pg:{}".format(page - 1)})
        nav_row.append({"text": self.strings('btn_page_number').format(current=page + 1, total=total), "data": "cchelp:noop"})
        if page < total - 1:
            nav_row.append({"text": self.strings('btn_page_next'), "data": "cchelp:pg:{}".format(page + 1)})
        btns = [nav_row]
        if cc_help_telegraph_url:
            btns.append([{"text": self.strings('btn_help_page'), "url": cc_help_telegraph_url}])
        btns.append([{"text": self.strings('btn_close'), "data": "cchelp:close"}])
        return pages[page], btns

    def _cchelp_extract_ids(self, obj, fallback_cid=0):
        imid = getattr(obj, "inline_message_id", None)
        cid = getattr(obj, "chat_id", None)
        mid = getattr(obj, "message_id", None)
        if not mid:
            msg_obj = getattr(obj, "message", None)
            if msg_obj is not None:
                mid = getattr(msg_obj, "id", None) or getattr(msg_obj, "message_id", None)
                if not cid:
                    cid = getattr(msg_obj, "chat_id", None) or getattr(getattr(msg_obj, "chat", None), "id", None)
        if not imid:
            q = getattr(obj, "query", None) or getattr(obj, "original_update", None)
            if q is not None:
                imid = getattr(q, "inline_message_id", None)
                if not mid:
                    mid = getattr(q, "msg_id", None) or getattr(getattr(q, "message", None), "id", None)
        uid = getattr(obj, "unit_id", None)
        units = getattr(getattr(self, "inline", None), "_units", None)
        unit = None
        if isinstance(units, dict):
            if uid and uid in units:
                unit = units[uid]
            elif imid:
                for u in units.values():
                    if isinstance(u, dict) and u.get("inline_message_id") == imid:
                        unit = u
                        break
        if isinstance(unit, dict):
            if not imid:
                imid = unit.get("inline_message_id")
            if not cid:
                cid = unit.get("chat") or unit.get("chat_id")
            if not mid:
                um = unit.get("message")
                mid = unit.get("message_id") or (getattr(um, "id", None) if um is not None else None)
        if not cid and fallback_cid:
            cid = fallback_cid
        cid = self._as_int(cid)
        mid = self._as_int(mid)
        return (str(imid) if imid else None), cid, mid

    def _cchelp_remember(self, form_obj, fallback_cid=0):
        imid, cid, mid = self._cchelp_extract_ids(form_obj, fallback_cid=fallback_cid)
        if imid and cid and mid:
            self._cchelp_msgs[imid] = [cid, mid]
            if len(self._cchelp_msgs) > 30:
                for k in list(self._cchelp_msgs.keys())[:-30]:
                    self._cchelp_msgs.pop(k, None)
            self._save_help_messages()

    def _save_help_messages(self):
        try:
            self.set("cchelp_msgs", self._cchelp_msgs)
        except (OSError, TypeError, ValueError, RuntimeError):
            logger.warning(self.strings('log_save_help_messages_1'), exc_info=True)

    def _panel_active_text(self):
        active_text = self.strings('copy_value_no')
        last_flood = self.strings('unknown')
        if self.current_dump_task and self.current_dump_task in self.active_dumps:
            task = self.active_dumps[self.current_dump_task]
            name = html.escape(task.get('name', self.strings('unknown')))
            count = task.get('current', 0)
            total = task.get('total_estimated', 0)
            status = task.get('status', 'unknown')
            start_ts = task.get('start_time', time.time())
            elapsed = time.time() - start_ts
            if status == 'running':
                speed = task.get('current_speed', 0)
                progress = round((count / total * 100), 1) if total > 0 else 0
                eta = self._calculate_eta(count, total, speed)
                elapsed_str = self._format_duration(elapsed)
                start_dt = self._time_from_ts(start_ts)
                start_time = self._format_clock(start_dt)
                end_time = self._calculate_end_time(self._now(), max(0, total - count), speed)
                active_text = self.strings('panel_task_running').format(
                    name=name,
                    count=count,
                    total=total,
                    speed=round(speed, 1),
                    progress=progress,
                    elapsed=elapsed_str,
                    eta=eta,
                    start_time=start_time,
                    end_time=end_time
                )
            elif status == 'paused':
                current_fw = task.get('current_flood_wait', 0)
                fw_str = ("{}m {}s".format(current_fw // 60, current_fw % 60)
                       if current_fw >= 60 else "{}s".format(current_fw))
                resume_at = task.get('flood_wait_until', 0)
                resume_time = self._format_clock(resume_at) if resume_at else self.strings('manual_resume')
                active_text = self.strings('panel_task_paused').format(
                    name=name,
                    flood_time=fw_str,
                    count=count,
                    total=total,
                    speed=round(task.get('current_speed', 0), 1),
                    resume_time=resume_time
                )
            else:
                active_text = self.strings('panel_task_status').format(name=name, status=status)
        elif self.last_flood_info.get("time"):
            last_flood = self.last_flood_info["time"]
        return active_text, last_flood

    def _panel_buttons(self, cid):
        return [
            [{"text": self.strings('btn_tasks'), "callback": self._panel_tasks}, {"text": self.strings('btn_watch'), "callback": self._panel_watching, "args": [cid]}],
            [{"text": self.strings('btn_profiles'), "callback": self._panel_profiles, "args": [cid]}],
            [{"text": self.strings('btn_settings'), "callback": self._panel_settings}, {"text": self.strings('btn_stats'), "callback": self._panel_stats}],
            [{"text": self.strings('btn_close'), "action": "close"}],
        ]

    async def _show_main_panel(self, message, edit=False):
        active_text, last_flood = self._panel_active_text()
        text = self.strings('panel_summary').format(
            queue_len=len([t for t in self.task_queue if t['status'] == 'queued']),
            active=active_text,
            watching_count=len(self.watchlist),
            last_flood=last_flood
        )
        waiting = sum(t.get("status") == "paused" and t.get("tid") not in self.active_dumps
                      for t in self.task_queue)
        failed_watches = sum(
            1 for cfg in self.watchlist.values()
            if cfg.get("paused") and cfg.get("retry_from_id") and not cfg.get("paused_by_user")
        )
        if waiting:
            text += self.strings('panel_waiting_count').format(count=waiting)
        if failed_watches:
            text += self.strings('panel_failed_watch_count').format(count=failed_watches)
        queue_size = self.queue.qsize()
        if queue_size > 0:
            text += self.strings('panel_watcher_queue_count').format(count=queue_size)
        text += self.strings('panel_profiles_count').format(count=len(self.profiles))
        pm_cid = getattr(message, "chat_id", 0) or 0
        if not pm_cid:
            pm_cid = self._call_chat_id(message) or self._last_panel_cid or 0
        if pm_cid:
            self._last_panel_cid = pm_cid
        btns = self._panel_buttons(pm_cid)
        if edit:
            await self._inline_edit(message, text, reply_markup=btns)
        else:
            if not await self._inline_form(text=text, message=message, reply_markup=btns):
                await utils.answer(
                    message,
                    text + self.strings('panel_unavailable'),
                )

    def _panel_task_line(self, task):
        num = task['display_num']
        src = html.escape(self._short_title(task['src'], 36))
        dest = html.escape(self._short_title(task['dest'], 36))
        status = task.get('status', 'queued')
        if status == 'running':
            active = self.active_dumps.get(task['tid'], {})
            current = active.get('current', 0)
            total = active.get('total_estimated', task.get('total_msgs', 0))
            progress = round((current / total * 100), 1) if total > 0 else 0
            return self.strings('task_item_compact_running').format(
                num=num, src=src, dest=dest, progress=progress,
            )
        template = {
            'paused': 'task_item_compact_paused',
            'completed': 'task_item_compact_completed',
            'stopped': 'task_item_compact_stopped',
            'error': 'task_item_compact_error',
        }.get(status)
        if template:
            return self.strings(template).format(num=num, src=src, dest=dest)
        return self.strings('task_item_compact_queued').format(
            num=num,
            src=src,
            dest=dest,
            wait=self._calculate_task_wait_time(task.get('position', num)),
        )

    async def _panel_tasks(self, call):
        all_tasks = []
        for i, task in enumerate(self.task_queue, 1):
            task_with_num = task.copy()
            task_with_num['display_num'] = i
            all_tasks.append(task_with_num)
        if not all_tasks:
            text = self.strings('task_list_header').format(total=0) + self.strings('no_tasks')
            btns = [[{"text": self.strings('btn_back'), "callback": self._cb_back}]]
            await self._inline_edit(call, text, reply_markup=btns)
            return
        text = self.strings('task_list_header').format(total=len(all_tasks))
        for task in all_tasks:
            text += self._panel_task_line(task) + "\n"
        btns = []
        row = []
        for task in all_tasks:
            num = task['display_num']
            status = task.get('status', 'queued')
            emoji_key = {
                "queued": "icon_queued",
                "running": "icon_running",
                "paused": "icon_paused",
                "completed": "icon_completed",
                "stopped": "icon_stopped",
                "error": "icon_error",
            }.get(status, "icon_error")
            emoji = self.strings(emoji_key)
            row.append({"text": self.strings('btn_task_number').format(emoji=emoji, num=num), "callback": self._show_task_detail, "args": [task['tid'], num]})
            if len(row) == 5:
                btns.append(row)
                row = []
        if row:
            btns.append(row)
        btns.append([{"text": self.strings('btn_refresh'), "callback": self._panel_tasks}])
        btns.append([{"text": self.strings('btn_back'), "callback": self._cb_back}])
        await self._inline_edit(call, text, reply_markup=btns)

    def _task_detail_view(self, task, tid, num):
        status = task.get('status', 'queued')
        src = html.escape(task['src'])
        dest = html.escape(task['dest'])
        total = task.get('total_msgs', 0)
        position = task.get('position', num)
        if status == 'running':
            active_data = self.active_dumps.get(tid, {})
            current = active_data.get('current', 0)
            speed = active_data.get('current_speed', 0)
            start_ts = active_data.get('start_time', time.time())
            start_dt = self._time_from_ts(start_ts)
            start_time = self._format_clock(start_dt)
            elapsed = time.time() - start_ts
            elapsed_str = self._format_duration(elapsed)
            progress = round((current / total * 100), 1) if total > 0 else 0
            eta_left = self._calculate_eta(current, total, speed)
            end_time = self._calculate_end_time(self._now(), max(0, total - current), speed)
            text = self.strings('task_detail_running').format(
                num=num, src=src, dest=dest, current=current, total=total,
                progress=progress, speed=round(speed, 1), eta_left=eta_left,
                elapsed=elapsed_str, start_time=start_time, end_time=end_time, position=position
            )
            btns = [
                [{"text": self.strings('btn_pause'), "callback": self._action_task, "args": [tid, "pause"]},
                 {"text": self.strings('btn_stop'), "callback": self._stop_specific, "args": [tid]}],
                [{"text": self.strings('btn_list'), "callback": self._panel_tasks}]
            ]
        elif status == 'queued':
            eta_start = self._calculate_task_wait_time(position)
            estimated = self._estimate_duration(total)
            text = self.strings('task_detail_queued').format(
                num=num, src=src, dest=dest, total=total, eta_start=eta_start,
                position=position, estimated_duration=estimated
            )
            btns = [[{"text": self.strings('btn_delete_queue'), "callback": self._remove_specific, "args": [tid]}],
                    [{"text": self.strings('btn_list'), "callback": self._panel_tasks}]
            ]
        elif status == 'paused':
            active_data = self.active_dumps.get(tid, {})
            current = active_data.get('current', task.get('current', 0))
            flood_count = active_data.get('flood_count', 0)
            flood_seconds = active_data.get('flood_total_seconds', 0)
            speed = active_data.get('current_speed', 0)
            resume_at = active_data.get('flood_wait_until', 0)
            resume_time = self._format_clock(resume_at) if resume_at else self.strings('manual_resume')
            progress = round((current / total * 100), 1) if total > 0 else 0
            remaining = max(0, total - current)
            text = self.strings('task_detail_paused').format(
                num=num, src=src, dest=dest, current=current, total=total,
                progress=progress, flood_count=flood_count,
                flood_time=self._format_duration(flood_seconds),
                resume_time=resume_time, speed=round(speed, 1), remaining=remaining
            )
            if task.get("pause_reason") == "error":
                text += self.strings('task_paused_error')
            if not active_data:
                last = int(task.get("last_processed_id") or 0)
                text += self.strings('task_paused_resume').format(id=last + 1)
            btns = [
                [{"text": self.strings('btn_resume'), "callback": self._action_task, "args": [tid, "resume"]},
                 {"text": self.strings('btn_stop'), "callback": self._stop_specific, "args": [tid]}],
                [{"text": self.strings('btn_list'), "callback": self._panel_tasks}]
            ]
        elif status == 'stopped':
            text = self.strings('task_stopping').format(num=num, src=src, dest=dest)
            btns = [[{"text": self.strings('btn_list'), "callback": self._panel_tasks}]]
        else:
            text = self.strings('task_detail_error').format(num=num, src=src, dest=dest)
            btns = [
                [{"text": self.strings('profiles_btn_delete'), "callback": self._remove_specific, "args": [tid]}],
                [{"text": self.strings('btn_list'), "callback": self._panel_tasks}]
            ]
        return text, btns

    async def _show_task_detail(self, call, tid, num):
        task = self._find_task(tid)
        if not task:
            history_task = next((t for t in self.task_history if t.get('tid') == tid), None)
            if history_task:
                await self._show_history_task_detail(call, history_task, num)
                return
            await call.answer(self.strings('ui__show_task_detail_1'))
            return
        if task.get('status') == 'completed':
            await self._show_history_task_detail(call, task, num)
            return
        text, btns = self._task_detail_view(task, tid, num)
        await self._inline_edit(call, text, reply_markup=btns)

    async def _show_history_task_detail(self, call, task, num):
        src = html.escape(task.get('src', 'Unknown'))
        dest = html.escape(task.get('dest', 'Unknown'))
        count = task.get('current', 0)
        end_time = task.get('end_time', self._now())
        if isinstance(end_time, datetime):
            end_time_str = self._format_clock(end_time)
        else:
            end_time_str = str(end_time)
        start_ts = task.get('start_time', time.time())
        if isinstance(start_ts, (int, float)):
            duration_seconds = (end_time.timestamp() if isinstance(end_time, datetime) else time.time()) - start_ts
        else:
            duration_seconds = (end_time - start_ts).total_seconds() if isinstance(end_time, datetime) else 0
        duration_str = self._format_duration(duration_seconds)
        floods = task.get('flood_count', 0)
        avg_speed = task.get("avg_speed", 0)
        text = self.strings('task_detail_completed').format(
            num=num, src=src, dest=dest, count=count, duration=duration_str,
            avg_speed=avg_speed, end_time=end_time_str, floods=floods
        )
        btns = [[{"text": self.strings('btn_list'), "callback": self._panel_tasks}]]
        await self._inline_edit(call, text, reply_markup=btns)

    async def _ensure_watch_names(self, cid, cfg, save=True):
        changed = False
        info_name = (self.last_watched.get(cid) or {}).get("name")
        if self._looks_like_id(cfg.get("src_name")):
            if info_name and not self._looks_like_id(info_name):
                cfg["src_name"] = str(info_name)
                changed = True
            else:
                name = await self._resolve_chat_title(cfg.get("src_entity_id") or cid)
                if name:
                    cfg["src_name"] = name
                    changed = True
        if self._looks_like_id(cfg.get("dest_name")):
            name = await self._resolve_chat_title(cfg.get("dest_entity_id") or cfg.get("dest"))
            if name:
                cfg["dest_name"] = name
                changed = True
        if changed and save:
            self.set("watchlist", self.watchlist)
        return changed

    def _watch_names(self, cid, cfg):
        info = self.last_watched.get(cid) or {}
        src = cfg.get("src_name")
        if self._looks_like_id(src) and info.get("name") and not self._looks_like_id(info.get("name")):
            src = info["name"]
        src = src or str(cid)
        dst = cfg.get("dest_name") or str(cfg.get("dest", "?"))
        return str(src), str(dst)

    def _watch_chat_link(self, chat_id, topic_id=None, msg_id=None):
        parts = []
        if topic_id and int(topic_id or 0) > 0:
            parts.append(int(topic_id))
        if msg_id and int(msg_id or 0) > 0:
            parts.append(int(msg_id))
        return self._profile_c_link(chat_id, *parts) if parts else None

    def _watch_flags_short(self, cfg):
        parts = []
        if cfg.get("paused"):
            parts.append(self.strings("icon_paused"))
        parts.append(self._filter_name(cfg.get("filter_type", "all")))
        parts.append(self.strings('profile_flag_no_author') if cfg.get("no_author") else self.strings('profile_flag_with_author'))
        if cfg.get("no_captions"):
            parts.append(self.strings('profile_flag_no_captions'))
        cm = cfg.get("comments_mode")
        if cm:
            cm_txt = {
                "thread": self.strings('profile_comments_thread_short'),
                "flat": self.strings('profile_comments_flat_short'),
            }.get(cm, self.strings('profile_comments_short').format(value=cm))
            parts.append(cm_txt)
        return " • ".join(parts)

    async def _panel_watching(self, call, panel_cid=0):
        if not panel_cid:
            panel_cid = self._call_chat_id(call) or self._last_panel_cid or 0
        if panel_cid:
            self._last_panel_cid = panel_cid
        for key in self._chat_id_variants(panel_cid):
            ws = self._wizard_state.get(str(key))
            if ws and str(ws.get("step", "")).startswith("watch_"):
                self._wizard_state.pop(str(key), None)
        if not self.watchlist:
            text = self.strings('watch_list_empty')
            await self._inline_edit(call, text, reply_markup=[[{"text": self.strings('btn_back'), "callback": self._cb_back}]])
            return
        dirty = False
        for cid, cfg in list(self.watchlist.items()):
            if await self._ensure_watch_names(cid, cfg, save=False):
                dirty = True
        if dirty:
            self.set("watchlist", self.watchlist)
        text = self.strings('watch_list_header').format(count=len(self.watchlist))
        btns = []
        for i, (cid, cfg) in enumerate(self.watchlist.items(), 1):
            info = self.last_watched.get(cid, {"time": self.strings('unknown')})
            src, dst = self._watch_names(cid, cfg)
            src_s = self._short_title(src, 48)
            dst_s = self._short_title(dst, 48)
            mark = self.strings("icon_paused") if cfg.get("paused") else '►'
            src_disp = self._html_link(src_s, self._watch_chat_link(cid, cfg.get("fixed_src_topic"), self.last_processed_ids.get(cid, 0)), bold=True)
            dst_disp = self._html_link(dst_s, self._watch_chat_link(cfg.get("dest"), cfg.get("fixed_dest_topic")), bold=True)
            act = info.get("time", self.strings('unknown'))
            tail = self.strings('watch_activity_tail').format(activity=act) if act != self.strings('unknown') else ""
            sep = "\n   → " if (len(src_s) + len(dst_s) > 30) else " → "
            text += self.strings('watch_item').format(
                mark=mark, num=i, src=src_disp, separator=sep, dest=dst_disp,
                flags=self._watch_flags_short(cfg), tail=tail,
            )
            mark = self.strings("icon_paused") if cfg.get("paused") else '⌘'
            btns.append({"text": self.strings('btn_watch_number').format(emoji=mark, num=i), "callback": self._watch_detail, "args": [cid, panel_cid]})
        rows = list(utils.chunks(btns, 4)) if btns else []
        rows.append([{"text": self.strings('btn_refresh'), "callback": self._panel_watching, "args": [panel_cid]},
                     {"text": self.strings('btn_back'), "callback": self._cb_back}])
        await self._inline_edit(call, text, reply_markup=rows)

    def _watch_detail_text(self, cid, cfg):
        src, dst = self._watch_names(cid, cfg)
        info = self.last_watched.get(cid, {"time": self.strings('unknown')})
        last_id = int(self.last_processed_ids.get(cid, 0) or 0)
        paused = bool(cfg.get("paused", False))
        flt = cfg.get("filter_type", "all")
        auth_lbl = self.strings('watch_author_off') if cfg.get("no_author") else self.strings('watch_author_on')
        capt_lbl = self.strings('watch_captions_off') if cfg.get("no_captions") else self.strings('watch_captions_on')
        cm = cfg.get("comments_mode")
        cm_lbl = {
            "thread": self.strings('watch_comments_thread_label'),
            "flat": self.strings('watch_comments_flat_label'),
        }.get(cm, self.strings('watch_added_comments_off'))
        src_t = cfg.get("fixed_src_topic")
        dst_t = cfg.get("fixed_dest_topic")
        if dst_t:
            t_lbl = self.strings('watch_topic_fixed').format(topic=dst_t)
        elif cfg.get("map_topics"):
            t_lbl = self.strings('watch_topic_auto')
        else:
            t_lbl = self.strings('watch_added_comments_off')
        if src_t:
            t_lbl = self.strings('watch_topic_from').format(topic=src_t, label=t_lbl)
        ign = self._format_ignored_topics(cfg.get("ignored_topics", []))
        src_url = self._watch_chat_link(cid, src_t, last_id)
        dst_url = self._watch_chat_link(cfg.get("dest"), dst_t)
        src_disp = self._html_link(src, src_url, bold=not src_url)
        dst_disp = self._html_link(dst, dst_url, bold=not dst_url)
        last_disp = self._html_link(last_id, src_url, code=True) if last_id > 0 else "<code>0</code>"
        status_lbl = self.strings('watch_status_paused') if paused else self.strings('watch_status_active')
        text = self.strings('watch_detail_text').format(
            src=src_disp, src_id=cid, dest=dst_disp, dest_id=cfg.get("dest"),
            status=status_lbl, last=last_disp, activity=info.get("time", self.strings('unknown')),
            topics=t_lbl, filter=self._filter_name(flt), author=auth_lbl, captions=capt_lbl,
            comments=cm_lbl, ignored=html.escape(ign),
        )
        if paused and cfg.get("retry_from_id"):
            reason = self.strings('watch_pause_user') if cfg.get("paused_by_user") else self.strings('watch_pause_error')
            text += self.strings('watch_pause_resume').format(reason=reason, id=cfg["retry_from_id"])
        return text

    def _watch_detail_buttons(self, cid, cfg, panel_cid):
        flt = cfg.get("filter_type", "all")
        paused = bool(cfg.get("paused", False))
        auth_lbl = self.strings('watch_author_off') if cfg.get("no_author") else self.strings('watch_author_on')
        capt_lbl = self.strings('watch_captions_off') if cfg.get("no_captions") else self.strings('watch_captions_on')
        cm = cfg.get("comments_mode")
        cm_lbl = {
            "thread": self.strings('watch_comments_thread_label'),
            "flat": self.strings('watch_comments_flat_label'),
        }.get(cm, self.strings('watch_added_comments_off'))
        return [
            [{"text": self.strings('watch_btn_resume') if paused else self.strings('btn_pause'), "callback": self._watch_toggle, "args": [cid, "paused", panel_cid]},
             {"text": self.strings('watch_btn_filter').format(value=self._filter_name(flt)), "callback": self._watch_toggle, "args": [cid, "filter", panel_cid]}],
            [{"text": self.strings('watch_btn_author').format(value=auth_lbl), "callback": self._watch_toggle, "args": [cid, "auth", panel_cid]},
             {"text": self.strings('watch_btn_captions').format(value=capt_lbl), "callback": self._watch_toggle, "args": [cid, "capt", panel_cid]}],
            [{"text": self.strings('watch_btn_comments').format(value=cm_lbl), "callback": self._watch_toggle, "args": [cid, "comments", panel_cid]},
             {"text": self.strings('watch_btn_topics').format(value=self.strings('toggle_on') if cfg.get("map_topics") else self.strings('toggle_off')), "callback": self._watch_toggle, "args": [cid, "topics", panel_cid]}],
            [{"text": self.strings('btn_watch_dest'), "callback": self._watch_ask_input, "args": [cid, "dest", panel_cid]},
             {"text": self.strings('btn_watch_ignore'), "callback": self._watch_ask_input, "args": [cid, "ignored", panel_cid]}],
            [{"text": self.strings('btn_watch_delete'), "callback": self._stop_watch, "args": [cid, panel_cid]}],
            [{"text": self.strings('btn_list'), "callback": self._panel_watching, "args": [panel_cid]}],
        ]

    def _watch_detail_view(self, cid, cfg, panel_cid):
        return self._watch_detail_text(cid, cfg), self._watch_detail_buttons(cid, cfg, panel_cid)

    async def _watch_detail(self, call, cid, panel_cid=0):
        if not panel_cid:
            panel_cid = self._call_chat_id(call) or self._last_panel_cid or 0
        for key in self._chat_id_variants(panel_cid):
            ws = self._wizard_state.get(str(key))
            if ws and str(ws.get("step", "")).startswith("watch_"):
                self._wizard_state.pop(str(key), None)
        cfg = self.watchlist.get(cid)
        if not cfg:
            await call.answer(self.strings('ui__watch_detail_1'))
            return await self._panel_watching(call, panel_cid)
        await self._ensure_watch_names(cid, cfg)
        text, btns = self._watch_detail_view(cid, cfg, panel_cid)
        await self._inline_edit(call, text, reply_markup=btns)

    async def _watch_toggle_pause(self, cid, cfg):
        cfg["paused"] = not cfg.get("paused", False)
        if cfg["paused"]:
            state = self._watch_states.get(cid)
            if state and (state.pending or state.queued):
                first = self._watch_retry_start(cid, state)
                cfg["retry_from_id"] = min(first, min(state.queued, default=first))
            if cfg.get("retry_from_id"):
                cfg["paused_by_user"] = True
            self._clear_watch_buffers(cid)
            return
        cfg.pop("paused_by_user", None)
        if cfg.get("retry_from_id"):
            self._start_watch_recovery(cid)

    async def _watch_toggle_comments(self, call, cid, cfg):
        current = cfg.get("comments_mode")
        if not current:
            try:
                src_entity, dest_entity = await self._watch_get_entities(cid, int(cid), cfg["dest"])
                detected = await self._cc_detect_mode(src_entity, dest_entity, force_flat=False)
            except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError):
                detected = None
            if not detected:
                await call.answer(self.strings('ui__watch_toggle_2'), show_alert=True)
                return False
            cfg["comments_mode"] = detected
        elif current == "thread":
            cfg["comments_mode"] = "flat"
        else:
            cfg["comments_mode"] = None
        return True

    async def _watch_toggle(self, call, cid, what, panel_cid=0):
        cfg = self.watchlist.get(cid)
        if not cfg:
            await call.answer(self.strings('ui__watch_detail_1'))
            return await self._panel_watching(call, panel_cid)
        if what == "paused":
            await self._watch_toggle_pause(cid, cfg)
        elif what in ("auth", "capt", "filter", "hide_both"):
            if not await self._toggle_copy_flag(call, cfg, what, default_no_author=False):
                return await self._confirm_captions(
                    call,
                    confirm=(self._watch_toggle, [cid, "hide_both", panel_cid]),
                    back=(self._watch_detail, [cid, panel_cid]),
                )
        elif what == "topics":
            cfg["map_topics"] = not cfg.get("map_topics", False)
            if cfg["map_topics"]:
                cfg["fixed_dest_topic"] = None
        elif what == "comments" and not await self._watch_toggle_comments(call, cid, cfg):
            return
        self.set("watchlist", self.watchlist)
        await self._watch_detail(call, cid, panel_cid)

    async def _watch_ask_input(self, call, cid, what, panel_cid=0):
        if not panel_cid:
            panel_cid = self._call_chat_id(call) or self._last_panel_cid or 0
        if cid not in self.watchlist:
            return await self._panel_watching(call, panel_cid)
        self._wizard_state[str(panel_cid)] = {
            "step": "watch_{}".format(what),
            "cid": panel_cid,
            "call": call,
            "watch_cid": cid,
        }
        if what == "dest":
            prompt = self.strings('watch_input_dest')
        else:
            cur_ign = self._format_ignored_topics(self.watchlist[cid].get("ignored_topics", []))
            prompt = self.strings('watch_input_ignored').format(current=html.escape(cur_ign))
        await self._inline_edit(
            call, prompt,
            reply_markup=[[{"text": self.strings('btn_back'), "callback": self._watch_detail, "args": [cid, panel_cid]}]],
        )

    async def _watch_apply_destination(self, cfg, wcid, text):
        entity, info = await self._safe_resolve_profile_input(text, "dst")
        if not entity:
            return False
        dest_id = int(self._get_normalized_id(entity))
        dest_topic = info.get("dest_topic_id") or None
        if cfg.get("dest") != dest_id or cfg.get("fixed_dest_topic") != dest_topic:
            self._remove_watch(wcid, keep_config=True)
        cfg.update({
            "dest": dest_id, "dest_entity_id": dest_id,
            "dest_name": self._entity_name(entity),
            "fixed_dest_topic": dest_topic,
        })
        if cfg["fixed_dest_topic"]:
            cfg["map_topics"] = False
        self._clear_watch_buffers(wcid)
        self._watch_entities.pop(wcid, None)
        return True

    def _watch_apply_ignored(self, cfg, text):
        low = text.strip().lower()
        cfg["ignored_topics"] = [] if low in ("0", "-", "нет", "none", "clear", "очистить") else self._ignored_topics(text.split(","))

    async def _watch_apply_input(self, message, ws, panel_cid, text):
        wcid = ws.get("watch_cid")
        cfg = self.watchlist.get(wcid)
        if not cfg:
            await utils.answer(message, self.strings('ui__watch_apply_input_1'))
            return True
        step = ws.get("step")
        if step == "watch_dest":
            if not await self._watch_apply_destination(cfg, wcid, text):
                await utils.answer(message, self.strings('profiles_wizard_bad_entity'))
                return True
        elif step == "watch_ignored":
            self._watch_apply_ignored(cfg, text)
        self.set("watchlist", self.watchlist)
        for key in self._chat_id_variants(panel_cid):
            self._wizard_state.pop(str(key), None)
        text, buttons = self._watch_detail_view(wcid, cfg, panel_cid)
        await self._finish_wizard_input(message, ws, text, buttons, self.strings('ui__watch_apply_input_2'))
        return True

    async def _cycle_log_level(self, call):
        current = self._apply_log_level()
        levels = tuple(_cc_log_levels)
        next_level = levels[(levels.index(current) + 1) % len(levels)]
        self.config["log_level"] = next_level
        self._apply_log_level()
        await call.answer(self.strings('ui__cycle_log_level_1').format(level=_cc_log_levels[next_level]))
        await self._panel_settings(call)

    async def _panel_settings(self, call):
        log_level = self._apply_log_level()
        w_delay = round(float(self.config.get("watch_album_delay", 1.5) or 1.5), 1)
        text = self.strings('panel_settings_title').format(
            batch=self.config["batch_size"], delay=self.config["delay"],
            pool_count=len(self.pool), pool_limit=self._pool_limit(),
            flood_buffer=self.config["flood_buffer"], album_delay=w_delay,
            timezone=self.config["timezone_offset"], log_level=_cc_log_levels[log_level],
        )
        btns = [
            [{"text": self.strings('btn_batch_add'), "callback": self._change_setting, "args": ["batch_size", 10]},
             {"text": self.strings('btn_batch_remove'), "callback": self._change_setting, "args": ["batch_size", -10]}],
            [{"text": self.strings('btn_delay_add'), "callback": self._change_setting, "args": ["delay", 5]},
             {"text": self.strings('btn_delay_remove'), "callback": self._change_setting, "args": ["delay", -5]}],
            [{"text": self.strings('btn_flood_add'), "callback": self._change_setting, "args": ["flood_buffer", 5]},
             {"text": self.strings('btn_flood_remove'), "callback": self._change_setting, "args": ["flood_buffer", -5]}],
            [{"text": self.strings('btn_album_add'), "callback": self._change_setting, "args": ["watch_album_delay", 0.2]},
             {"text": self.strings('btn_album_remove'), "callback": self._change_setting, "args": ["watch_album_delay", -0.2]}],
            [{"text": self.strings('btn_timezone_add'), "callback": self._change_setting, "args": ["timezone_offset", 1]},
             {"text": self.strings('btn_timezone_remove'), "callback": self._change_setting, "args": ["timezone_offset", -1]}],
            [{"text": self.strings('settings_log').format(level=_cc_log_levels[log_level]), "callback": self._cycle_log_level}],
            [{"text": self.strings('btn_settings_backup'), "callback": self._panel_export},
             {"text": self.strings('btn_topics_clear'), "callback": self._clear_topics_cache}],
            [{"text": self.strings('btn_back'), "callback": self._cb_back}]
        ]
        await self._inline_edit(call, text, reply_markup=btns)

    async def _panel_stats(self, call):
        total_tasks = len(self.task_stats)
        completed = sum(1 for t in self.task_stats.values() if t.get('completed_at'))
        stopped = total_tasks - completed
        total_floods = sum(t.get('flood_count', 0) for t in self.task_stats.values())
        total_flood_time = sum(t.get('flood_time', 0) for t in self.task_stats.values())
        avg_speeds = [t.get('avg_speed', 0) for t in self.task_stats.values() if t.get('avg_speed', 0) > 0]
        if self.current_dump_task and self.current_dump_task in self.active_dumps:
            active_task_data = self.active_dumps[self.current_dump_task]
            total_tasks += 1
            total_floods += active_task_data.get('flood_count', 0)
            total_flood_time += active_task_data.get('flood_total_seconds', 0)
            if active_task_data.get('current_speed', 0) > 0:
                avg_speeds.append(active_task_data['current_speed'])
        global_avg = round(sum(avg_speeds) / len(avg_speeds), 1) if avg_speeds else 0
        text = self.strings('stats_title')
        text += self.strings('stats_total').format(
            total=total_tasks,
            completed=completed,
            stopped=stopped,
            floods=total_floods
        )
        if global_avg > 0:
            text += self.strings('status_avg_speed').format(speed=global_avg)
        if total_flood_time > 0:
            hours = int(total_flood_time // 3600)
            mins = int((total_flood_time % 3600) // 60)
            text += self.strings('status_total_flood_time').format(hours=hours, mins=mins)
        btns = [
            [{"text": self.strings('btn_stats_reset'), "callback": self._stats_reset_ask}],
            [{"text": self.strings('btn_back'), "callback": self._cb_back}],
        ]
        await self._inline_edit(call, text, reply_markup=btns)

    async def _stats_reset_ask(self, call):
        speed_hist = getattr(self, "speed_hist", {}) or {}
        has_any = bool(
            self.task_stats
            or self.task_history
            or self.global_speed_history
            or any(speed_hist.values())
            or self.last_flood_info.get("time")
        )
        if not has_any:
            await call.answer(self.strings('ui__stats_reset_ask_1'))
            return
        text = self.strings('stats_reset_prompt')
        btns = [
            [{"text": self.strings('btn_stats_reset_confirm'), "callback": self._stats_reset_confirm}],
            [{"text": self.strings('btn_back'), "callback": self._panel_stats}],
        ]
        await self._inline_edit(call, text, reply_markup=btns)

    async def _stats_reset_confirm(self, call):
        self.task_stats = {}
        self.speed_hist = {"forward": [], "bypass": []}
        self.global_speed_history = []
        self.task_history = []
        self.last_flood_info = {"time": None, "duration": 0, "task": None, "resume_at": None}
        self.set("task_stats", self.task_stats)
        self.set("speed_hist", self.speed_hist)
        await call.answer(self.strings('ui__stats_reset_confirm_1'))
        await self._panel_stats(call)
    @staticmethod
    def _setting_value(key, value, *, importing=False):
        try:
            if key == "watch_album_delay":
                seconds = float(value)
                if math.isfinite(seconds):
                    return round(min(5.0, max(0.2, seconds)), 1)
                return None
            if key == "log_level" and isinstance(value, float) and not value.is_integer():
                return None
            value = int(value)
        except (ValueError, TypeError, OverflowError):
            return None
        match key:
            case "log_level":
                return value if value in _cc_log_levels else None
            case "batch_size":
                return min(100, max(1, value))
            case "delay":
                return max(1, min(value, 86400) if importing else value)
            case "flood_buffer":
                return min(60, max(0, value))
            case "pool_max":
                return min(20, max(0, value))
            case "timezone_offset":
                return min(14, max(-12, value))
        return None

    async def _change_setting(self, call, key, delta):
        if key in self.config:
            value = self._setting_value(key, self.config[key] + delta)
            if value is not None:
                self.config[key] = value
        await self._panel_settings(call)

    async def _clear_topics_cache(self, call):
        self._reset_topics()
        await call.answer(self.strings('ui__clear_topics_cache_1'))
        await self._panel_settings(call)

    async def _cb_back(self, call):
        await self._show_main_panel(call, edit=True)

    async def _safe_resolve_profile_arg(self, text):
        try:
            resolved = await self._resolve_arg(text)
        except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as e:
            logger.debug(self.strings('log_safe_resolve_profile_arg_1'), text, e)
            return None
        if isinstance(resolved, tuple):
            return resolved[0] if resolved else None
        return resolved

    async def _safe_resolve_profile_input(self, text, role):
        try:
            resolved = await self._resolve_arg(text)
        except (errors.RPCError, TimeoutError, OSError, TypeError, ValueError) as e:
            logger.debug(self.strings('log_safe_resolve_profile_arg_1'), text, e)
            return None, {}
        if isinstance(resolved, tuple):
            entity, extra = resolved
        else:
            entity, extra = resolved, {}
        info = {}
        if role == "src":
            if extra.get("msg"):
                info["src_topic_id"] = extra.get("topic")
                info["start_id"] = extra.get("msg")
            elif extra.get("topic"):
                info["start_id"] = extra.get("topic")
        elif role == "dst" and extra.get("topic"):
            info["dest_topic_id"] = extra.get("topic")
        return entity, info

    async def _profile_start_from_text(self, text):
        text = (text or "").strip()
        low = text.lower()
        if low in ("0", "-", "нет", "сначала", "с начала", "new", "новый"):
            return 0
        if text.isdigit():
            return max(int(text), 0)
        _, info = await self._safe_resolve_profile_input(text, "src")
        if info.get("start_id"):
            return max(int(info.get("start_id", 0) or 0), 0)
        return None

    def _profile_start_display(self, start_id):
        start_id = int(start_id or 0)
        return str(start_id) if start_id > 0 else self.strings('profile_start_from_beginning')

    def _profile_topic_display(self, topic_id):
        topic_id = int(topic_id or 0)
        return str(topic_id) if topic_id > 0 else self.strings('profile_topic_auto_none')

    def _profile_end_display(self, final_id):
        final_id = int(final_id or 0)
        return str(final_id) if final_id > 0 else self.strings('profile_end_unlimited')
    @staticmethod
    def _profile_next_id(profile):
        start = int(profile.get("start_id") or 0)
        last = int(profile.get("last_processed_id") or 0)
        return max(start, last + 1) if last > 0 else max(start, 0)

    def _profile_c_id(self, chat_id):
        try:
            raw_id, _ = tl_utils.resolve_id(int(chat_id))
        except (TypeError, ValueError):
            return None
        return str(raw_id) if raw_id > 0 else None

    def _profile_c_link(self, chat_id, *parts):
        base = self._profile_c_id(chat_id)
        clean_parts = []
        for part in parts:
            try:
                part = int(part or 0)
            except (TypeError, ValueError):
                part = 0
            if part > 0:
                clean_parts.append(str(part))
        if not base or not clean_parts:
            return None
        return "https://t.me/c/{}/{}".format(base, "/".join(clean_parts))

    def _profile_source_link(self, p, message_id=None):
        topic_id = int(p.get("src_topic_id", 0) or 0)
        message_id = int(message_id or 0)
        if topic_id > 0 and message_id > 0:
            return self._profile_c_link(p.get("src_id"), topic_id, message_id)
        if message_id > 0:
            return self._profile_c_link(p.get("src_id"), message_id)
        if topic_id > 0:
            return self._profile_c_link(p.get("src_id"), topic_id)
        return None

    def _profile_dest_link(self, p):
        dest_topic = int(p.get("dest_topic_id", 0) or 0)
        if dest_topic > 0:
            return self._profile_c_link(p.get("dest_id"), dest_topic)
        return None

    def _html_link(self, text, url=None, code=False, bold=False):
        text = html.escape(str(text))
        if url:
            return '<a href="{}">{}</a>'.format(url, text)
        if code:
            text = "<code>{}</code>".format(text)
        elif bold:
            text = "<b>{}</b>".format(text)
        return text

    def _profile_next_display(self, p, linked=False):
        next_id = self._profile_next_id(p)
        final_id = int(p.get("final_id", 0) or 0)
        if final_id > 0 and next_id > final_id:
            return self.strings('profile_end_reached')
        if next_id <= 0:
            return self.strings('profile_start_from_beginning')
        return self._html_link(next_id, self._profile_source_link(p, next_id) if linked else None, code=True)

    def _profile_topic_display_linked(self, p, role):
        if role == "src":
            topic_id = int(p.get("src_topic_id", 0) or 0)
            url = self._profile_source_link(p)
        else:
            topic_id = int(p.get("dest_topic_id", 0) or 0)
            url = self._profile_dest_link(p)
        if topic_id <= 0:
            return self.strings('profile_topic_auto_none')
        return self._html_link(topic_id, url, code=True)

    def _profile_chat_display(self, p, role, full=False):
        if role == "src":
            raw = str(p.get("src_name", p.get("src_id", "?")))
            url = self._profile_source_link(p, self._profile_next_id(p))
        else:
            raw = str(p.get("dest_name", p.get("dest_id", "?")))
            url = self._profile_dest_link(p)
        name = raw if full else self._short_title(raw, 44)
        return self._html_link(name, url, bold=not url)

    def _profile_details(self, p):
        parts = []
        next_id = self._profile_next_id(p)
        dest_topic = int(p.get("dest_topic_id", 0) or 0)
        src_topic = int(p.get("src_topic_id", 0) or 0)
        final_id = int(p.get("final_id", 0) or 0)
        if final_id > 0 and next_id > final_id:
            parts.append(self.strings('profile_end_reached'))
        elif next_id > 0:
            parts.append(self.strings('profile_next_id').format(value=self._profile_next_display(p, linked=True)))
        else:
            parts.append(self.strings('profile_start_from_beginning'))
        if final_id > 0:
            parts.append(self.strings('profile_end_id').format(value=self._html_link(final_id, self._profile_source_link(p, final_id), code=True)))
        if src_topic > 0:
            parts.append(self.strings('profile_source_topic').format(value=self._profile_topic_display_linked(p, "src")))
        if dest_topic > 0:
            parts.append(self.strings('profile_dest_topic').format(value=self._profile_topic_display_linked(p, "dst")))
        return self.strings('profile_details_wrap').format(value=", ".join(parts)) if parts else ""

    def _profiles_source_view(self, ws, cid):
        buttons = []
        if ws.get("src_id"):
            buttons.append([{"text": self.strings('profiles_btn_next'), "callback": self._profiles_wizard_goto, "args": ["dst", cid]}])
        buttons.append([{"text": self.strings('profiles_btn_cancel_wizard'), "callback": self._profiles_wizard_cancel, "args": [cid]}])
        return self.strings('profiles_wizard_title') + self.strings('profiles_wizard_ask_src'), buttons

    def _profiles_destination_view(self, ws, cid):
        buttons = [[{"text": self.strings('btn_back'), "callback": self._profiles_wizard_goto, "args": ["src", cid]}]]
        if ws.get("dest_id"):
            buttons[0].append({"text": self.strings('profiles_btn_next'), "callback": self._profiles_wizard_goto, "args": ["start", cid]})
        buttons.append([{"text": self.strings('profiles_btn_cancel_wizard'), "callback": self._profiles_wizard_cancel, "args": [cid]}])
        return self.strings('profiles_wizard_title') + self.strings('profiles_wizard_ask_dst'), buttons

    def _profiles_start_view(self, ws, cid):
        detected_id = int(ws.get("detected_start_id", 0) or 0)
        text = self.strings('profiles_wizard_title') + self.strings('profiles_wizard_ask_start').format(
            src=html.escape(str(ws.get("src_name", "?"))),
            detected=self._profile_start_display(detected_id),
            current=self._profile_start_display(ws.get("start_id", 0)),
        )
        buttons = []
        if detected_id > 0:
            buttons.append([{"text": self.strings('profiles_btn_use_detected').format(id=detected_id), "callback": self._profiles_start_set, "args": ["detected", cid]}])
        buttons.append([{"text": self.strings('profiles_btn_from_start'), "callback": self._profiles_start_set, "args": ["zero", cid]}])
        buttons.append([
            {"text": self.strings('btn_back'), "callback": self._profiles_wizard_goto, "args": ["dst", cid]},
            {"text": self.strings('profiles_btn_next'), "callback": self._profiles_wizard_goto, "args": ["flags", cid]},
        ])
        buttons.append([{"text": self.strings('profiles_btn_cancel_wizard'), "callback": self._profiles_wizard_cancel, "args": [cid]}])
        return text, buttons

    def _profiles_step_view(self, ws):
        cid = ws.get("cid", 0)
        step = ws.get("step", "src")
        if step == "src":
            return self._profiles_source_view(ws, cid)
        if step == "dst":
            return self._profiles_destination_view(ws, cid)
        if step == "start":
            return self._profiles_start_view(ws, cid)
        return self._profiles_flags_view(ws)

    def _profiles_flags_view(self, ws):
        amap = {True: self.strings('watch_author_off'), False: self.strings('watch_author_on')}
        cmap = {True: self.strings('watch_captions_off'), False: self.strings('watch_captions_on')}
        text = self.strings('profiles_wizard_title') + self.strings('profiles_wizard_ask_flags').format(
            src=html.escape(str(ws.get("src_name", "?"))),
            dst=html.escape(str(ws.get("dest_name", "?"))),
            start=self._profile_start_display(ws.get("start_id", 0)),
            dest_topic=self._profile_topic_display(ws.get("dest_topic_id", 0)),
            filter=self._filter_name(ws.get("filter_type", "all")),
            auth=amap.get(ws.get("no_author", True), "?"),
            capt=cmap.get(ws.get("no_captions", False), "?"),
            ignored=self._format_ignored_topics(ws.get("ignored_topics", [])),
        )
        cid = ws.get("cid", 0)
        btns = [
            [{"text": self.strings('profiles_btn_toggle_filter').format(val=self._filter_name(ws.get("filter_type", "all"))), "callback": self._profiles_flags_toggle, "args": ["filter", cid]}],
            [{"text": self.strings('profiles_btn_toggle_auth').format(val=amap.get(ws.get("no_author", True), "?")), "callback": self._profiles_flags_toggle, "args": ["auth", cid]}],
            [{"text": self.strings('profiles_btn_toggle_capt').format(val=cmap.get(ws.get("no_captions", False), "?")), "callback": self._profiles_flags_toggle, "args": ["capt", cid]}],
            [{"text": self.strings('profile_comments_detail_button').format(value=self.strings('toggle_on') if ws.get("comments") else self.strings('toggle_off')), "callback": self._profiles_flags_toggle, "args": ["comments", cid]}],
            [
                {"text": self.strings('profiles_btn_change_src'), "callback": self._profiles_wizard_goto, "args": ["src", cid]},
                {"text": self.strings('profiles_btn_change_dst'), "callback": self._profiles_wizard_goto, "args": ["dst", cid]},
                {"text": self.strings('profiles_btn_change_start'), "callback": self._profiles_wizard_goto, "args": ["start", cid]},
            ],
            [
                {"text": self.strings('btn_back'), "callback": self._profiles_wizard_goto, "args": ["start", cid]},
                {"text": self.strings('profiles_btn_save'), "callback": self._profiles_flags_save, "args": [cid]},
            ],
            [{"text": self.strings('profiles_btn_cancel_wizard'), "callback": self._profiles_wizard_cancel, "args": [cid]}],
        ]
        return text, btns

    def _profiles_flag_icons(self, p):
        code = p.get("filter_type", "all")
        flags = self.strings("profiles_flag_filter_" + code) if code in filters else '▪'
        flags += self.strings('profiles_flag_noauth') if p.get("no_author") else self.strings('profiles_flag_auth')
        flags += self.strings('profiles_flag_nocapt') if p.get("no_captions") else self.strings('profiles_flag_capt')
        if p.get("comments"):
            flags += '❯'
        return flags

    async def _ensure_profile_names(self, prof, save=True):
        changed = False
        if self._looks_like_id(prof.get("src_name")):
            name = await self._resolve_chat_title(prof.get("src_id"))
            if name:
                prof["src_name"] = name
                changed = True
        if self._looks_like_id(prof.get("dest_name")):
            name = await self._resolve_chat_title(prof.get("dest_id"))
            if name:
                prof["dest_name"] = name
                changed = True
        if changed and save:
            self._save_profiles()
        return changed

    async def _refresh_profile_names(self):
        changed = False
        for profile in self.profiles.values():
            if await self._ensure_profile_names(profile, save=False):
                changed = True
        if changed:
            self._save_profiles()

    def _profile_list_text(self):
        text = self.strings('profiles_title')
        for number, profile in enumerate(self.profiles.values(), 1):
            flags = self._profiles_flag_icons(profile)
            src_raw = self._short_title(profile.get("src_name", profile.get("src_id", "?")), 44)
            dst_raw = self._short_title(profile.get("dest_name", profile.get("dest_id", "?")), 44)
            values = {
                "num": number,
                "flags": flags,
                "src": self._profile_chat_display(profile, "src"),
                "dst": self._profile_chat_display(profile, "dst"),
                "details": self._profile_details(profile),
            }
            key = 'profiles_item_wide' if len(src_raw) + len(dst_raw) > 30 else 'profiles_item'
            text += self.strings(key).format(**values)
        return text

    def _profile_list_buttons(self, cid):
        buttons, row = [], []
        for number, pid in enumerate(self.profiles, 1):
            row.append({"text": str(number), "callback": self._profile_detail, "args": [pid, cid]})
            if len(row) == 5:
                buttons.append(row)
                row = []
        if row:
            buttons.append(row)
        buttons.extend([
            [
                {"text": self.strings('profiles_btn_create'), "callback": self._profiles_create_start, "args": [cid]},
                {"text": self.strings('profiles_btn_delete'), "callback": self._profiles_delete_ask, "args": [cid]},
            ],
            [
                {"text": self.strings('profiles_btn_reset'), "callback": self._profiles_reset_ask, "args": [cid]},
                {"text": self.strings('btn_back'), "callback": self._cb_back},
            ],
        ])
        return buttons

    async def _panel_profiles(self, call, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        if cid:
            self._last_panel_cid = cid
        for key in self._chat_id_variants(cid):
            ws = self._wizard_state.get(str(key))
            if ws and str(ws.get("step", "")).startswith("profile_"):
                self._wizard_state.pop(str(key), None)
        if not self.profiles:
            text = self.strings('profiles_title') + self.strings('profiles_empty')
            btns = [
                [{"text": self.strings('profiles_btn_create'), "callback": self._profiles_create_start, "args": [cid]}],
                [{"text": self.strings('btn_back'), "callback": self._cb_back}]
            ]
            await self._inline_edit(call, text, reply_markup=btns)
            return
        await self._refresh_profile_names()
        await self._inline_edit(
            call,
            self._profile_list_text(),
            reply_markup=self._profile_list_buttons(cid),
        )

    async def _profiles_delete_ask(self, call, cid=0):
        if not self.profiles:
            await call.answer(self.strings('ui__profiles_delete_ask_1'))
            return
        btns = []
        for i, pid in enumerate(self.profiles.keys(), 1):
            btns.append([{"text": self.strings('btn_profile_delete_number').format(num=i), "callback": self._profile_delete, "args": [pid, cid]}])
        btns.append([{"text": self.strings('btn_back'), "callback": self._panel_profiles, "args": [cid]}])
        await self._inline_edit(call, self.strings('ui__profiles_delete_ask_2'), reply_markup=btns)

    async def _profiles_reset_ask(self, call, cid=0):
        if not self.profiles:
            await call.answer(self.strings('ui__profiles_delete_ask_1'))
            return
        btns = []
        for i, pid in enumerate(self.profiles.keys(), 1):
            btns.append([{"text": self.strings('btn_profile_reset_number').format(num=i), "callback": self._profile_reset, "args": [pid, cid]}])
        btns.append([{"text": self.strings('btn_back'), "callback": self._panel_profiles, "args": [cid]}])
        await self._inline_edit(call, self.strings('profiles_reset_ask'), reply_markup=btns)

    def _profile_number(self, pid):
        try:
            return list(self.profiles).index(pid) + 1
        except ValueError:
            return None

    def _profile_by_num(self, num):
        if not isinstance(num, int) or not 1 <= num <= len(self.profiles):
            return None, None
        pid = list(self.profiles)[num - 1]
        return pid, self.profiles[pid]

    def _profile_text_values(self, p):
        last_id = int(p.get("last_processed_id", 0) or 0)
        return {
            "src": self._profile_chat_display(p, "src", full=True),
            "dst": self._profile_chat_display(p, "dst", full=True),
            "src_id": html.escape(str(p.get("src_id", "?"))),
            "dest_id": html.escape(str(p.get("dest_id", "?"))),
            "start": self._profile_start_display(p.get("start_id", 0)),
            "next": self._profile_next_display(p, linked=True),
            "end": self._profile_end_display(p.get("final_id", 0)),
            "last": str(last_id) if last_id > 0 else self.strings('profile_started_never'),
            "src_topic": self._profile_topic_display_linked(p, "src"),
            "dest_topic": self._profile_topic_display_linked(p, "dst"),
            "filter": self._filter_name(p.get("filter_type", "all")),
            "auth": self.strings('watch_author_off') if p.get("no_author", True) else self.strings('watch_author_on'),
            "capt": self.strings('watch_captions_off') if p.get("no_captions", False) else self.strings('watch_captions_on'),
            "comments": self.strings('toggle_on') if p.get("comments") else self.strings('toggle_off'),
            "ignored": html.escape(self._format_ignored_topics(p.get("ignored_topics", []))),
        }

    def _profile_detail_buttons(self, cid, pid, p):
        auth = self.strings('watch_author_off') if p.get("no_author", True) else self.strings('watch_author_on')
        capt = self.strings('watch_captions_off') if p.get("no_captions", False) else self.strings('watch_captions_on')
        return [
            [{"text": self.strings('profiles_btn_run'), "callback": self._profile_run_ask, "args": [pid, cid]}],
            [
                {"text": self.strings('profiles_btn_edit'), "callback": self._profile_edit_start, "args": [pid, cid]},
                {"text": self.strings('profiles_btn_range'), "callback": self._profile_range_settings, "args": [pid, cid]},
            ],
            [
                {"text": self.strings('profiles_btn_toggle_filter').format(val=self._filter_name(p.get("filter_type", "all"))), "callback": self._profile_toggle_setting, "args": [pid, "filter", cid]},
                {"text": self.strings('watch_btn_comments').format(value=self.strings('toggle_on') if p.get("comments") else self.strings('toggle_off')), "callback": self._profile_toggle_setting, "args": [pid, "comments", cid]},
            ],
            [
                {"text": self.strings('watch_btn_author').format(value=auth), "callback": self._profile_toggle_setting, "args": [pid, "auth", cid]},
                {"text": self.strings('watch_btn_captions').format(value=capt), "callback": self._profile_toggle_setting, "args": [pid, "capt", cid]},
            ],
            [{"text": self.strings('btn_watch_ignore'), "callback": self._profile_ignored_ask, "args": [pid, cid]}],
            [
                {"text": self.strings('profiles_btn_reset'), "callback": self._profile_reset, "args": [pid, cid, "detail"]},
                {"text": self.strings('profiles_btn_delete'), "callback": self._profile_delete_confirm, "args": [pid, cid]},
            ],
            [{"text": self.strings('btn_back'), "callback": self._panel_profiles, "args": [cid]}],
        ]
    @_profile_required
    async def _profile_detail(self, call, num, pid, prof, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        for key in self._chat_id_variants(cid):
            ws = self._wizard_state.get(str(key))
            if ws and str(ws.get("step", "")).startswith(("profile_range_", "profile_ignored")):
                self._wizard_state.pop(str(key), None)
        await self._ensure_profile_names(prof)
        vals = self._profile_text_values(prof)
        await self._inline_edit(call,
            self.strings('profiles_detail').format(num=num, **vals),
            reply_markup=self._profile_detail_buttons(cid, pid, prof),
        )
    @_profile_required
    async def _profile_ignored_ask(self, call, num, pid, prof, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        self._wizard_state[str(cid)] = {
            "step": "profile_ignored",
            "cid": cid,
            "call": call,
            "profile_num": num,
            "profile_pid": pid,
        }
        cur_ign = self._format_ignored_topics(prof.get("ignored_topics", []))
        prompt = self.strings('profile_input_ignored').format(
            num=num, current=html.escape(cur_ign),
        )
        await self._inline_edit(
            call, prompt,
            reply_markup=[[{"text": self.strings('btn_back'), "callback": self._profile_detail, "args": [pid, cid]}]],
        )

    async def _profile_ignored_apply(self, message, ws, cid, text):
        num = self._profile_number(ws.get("profile_pid")) or ws.get("profile_num")
        pid = ws.get("profile_pid")
        if pid not in self.profiles:
            await utils.answer(message, self.strings('profiles_not_found').format(num=num))
            return True
        low = text.strip().lower()
        if low in ("0", "-", "нет", "none", "clear", "очистить"):
            self.profiles[pid]["ignored_topics"] = []
        else:
            self.profiles[pid]["ignored_topics"] = self._ignored_topics(text.split(","))
        self._save_profiles()
        for key in self._chat_id_variants(cid):
            self._wizard_state.pop(str(key), None)
        prof = self.profiles[pid]
        vals = self._profile_text_values(prof)
        await self._finish_wizard_input(
            message, ws, self.strings('profiles_detail').format(num=num, **vals),
            self._profile_detail_buttons(cid, pid, prof),
            self.strings('ui__profile_ignored_apply_1'),
        )
        return True
    @_profile_required
    async def _profile_run_ask(self, call, num, pid, prof, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        vals = self._profile_text_values(prof)
        await self._inline_edit(call,
            self.strings('profiles_run_confirm').format(num=num, **vals),
            reply_markup=[
                [{"text": self.strings('profiles_btn_confirm_run'), "callback": self._profile_run, "args": [pid, cid]}],
                [{"text": self.strings('btn_back'), "callback": self._profile_detail, "args": [pid, cid]}],
            ],
        )
    @_profile_required
    async def _profile_toggle_setting(self, call, num, pid, prof, what, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        if what == "comments":
            prof["comments"] = not prof.get("comments", False)
        elif not await self._toggle_copy_flag(call, prof, what):
            return await self._confirm_captions(
                call,
                confirm=(self._profile_toggle_setting, [pid, "hide_both", cid]),
                back=(self._profile_detail, [pid, cid]),
            )
        self._save_profiles()
        await self._profile_detail(call, pid, cid)

    async def _profile_delete_confirm(self, call, pid, cid=0):
        num = self._profile_number(pid)
        if num is None:
            return await call.answer(self.strings('profiles_changed'), show_alert=True)
        vals = self._profile_text_values(self.profiles[pid])
        await self._inline_edit(call,
            self.strings('ui__profile_delete_confirm_1').format(num=num, src=vals['src'], dst=vals['dst']),
            reply_markup=[
                [{"text": self.strings('profiles_btn_delete'), "callback": self._profile_delete, "args": [pid, cid]}],
                [{"text": self.strings('btn_back'), "callback": self._profile_detail, "args": [pid, cid]}],
            ],
        )
    @_profile_required
    async def _profile_range_settings(self, call, num, pid, prof, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        for key in self._chat_id_variants(cid):
            ws = self._wizard_state.get(str(key))
            if ws and str(ws.get("step", "")).startswith("profile_range_"):
                self._wizard_state.pop(str(key), None)
        text, buttons = self._profile_range_view(num, cid, pid, prof)
        await self._inline_edit(call, text, reply_markup=buttons)
    @_profile_required
    async def _profile_range_ask(self, call, num, pid, prof, what, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        ckey = str(cid)
        self._wizard_state[ckey] = {
            "step": "profile_range_{}".format(what),
            "cid": cid,
            "call": call,
            "profile_num": num,
            "profile_pid": pid,
        }
        text_key = "profiles_range_ask_start" if what == "start" else "profiles_range_ask_end"
        await self._inline_edit(call,
            self.strings(text_key).format(num=num),
            reply_markup=[[{"text": self.strings('btn_back'), "callback": self._profile_range_settings, "args": [pid, cid]}]],
        )
    @_profile_required
    async def _profile_range_clear_end(self, call, num, pid, prof, cid=0):
        prof["final_id"] = 0
        self._save_profiles()
        await self._profile_range_settings(call, pid, cid)

    async def _profile_range_apply(self, message, ws, cid, text):
        num = self._profile_number(ws.get("profile_pid")) or ws.get("profile_num")
        pid = ws.get("profile_pid")
        if pid not in self.profiles:
            await utils.answer(message, self.strings('profiles_not_found').format(num=num))
            return True
        value = await self._profile_start_from_text(text)
        if value is None:
            await utils.answer(message, self.strings('ui__profile_range_apply_1'))
            return True
        prof = self.profiles[pid]
        if ws.get("step") == "profile_range_start":
            final_id = int(prof.get("final_id", 0) or 0)
            if final_id > 0 and value > final_id:
                await utils.answer(message, self.strings('ui__profile_range_apply_2'))
                return True
            prof["start_id"] = value
            prof["last_processed_id"] = value - 1 if value > 0 else 0
        else:
            start_id = int(prof.get("start_id", 0) or 0)
            if value > 0 and start_id > 0 and value < start_id:
                await utils.answer(message, self.strings('ui__profile_range_apply_3'))
                return True
            prof["final_id"] = value
        self._save_profiles()
        for key in self._chat_id_variants(cid):
            self._wizard_state.pop(str(key), None)
        text, buttons = self._profile_range_view(num, cid, pid, prof)
        await self._finish_wizard_input(
            message, ws, text, buttons,
            self.strings('profiles_range_settings').format(num=num, **self._profile_text_values(prof)),
        )
        return True

    def _profile_range_view(self, num, cid, pid, prof):
        vals = self._profile_text_values(prof)
        text = self.strings('profiles_range_settings').format(num=num, **vals)
        buttons = [
            [
                {"text": self.strings('profiles_btn_set_start'), "callback": self._profile_range_ask, "args": [pid, "start", cid]},
                {"text": self.strings('profiles_btn_set_end'), "callback": self._profile_range_ask, "args": [pid, "end", cid]},
            ],
            [{"text": self.strings('profiles_btn_clear_end'), "callback": self._profile_range_clear_end, "args": [pid, cid]}],
            [{"text": self.strings('btn_back'), "callback": self._profile_detail, "args": [pid, cid]}],
        ]
        return text, buttons
    @_profile_required
    async def _profile_edit_start(self, call, num, pid, prof, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        self._last_panel_cid = cid
        ckey = str(cid)
        self._wizard_state[ckey] = {
            "step": "flags",
            "cid": cid,
            "call": call,
            "edit_pid": pid,
            "edit_num": num,
            "src_id": prof.get("src_id"),
            "src_name": prof.get("src_name", prof.get("src_id", "?")),
            "src_topic_id": int(prof.get("src_topic_id", 0) or 0),
            "dest_id": prof.get("dest_id"),
            "dest_name": prof.get("dest_name", prof.get("dest_id", "?")),
            "dest_topic_id": int(prof.get("dest_topic_id", 0) or 0),
            "start_id": int(prof.get("start_id", 0) or 0),
            "detected_start_id": int(prof.get("start_id", 0) or 0),
            "final_id": int(prof.get("final_id", 0) or 0),
            "filter_type": prof.get("filter_type", "all"),
            "no_author": prof.get("no_author", True),
            "no_captions": prof.get("no_captions", False),
            "comments": prof.get("comments", False),
            "ignored_topics": prof.get("ignored_topics", []),
        }
        await self._profiles_show_wizard_step(call, self._wizard_state[ckey])

    async def _profile_delete(self, call, pid, cid=0):
        num = self._profile_number(pid)
        if num is None:
            return await call.answer(self.strings('profiles_changed'), show_alert=True)
        del self.profiles[pid]
        self._save_profiles()
        await call.answer(self.strings('profiles_deleted').format(num=num))
        await self._panel_profiles(call, cid)

    async def _profile_reset(self, call, pid, cid=0, origin="list"):
        num = self._profile_number(pid)
        if num is None:
            return await call.answer(self.strings('profiles_changed'), show_alert=True)
        if pid in self._running_profiles:
            return await call.answer(self.strings('profiles_reset_busy').format(num=num), show_alert=True)
        profile = self.profiles[pid]
        start = int(profile.get("start_id") or 0)
        profile["last_processed_id"] = max(0, start - 1)
        self._save_profiles()
        await call.answer(self.strings('profiles_reset').format(num=num))
        if origin == "detail" and pid in self.profiles:
            return await self._profile_detail(call, pid, cid)
        await self._panel_profiles(call, cid)

    def _wizard_for_chat(self, cid):
        for key in self._chat_id_variants(cid):
            ws = self._wizard_state.get(str(key))
            if ws:
                return ws
        return None

    def _set_wizard_defaults(self, ws):
        ws.setdefault("filter_type", "all")
        ws.setdefault("no_author", True)
        ws.setdefault("no_captions", False)
        ws.setdefault("comments", False)
        ws.setdefault("ignored_topics", [])
        ws.setdefault("start_id", 0)
        ws.setdefault("detected_start_id", 0)
        ws.setdefault("src_topic_id", 0)
        ws.setdefault("dest_topic_id", 0)
        ws.setdefault("final_id", 0)

    async def _profiles_show_wizard_step(self, call, ws):
        ws["call"] = call
        text, btns = self._profiles_step_view(ws)
        await self._inline_edit(call, text, reply_markup=btns)

    async def _profiles_wizard_goto(self, call, step, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        ws = self._wizard_for_chat(cid)
        if not ws:
            await call.answer(self.strings('ui__profiles_wizard_goto_1'))
            return
        if step in ("dst", "start", "flags") and not ws.get("src_id"):
            await call.answer(self.strings('ui__profiles_wizard_goto_2'))
            step = "src"
        elif step in ("start", "flags") and not ws.get("dest_id"):
            await call.answer(self.strings('ui__profiles_wizard_goto_3'))
            step = "dst"
        if step == "flags":
            self._set_wizard_defaults(ws)
        ws["step"] = step
        await self._profiles_show_wizard_step(call, ws)

    async def _profiles_start_set(self, call, mode, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        ws = self._wizard_for_chat(cid)
        if not ws:
            await call.answer(self.strings('ui__profiles_wizard_goto_1'))
            return
        if mode == "detected":
            ws["start_id"] = int(ws.get("detected_start_id", 0) or 0)
        else:
            ws["start_id"] = 0
        self._set_wizard_defaults(ws)
        ws["step"] = "flags"
        await self._profiles_show_wizard_step(call, ws)

    async def _profiles_create_start(self, call, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        if not cid:
            await call.answer(self.strings('ui__profiles_create_start_1'))
            return
        self._last_panel_cid = cid
        ckey = str(cid)
        self._wizard_state[ckey] = {"step": "src", "cid": cid, "call": call}
        await self._profiles_show_wizard_step(call, self._wizard_state[ckey])

    async def _wizard_profile_step(self, message, ws, step, text):
        if step == "src":
            entity, info = await self._safe_resolve_profile_input(text, "src")
            if not entity:
                await utils.answer(message, self.strings('profiles_wizard_bad_entity'))
                return True
            ws.update({
                "src_id": self._get_normalized_id(entity),
                "src_name": self._entity_name(entity),
                "src_topic_id": int(info.get("src_topic_id", 0) or 0),
                "detected_start_id": int(info.get("start_id", 0) or 0),
                "start_id": int(info.get("start_id", ws.get("start_id", 0)) or 0),
                "step": "dst",
            })
            prompt, buttons = self._profiles_step_view(ws)
        elif step == "dst":
            entity, info = await self._safe_resolve_profile_input(text, "dst")
            if not entity:
                await utils.answer(message, self.strings('profiles_wizard_bad_entity'))
                return True
            ws.update({
                "dest_id": self._get_normalized_id(entity),
                "dest_name": self._entity_name(entity),
                "dest_topic_id": int(info.get("dest_topic_id", 0) or 0),
                "step": "start",
            })
            self._set_wizard_defaults(ws)
            prompt, buttons = self._profiles_step_view(ws)
        else:
            start_id = await self._profile_start_from_text(text)
            if start_id is None:
                await utils.answer(message, self.strings('ui__wizard_handler_1'))
                return True
            ws.update({"start_id": start_id, "step": "flags"})
            self._set_wizard_defaults(ws)
            prompt, buttons = self._profiles_flags_view(ws)
        if await self._edit_wizard_panel(ws, prompt, buttons):
            await self._delete_input(message)
        else:
            await utils.answer(message, prompt, reply_markup=buttons)
        return True

    async def _wizard_handler(self, message, ws, cid, wkey=None):
        step = ws.get("step")
        if str(step).startswith("cu_import_"):
            return await self._cu_panel_import_apply(message, ws, cid)
        text = (getattr(message, "text", None) or "").strip()
        if not text:
            return False
        if self._is_command_text(text):
            return False
        if str(step).startswith("profile_range_"):
            return await self._profile_range_apply(message, ws, cid, text)
        if step == "profile_ignored":
            return await self._profile_ignored_apply(message, ws, cid, text)
        if str(step).startswith("watch_"):
            return await self._watch_apply_input(message, ws, cid, text)
        if step in {"src", "dst", "start"}:
            return await self._wizard_profile_step(message, ws, step, text)
        return False

    async def _profiles_flags_toggle(self, call, what, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        ws = self._wizard_for_chat(cid)
        if not ws:
            await call.answer(self.strings('ui__profiles_wizard_goto_1'))
            return
        cid = ws.get("cid", cid)
        if what == "comments":
            ws["comments"] = not ws.get("comments", False)
        elif not await self._toggle_copy_flag(call, ws, what):
            return await self._confirm_captions(
                call,
                confirm=(self._profiles_flags_toggle, ["hide_both", cid]),
                back=(self._profiles_wizard_goto, ["flags", cid]),
            )
        text, btns = self._profiles_flags_view(ws)
        await self._inline_edit(call, text, reply_markup=btns)

    def _profile_save_data(self, ws, old_profile, existing):
        start_id = int(ws.get("start_id", 0) or 0)
        final_id = int(ws.get("final_id", 0) or 0)
        if final_id > 0 and start_id > final_id:
            final_id = 0
        reset_progress = (
            not existing
            or str(old_profile.get("src_id")) != str(ws.get("src_id"))
            or int(old_profile.get("src_topic_id", 0) or 0) != int(ws.get("src_topic_id", 0) or 0)
            or int(old_profile.get("start_id", 0) or 0) != start_id
        )
        last_processed_id = start_id - 1 if start_id > 0 and reset_progress else 0
        if not reset_progress:
            last_processed_id = int(old_profile.get("last_processed_id", 0) or 0)
        profile = {
            "src_id": ws["src_id"],
            "src_name": ws["src_name"],
            "src_topic_id": int(ws.get("src_topic_id", 0) or 0),
            "dest_id": ws["dest_id"],
            "dest_name": ws["dest_name"],
            "dest_topic_id": int(ws.get("dest_topic_id", 0) or 0),
            "no_author": ws.get("no_author", True),
            "no_captions": ws.get("no_captions", False),
            "comments": bool(ws.get("comments", False)),
            "filter_type": ws.get("filter_type", "all"),
            "ignored_topics": ws.get("ignored_topics", []),
            "start_id": start_id,
            "final_id": final_id,
            "last_processed_id": last_processed_id,
            "created_at": old_profile.get("created_at", time.time()),
        }
        if old_profile.get("last_used"):
            profile["last_used"] = old_profile["last_used"]
        return profile, start_id, final_id

    async def _profiles_flags_save(self, call, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        ws = None
        for key in self._chat_id_variants(cid):
            ws = self._wizard_state.pop(str(key), None)
            if ws:
                break
        if not ws:
            await call.answer(self.strings('ui__profiles_wizard_goto_1'))
            return
        cid = ws.get("cid", cid)
        self._set_wizard_defaults(ws)
        edit_pid = ws.get("edit_pid")
        edit_num = self._profile_number(edit_pid)
        existing_edit = edit_pid in self.profiles
        pid = edit_pid if existing_edit else "prof_{}_{}".format(time.time_ns(), cid)
        old_profile = self.profiles.get(pid, {})
        profile_data, start_id, final_id = self._profile_save_data(ws, old_profile, existing_edit)
        self.profiles[pid] = profile_data
        self._save_profiles()
        num = edit_num if existing_edit else len(self.profiles)
        flags = self._profiles_flag_icons(self.profiles[pid])
        text_key = "profiles_updated" if existing_edit else "profiles_created"
        back_cb = self._profile_detail if existing_edit else self._panel_profiles
        back_args = [pid, cid] if existing_edit else [cid]
        await self._inline_edit(call,
            self.strings(text_key).format(
                num=num,
                src=html.escape(ws["src_name"]),
                dst=html.escape(ws["dest_name"]),
                start=self._profile_start_display(start_id),
                end=self._profile_end_display(final_id),
                dest_topic=self._profile_topic_display(ws.get("dest_topic_id", 0)),
                flags=flags,
            ),
            reply_markup=[[{"text": self.strings('profiles_back_one') if existing_edit else self.strings('profiles_back_many'), "callback": back_cb, "args": back_args}]]
        )

    async def _profiles_wizard_cancel(self, call, cid=0):
        if not cid:
            cid = self._call_chat_id(call) or self._last_panel_cid or 0
        for key in self._chat_id_variants(cid):
            self._wizard_state.pop(str(key), None)
        await self._inline_edit(call,
            self.strings('profiles_wizard_cancelled'),
            reply_markup=[[{"text": self.strings('btn_back'), "callback": self._panel_profiles, "args": [cid]}]]
        )

    def _backup_sections(self, args):
        sections = []
        for arg in args:
            code = self._backup_aliases.get(arg)
            if code == "all":
                return list(self._backup_sections_order)
            if not code:
                raise ValueError(self.strings('backup_unknown_section').format(
                    section=arg, sections=", ".join(self._backup_sections_order),
                ))
            if code not in sections:
                sections.append(code)
        return sections or list(self._backup_sections_order)

    async def _import_file(self, message, *, replace, wanted=None):
        raw = await self.client.download_media(message, file=bytes)
        payload = json.loads(raw.decode("utf-8-sig"))
        report = self._cu_import(payload, wanted=wanted, replace=replace)
        mode = self.strings('backup_mode_replace') if replace else self.strings('backup_mode_merge')
        return self.strings('backup_import_result').format(mode=mode, report=" | ".join(report))

    def _validate_backup_queue(self, rows):
        required = ("tid", "src", "dest", "src_id", "dest_id", "no_author")
        for row in rows:
            if not isinstance(row, dict) or not all(key in row for key in required):
                raise ValueError(self.strings('backup_queue_missing_fields'))
            if not isinstance(row["tid"], str) or not row["tid"]:
                raise ValueError(self.strings('backup_task_id_missing'))

    def _validate_backup_watch(self, watch):
        if not isinstance(watch.get("watchlist"), dict):
            raise ValueError(self.strings('backup_no_watchlist'))
        for cid, cfg in watch["watchlist"].items():
            if not str(cid).lstrip("-").isdigit() or not isinstance(cfg, dict) or not cfg.get("dest"):
                raise ValueError(self.strings('backup_watch_invalid'))
        for key in ("last_processed_ids", "cc_watch_done", "cc_watch_pending"):
            if key in watch and not isinstance(watch[key], dict):
                raise ValueError(self.strings('backup_invalid_value').format(key=key))

    def _validate_backup(self, data, sections):
        for section in sections:
            expected = list if section == "queue" else dict
            if not isinstance(data[section], expected):
                raise TypeError(self.strings('backup_invalid_section').format(section=section))
        if "queue" in sections:
            self._validate_backup_queue(data["queue"])
        if "profiles" in sections:
            for profile in data["profiles"].values():
                if not isinstance(profile, dict) or not profile.get("src_id") or not profile.get("dest_id"):
                    raise ValueError(self.strings('backup_profile_incomplete'))
        if "watch" in sections:
            self._validate_backup_watch(data["watch"])
        if "stats" in sections:
            for key in ("task_stats", "speed_hist"):
                if key in data["stats"] and not isinstance(data["stats"][key], dict):
                    raise ValueError(self.strings('backup_invalid_value').format(key=key))

    def _cu_collect(self, sections):
        data = {}
        counts = []
        if "config" in sections:
            cfg_dump = {key: self.config[key] for key in self.config}
            data["config"] = cfg_dump
            counts.append(self.strings("backup_count").format(section="config", count=len(cfg_dump)))
        if "profiles" in sections:
            prof_dump = self._make_serializable(self.profiles)
            data["profiles"] = prof_dump
            counts.append(self.strings("backup_count").format(section="profiles", count=len(prof_dump)))
        if "watch" in sections:
            w_dump = {
                "watchlist": self._make_serializable(self.watchlist),
                "last_processed_ids": self._make_serializable(self.last_processed_ids),
                "cc_watch_done": self._make_serializable(self._cc_watch_done),
                "cc_watch_pending": self._make_serializable(self._cc_watch_pending),
            }
            data["watch"] = w_dump
            counts.append(self.strings("backup_count").format(section="watch", count=len(self.watchlist)))
        if "topics" in sections:
            t_dump = self._make_serializable(self.topic_mapping)
            data["topics"] = t_dump
            counts.append(self.strings("backup_count").format(section="topics", count=len(t_dump)))
        if "queue" in sections:
            q_dump = self._queue_snapshot()
            data["queue"] = q_dump
            counts.append(self.strings("backup_count").format(section="queue", count=len(q_dump)))
        if "stats" in sections:
            s_dump = {
                "task_stats": self._make_serializable(self.task_stats),
                "speed_hist": self._make_serializable(getattr(self, "speed_hist", {"forward": [], "bypass": []})),
            }
            data["stats"] = s_dump
            counts.append(self.strings("backup_count").format(section="stats", count=len(self.task_stats)))
        payload = {
            "module": "ChatCopy",
            "version": ".".join(__version__),
            "exported_at": self._now().isoformat(),
            "sections": list(sections),
            "data": data,
        }
        return payload, counts

    def _cu_apply_config(self, cfg_data):
        if not isinstance(cfg_data, dict):
            return 0
        applied = 0
        for key, raw in cfg_data.items():
            value = self._setting_value(key, raw, importing=True)
            if value is not None:
                self.config[key] = value
                applied += 1
        self._apply_log_level()
        return applied

    def _cu_import_profiles(self, payload, replace):
        if replace:
            self.profiles = {}
        self.profiles.update(payload)
        self._save_profiles()
        return len(payload)

    def _cu_import_watch(self, payload, replace):
        watchlist = payload["watchlist"]
        for cid in list(self._watch_states):
            if replace or cid in watchlist:
                self._clear_watch_buffers(cid)
        if replace:
            self.watchlist = {}
            self.last_processed_ids = {}
            self._cc_watch_done = {}
            self._cc_watch_pending = {}
        self.watchlist.update(watchlist)
        targets = {
            "last_processed_ids": self.last_processed_ids,
            "cc_watch_done": self._cc_watch_done,
            "cc_watch_pending": self._cc_watch_pending,
        }
        for name, target in targets.items():
            values = payload.get(name)
            if isinstance(values, dict):
                target.update(values)
        self._watch_entities.clear()
        self.set("watchlist", self.watchlist)
        self.set("last_processed_ids", self.last_processed_ids)
        self.set("cc_watch_done", self._cc_watch_done)
        self._save_watch_pending()
        return len(watchlist)

    def _cu_import_topics(self, payload, replace):
        if replace:
            self.topic_mapping = {}
        self.topic_mapping.update(payload)
        self._dest_topics_cache.clear()
        self.topic_info_cache.clear()
        self.set("topic_mapping", self.topic_mapping)
        return len(payload)

    def _cu_import_queue(self, payload, replace):
        incoming = self._paused_tasks(payload)
        if replace:
            self.task_queue = [task for task in self.task_queue if task["tid"] in self.active_dumps]
        existing = {task["tid"] for task in self.task_queue}
        added = [task for task in incoming if task["tid"] not in existing]
        self.task_queue.extend(added)
        self._save_tasks()
        return len(added)

    def _cu_import_stats(self, payload, replace):
        task_stats = payload.get("task_stats")
        if isinstance(task_stats, dict):
            if replace:
                self.task_stats = {}
            self.task_stats.update(task_stats)
            self.set("task_stats", self.task_stats)
        speed_hist = payload.get("speed_hist")
        if isinstance(speed_hist, dict):
            if replace:
                self.speed_hist = {"forward": [], "bypass": []}
            for key in ("forward", "bypass"):
                values = speed_hist.get(key)
                if isinstance(values, list):
                    self.speed_hist[key] = (self.speed_hist.get(key, []) + values)[-50:]
            self.set("speed_hist", self.speed_hist)
        return len(task_stats or {}) if isinstance(task_stats, dict) else 0

    def _cu_import(self, payload, wanted=None, replace=False):
        data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
        if not isinstance(data, dict):
            raise TypeError(self.strings('backup_invalid_json'))
        avail = [s for s in self._backup_sections_order if s in data]
        targets = [s for s in wanted if s in data] if wanted else avail
        if not targets:
            raise ValueError(self.strings('backup_no_sections'))
        self._validate_backup(data, targets)
        handlers = {
            "config": lambda: self._cu_apply_config(data["config"]),
            "profiles": lambda: self._cu_import_profiles(data["profiles"], replace),
            "watch": lambda: self._cu_import_watch(data["watch"], replace),
            "topics": lambda: self._cu_import_topics(data["topics"], replace),
            "queue": lambda: self._cu_import_queue(data["queue"], replace),
            "stats": lambda: self._cu_import_stats(data["stats"], replace),
        }
        report = []
        for section in targets:
            payload_section = data.get(section)
            if section == "config" or isinstance(payload_section, (dict, list)):
                count = handlers[section]()
                report.append(self.strings("backup_count").format(section=section, count=count))
        return report

    async def _cu_send_file(self, chat_id, sections, reply_to=None):
        payload, counts = self._cu_collect(sections)
        tag = "all" if len(sections) == len(self._backup_sections_order) else "-".join(sections)
        stamp = self._now().strftime("%Y%m%d_%H%M%S")
        bio = io.BytesIO(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
        bio.name = "ChatCopy_{}_{}.json".format(tag, stamp)
        cap = self.strings('cu_file_caption').format(tag=tag, counts=" | ".join(counts))
        await self.client.send_file(chat_id, bio, caption=cap, reply_to=reply_to)

    def _panel_export_view(self):
        text = self.strings('panel_export_text').format(
            config=len(self.config), profiles=len(self.profiles),
            watch=len(self.watchlist), ids=len(self.last_processed_ids),
            topics=len(self.topic_mapping), queue=len(self.task_queue),
            stats=len(self.task_stats),
        )
        btns = [
            [{"text": self.strings('btn_export_all'), "callback": self._panel_export_run, "args": ["all"]}],
            [{"text": self.strings('btn_profiles'), "callback": self._panel_export_run, "args": ["profiles"]},
             {"text": self.strings('btn_watch'), "callback": self._panel_export_run, "args": ["watch"]}],
            [{"text": self.strings('btn_export_config'), "callback": self._panel_export_run, "args": ["config"]},
             {"text": self.strings('btn_export_topics'), "callback": self._panel_export_run, "args": ["topics"]}],
            [{"text": self.strings('btn_export_queue'), "callback": self._panel_export_run, "args": ["queue"]},
             {"text": self.strings('btn_stats'), "callback": self._panel_export_run, "args": ["stats"]}],
            [{"text": self.strings('btn_import_merge'), "callback": self._panel_import_ask, "args": [False]},
             {"text": self.strings('btn_import_replace'), "callback": self._panel_import_ask, "args": [True]}],
            [{"text": self.strings('btn_back'), "callback": self._panel_settings}],
        ]
        return text, btns

    async def _panel_export(self, call):
        cid = self._call_chat_id(call) or self._last_panel_cid or 0
        for key in self._chat_id_variants(cid):
            ws = self._wizard_state.get(str(key))
            if ws and str(ws.get("step", "")).startswith("cu_import_"):
                self._wizard_state.pop(str(key), None)
        text, btns = self._panel_export_view()
        await self._inline_edit(call, text, reply_markup=btns)

    async def _panel_export_run(self, call, what):
        cid = self._call_chat_id(call) or self._last_panel_cid
        if not cid:
            return await call.answer(self.strings('ui__panel_export_run_1'), show_alert=True)
        secs = list(self._backup_sections_order) if what == "all" else [what]
        try:
            await self._cu_send_file(cid, secs)
            await call.answer(self.strings('ui__panel_export_run_2'))
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError) as e:
            await call.answer(self.strings('ui__panel_export_run_3').format(error=e), show_alert=True)

    async def _panel_import_ask(self, call, replace=False):
        cid = self._call_chat_id(call) or self._last_panel_cid or 0
        if not cid:
            return await call.answer(self.strings('ui__panel_export_run_1'), show_alert=True)
        self._last_panel_cid = cid
        self._wizard_state[str(cid)] = {
            "step": "cu_import_replace" if replace else "cu_import_merge",
            "cid": cid,
            "call": call,
            "replace": bool(replace),
        }
        if replace:
            mode_txt = self.strings('panel_import_replace')
        else:
            mode_txt = self.strings('panel_import_merge')
        text = self.strings('panel_import_text').format(mode=mode_txt)
        await self._inline_edit(
            call, text,
            reply_markup=[[{"text": self.strings('btn_back'), "callback": self._panel_export}]],
        )

    async def _cu_panel_import_apply(self, message, ws, cid):
        if self._is_command_text((getattr(message, "text", None) or "").strip()):
            return False
        if not getattr(message, "document", None):
            return False
        replace = bool(ws.get("replace", False))
        try:
            done_txt = await self._import_file(message, replace=replace)
        except (errors.RPCError, TimeoutError, OSError, ValueError, TypeError, json.JSONDecodeError) as e:
            await utils.answer(message, self.strings('ui__cu_panel_import_apply_1').format(error=html.escape(str(e))))
            return True
        for key in self._chat_id_variants(cid):
            self._wizard_state.pop(str(key), None)
        await self._finish_wizard_input(
            message, ws, done_txt,
            [[{"text": self.strings('btn_backups'), "callback": self._panel_export}],
             [{"text": self.strings('btn_back'), "callback": self._panel_settings}]],
            done_txt,
        )
        return True
