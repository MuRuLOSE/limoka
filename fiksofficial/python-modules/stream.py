
# scope: inline

import asyncio
import contextlib
import logging
import mimetypes
import os
import re
import shutil
import tempfile
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from herokutl.errors import RPCError

from .. import loader, utils
from ..inline.types import InlineCall

logger = logging.getLogger(__name__)
BITRATE = r"[1-9][0-9]{0,6}k\Z"
RTMP_URL = r"rtmps?://[^/\s]+(?:/[^\s]*)?\Z"
RESOLUTION = r"(?:[1-9][0-9]{0,3}[02468]x[1-9][0-9]{0,3}[02468])?\Z"
TYPE_ICON = {"video": "🎬", "audio": "🎵", "image": "🖼️"}
PRESETS   = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"]
TUNES     = ["zerolatency", "film", "animation", "grain", "stillimage", "fastdecode"]
SCALES    = ["off", "426x240", "640x360", "854x480", "1280x720", "1920x1080", "2560x1440"]
FPS_OPT   = [24, 25, 30, 48, 60]


def detect_type(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or ""
    if path.lower().endswith((".oga", ".ogg", ".opus", ".m4a")):
        return "audio"
    if mime == "image/gif":
        return "video"
    category = mime.partition("/")[0]
    return category if category in TYPE_ICON else "video"


def _media_extension(file):
    mime = file.mime_type or ""
    extension = {
        "audio/ogg": ".ogg",
        "audio/mp4": ".m4a",
        "audio/x-m4a": ".m4a",
        "audio/x-wav": ".wav",
        "audio/mpeg": ".mp3",
    }.get(mime) or file.ext or ""
    if not re.fullmatch(r"\.[a-zA-Z0-9]{1,10}", extension):
        return None
    guessed = mimetypes.guess_type("media" + extension)[0] or ""
    if guessed.partition("/")[0] in TYPE_ICON or extension in (".ogg", ".opus", ".m4a", ".wav"):
        return extension
    return None


def build_cmd(file_path: str, rtmp_url: str, cfg: dict) -> list:
    preset  = cfg.get("preset",     "veryfast")
    tune    = cfg.get("tune",       "zerolatency")
    vbr     = cfg.get("vbitrate",   "2000k")
    abr     = cfg.get("abitrate",   "128k")
    fps     = str(cfg.get("fps",    30))
    res     = cfg.get("resolution", None)
    threads = str(cfg.get("threads", 0))
    gop     = str(int(fps) * 2)
    bufsize = f"{int(vbr.removesuffix('k')) * 2}k"
    ftype = detect_type(file_path)

    # Each process plays one item. Only the queue worker decides when to loop.
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-re", "-protocol_whitelist", "file"]
    if ftype == "image":
        cmd += ["-loop", "1", "-framerate", fps]
    cmd += ["-i", file_path]
    if ftype == "audio":
        size = res or "1280x720"
        cmd += ["-f", "lavfi", "-i", f"color=c=black:s={size}:r={fps}",
                "-map", "1:v:0", "-map", "0:a:0", "-shortest"]
    else:
        if ftype == "image":
            cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-map", "0:v:0", "-map", "1:a:0"]
            if not cfg.get("loop", True):
                cmd += ["-t", "10"]
        else:
            cmd += ["-map", "0:v:0", "-map", "0:a:0?"]
        scale = res.replace("x", ":") if res else "ceil(iw/2)*2:ceil(ih/2)*2"
        cmd += ["-vf", f"scale={scale}"]

    return cmd + [
        "-c:v", "libx264", "-preset", preset, "-tune", tune, "-threads", threads,
        "-pix_fmt", "yuv420p", "-profile:v", "baseline",
        "-r", fps, "-g", gop, "-keyint_min", gop, "-sc_threshold", "0",
        "-b:v", vbr, "-maxrate", vbr, "-bufsize", bufsize,
        "-c:a", "aac", "-b:a", abr, "-ar", "44100", "-f", "flv", rtmp_url,
    ]

@loader.tds
class StreamMod(loader.Module):
    """📡 RTMP media streaming"""
    strings = {
        "name": "Stream",
        "status_active":  "▶️ <b>Stream is live</b>\n\n{icon} <code>{file}</code>\n⏱ Time: <b>{elapsed}</b>\n🔢 PID: <code>{pid}</code>\n📡 <code>{rtmp}</code>\n🎥 <b>{vbr}</b> | <b>{fps}fps</b> | <b>{preset}</b>\n🔊 <b>{abr}</b>\n📋 Queue: <b>{queue}</b>",
        "status_idle":    "⏸ <b>Stream is not active</b>",
        "status_queue":   "\n📋 Queue: <b>{n}</b>",
        "stopped":        "⏹ <b>Stream stopped.</b>",
        "no_rtmp":        "❌ <b>RTMP not configured!</b>\nTap a button to set it up.",
        "downloading":    "⏳ Downloading…",
        "dl_failed":      "❌ Failed to download file.",
        "start_failed":   "Could not start FFmpeg. Check the installation and stream settings.",
        "no_ffmpeg":      "Install FFmpeg and add it to PATH to start streaming.",
        "reconnecting":   "Reconnecting…",
        "invalid":        "Invalid value. Check the input format.",
        "queued":         "📋 Added to queue ({n})\n{icon} <code>{file}</code>",
        "not_running":    "Not running",
        "queue_empty":    "Queue is empty",
        "queue_header":   "📋 Queue:\n",
        "settings_title": "⚙️ <b>Stream settings</b>",
        "btn_stop":       "⏹ Stop",
        "btn_queue":      "📋 Queue",
        "btn_refresh":    "🔄 Refresh",
        "btn_settings":   "⚙️ Settings",
        "btn_status":     "📊 Status",
        "btn_back":       "🔙 Back",
        "btn_preset":     "🎞 Preset: {v}",
        "btn_tune":       "🎭 Tune: {v}",
        "btn_vbr":        "🎥 Video: {v}",
        "btn_abr":        "🔊 Audio: {v}",
        "btn_fps":        "📐 FPS: {v}",
        "btn_res":        "🖥 Res: {v}",
        "btn_threads":    "🧵 Threads: {v}",
        "btn_rtmps":      "📡 RTMP URL",
        "btn_key":        "🔑 Stream key",
        "btn_set_rtmps":  "📡 Set RTMP URL",
        "btn_set_key":    "🔑 Set stream key",
        "ph_vbr":         "Video bitrate, e.g. 2000k",
        "ph_abr":         "Audio bitrate, e.g. 128k",
        "ph_threads":     "Thread count (0 = auto)",
        "ph_rtmps":       "rtmp://a.rtmp.youtube.com/live2",
        "ph_key":         "Stream key...",
    }

    strings_ru = {
        "_cls_doc":       "📡 RTMP стриминг медиафайлов",
        "status_active":  "▶️ <b>Трансляция идёт</b>\n\n{icon} <code>{file}</code>\n⏱ Время: <b>{elapsed}</b>\n🔢 PID: <code>{pid}</code>\n📡 <code>{rtmp}</code>\n🎥 <b>{vbr}</b> | <b>{fps}fps</b> | <b>{preset}</b>\n🔊 <b>{abr}</b>\n📋 В очереди: <b>{queue}</b>",
        "status_idle":    "⏸ <b>Трансляция не активна</b>",
        "status_queue":   "\n📋 В очереди: <b>{n}</b>",
        "stopped":        "⏹ <b>Трансляция остановлена.</b>",
        "no_rtmp":        "❌ <b>RTMP не настроен!</b>\nНажми кнопку чтобы задать прямо сейчас.",
        "downloading":    "⏳ Скачиваю…",
        "dl_failed":      "❌ Не удалось скачать файл.",
        "start_failed":   "Не удалось запустить FFmpeg. Проверьте установку и настройки трансляции.",
        "no_ffmpeg":      "Чтобы запустить трансляцию, установите FFmpeg и добавьте его в PATH.",
        "reconnecting":   "Переподключение…",
        "invalid":        "Недопустимое значение. Проверьте формат ввода.",
        "queued":         "📋 Добавлено в очередь ({n} шт.)\n{icon} <code>{file}</code>",
        "not_running":    "Не запущено",
        "queue_empty":    "Очередь пуста",
        "queue_header":   "📋 Очередь:\n",
        "settings_title": "⚙️ <b>Настройки трансляции</b>",
        "btn_stop":       "⏹ Стоп",
        "btn_queue":      "📋 Очередь",
        "btn_refresh":    "🔄 Обновить",
        "btn_settings":   "⚙️ Настройки",
        "btn_status":     "📊 Статус",
        "btn_back":       "🔙 Назад",
        "btn_preset":     "🎞 Пресет: {v}",
        "btn_tune":       "🎭 Tune: {v}",
        "btn_vbr":        "🎥 Видео: {v}",
        "btn_abr":        "🔊 Аудио: {v}",
        "btn_fps":        "📐 FPS: {v}",
        "btn_res":        "🖥 Разр: {v}",
        "btn_threads":    "🧵 Треды: {v}",
        "btn_rtmps":      "📡 RTMP URL",
        "btn_key":        "🔑 Ключ",
        "btn_set_rtmps":  "📡 Задать RTMP URL",
        "btn_set_key":    "🔑 Задать ключ",
        "ph_vbr":         "Битрейт видео, напр. 2000k",
        "ph_abr":         "Битрейт аудио, напр. 128k",
        "ph_threads":     "Потоков (0 = авто)",
        "ph_rtmps":       "rtmp://a.rtmp.youtube.com/live2",
        "ph_key":         "Ключ трансляции...",
    }

    def __init__(self):
        self._proc: asyncio.subprocess.Process | None = None
        self._file: str | None = None
        self._started: float | None = None
        self._endpoint = ""
        self._failed = False
        self._queue: deque[str] = deque()
        self._qtask: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._generation = 0
        self.config = loader.ModuleConfig(
            loader.ConfigValue("rtmps", "", "Base RTMP URL (rtmp://...)",
                               validator=loader.validators.Hidden(loader.validators.RegExp(f"^$|^{RTMP_URL}"))),
            loader.ConfigValue("key", "", "Stream key", validator=loader.validators.Hidden()),
            loader.ConfigValue("preset",     "veryfast",   "x264 preset",
                               validator=loader.validators.Choice(PRESETS)),
            loader.ConfigValue("tune",       "zerolatency","x264 tune",
                               validator=loader.validators.Choice(TUNES)),
            loader.ConfigValue("vbitrate", "2000k", "Video bitrate (e.g. 1500k, 3000k)",
                               validator=loader.validators.RegExp(BITRATE)),
            loader.ConfigValue("abitrate", "128k", "Audio bitrate (e.g. 64k, 192k)",
                               validator=loader.validators.RegExp(BITRATE)),
            loader.ConfigValue("fps",        30,           "Frames per second",
                               validator=loader.validators.Integer(minimum=1, maximum=120)),
            loader.ConfigValue("resolution", "", "Output resolution (e.g. 1280x720, empty = no scaling)",
                               validator=loader.validators.RegExp(RESOLUTION)),
            loader.ConfigValue("threads",    0,            "FFmpeg thread count (0 = auto)",
                               validator=loader.validators.Integer(minimum=0, maximum=64)),
            loader.ConfigValue("loop",       True,         "Loop the file indefinitely",
                               validator=loader.validators.Boolean()),
            loader.ConfigValue("reconnect",  True,         "Auto-restart on stream disconnect",
                               validator=loader.validators.Boolean()),
        )

    def _s(self, key: str, **kw) -> str:
        return self.strings[key].format(**kw) if kw else self.strings[key]

    def _running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @staticmethod
    def _remove(path):
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove stream file %s", path, exc_info=True)

    async def _stop(self):
        async with self._lock:
            self._generation += 1
            self._failed = False
            if self._qtask:
                self._qtask.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._qtask
                self._qtask = None
            if self._running():
                with contextlib.suppress(ProcessLookupError):
                    self._proc.terminate()
                try:
                    await asyncio.wait_for(self._proc.wait(), timeout=5)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        self._proc.kill()
                    await self._proc.wait()
            if self._file:
                self._remove(self._file)
            while self._queue:
                self._remove(self._queue.popleft())
            self._proc = self._file = self._started = None

    async def on_unload(self):
        await self._stop()

    async def _launch(self, path: str):
        cfg = {k: self.config[k] for k in (
            "preset", "tune", "vbitrate", "abitrate", "fps", "threads", "resolution", "loop"
        )}
        if self._queue:
            cfg["loop"] = False
        rtmp = f"{(self.config['rtmps'] or '').rstrip('/')}/{self.config['key']}"
        endpoint = urlsplit(rtmp)
        if not endpoint.hostname or not re.fullmatch(RTMP_URL, rtmp) or not self.config["key"]:
            raise ValueError("Invalid RTMP destination")
        self._endpoint = utils.escape_html(f"{endpoint.scheme}://{endpoint.hostname}/***")
        self._proc = await asyncio.create_subprocess_exec(
            *build_cmd(path, rtmp, cfg),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._file = path
        self._started = time.monotonic()
        self._failed = False

    async def _watch(self):
        while True:
            code = await self._proc.wait()
            # Do not restart a broken input or configuration forever.
            disconnected = code and time.monotonic() - self._started >= 1
            if disconnected and self.config["reconnect"] and not self._queue:
                await asyncio.sleep(3)
            async with self._lock:
                repeat = (disconnected and self.config["reconnect"]) if code else self.config["loop"]
                self._failed = bool(code and not self._queue and not repeat)
                if self._queue or not repeat:
                    self._remove(self._file)
                    self._file = self._queue.popleft() if self._queue else None
                self._proc = self._started = None
                if self._file:
                    try:
                        await self._launch(self._file)
                    except (OSError, ValueError):
                        logger.warning("Unable to restart FFmpeg")
                        self._failed = True
                        self._remove(self._file)
                        self._file = None
                        while self._queue:
                            self._remove(self._queue.popleft())
                if not self._file:
                    self._qtask = None
                    return

    def _elapsed(self) -> str:
        if not self._started:
            return "00:00:00"
        e = int(time.monotonic() - self._started)
        return f"{e//3600:02d}:{(e%3600)//60:02d}:{e%60:02d}"

    def _status_text(self) -> str:
        if not self._running():
            if self._failed:
                return self._s("start_failed")
            txt = self._s("reconnecting" if self._qtask else "status_idle")
            if self._queue:
                txt += self._s("status_queue", n=len(self._queue))
            return txt
        ftype = detect_type(self._file or "")
        return self._s(
            "status_active",
            icon=TYPE_ICON.get(ftype, "📄"),
            file=os.path.basename(self._file or "?"),
            elapsed=self._elapsed(),
            pid=self._proc.pid if self._proc else "—",
            rtmp=self._endpoint,
            vbr=self.config["vbitrate"],
            fps=self.config["fps"],
            preset=self.config["preset"],
            abr=self.config["abitrate"],
            queue=len(self._queue),
        )

    def _res_label(self) -> str:
        r = self.config["resolution"]
        return r if r else "auto"

    def _thr_label(self) -> str:
        t = self.config["threads"]
        return str(t) if t else "auto"

    def _main_markup(self) -> list:
        return [
            [
                *([{"text": self._s("btn_stop"), "callback": self._cb_stop}] if self._qtask else []),
                {"text": self._s("btn_queue"), "callback": self._cb_queue},
                {"text": self._s("btn_refresh"), "callback": self._cb_refresh},
            ],
            [
                {"text": self._s("btn_settings"), "callback": self._cb_settings},
                {"text": self._s("btn_status"),   "callback": self._cb_status},
            ],
        ]

    def _settings_markup(self) -> list:
        return [
            [
                {"text": self._s("btn_preset",  v=self.config["preset"]), "callback": self._cb_set_preset},
                {"text": self._s("btn_tune",    v=self.config["tune"]),   "callback": self._cb_set_tune},
            ],
            [
                {"text": self._s("btn_vbr", v=self.config["vbitrate"]),
                 "input": self._s("ph_vbr"), "handler": self._ih_vbr},
                {"text": self._s("btn_abr", v=self.config["abitrate"]),
                 "input": self._s("ph_abr"), "handler": self._ih_abr},
            ],
            [
                {"text": self._s("btn_fps", v=self.config["fps"]),        "callback": self._cb_set_fps},
                {"text": self._s("btn_res", v=self._res_label()),         "callback": self._cb_set_res},
            ],
            [
                {"text": self._s("btn_threads", v=self._thr_label()),
                 "input": self._s("ph_threads"), "handler": self._ih_threads},
            ],
            [
                {"text": self._s("btn_rtmps"),
                 "input": self._s("ph_rtmps"), "handler": self._ih_rtmps},
                {"text": self._s("btn_key"),
                 "input": self._s("ph_key"),   "handler": self._ih_key},
            ],
            [{"text": self._s("btn_back"), "callback": self._cb_back}],
        ]

    async def _set_input(self, call, key, value):
        text = self._s("settings_title")
        try:
            if not value:
                raise ValueError
            if key == "rtmps" and not urlsplit(value).hostname:
                raise ValueError
            self.config[key] = value
        except (ValueError, loader.validators.ValidationError):
            text += "\n" + self._s("invalid")
        await call.edit(text, reply_markup=self._settings_markup())

    async def _ih_vbr(self, call: InlineCall, query: str):
        await self._set_input(call, "vbitrate", query.strip().lower())

    async def _ih_abr(self, call: InlineCall, query: str):
        await self._set_input(call, "abitrate", query.strip().lower())

    async def _ih_threads(self, call: InlineCall, query: str):
        await self._set_input(call, "threads", query.strip())

    async def _ih_rtmps(self, call: InlineCall, query: str):
        await self._set_input(call, "rtmps", query.strip().rstrip("/"))

    async def _ih_key(self, call: InlineCall, query: str):
        await self._set_input(call, "key", query.strip())

    async def _cb_refresh(self, call: InlineCall):
        await call.edit(self._status_text(), reply_markup=self._main_markup())

    async def _cb_status(self, call: InlineCall):
        await call.answer(self._elapsed() if self._running() else self._s("not_running"))

    async def _cb_stop(self, call: InlineCall):
        await self._stop()
        await call.edit(self._s("stopped"), reply_markup=self._main_markup())

    async def _cb_queue(self, call: InlineCall):
        if not self._queue:
            await call.answer(self._s("queue_empty"), show_alert=True)
            return
        lines = [f"{i}. {TYPE_ICON.get(detect_type(f), '📄')} {os.path.basename(f)}"
                 for i, f in enumerate(self._queue, 1)]
        await call.answer((self._s("queue_header") + "\n".join(lines))[:200], show_alert=True)

    async def _cb_back(self, call: InlineCall):
        await call.edit(self._status_text(), reply_markup=self._main_markup())

    async def _cb_settings(self, call: InlineCall):
        await call.edit(self._s("settings_title"), reply_markup=self._settings_markup())

    async def _cb_set_preset(self, call: InlineCall):
        cur = self.config["preset"]
        self.config["preset"] = PRESETS[(PRESETS.index(cur) + 1) % len(PRESETS)]
        await call.edit(self._s("settings_title"), reply_markup=self._settings_markup())

    async def _cb_set_tune(self, call: InlineCall):
        cur = self.config["tune"]
        self.config["tune"] = TUNES[(TUNES.index(cur) + 1) % len(TUNES)]
        await call.edit(self._s("settings_title"), reply_markup=self._settings_markup())

    async def _cb_set_fps(self, call: InlineCall):
        cur = self.config["fps"]
        self.config["fps"] = FPS_OPT[(FPS_OPT.index(cur) + 1) % len(FPS_OPT)] if cur in FPS_OPT else 30
        await call.edit(self._s("settings_title"), reply_markup=self._settings_markup())

    async def _cb_set_res(self, call: InlineCall):
        cur = self.config["resolution"] or "off"
        idx = SCALES.index(cur) if cur in SCALES else 0
        nxt = SCALES[(idx + 1) % len(SCALES)]
        self.config["resolution"] = "" if nxt == "off" else nxt
        await call.edit(self._s("settings_title"), reply_markup=self._settings_markup())

    @loader.command(ru_doc="[ответ на медиа] – запустить трансляцию")
    async def stream(self, message):
        """[reply to media] — start stream or add to queue"""
        if not self.config["rtmps"] or not self.config["key"]:
            await self.inline.form(
                self._s("no_rtmp"),
                message=message,
                reply_markup=[
                    [{"text": self._s("btn_set_rtmps"), "input": self._s("ph_rtmps"), "handler": self._ih_rtmps}],
                    [{"text": self._s("btn_set_key"),   "input": self._s("ph_key"),   "handler": self._ih_key}],
                ],
            )
            return

        generation = self._generation
        reply = await message.get_reply_message()
        if not reply or not reply.media:
            await self.inline.form(
                self._status_text(),
                message=message,
                reply_markup=self._main_markup(),
            )
            return

        if not shutil.which("ffmpeg"):
            return await utils.answer(message, self._s("no_ffmpeg"))

        extension = _media_extension(reply.file) if reply.file else None
        if not extension:
            return await utils.answer(message, self._s("dl_failed"))

        status = await utils.answer(message, self._s("downloading"))
        path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="stream_", suffix=extension, delete=False) as tmp:
                path = tmp.name
            if not await reply.download_media(file=path) or not os.path.getsize(path):
                return await utils.answer(status, self._s("dl_failed"))

            async with self._lock:
                if generation != self._generation:
                    text = self._s("stopped")
                elif self._qtask:
                    self._queue.append(path)
                    path = None
                    if self._running() and detect_type(self._file) == "image" and len(self._queue) == 1:
                        with contextlib.suppress(ProcessLookupError):
                            self._proc.terminate()
                    text = self._s("queued", n=len(self._queue),
                                   icon=TYPE_ICON[detect_type(self._queue[-1])],
                                   file=os.path.basename(self._queue[-1]))
                else:
                    try:
                        await self._launch(path)
                    except (OSError, ValueError):
                        text = self._s("start_failed")
                    else:
                        path = None
                        self._qtask = asyncio.create_task(self._watch())
                        text = None
        except (OSError, ValueError, RPCError):
            return await utils.answer(status, self._s("dl_failed"))
        finally:
            if path:
                self._remove(path)

        if text is None:
            # Allow immediate FFmpeg failures to reach the initial panel.
            await asyncio.wait({self._qtask}, timeout=0.5)
            text = self._status_text()
        await self.inline.form(text, message=status, reply_markup=self._main_markup())

    @loader.command(ru_doc="– панель управления трансляцией")
    async def streamctl(self, message):
        """– open stream control panel"""
        await self.inline.form(
            self._status_text(),
            message=message,
            reply_markup=self._main_markup(),
        )

    @loader.command(ru_doc="– остановить трансляцию и очистить очередь")
    async def streamstop(self, message):
        """– stop stream and clear queue"""
        await self._stop()
        await utils.answer(message, self._s("stopped"))