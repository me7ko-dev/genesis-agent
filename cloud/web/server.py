"""Етап 2: вход, уеб чат и сваляне на файловете от задачата; етап 3: плащане.

    python -m cloud.web.server add-user ivan@example.com        # отпечатва парола
    python -m cloud.web.server serve --data /srv/genesis/web --jobs /srv/jobs \\
        --env-file /srv/genesis/keys.env                          # 127.0.0.1:8080
    python -m cloud.web.server users | balance | grant | disable | enable |
        limits | invite | reconcile | reset-password              # оператор, само локално

Всяко съобщение в разговор е нов контейнер (cloud/runner/launch.py) върху
СЪЩАТА папка — файловете остават, историята е в /work/.genesis (task.py).
Само стандартната библиотека: услугата стои зад Cloudflare/Caddy с HTTPS, тук
е само приложението.

Какво пази:
  - вход с имейл и парола (scrypt); бисквитка HttpOnly + SameSite=Strict (+ Secure);
  - POST иска JSON и Origin от същия хост — чужда страница не може да праща
    от името на влязъл човек;
  - 5 грешни пароли за 15 мин → 429 (на имейл и на IP) — и грешната стара
    парола при смяна в „Сметка“ се брои там (2026-11-15);
  - разговорите и файловете на друг човек изглеждат като липсващи (404);
  - по един ход на човек, общо най-много `--workers` контейнера наведнъж;
  - файловете се сваля само като прикачени (никога не се показват в нашия
    произход), без символни връзки (кодът в контейнера е чужд) и само докато
    в разговора не върви ход;
  - качването (2026-11-12) е сурово тяло към /upload, само между ходовете,
    само в корена на папката и никога през връзка, оставена от контейнера;
  - етап 3 (2026-10-11): спрян профил няма сесия; таксата е от шлюза, не от
    контейнера; webhook-ът на Stripe е единственият POST без вход — пази го
    подписът; админ командите са само в командния ред.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import json
import logging
import os
import re
import secrets
import shutil
import signal
import sqlite3
import stat
import sys
import threading
import time
import unicodedata
import uuid
import zipfile
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from cloud.gateway import gateway as gw
from cloud.runner import launch
from cloud.web import billing, legal
from cloud.web.store import MICRO, SESSION_SECONDS, Store, check_new_password

log = logging.getLogger("genesis.cloud.web")

STATIC = Path(__file__).with_name("static")
COOKIE = "genesis_session"
MAX_BODY = 64 * 1024
DRAIN_MAX = 16 * 1024 * 1024   # колко от отказано тяло се прочита и изхвърля
MAX_WEBHOOK = 256 * 1024     # събитие от Stripe (сесия/фактура) е няколко KiB
MAX_TEXT = 4000
MAX_FILES = 1000
# Архивът „сваля всичко“ — не спира на MAX_FILES (одит 2026-10-11: при 1500
# файла в out/ result/report.pdf липсваше без знак). Над този брой — 413.
MAX_ZIP_FILES = 20000
MAX_ZIP_BYTES = 200 * 1024 * 1024
# Качване на файл в разговора (2026-11-12). Страницата за ранен достъп обещава
# „извади сумите от тези PDF фактури“, а чатът приемаше само 4000 знака текст.
# 25 MiB на файл: сканирана фактура е 0.2–3 MB, снимка от телефон 3–8 MB. Общо
# колкото архивът за сваляне — иначе „свали всички“ спира да работи.
MAX_UPLOAD = 25 * 1024 * 1024
MAX_UPLOAD_TOTAL = MAX_ZIP_BYTES
# На човек на ден (UTC), през всичките му разговори: таванът на разговор сам не
# пази диска — разговорите са без брой, а качването е без такса.
MAX_UPLOAD_DAY = 1024 * 1024 * 1024
UPLOAD_SECONDS = 300          # общ срок: сокетът чака 60 s на четене, не общо
UPLOAD_PART = ".upload-"      # недовършеното — до папката на разговора, не в нея
MAX_NAME_BYTES = 200
NOTE_FILES = 30               # колко имена влизат в бележката към модела
LOGIN_WINDOW = 15 * 60
LOGIN_FAILURES = 5
# Подразбиранията за всеки човек (2026-10-11) — профилът може да ги смени
# (`limits`). Ходовете на ден важат и без плащане: всеки ход е контейнер.
TURNS_PER_DAY = 50
# Текстът на живо на един ход (поток "delta", 2026-11-23) — краят му, ако е по-дълъг.
LIVE_MAX_CHARS = 64 * 1024
# Части в паметта на един ход най-много; над тях се слепват в една (ревю
# 2026-11-23: `текст + част` под общата ключалка беше квадратично копиране —
# хиляди бързи части от чуждия код в контейнера държаха ключалката на всички).
LIVE_MAX_CHUNKS = 256
# Части на ход най-много (след тях — пренебрегват се; крайният отговор пак идва).
LIVE_MAX_DELTAS = 20_000


class _LiveText:
    """Текстът на живо на един ход: части в deque с текуща дължина, орязани
    отпред до LIVE_MAX_CHARS. Добавянето е O(част) (слепването на LIVE_MAX_CHUNKS
    части е O(LIVE_MAX_CHARS) веднъж на 256 — линейно общо); целият низ се
    сглобява само при четене (live_text)."""

    __slots__ = ("chunks", "count", "size", "trimmed")

    def __init__(self) -> None:
        self.chunks: deque[str] = deque()
        self.size = 0
        self.count = 0
        self.trimmed = False

    def add(self, text: str) -> None:
        self.count += 1
        if len(text) >= LIVE_MAX_CHARS:
            self.chunks.clear()
            self.size, self.trimmed = 0, True
            text = text[-LIVE_MAX_CHARS:]
        self.chunks.append(text)
        self.size += len(text)
        while self.size > LIVE_MAX_CHARS:
            head = self.chunks.popleft()
            self.size -= len(head)
            self.trimmed = True
            if self.size < LIVE_MAX_CHARS:
                keep = head[len(head) - (LIVE_MAX_CHARS - self.size):]
                self.chunks.appendleft(keep)
                self.size += len(keep)
        if len(self.chunks) > LIVE_MAX_CHUNKS:
            self.chunks = deque(["".join(self.chunks)])

    def text(self) -> str:
        return ("…" if self.trimmed else "") + "".join(self.chunks)
MONTHLY_CAP = 2000 * MICRO
HIDDEN = ".genesis"          # историята на разговора (task.py) — не е за сваляне
# През колко секунди shutdown() почиства отново, докато чака живите ходове.
SHUTDOWN_POLL = 1.0
EXPIRE_EVERY = 3600.0         # срокът на разговорите (expire) — проход на всеки час

Runner = Callable[..., launch.Result]

_STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8"}
_SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                               "form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


class LoginBlocked(Exception):
    """Твърде много неуспешни опити — 429."""


class TurnRefused(Exception):
    """Ходът не започва: HTTP статус и обяснение за човека."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class App:
    """Всичко без HTTP: може да се тества и да се пусне с фалшив runner."""

    def __init__(self, store: Store, jobs_dir: Path, *, runner: Runner = launch.run_task,
                 workers: int = 2, limits: launch.Limits | None = None,
                 env_file: str | None = None, runtime: str | None = None,
                 secure_cookie: bool = True, trust_proxy: bool | str = False,
                 gateway: launch.Gateway | None = None, recover: bool = True,
                 cleanup: Callable[[], int] | None = None,
                 prices: billing.Prices | None = None, turns_per_day: int = TURNS_PER_DAY,
                 max_tokens_per_turn: int = launch.TASK_BUDGET,
                 monthly_cap: int = MONTHLY_CAP, stripe: billing.StripeConfig | None = None,
                 stripe_opener: billing.Opener | None = None,
                 legal_values: dict[str, str] | None = None, keep_days: int = 0) -> None:
        if prices is not None and gateway is None:
            # Без шлюза токените ги казва кодът в контейнера (2026-10-11).
            raise ValueError("плащането иска шлюза (--gateway-usage)")
        self.store = store
        self.jobs_dir = jobs_dir
        self.runner = runner
        self.limits = limits or launch.Limits()
        self.env_file = env_file
        self.runtime = runtime
        self.secure_cookie = secure_cookie
        self.trust_proxy = trust_proxy
        self.gateway = gateway
        self.prices = prices          # None = без плащане
        self.turns_per_day = turns_per_day
        self.max_tokens_per_turn = max_tokens_per_turn
        self.monthly_cap = monthly_cap  # µc
        if stripe is not None and (prices is None or not stripe.public_url):
            raise ValueError("Stripe иска плащане (--billing) и --public-url")
        self.stripe = stripe
        self.stripe_opener = stripe_opener
        # Данните на продавача за правните страници (--legal); {} = празни места.
        self.legal_values = legal_values or {}
        # След колко дни без ход разговорът се трие (expire); 0 = никога.
        self.keep_days = keep_days
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="turn")
        self._failures: dict[str, list[float]] = {}
        self._noted: dict[str, float] = {}     # ключ → кога заключването е записано
        self._lock = threading.Lock()
        # чат → колко сваляния текат сега. Брояч, не множество (одит
        # 2026-10-22): второ сваляне от същия разговор, докато първото още
        # тече, получаваше 409 „задачата още върви“, а задача нямаше. Свалянията
        # не си пречат — само нов ход чака да свършат.
        self._downloading: Counter[str] = Counter()
        # Качените след последния ход, по разговор — за бележката към модела.
        # Само в паметта: след рестарт моделът пак ги вижда в папката.
        self._uploaded: dict[str, list[str]] = {}
        self._uploading: set[str] = set()                 # разговори с качване в ход
        self._upload_day: dict[int, tuple[int, int]] = {}  # човек → (ден, байтове)
        # Текстът на модела, докато пристига (поток "delta", 2026-11-23), по ход.
        # Само в паметта, не в базата: частите са до ~4 на секунда и иначе пълнеха
        # web.db и тавана от 2000 събития на ход. Крайният отговор е в базата.
        self._live: dict[int, _LiveText] = {}
        self._cleanup = cleanup or launch.cleanup_leftovers
        self._stopping = threading.Event()
        self._futures: set[Future[None]] = set()
        if recover:
            self.recover()

    # ── старт и спиране ─────────────────────────────────────────────────────
    def recover(self) -> None:
        """При старт: контейнерите от предишния процес се убиват, после ходовете
        им стават „failed“ — в тази последователност, иначе човекът пуска нов
        ход в папка, в която старият контейнер още пише (деплой одит 2026-10-11:
        два genesis-task контейнера върху една jobs/1/<чат>). main() го вика
        ЧАК след като портът е зает — втори `serve`, който пада с „Address
        already in use“, не пипа ходовете и контейнерите на живия сървър."""
        self._cleanup()
        # Недовършени качвания от убит процес. Стоят до папките на разговорите
        # (jobs/<човек>/), където контейнерът не пише — връзка там няма кой да сложи.
        for part in self.jobs_dir.glob(f"*/{UPLOAD_PART}*"):
            with contextlib.suppress(OSError):
                if stat.S_ISREG(part.lstat().st_mode):
                    part.unlink()
        self.store.fail_unfinished("сървърът беше рестартиран по време на задачата")
        if self.prices is not None and self.gateway is not None:
            # Ходове без такса от предишния живот: срив между края и таксата,
            # или прекъснати от рестарта (горе) — шлюзът ги е таксувал.
            charged = billing.reconcile(self.store, self.prices, self.gateway.usage)
            if charged:
                print(f"сметка: таксувани {charged} хода от преди рестарта", file=sys.stderr)

    def shutdown(self) -> None:
        """SIGTERM/Ctrl+C: текущите задачи се спират (контейнерите им се убиват),
        чакащите не тръгват. Без това контейнер оставаше Up без срок."""
        self._stopping.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
        # Почиства се отново, докато има живи ходове (ревю 2026-10-11): ход,
        # минал проверката `_stopping` точно преди set(), пуска контейнера СЛЕД
        # първото почистване — тогава shutdown чакаше задачата до края ѝ (до
        # 600 s), контейнерът живееше, а ходът ставаше „ok“.
        while True:
            self._cleanup()
            with self._lock:
                running = set(self._futures)
            if not running or not wait(running, timeout=SHUTDOWN_POLL).not_done:
                break
        self.pool.shutdown(wait=True)

    # ── срок на разговорите ─────────────────────────────────────────────────
    def expire(self, now: float | None = None) -> int:
        """Трие разговорите без ход от `keep_days` дни — редовете и папката.

        Поверителността (2026-11-15) обещава срок {{СРОК_РАЗГОВОРИ}}, а нищо не
        триеше: с качването (фактури, до 1 GiB на човек на ден) дискът растеше
        без край. Не пипа разговор с ход в ход, с неокончателна сметка (като
        `forget`), със сваляне или качване в ход, нито такъв, чиято папка е
        пипана след срока (каченият файл не е ход — денят му е в папката)."""
        if self.keep_days <= 0:
            return 0
        before = (time.time() if now is None else now) - self.keep_days * 86400
        stale = [(uid, chat) for uid, chat in self.store.stale_chats(before)
                 if _untouched_since(self.workspace(uid, chat), before)]
        with self._lock:
            # Под заключването, с което start_turn и сваляне/качване започват:
            # след drop_chats разговорът го няма и те го отказват.
            stale = [(uid, chat) for uid, chat in stale if self._downloading[chat] <= 0]
            gone = self.store.drop_chats([chat for _, chat in stale], before)
            for chat in gone:
                self._uploaded.pop(chat, None)
        # Папката — след базата (като forget): ако триенето спре, следващият
        # проход я намира като папка без разговор.
        for uid, chat in stale:
            if chat in gone:
                _remove_tree(self.workspace(uid, chat))
        self._sweep_orphans(before)
        return len(gone)

    def _sweep_orphans(self, before: float) -> None:
        if not self.jobs_dir.is_dir():
            return
        for user_dir in self.jobs_dir.iterdir():
            if not user_dir.name.isdigit() or user_dir.is_symlink() or not user_dir.is_dir():
                continue
            for folder in user_dir.iterdir():
                if _CHAT_ID.fullmatch(folder.name) and _untouched_since(folder, before) \
                        and not self.store.has_chat(folder.name):
                    _remove_tree(folder)

    def expire_loop(self, every: float = EXPIRE_EVERY) -> None:
        """Нишката на `serve --keep-days`: проход веднага и после на всеки час."""
        while True:
            try:
                n = self.expire()
                if n:
                    print(f"срок: изтрити {n} разговора без ход от {self.keep_days} дни",
                          file=sys.stderr)
            except (OSError, sqlite3.Error) as e:
                print(f"срок: {type(e).__name__}: {e}", file=sys.stderr)
            if self._stopping.wait(every):
                return

    # ── вход ────────────────────────────────────────────────────────────────
    def _recent_failures(self, key: str) -> list[float]:
        now = time.time()
        with self._lock:
            kept = [t for t in self._failures.get(key, []) if now - t < LOGIN_WINDOW]
            self._failures[key] = kept
            return kept

    @staticmethod
    def _email_key(email: str) -> str:
        # Същото свеждане като store.check_password: „ivan@x.bg “ с интервал е
        # същият човек, а броячът беше нов за всеки вариант (одит 2026-10-07:
        # 12 грешни опита с 0..11 интервала — нито един 429).
        return f"e:{email.strip().lower()}"

    def _fresh_lockouts(self, keys: list[str], now: float) -> list[str]:
        """Под self._lock: от заключените `keys` — тези, чието заключване още не
        е записано в този прозорец. По един ред на ключ на 15 мин, не на всеки
        отказан опит: при налучкване с 1000 заявки/s базата не расте с тях."""
        self._noted = {k: t for k, t in self._noted.items() if now - t < LOGIN_WINDOW}
        fresh = [k for k in keys if k not in self._noted]
        for k in fresh:
            self._noted[k] = now
        return fresh

    def _note_lockouts(self, keys: list[str]) -> None:
        """Записва заключванията за cloud/monitor.py (2026-10-12) — само вида."""
        for k in keys:
            kind = "email" if k.startswith("e:") else "signup" if k.startswith("signup:") else "ip"
            # 429 на човека е по-важен от реда за наблюдението.
            with contextlib.suppress(sqlite3.Error):
                self.store.add_lockout(kind)

    def login_blocked(self, email: str, ip: str) -> bool:
        return any(len(self._recent_failures(k)) >= LOGIN_FAILURES
                   for k in (self._email_key(email), f"ip:{ip}"))

    def login(self, email: str, password: str, ip: str) -> str | None:
        """None при грешка ИЛИ при заключване. Опитът се записва като провал
        ПРЕДИ проверката на паролата и под заключване (одит 2026-10-07: 60
        паралелни опита минаваха проверката преди първият провал да е записан
        — 60 проверки, 0 × 429) и се маха само при успех."""
        keys = (self._email_key(email), f"ip:{ip}")
        stamp = time.time()
        with self._lock:
            now = time.time()
            for k in keys:
                self._failures[k] = [t for t in self._failures.get(k, []) if now - t < LOGIN_WINDOW]
            blocked = [k for k in keys if len(self._failures[k]) >= LOGIN_FAILURES]
            fresh = self._fresh_lockouts(blocked, now)
            if not blocked:
                for k in keys:
                    self._failures[k].append(stamp)
        if blocked:
            self._note_lockouts(fresh)
            raise LoginBlocked
        user_id = self.store.check_password(email, password)
        if user_id is None:
            return None
        with self._lock:
            self._failures.pop(self._email_key(email), None)
            ip_list = self._failures.get(f"ip:{ip}", [])
            if stamp in ip_list:
                ip_list.remove(stamp)
        return self.store.new_session(user_id)

    def signup(self, code: str, email: str, password: str, ip: str) -> str:
        """Регистрация с покана → жетон на сесия. ValueError с причината.

        Същата спирачка като входа, на IP (2026-10-11): опитът се брои като
        провал преди проверката и се маха само при успех — иначе поканите се
        налучкваха без таван (6-ият грешен код от един IP е 429)."""
        key = f"ip:{ip}"
        stamp = time.time()
        with self._lock:
            now = time.time()
            self._failures[key] = [t for t in self._failures.get(key, []) if now - t < LOGIN_WINDOW]
            blocked = len(self._failures[key]) >= LOGIN_FAILURES
            fresh = self._fresh_lockouts([f"signup:{key}"] if blocked else [], now)
            if not blocked:
                self._failures[key].append(stamp)
        if blocked:
            self._note_lockouts(fresh)
            raise LoginBlocked
        user_id = self.store.signup(code, email, password)
        with self._lock:
            ip_list = self._failures.get(key, [])
            if stamp in ip_list:
                ip_list.remove(stamp)
        return self.store.new_session(user_id)

    def change_password(self, user: dict[str, Any], token: str, old: str, new: str,
                        ip: str) -> bool:
        """Смяна от „Сметка“ (2026-11-15). False при грешна стара парола.

        Новата се проверява първо (400 без брояч — не казва нищо за старата).
        Грешната стара парола се брои към заключването на входа, на имейла и на
        IP, както /api/login: откраднатата бисквитка не дава безкрайно налучкване
        на паролата. При успех текущата сесия остава, другите се затварят."""
        check_new_password(new)
        keys = (self._email_key(user["email"]), f"ip:{ip}")
        stamp = time.time()
        with self._lock:
            now = time.time()
            for k in keys:
                self._failures[k] = [t for t in self._failures.get(k, []) if now - t < LOGIN_WINDOW]
            blocked = [k for k in keys if len(self._failures[k]) >= LOGIN_FAILURES]
            fresh = self._fresh_lockouts(blocked, now)
            if not blocked:
                for k in keys:
                    self._failures[k].append(stamp)
        if blocked:
            self._note_lockouts(fresh)
            raise LoginBlocked
        if not self.store.password_ok(user["id"], old):
            return False
        with self._lock:
            self._failures.pop(self._email_key(user["email"]), None)
            ip_list = self._failures.get(f"ip:{ip}", [])
            if stamp in ip_list:
                ip_list.remove(stamp)
        self.store.set_password(user["id"], new, keep_token=token)
        return True

    # ── сваляне ─────────────────────────────────────────────────────────────
    def begin_download(self, chat_id: str) -> bool:
        """Сваляне само между ходовете — и ход не започва, докато трае.

        Проверка „не е зает“ веднъж в началото не стигаше (одит 2026-10-07):
        ход, пуснат милисекунди след нея, подменяше папка с връзка посред
        архивирането и в zip-а влизаха файлове на сървъра."""
        with self._lock:
            if self.store.busy(chat_id=chat_id):
                return False
            self._downloading[chat_id] += 1
            return True

    def end_download(self, chat_id: str) -> None:
        with self._lock:
            self._downloading[chat_id] -= 1
            if self._downloading[chat_id] <= 0:
                del self._downloading[chat_id]

    # ── качване ─────────────────────────────────────────────────────────────
    def begin_upload(self, user_id: int, chat_id: str, length: int) -> str:
        """"" ако качването може да започне, иначе причината: "gone" (разговорът
        е изтрит), "busy" (върви ход),
        "uploading" (друго качване в същия разговор — двете биха минали заедно
        покрай тавана на папката) или "day" (дневният таван на човека).

        Държи разговора като свалянето (begin_download): само между ходовете —
        жив контейнер може да подмени име с връзка между проверката и записа —
        и докато трае, ход в този разговор не започва."""
        with self._lock:
            if self.store.chat(user_id, chat_id) is None:
                return "gone"   # изтрит от срока (expire) между обработчика и тук
            if self.store.busy(chat_id=chat_id):
                return "busy"
            if chat_id in self._uploading:
                return "uploading"
            day = int(time.time() // 86400)
            was, used = self._upload_day.get(user_id, (day, 0))
            if was != day:
                used = 0
            if used + length > MAX_UPLOAD_DAY:
                return "day"
            self._upload_day[user_id] = (day, used + length)
            self._uploading.add(chat_id)
            self._downloading[chat_id] += 1
            return ""

    def end_upload(self, user_id: int, chat_id: str, *, name: str = "", refund: int = 0) -> None:
        """Край на качването. `name` — качено е, следващият ход го казва на
        модела; `refund` — байтове, които не са стигнали до диска."""
        with self._lock:
            self._uploading.discard(chat_id)
            if refund:
                day, used = self._upload_day.get(user_id, (0, 0))
                self._upload_day[user_id] = (day, max(0, used - refund))
            if name:
                names = self._uploaded.setdefault(chat_id, [])
                if name not in names:
                    names.append(name)
        self.end_download(chat_id)

    # ── ходове ──────────────────────────────────────────────────────────────
    def workspace(self, user_id: int, chat_id: str) -> Path:
        return self.jobs_dir / str(user_id) / chat_id

    def limits_for(self, account: dict[str, Any]) -> tuple[int, int, int]:
        """(ходове на ден, токени на ход, месечен таван в µc) за този профил."""
        def pick(key: str, default: int) -> int:
            return default if account[key] is None else int(account[key])
        return (pick("turns_per_day", self.turns_per_day),
                pick("max_tokens_per_turn", self.max_tokens_per_turn),
                pick("monthly_cap", self.monthly_cap))

    def account_view(self, user: dict[str, Any]) -> dict[str, Any]:
        """Сметката на ТОЗИ човек за страницата „Сметка“. Без `ref` (Stripe
        номера, разбивка по модели) — те са за оператора."""
        uid = user["id"]
        account = self.store.account(uid)
        per_day, max_tokens, cap = self.limits_for(account)
        if self.prices is not None and self.gateway is not None:
            # Одит 2026-11-10: окончателната сметка се правеше само при нов ход —
            # на тих сървър страницата показваше „задържани … до ~17 мин“ и 2 часа
            # след изтичането на жетона (96.20 от 97.87 кр.).
            with self._lock:
                billing.settle(self.store, self.prices, self.gateway.usage, user_id=uid)
        balance = self.store.balance(uid)
        spent = self.store.month_spent(uid)
        prices = self.prices

        def offers(items: Any) -> list[dict[str, Any]]:
            # Само купуваемите: без price id бутонът би дал 400.
            return [{"id": o.id, "credits": o.credits, "price": o.price}
                    for o in items.values() if o.stripe_price]

        packs = offers(prices.packs) if prices else []
        plans = offers(prices.plans) if prices else []
        fmt = billing.fmt_credits
        return {
            "email": user["email"], "balance": fmt(balance), "balance_micro": balance,
            "held": fmt(self.held(uid)),
            "month_spent": fmt(spent), "monthly_cap": fmt(cap),
            "turns_today": self.store.turns_today(uid), "turns_per_day": per_day,
            "max_tokens_per_turn": max_tokens, "plan": account["plan"],
            "plan_ends": self.store.plan_ends(uid) if account["plan"] else None,
            "billing": prices is not None, "stripe": self.stripe is not None,
            "packs": packs, "plans": plans,
            # Stripe без нито един price_… в prices.json (2026-11-10): страницата
            # оставаше без бутон и без дума защо — сега казва „пиши ни“.
            # Одит 2026-11-10: абонат при цени само с планове (без пакети) виждаше
            # „зареждането с карта още не е включено“ — а то е включено и той плаща.
            "can_buy": self.stripe is not None and bool(packs or plans),
            "history": [{"at": e["created"], "kind": e["kind"], "credits": fmt(e["amount"]),
                         "turn_id": e["turn_id"]} for e in self.store.ledger_entries(uid, 50)],
        }

    def held(self, user_id: int) -> int:
        """µc, задържани за ходове с още жив жетон (0 без плащане)."""
        if self.prices is None:
            return 0
        return billing.held(self.store, self.prices, user_id)

    def _affordable(self, user_id: int, cap: int, prices: billing.Prices, budget: int) -> int:
        """Колко токена може да плати човекът за следващия ход — или TurnRefused.

        Таванът на токените в шлюза (жетонът на задачата) става толкова: шлюзът
        вече спира задачата на него, значи надхарчването е най-много грешката
        в оценката на шлюза. Неизхарченото от жетоните, които още живеят, е
        задържано (ревю 2026-10-11): иначе всеки ход харчеше и бюджета на
        предишния — жетонът му, записан в /work, важи до 11 мин след края."""
        assert self.gateway is not None   # prices без шлюз не тръгва (__init__)
        # Ходовете с изтекъл жетон — окончателно, преди да се смята задържаното.
        billing.settle(self.store, prices, self.gateway.usage, user_id=user_id)
        spent = self.store.month_spent(user_id)
        if spent >= cap:
            raise TurnRefused(402, f"достигна месечния си таван от {billing.fmt_credits(cap)} "
                                   "кредита — пиши ни, ако ти трябва повече")
        balance = self.store.balance(user_id)
        held = billing.held(self.store, prices, user_id)
        room = min(balance, cap - spent) - held
        left = room - prices.per_turn_micro
        if prices.max_rate:
            affordable = left // prices.max_rate
        else:
            affordable = budget if left >= 0 else -1
        if affordable < prices.min_turn_tokens:
            free = min(balance, cap - spent) - prices.per_turn_micro
            if held and (free // prices.max_rate if prices.max_rate
                         else (budget if free >= 0 else -1)) >= prices.min_turn_tokens:
                minutes = -(-(launch.token_ttl(self.limits) + billing.LATE_MARGIN) // 60)
                raise TurnRefused(402, f"{billing.fmt_credits(held)} кредита са задържани за "
                                       "последните ти задачи, докато изтече достъпът им до "
                                       f"моделите (до {minutes} мин след началото им) — опитай "
                                       "след малко или зареди от „Сметка“.")
            if cap - spent < balance:
                raise TurnRefused(402, f"достигна месечния си таван от {billing.fmt_credits(cap)} "
                                       "кредита — пиши ни, ако ти трябва повече")
            need = prices.per_turn_micro + prices.min_turn_tokens * prices.max_rate
            raise TurnRefused(402, f"балансът ти е {billing.fmt_credits(balance)} кредита — "
                                   f"за нова задача трябват поне {billing.fmt_credits(need)}. "
                                   "Зареди от „Сметка“.")
        return affordable

    def start_turn(self, user: dict[str, Any], chat_id: str, text: str) -> int:
        """Нов ход — или TurnRefused. Всички проверки са под заключването: два
        раздела не могат да минат едновременно покрай тях."""
        uid = user["id"]
        with self._lock:
            account = self.store.account(uid)
            if account["disabled"]:
                # Сесията вече е невалидна (session_user) — това е само втора стена.
                raise TurnRefused(403, "профилът е спрян — пиши на поддръжката")
            if self.store.chat(uid, chat_id) is None:
                # Изтрит (срокът, expire) между обработчика и тук — без ред в
                # chats ходът би останал сирак, а папката — без собственик.
                raise TurnRefused(404, "няма такъв разговор")
            if self.store.busy(user_id=uid) or self._downloading[chat_id] > 0:
                raise TurnRefused(409, "предишната ти задача още върви")
            per_day, budget, cap = self.limits_for(account)
            if self.store.turns_today(uid) >= per_day:
                raise TurnRefused(429, f"днешният лимит от {per_day} задачи е изчерпан — "
                                       "опитай пак утре")
            if budget <= 0:
                # Одит 2026-11-10: `limits --max-tokens 0` („0 спира човека“) пускаше
                # хода с жетон за 0 токена — всяко обръщение 429, ходът пада и се
                # таксува таксата на ход (3 хода: 100 → 94 кр.).
                raise TurnRefused(403, "лимитът ти на токени за задача е 0 — пиши на поддръжката")
            if self.prices is not None:
                budget = min(budget, self._affordable(uid, cap, self.prices, budget))
            # Таванът е лимитът (на сървъра или на профила), не подразбирането на
            # launch.Gateway (одит 2026-11-10): --max-tokens-per-turn 1000000 печаташе
            # „токени на ход 1000000“, а жетонът оставаше 300 000.
            gateway = (dataclasses.replace(self.gateway, budget=budget)
                       if self.gateway is not None else None)
            turn_id = self.store.add_turn(chat_id, text)
            # След всички откази: отказан ход не губи бележката за файловете.
            # В разговора остава написаното от човека; бележката е за модела —
            # без нея „тези фактури“ е гадаене кое в папката е ново.
            task_text = text + upload_note(self._uploaded.pop(chat_id, []))
            job = launch.new_task_name()
            usage_start = gw.usage_size(gateway.usage) if gateway is not None else 0
            if self.prices is not None and gateway is not None:
                # Името на задачата в шлюза — ПРЕДИ контейнера: срив посред хода
                # не губи сметката, reconcile при старт я намира по него. С
                # бюджета на жетона — от него е задържаното (billing.held), и
                # докъде е файлът на шлюза сега: по-рано редове на задачата
                # няма, четенето на сметката почва оттам (както usage_for).
                self.store.set_job(turn_id, job, gateway.budget, usage_start=usage_start)
        fut = self.pool.submit(self._run, turn_id, uid, task_text, self.workspace(uid, chat_id),
                               job, gateway, usage_start)
        with self._lock:
            self._futures.add(fut)
        fut.add_done_callback(self._forget)
        return turn_id

    def _event(self, turn_id: int, event: dict[str, Any]) -> None:
        """Събитие от контейнера. "delta" (2026-11-23) расте текста на живо в
        паметта: "start" го почва наново (следващ модел), без "start" след
        затворен поток — нищо (закъсняла част след крайния отговор). Всяко друго
        освен "progress"/"thinking" затваря потока и отива в базата."""
        kind = event.get("kind")
        if kind == "delta":
            text = event.get("text")
            if not isinstance(text, str):
                return
            with self._lock:
                live = self._live.get(turn_id)
                if event.get("start") is True:
                    # Нов опит: таванът на частите остава за целия ход.
                    count = live.count if live is not None else 0
                    live = self._live[turn_id] = _LiveText()
                    live.count = count
                elif live is None:
                    return
                # Кодът в контейнера е чужд: таван на броя и на размера.
                if live.count < LIVE_MAX_DELTAS:
                    live.add(text)
            return
        if kind == "delta_end":
            # Заявката свърши само с tool_calls: текстът на живо изчезва, а
            # самото събитие не е за базата (преглед на PR #133).
            with self._lock:
                self._live.pop(turn_id, None)
            return
        if kind not in ("progress", "thinking"):
            with self._lock:
                self._live.pop(turn_id, None)
        self.store.add_event(turn_id, event)

    def live_text(self, turn_id: int) -> str:
        with self._lock:
            live = self._live.get(turn_id)
            return live.text() if live is not None else ""

    def _forget(self, fut: Future[None]) -> None:
        with self._lock:
            self._futures.discard(fut)

    def _run(self, turn_id: int, user_id: int, text: str, workspace: Path, job: str,
             gateway: launch.Gateway | None, usage_start: int = 0) -> None:
        prices = self.prices if gateway is not None else None
        if self._stopping.is_set():
            # Ход, тръгнал след shutdown(), би пуснал контейнер след почистването.
            # Контейнер и жетон няма — няма и какво да се таксува (2026-10-11).
            self.store.drop_job(turn_id)
            self.store.finish_turn(turn_id, ok=False, tokens={}, seconds=0.0,
                                   error="сървърът спря по време на задачата — пусни я пак")
            return
        self.store.set_status(turn_id, "running")
        on_token: Callable[[int], None] | None = None
        minted = threading.Event()
        if prices is not None:
            # Жетонът се прави в run_task, след мрежата на задачата: дотогава —
            # оценка оттук (не NULL: settle смята NULL за „не е тръгнал“), а
            # on_token я сменя с истинското изтичане, преди контейнерът да
            # тръгне (ревю 2026-10-11: бавен docker демон — до 2×60 s по-късно).
            self.store.job_started(turn_id, billing.settle_after(time.time(),
                                                                 launch.token_ttl(self.limits)))

            def on_token(expires: int) -> None:
                minted.set()
                self.store.job_started(turn_id, expires + billing.LATE_MARGIN)
        ok, error, seconds = False, "", 0.0
        tokens: dict[str, int] = {}
        try:
            res = self.runner(text, workspace, limits=self.limits,
                              on_event=lambda e: self._event(turn_id, e),
                              env_file=self.env_file, runtime=self.runtime,
                              gateway=gateway, name=job, on_token=on_token)
            ok, error, tokens, seconds = res.ok, res.error, res.tokens, res.seconds
            if not ok and self._stopping.is_set():
                error = "сървърът спря по време на задачата — пусни я пак"
        except Exception as e:
            log.debug("ходът %s завърши с грешка", turn_id, exc_info=True)
            error = f"{type(e).__name__}: {e}"
        if prices is not None and gateway is not None:
            # Таксата ПРЕДИ края на хода (ревю 2026-10-11): докато е 'running',
            # човекът е зает и нов ход не минава приема с баланс без нея. И
            # провален ход се таксува: шлюзът вече е платил токените му.
            # Сметката е от файла на шлюза по името на задачата — същият път
            # като reconcile, независимо какво е върнал контейнерът. Грешка тук
            # не проваля хода: reconcile при следващия старт го таксува.
            try:
                lines = gw.usage_lines(gateway.usage, job, usage_start)
                if not minted.is_set() and not lines:
                    # Одит 2026-10-22: run_task се връща преди жетона, ако
                    # мрежата на задачата не стане (Docker демонът не отговаря).
                    # Таксата на ход се взимаше (2.00 кредита) и целият бюджет
                    # оставаше задържан ~17 мин — следващият ход беше 402 за
                    # жетон, който не съществува. Като drop_job при спиране:
                    # без жетон и без разход в шлюза няма такса и задържане.
                    self.store.drop_job(turn_id)
                    if not ok:
                        # Суровата грешка на Docker (пътят на сокета) е за оператора.
                        print(f"ход {turn_id}: контейнерът не тръгна: {error}", file=sys.stderr)
                        if not self._stopping.is_set():
                            error = "задачата не успя да тръгне — опитай пак след малко"
                else:
                    billing.charge_turn(self.store, prices, user_id, turn_id, lines)
            except Exception as e:  # noqa: BLE001 — вече се печата в stderr; reconcile при следващия старт го таксува
                print(f"сметка: ход {turn_id} не е таксуван: {type(e).__name__}: {e}",
                      file=sys.stderr)
        with self._lock:
            self._live.pop(turn_id, None)
        self.store.finish_turn(turn_id, ok=ok, error=error, tokens=tokens, seconds=seconds)
        if prices is not None and gateway is not None:
            # Покрай всеки ход — окончателната сметка на ходовете с изтекъл жетон
            # (и на хора, които не са пускали нищо оттогава).
            try:
                billing.settle(self.store, prices, gateway.usage)
            except Exception as e:  # noqa: BLE001 — вече се печата в stderr
                print(f"сметка: окончателната сметка не мина: {type(e).__name__}: {e}",
                      file=sys.stderr)


# ── файлове: кодът в контейнера е чужд, всичко от /work е недоверено ────────

# Ревю 2026-10-11: име извън UTF-8 (cp1251 от стар архив или от кода в
# контейнера) идва от os.walk като lone surrogates. JSON-ът и zip-ът гърмяха с
# тях, а пропускането им криеше файла без знак. Показва се с U+FFFD на
# мястото на всеки невалиден байт; за четене остава истинското име.
_SURROGATES = re.compile("[\ud800-\udfff]")


def _shown(workspace: Path, rel: str, used: set[str]) -> str:
    """Показаното име на `rel` — уникално в папката.

    Ревю 2026-10-11: две имена, различни само по невалидните байтове (или
    истинско „�.txt“ до невалидно), се показваха еднакво — find_file даваше
    винаги първото, а files.zip пишеше два записа с едно име и при разархивиране
    единият файл затриваше другия. При съвпадение се добавя „ (2)“, „ (3)“…
    Проверява се и диска, не само обходеното: показано име никога не е името
    на истински файл, затова safe_file(показано) не може да даде чужд файл."""
    shown = _SURROGATES.sub("�", rel)
    if shown == rel:
        return rel
    base = PurePosixPath(shown)
    n = 1
    while shown in used or os.path.lexists(workspace / shown):
        n += 1
        shown = str(base.with_name(f"{base.stem} ({n}){base.suffix}"))
    used.add(shown)
    return shown


def _walk(workspace: Path, limit: int) -> list[tuple[str, str, int]]:
    """До `limit` файла като (показано име, истинско име, размер)."""
    out: list[tuple[str, str, int]] = []
    used: set[str] = set()
    if not workspace.is_dir():
        return out
    for root, dirs, files in os.walk(workspace, followlinks=False):
        rel_root = Path(root).relative_to(workspace)
        dirs[:] = sorted(d for d in dirs if not (rel_root == Path(".") and d == HIDDEN)
                         and not (Path(root) / d).is_symlink())
        for name in sorted(files):
            p = Path(root) / name
            st = p.lstat()
            if not stat.S_ISREG(st.st_mode):
                continue  # символна връзка, fifo, устройство — не се дава
            rel = (rel_root / name).as_posix()
            out.append((_shown(workspace, rel, used), rel, st.st_size))
            if len(out) >= limit:
                return out
    return out


def list_files(workspace: Path, limit: int | None = None) -> list[dict[str, Any]]:
    """До `limit` файла (MAX_FILES по подразбиране)."""
    return [{"path": shown, "size": size}
            for shown, _, size in _walk(workspace, MAX_FILES if limit is None else limit)]


def find_file(workspace: Path, rel: str) -> Path | None:
    """Като safe_file, но намира и файл, показан с U+FFFD вместо истинското му
    име. Показаните имена са уникални (_shown), затова съвпадението е едно."""
    p = safe_file(workspace, rel)
    if p is None and "\ufffd" in rel:
        real = next((r for shown, r, _ in _walk(workspace, MAX_ZIP_FILES)
                     if shown == rel and r != rel), None)
        p = safe_file(workspace, real) if real is not None else None
    return p


def safe_file(workspace: Path, rel: str) -> Path | None:
    """Пътят до обикновен файл вътре в папката, или None. Без `..`, без
    абсолютни пътища, без символна връзка по пътя, без скритата история."""
    if not rel or "\\" in rel or ":" in rel or "\x00" in rel or rel.startswith("/"):
        return None
    parts = rel.split("/")  # не PurePosixPath: той мълчаливо маха "." и "//"
    if parts[0] == HIDDEN or any(p in ("", ".", "..") for p in parts):
        return None
    p = workspace
    for part in parts:
        p = p / part
        try:
            if stat.S_ISLNK(p.lstat().st_mode):
                return None
        except OSError:
            return None
    if not stat.S_ISREG(p.lstat().st_mode):
        return None
    if not p.resolve().is_relative_to(workspace.resolve()):
        return None
    return p


def read_file(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as f:
        return f.read()


def zip_files(workspace: Path) -> bytes | None:
    """Всички файлове в един zip, или None ако са над тавана."""
    files = _walk(workspace, MAX_ZIP_FILES + 1)
    if len(files) > MAX_ZIP_FILES or sum(size for _, _, size in files) > MAX_ZIP_BYTES:
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for shown, real, _ in files:
            p = safe_file(workspace, real)
            if p is not None:
                z.writestr(shown, read_file(p))
    return buf.getvalue()


# ── срок на разговорите ──────────────────────────────────────────────────────

_CHAT_ID = re.compile(r"[0-9a-f]{32}")


def _untouched_since(folder: Path, before: float) -> bool:
    """Папката (самата, не съдържанието — качване и ход я пипат) е от преди
    `before`, или я няма."""
    try:
        return folder.lstat().st_mtime < before
    except OSError:
        return True


def _remove_tree(folder: Path) -> None:
    """Папка на разговор — без да се следва връзка (кодът в контейнера е чужд;
    shutil.rmtree на Linux не следва връзките вътре)."""
    try:
        if folder.is_symlink() or not folder.is_dir():
            folder.unlink(missing_ok=True)
        else:
            shutil.rmtree(folder)
    except OSError as e:
        print(f"срок: {folder} не се изтри: {type(e).__name__}: {e}", file=sys.stderr)


# ── качване ──────────────────────────────────────────────────────────────────

# Знаци, които обръщат реда на показване: U+202E пред „fdp.exe“ се чете като exe.pdf.
_BIDI = frozenset("\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def upload_name(raw: str) -> str | None:
    """Името на качен файл, или None. Само в корена на папката: без разделители
    и `:` (safe_file не би го дал обратно), без водеща точка (.genesis е
    историята, .env — навик), без управляващи знаци (името се показва и влиза
    в текста към модела)."""
    if not raw or raw != raw.strip() or raw.startswith(".") or raw.endswith("."):
        return None
    if any(c in "/\\:" or c in _BIDI or unicodedata.category(c) in ("Cc", "Cs") for c in raw):
        return None
    try:
        if len(raw.encode("utf-8")) > MAX_NAME_BYTES:
            return None
    except UnicodeEncodeError:
        return None
    return raw


def upload_note(names: list[str]) -> str:
    if not names:
        return ""
    shown = ", ".join(names[:NOTE_FILES])
    more = f" и още {len(names) - NOTE_FILES}" if len(names) > NOTE_FILES else ""
    return f"\n\n[Качени файлове в работната папка: {shown}{more}]"


def _give_to_runner(path: Path) -> None:
    """Качен файл е на потребителя в контейнера (като папката му в
    prepare_workspace) — иначе задачата го чете, но не може да го промени."""
    chown = getattr(os, "chown", None)  # няма го на Windows (там се тества)
    try:
        if chown is None:
            raise OSError("no chown")
        chown(path, launch.RUNNER_UID, launch.RUNNER_UID)
        path.chmod(0o644)
    except OSError:
        path.chmod(0o666)


# ── HTTP ─────────────────────────────────────────────────────────────────────

def _with_cost(turn: dict[str, Any]) -> dict[str, Any]:
    """`cost` (кредити като низ) само ако ходът е таксуван; µc не излизат."""
    micro = turn.pop("cost_micro", None)
    if micro is not None:
        turn["cost"] = billing.fmt_credits(micro)
    return turn


_CHAT = re.compile(r"^/api/chats/([0-9a-f]{32})$")
_TURNS = re.compile(r"^/api/chats/([0-9a-f]{32})/turns$")
_FILES = re.compile(r"^/api/chats/([0-9a-f]{32})/files$")
_ZIP = re.compile(r"^/api/chats/([0-9a-f]{32})/files\.zip$")
_FILE = re.compile(r"^/api/chats/([0-9a-f]{32})/files/(.+)$")
_UPLOAD = re.compile(r"^/api/chats/([0-9a-f]{32})/upload$")
# До 18 цифри (одит 2026-10-22): 20 цифри гърмяха с OverflowError в sqlite,
# 5000 — с ValueError в int(); връзката се затваряше без отговор. Сега — 404.
_EVENTS = re.compile(r"^/api/turns/(\d{1,18})/events$")
_MAX_ROWID = 2**63 - 1


class Handler(BaseHTTPRequestHandler):
    # Сокетът чака най-много толкова и при четене, и при запис: свалящ,
    # който спре да чете, иначе държеше разговора заключен безкрайно (преглед
    # 2026-10-07 — нов ход връщаше 409 и след 30 s).
    timeout = 60
    server_version = "genesis-web"
    sys_version = ""
    app: App  # закача се от make_server

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"{self.address_string()} {format % args}\n")

    # ── помощни ──
    def _send(self, code: int, body: bytes, ctype: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in {**_SECURITY_HEADERS, **(headers or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, data: Any, headers: dict[str, str] | None = None) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode(),
                   "application/json; charset=utf-8", headers)

    def _error(self, code: int, message: str) -> None:
        self._json(code, {"error": message})

    def _ip(self) -> str:
        # Заглавие се вярва само от прокси, който го СЛАГА: зад Caddy клиентът
        # може да напише свой CF-Connecting-IP на всяка заявка и да получи нов
        # брояч за опити (одит 2026-10-07). Затова двата режима са отделни.
        if self.app.trust_proxy == "cloudflare":
            ip = self.headers.get("CF-Connecting-IP", "").strip()
            if ip:
                return ip
        elif self.app.trust_proxy:
            # От X-Forwarded-For — ПОСЛЕДНИЯТ адрес (добавен от нашия прокси);
            # първият е каквото клиентът е написал.
            fwd = self.headers.get("X-Forwarded-For", "")
            if fwd:
                return fwd.split(",")[-1].strip()
        return self.client_address[0]

    def _token(self) -> str:
        # На ръка, не със SimpleCookie (одит 2026-10-22): той спира мълчаливо
        # на първата бисквитка, която не харесва (consent={"ads":false},
        # theme=dark mode), и изпуска всички след нея — сесията изчезваше и
        # всеки адрес връщаше 401. Жетонът е token_urlsafe — няма какво да се
        # разкавичва. При две бисквитки с това име печели последната — както
        # при SimpleCookie досега (ревю 2026-10-22: първата се взимаше, а
        # браузърът праща първа тази с по-дълъг Path — подхвърлена от съседен
        # поддомейн с Path=/api, тя подменяше сесията на човека).
        token = ""
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                token = value.strip()
        return token

    def _user(self) -> dict[str, Any] | None:
        return self.app.store.session_user(self._token())

    def _cookie(self, value: str, max_age: int) -> str:
        parts = [f"{COOKIE}={value}", "Path=/", "HttpOnly", "SameSite=Strict", f"Max-Age={max_age}"]
        if self.app.secure_cookie:
            parts.append("Secure")
        return "; ".join(parts)

    def _drain(self, length: int, cap: int = DRAIN_MAX) -> None:
        """Изхвърля тялото на отказана заявка. Без това затварянето праща RST и
        клиентът губи отказа (шлюзът, 2026-11-05; тук 2026-11-10: 3 MB към
        /api/login → BrokenPipe в 3 от 20 проби вместо 413)."""
        left = min(length, cap)
        while left > 0:
            chunk = self.rfile.read(min(left, 65536))
            if not chunk:
                break
            left -= len(chunk)

    def _foreign_origin(self) -> bool:
        origin = self.headers.get("Origin")
        try:
            return bool(origin) and urlsplit(origin or "").netloc != self.headers.get("Host")
        except ValueError:
            # Одит 2026-11-10: `Origin: http://[` е ValueError в urlsplit — нишката
            # падаше с traceback и връзката се затваряше без отговор (без вход).
            return True

    def _body(self) -> dict[str, Any] | None:
        """JSON тялото на POST, или None (и отговорът вече е пратен)."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            self._drain(length)
            self._error(415, "очаква се JSON")
            return None
        if self._foreign_origin():
            self._drain(length)
            self._error(403, "чужд произход")
            return None
        if length < 0 or length > MAX_BODY:
            self._drain(length)
            self._error(413, "твърде голяма заявка")
            return None
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, RecursionError):   # "[" × 60 000 е RecursionError (2026-10-11)
            self._error(400, "невалиден JSON")
            return None
        if not isinstance(data, dict):
            self._error(400, "очаква се обект")
            return None
        try:
            # Одит 2026-10-22: половин двойка („\ud83d“ — текст, отрязан посред
            # емоджи) минава през json.loads, а sqlite гърмеше с
            # UnicodeEncodeError — връзката се затваряше без отговор.
            json.dumps(data, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            self._error(400, "текстът има невалиден знак (отрязан емоджи?)")
            return None
        return data

    # ── GET ──
    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        path = url.path
        if path in ("/", "/index.html", "/app.js", "/app.css"):
            f = STATIC / ("index.html" if path == "/" else path.lstrip("/"))
            self._send(200, f.read_bytes(), _STATIC_TYPES[f.suffix])
            return
        if path == "/healthz":
            self._json(200, {"ok": True})
            return
        if path.startswith("/legal/"):
            # Без вход (2026-11-13): условията се четат преди регистрация и плащане.
            page = path.removeprefix("/legal/")
            lang = "en" if parse_qs(url.query).get("lang") == ["en"] else "bg"
            if page not in legal.PAGES:
                self._error(404, "няма такава страница")
                return
            body = legal.render(page, lang, self.app.legal_values).encode()
            self._send(200, body, _STATIC_TYPES[".html"])
            return
        user = self._user()
        if user is None:
            self._error(401, "нужен е вход")
            return
        store = self.app.store
        if path == "/api/me":
            me = {"email": user["email"]}
            if self.app.prices is not None:
                me["balance"] = billing.fmt_credits(store.balance(user["id"]))
            self._json(200, me)
        elif path == "/api/account":
            self._json(200, self.app.account_view(user))
        elif path == "/api/chats":
            self._json(200, {"chats": store.chats(user["id"])})
        elif m := _CHAT.match(path):
            chat = store.chat(user["id"], m[1])
            if chat is None:
                self._error(404, "няма такъв разговор")
                return
            turns = store.turns(chat["id"])
            for t in turns:
                t["events"] = store.events(t["id"])
                _with_cost(t)
            self._json(200, {**chat, "turns": turns})
        elif m := _EVENTS.match(path):
            turn = store.turn(user["id"], int(m[1]))
            if turn is None:
                self._error(404, "няма такъв ход")
                return
            try:
                after = int(parse_qs(url.query).get("after", ["0"])[0])
            except ValueError:
                after = 0
            after = min(max(after, 0), _MAX_ROWID)  # иначе OverflowError в sqlite (2026-10-22)
            # "live" — текстът на модела, докато пристига (2026-11-23); само
            # докато тече, крайният отговор идва като събитие "assistant".
            # След събитията: _event маха текста ПРЕДИ да запише отговора, тоест
            # двете заедно не идват — иначе браузърът показваше отговора два пъти.
            events = store.events(turn["id"], after)
            live = self.app.live_text(turn["id"]) if turn["status"] == "running" else ""
            self._json(200, _with_cost({
                "status": turn["status"], "error": turn["error"], "tokens": turn["tokens"],
                "seconds": turn["seconds"], "events": events,
                "cost_micro": turn.get("cost_micro"), **({"live": live} if live else {})}))
        elif (m := _FILES.match(path)) or (m := _ZIP.match(path)) or (m := _FILE.match(path)):
            self._files(user, m)
        else:
            self._error(404, "няма такъв адрес")

    def _files(self, user: dict[str, Any], m: re.Match[str]) -> None:
        store = self.app.store
        chat = store.chat(user["id"], m[1])
        if chat is None:
            self._error(404, "няма такъв разговор")
            return
        ws = self.app.workspace(user["id"], chat["id"])
        if m.re is _FILES:
            # Едно отгоре — за да се знае, че списъкът е отрязан (2026-10-11).
            files = list_files(ws, MAX_FILES + 1)
            self._json(200, {"files": files[:MAX_FILES], "truncated": len(files) > MAX_FILES,
                             "busy": bool(store.busy(chat_id=chat["id"]))})
            return
        # Докато върви ход, кодът в контейнера може да подмени файл с връзка
        # между проверката и четенето. Затова се сваля само между ходовете —
        # и докато трае свалянето, нов ход в този разговор не започва.
        if not self.app.begin_download(chat["id"]):
            self._error(409, "задачата още върви — файловете ще са готови след нея")
            return
        try:
            if m.re is _ZIP:
                data = zip_files(ws)
                if data is None:
                    self._error(413, "файловете са твърде много или твърде големи за един архив")
                    return
                self._send(200, data, "application/octet-stream", {
                    "Content-Disposition": "attachment; filename*=UTF-8''genesis-files.zip"})
                return
            rel = unquote(m[2])
            p = find_file(ws, rel)
            if p is None:
                self._error(404, "няма такъв файл")
                return
            self._send_file(p, PurePosixPath(rel).name)
        finally:
            self.app.end_download(chat["id"])

    def _send_file(self, path: Path, name: str) -> None:
        """Един файл, на парчета — не целият в паметта (одит 2026-10-07: 3 GiB
        празен файл, направен от кода в контейнера, сваляше сървъра с MemoryError)."""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(path, flags)
        except OSError:
            self._error(404, "няма такъв файл")
            return
        with os.fdopen(fd, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            if size > MAX_ZIP_BYTES:
                self._error(413, "файлът е твърде голям за сваляне")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            headers = {**_SECURITY_HEADERS,
                       "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"}
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command == "HEAD":
                return
            left = size
            while left > 0:
                chunk = f.read(min(1 << 16, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    # ── POST ──
    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/stripe/webhook":
            # Преди _body(): подписът е върху суровите байтове, а Stripe не
            # праща Origin. Единственият POST без вход — пази го HMAC-ът.
            self._stripe_webhook()
            return
        if m := _UPLOAD.match(path):
            # Преди _body(): тялото е самият файл, не JSON.
            self._upload(m)
            return
        body = self._body()
        if body is None:
            return
        if path == "/api/login":
            email, password = str(body.get("email", "")), str(body.get("password", ""))
            ip = self._ip()
            try:
                token = self.app.login(email, password, ip)
            except LoginBlocked:
                self._error(429, "твърде много опити — опитай пак след 15 минути")
                return
            if token is None:
                self._error(401, "грешен имейл или парола")
                return
            self._json(200, {"ok": True}, {"Set-Cookie": self._cookie(token, SESSION_SECONDS)})
            return
        if path == "/api/signup":
            try:
                token = self.app.signup(str(body.get("code", "")), str(body.get("email", "")),
                                        str(body.get("password", "")), self._ip())
            except LoginBlocked:
                self._error(429, "твърде много опити — опитай пак след 15 минути")
                return
            except ValueError as e:
                self._error(400, str(e))
                return
            self._json(201, {"ok": True}, {"Set-Cookie": self._cookie(token, SESSION_SECONDS)})
            return
        user = self._user()
        if user is None:
            self._error(401, "нужен е вход")
            return
        store = self.app.store
        if path == "/api/logout":
            store.end_session(self._token())
            self._json(200, {"ok": True}, {"Set-Cookie": self._cookie("", 0)})
        elif path == "/api/checkout":
            self._checkout(user, body)
        elif path == "/api/subscription/cancel":
            self._cancel_plan(user)
        elif path == "/api/password":
            self._change_password(user, body)
        elif path == "/api/chats":
            title = str(body.get("title") or "Нов разговор").strip()
            self._json(201, {"id": store.new_chat(user["id"], title)})
        elif m := _TURNS.match(path):
            chat = store.chat(user["id"], m[1])
            if chat is None:
                self._error(404, "няма такъв разговор")
                return
            text = str(body.get("text", "")).strip()
            if not text or len(text) > MAX_TEXT:
                self._error(400, f"съобщението трябва да е между 1 и {MAX_TEXT} знака")
                return
            try:
                turn_id = self.app.start_turn(user, chat["id"], text)
            except TurnRefused as e:
                self._error(e.status, e.message)
                return
            self._json(202, {"turn_id": turn_id})
        else:
            self._error(404, "няма такъв адрес")


    # ── качване ──
    def _upload(self, m: re.Match[str]) -> None:
        """POST /api/chats/<id>/upload?name=<име> със суровите байтове на файла.

        application/octet-stream, не форма: такава заявка от чужда страница иска
        preflight, който тук няма кой да разреши (плюс Origin и SameSite=Strict).
        Всеки отказ първо изчита тялото — иначе клиентът вижда RST, не причината."""
        app = self.app
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else None
        except ValueError:
            length = None
        if length is not None and length < 0:
            length = None
        sent = length or 0

        def refuse(code: int, message: str, cap: int = DRAIN_MAX) -> None:
            self._drain(sent, cap)
            self._error(code, message)

        if self._foreign_origin():
            refuse(403, "чужд произход")
            return
        user = self._user()
        if user is None:
            refuse(401, "нужен е вход")
            return
        # Оттук нататък заявката е на влязъл човек: изчита се и файл до тавана,
        # за да стигне отказът (409 „още върви“) и при 20 MB тяло.
        cap = max(DRAIN_MAX, 2 * MAX_UPLOAD)
        chat = app.store.chat(user["id"], m[1])
        if chat is None:
            refuse(404, "няма такъв разговор", cap)
            return
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/octet-stream":
            refuse(415, "очаква се файл (application/octet-stream)", cap)
            return
        name = upload_name(parse_qs(urlsplit(self.path).query,
                                    keep_blank_values=True).get("name", [""])[0])
        if name is None:
            refuse(400, "името на файла не става: без /, \\, :, без точка отпред и "
                        f"до {MAX_NAME_BYTES} байта", cap)
            return
        if length is None:
            # Без дължина (chunked) няма как да се знае таванът предварително.
            self.close_connection = True
            self._error(411, "липсва Content-Length")
            self._linger()
            return
        if length == 0:
            self._error(400, "файлът е празен")
            return
        if length > MAX_UPLOAD:
            refuse(413, f"файлът е над {MAX_UPLOAD // (1024 * 1024)} MB", cap)
            return
        why = app.begin_upload(user["id"], chat["id"], length)
        if why:
            code, message = {
                "gone": (404, "няма такъв разговор"),
                "busy": (409, "задачата още върви — качи файла след нея"),
                "uploading": (409, "в този разговор вече се качва файл — изчакай го"),
                "day": (429, ("днешният лимит за качване "
                              f"({MAX_UPLOAD_DAY // (1024 * 1024)} MB) е изчерпан — опитай пак утре")),
            }[why]
            refuse(code, message, cap)
            return
        part: Path | None = None
        stored = ""
        held = True

        def release() -> None:
            """Преди отговора, не след него: клиентът праща следващия файл или
            задача веднага и получаваше 409 от вече свършило качване."""
            nonlocal held
            if held:
                held = False
                app.end_upload(user["id"], chat["id"], name=stored, refund=0 if stored else length)

        try:
            ws = app.workspace(user["id"], chat["id"])
            launch.prepare_workspace(ws)
            target = ws / name
            try:
                st: os.stat_result | None = target.lstat()
            except OSError:
                st = None
            if st is not None and stat.S_ISDIR(st.st_mode):
                release()
                refuse(409, "в разговора вече има папка с това име", cap)
                return
            replaced = st.st_size if st is not None and stat.S_ISREG(st.st_mode) else 0
            files = _walk(ws, MAX_ZIP_FILES + 1)
            total = sum(size for _, _, size in files) - replaced + length
            if total > MAX_UPLOAD_TOTAL or (not replaced and len(files) >= MAX_ZIP_FILES):
                release()
                refuse(413, "разговорът е пълен — файловете в него са над "
                            f"{MAX_UPLOAD_TOTAL // (1024 * 1024)} MB; започни нов разговор", cap)
                return
            # Недовършеното е ДО папката на разговора: контейнерът не я вижда,
            # а прекъснато качване не оставя половин файл с истинското име.
            part = ws.parent / f"{UPLOAD_PART}{uuid.uuid4().hex}"
            outcome = self._receive(part, length)
            if outcome != "ok":
                self.close_connection = True
                part.unlink(missing_ok=True)
                part = None
                release()
                if outcome == "slow":
                    self._error(408, "качването отне твърде дълго — опитай пак")
                elif outcome == "disk":
                    self._error(507, "на сървъра няма място — пиши на поддръжката")
                return  # "cut": връзката я няма, няма на кого да се отговори
            _give_to_runner(part)
            # replace сменя самото име: ако там има връзка, оставена от задачата,
            # изчезва връзката, не се пише в това, към което сочи.
            os.replace(part, target)
            part, stored = None, name
            release()
            self._json(201, {"path": name, "size": length})
        except OSError as e:
            print(f"качване: {type(e).__name__}: {e}", file=sys.stderr)
            self.close_connection = True
            if not stored:
                release()
                self._error(500, "файлът не се записа — опитай пак")
        finally:
            if part is not None:
                with contextlib.suppress(OSError):
                    part.unlink()
            release()

    def _receive(self, part: Path, length: int) -> str:
        """Тялото → `part`, на парчета. "ok", "cut" (връзката спря), "slow"
        (над общия срок) или "disk" (записът не мина)."""
        flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0))
        deadline = time.monotonic() + UPLOAD_SECONDS
        with os.fdopen(os.open(part, flags, 0o600), "wb") as f:
            left = length
            while left > 0:
                if time.monotonic() > deadline:
                    return "slow"
                try:
                    chunk = self.rfile.read(min(1 << 16, left))
                except OSError:
                    return "cut"
                if not chunk:
                    return "cut"
                try:
                    f.write(chunk)
                except OSError as e:
                    print(f"качване: записът спря: {type(e).__name__}: {e}", file=sys.stderr)
                    return "disk"
                left -= len(chunk)
        return "ok"

    def _linger(self) -> None:
        """След отказ на тяло без дължина: изчита каквото вече е дошло (до 1 s),
        за да не стане затварянето RST преди клиентът да е прочел отказа."""
        end = time.monotonic() + 1.0
        try:
            self.connection.settimeout(0.25)
            left = DRAIN_MAX
            while left > 0 and time.monotonic() < end:
                chunk = self.rfile.read1(65536)
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    # ── плащане ──
    def _stripe_webhook(self) -> None:
        app = self.app
        if app.stripe is None or app.prices is None:
            self._error(404, "няма такъв адрес")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length <= 0 or length > MAX_WEBHOOK:
            self._error(413, "тялото липсва или е твърде голямо")
            return
        payload = self.rfile.read(length)
        if not billing.verify_stripe_signature(payload, self.headers.get("Stripe-Signature", ""),
                                               app.stripe.webhook_secret):
            self._error(400, "невалиден подпис")
            return
        try:
            event = json.loads(payload)
        except (ValueError, RecursionError):
            self._error(400, "невалиден JSON")
            return
        if not isinstance(event, dict):
            self._error(400, "очаква се обект")
            return
        try:
            status, note = billing.handle_event(app.store, app.prices, event, live=app.stripe.live)
        except Exception as e:  # noqa: BLE001 — вече се печата в stderr
            # Всеки запис е един ред (или нищо) — Stripe ще опита пак.
            print(f"stripe: {event.get('id')}: {type(e).__name__}: {e}", file=sys.stderr)
            self._error(500, "грешка — ще се опита пак")
            return
        self._json(status, {"ok": status == 200, "note": note})

    def _checkout(self, user: dict[str, Any], body: dict[str, Any]) -> None:
        app = self.app
        if app.prices is None:
            self._error(404, "няма такъв адрес")
            return
        if app.stripe is None:
            self._error(503, "плащането още не е включено")
            return
        if body.get("pack"):
            offer, mode = app.prices.packs.get(str(body["pack"])), "payment"
        else:
            offer, mode = app.prices.plans.get(str(body.get("plan", ""))), "subscription"
        if offer is None or not offer.stripe_price:
            self._error(400, "няма такъв пакет или план")
            return
        account = app.store.account(user["id"])
        if mode == "subscription" and account["plan"]:
            self._error(409, "вече имаш абонамент")
            return
        kw = {"opener": app.stripe_opener} if app.stripe_opener is not None else {}
        try:
            url = billing.create_checkout(app.stripe, user_id=user["id"], email=user["email"],
                                          offer=offer, mode=mode, **kw)
        except billing.StripeError:
            self._error(502, "плащането не отговаря — опитай пак след малко")
            return
        self._json(200, {"url": url})


    def _change_password(self, user: dict[str, Any], body: dict[str, Any]) -> None:
        old, new = str(body.get("old", "")), str(body.get("new", ""))
        try:
            ok = self.app.change_password(user, self._token(), old, new, self._ip())
        except LoginBlocked:
            self._error(429, "твърде много опити — опитай пак след 15 минути")
            return
        except ValueError as e:
            self._error(400, str(e))
            return
        if not ok:
            # 403, не 401: 401 в страницата значи „излязъл си“ и показва входа.
            self._error(403, "грешна стара парола")
            return
        self._json(200, {"ok": True})

    def _cancel_plan(self, user: dict[str, Any]) -> None:
        app = self.app
        if app.prices is None or app.stripe is None:
            self._error(404, "няма такъв адрес")
            return
        customers = app.store.active_customers(user["id"])
        if not customers:
            self._error(409, "нямаш активен абонамент")
            return
        kw = {"opener": app.stripe_opener} if app.stripe_opener is not None else {}
        try:
            ends = billing.cancel_subscriptions(app.stripe, customers, **kw)
        except billing.StripeError:
            self._error(502, "Stripe не отговаря — опитай пак след малко")
            return
        if not ends:
            # В Stripe вече няма активен; customer.subscription.deleted идва
            # или е дошъл — планът изчезва с него.
            self._error(409, "абонаментът вече е спрян")
            return
        for customer, at in ends.items():
            app.store.set_cancel(customer, at)
        self._json(200, {"ends": app.store.plan_ends(user["id"]) or max(ends.values())})


# socketserver слуша с опашка 5: при 20 едновременни заявки Linux
# (syncookies) приема връзката и после я реже — клиентът получава
# ConnectionResetError вместо 409/429 (CI 3.13, 2026-10-11).
class _Server(ThreadingHTTPServer):
    request_queue_size = 128


def make_server(app: App, host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    server = _Server((host, port), handler)
    server.daemon_threads = True
    return server


# ── командите на оператора ───────────────────────────────────────────────────
# Само от командния ред, без HTTP (2026-10-11): до сървъра се стига през shell,
# който и без това е на оператора; админ адрес в уеба е още нещо за пазене.

def _who(store: Store, email: str) -> dict[str, Any] | None:
    user = store.user_by_email(email)
    if user is None:
        print(f"няма такъв човек: {email.strip().lower()}", file=sys.stderr)
    return user


def _admin(a: argparse.Namespace, store: Store) -> int:
    if a.cmd == "users":
        print(f"{'id':>4}  {'имейл':<32} {'спрян':<6} {'баланс':>10} {'месец':>10} "
              f"{'днес':>5}  план")
        for u in store.users():
            acc = store.account(u["id"])
            print(f"{u['id']:>4}  {u['email']:<32} {'да' if acc['disabled'] else '':<6} "
                  f"{billing.fmt_credits(store.balance(u['id'])):>10} "
                  f"{billing.fmt_credits(store.month_spent(u['id'])):>10} "
                  f"{store.turns_today(u['id']):>5}  {acc['plan']}")
        return 0
    if a.cmd == "invite":
        try:
            credits = billing.parse_credits(a.credits)
            if credits < 0:
                raise ValueError("кредитите на покана не са отрицателни")
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        public = (a.public_url or os.environ.get("GENESIS_PUBLIC_URL", "")).strip().rstrip("/")
        for code in store.new_invites(a.count, credits, a.note):
            print(f"{code}  {public}/?invite={code}" if public else code)
        return 0
    if a.cmd == "reconcile":
        try:
            prices = billing.load_prices(a.prices)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        n = billing.reconcile(store, prices, a.gateway_usage)
        print(f"таксувани ходове: {n}")
        return 0
    user = _who(store, a.email)
    if user is None:
        return 1
    uid = user["id"]
    if a.cmd == "balance":
        print(f"{user['email']}: {billing.fmt_credits(store.balance(uid))} кредита "
              f"(този месец похарчени {billing.fmt_credits(store.month_spent(uid))})")
        for row in store.ledger_entries(uid, 20):
            when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(row["created"]))
            print(f"  {when}  {row['kind']:<12} {billing.fmt_credits(row['amount']):>10}  "
                  f"{row['event_id']}  {row['ref'][:60] if row['kind'] != 'charge' else ''}")
        return 0
    if a.cmd == "grant":
        try:
            amount = billing.parse_credits(a.credits)
            if amount == 0:
                raise ValueError("нула кредита не е промяна")
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        store.add_entry(uid, f"admin:{uuid.uuid4()}", "grant" if amount > 0 else "adjust",
                        amount, ref=a.note)
        print(f"{user['email']}: {billing.fmt_credits(amount)} → баланс "
              f"{billing.fmt_credits(store.balance(uid))} кредита")
        return 0
    if a.cmd == "forget":
        why = store.forget(uid)
        if why:
            print(f"{user['email']}: не е изтрит — {why}", file=sys.stderr)
            return 1
        # Папките на разговорите (файловете от задачите) — след базата: ако
        # триенето спре по средата, човекът вече не може да влезе.
        folder = a.jobs / str(uid)
        if folder.is_dir() and not folder.is_symlink():
            shutil.rmtree(folder)
        print(f"{user['email']}: изтрит (deleted-{uid}@invalid); сметката остава за счетоводството")
        return 0
    if a.cmd == "reset-password":
        # 2026-11-15: човек, забравил паролата — операторът дава нова (възстановяване
        # по имейл няма, сървърът не праща поща). Спрян или изтрит профил — отказ:
        # нова парола не бива тихо да връща достъп, който е спрян нарочно.
        if user["email"].startswith("deleted-") and user["email"].endswith("@invalid"):
            print(f"{user['email']}: изтрит профил — нова парола няма", file=sys.stderr)
            return 1
        if store.account(uid)["disabled"]:
            print(f"{user['email']}: спрян профил — първо enable", file=sys.stderr)
            return 1
        password = secrets.token_urlsafe(12)
        store.set_password(uid, password)
        print(f"{user['email']}  парола: {password}")
        print("всички сесии са затворени", file=sys.stderr)
        return 0
    if a.cmd in ("disable", "enable"):
        store.set_disabled(uid, a.cmd == "disable")
        print(f"{user['email']}: {'спрян, сесиите са затворени' if a.cmd == 'disable' else 'пуснат'}")
        return 0
    # limits
    fields: dict[str, Any] = {}
    if a.clear:
        fields = {"turns_per_day": None, "max_tokens_per_turn": None, "monthly_cap": None}
    for key, value in (("turns_per_day", a.turns_per_day), ("max_tokens_per_turn", a.max_tokens)):
        if value is not None:
            if value < 0:
                # 2026-10-22: отрицателно се записваше без проверка.
                print("лимитите не са отрицателни (0 спира човека)", file=sys.stderr)
                return 2
            fields[key] = value
    if a.monthly_cap is not None:
        try:
            fields["monthly_cap"] = billing.parse_credits(a.monthly_cap)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
    store.set_account(uid, **fields)
    acc = store.account(uid)
    cap = acc["monthly_cap"]

    def shown(v: Any) -> Any:
        # Одит 2026-10-22: `v or 'подразбиране'` показваше 0 като подразбирането
        # (50 хода), а limits_for ползва 0 — човекът е спрян.
        return v if v is not None else "подразбиране"

    print(f"{user['email']}: ходове на ден {shown(acc['turns_per_day'])}, "
          f"токени на ход {shown(acc['max_tokens_per_turn'])}, "
          f"месечен таван {billing.fmt_credits(cap) if cap is not None else 'подразбиране'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Командите и флаговете — и за main, и за cloud/golive_check.py, който
    чете аргументите от /etc/default/genesis-web точно както serve."""
    p = argparse.ArgumentParser(description="Genesis онлайн — вход, чат, файлове.")
    sub = p.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add-user", help="нов човек (бета — само ръчно)")
    add.add_argument("email")
    add.add_argument("--data", type=Path, default=Path("/srv/genesis/web"))
    admin = {
        "users": sub.add_parser("users", help="всички хора: баланс, месец, днес, план"),
        "balance": sub.add_parser("balance", help="баланс и последните 20 реда"),
        "grant": sub.add_parser("grant", help="кредити на човек (отрицателно = корекция)"),
        "disable": sub.add_parser("disable", help="спира човека и затваря сесиите му"),
        "enable": sub.add_parser("enable", help="пуска спрян човек"),
        "reset-password": sub.add_parser(
            "reset-password", help="нова случайна парола; всички сесии се затварят"),
        "forget": sub.add_parser("forget", help="изтрива човека по искане (ОРЗД); сметката остава"),
        "limits": sub.add_parser("limits", help="лимити на един човек"),
        "invite": sub.add_parser("invite", help="нови покани (кодове за еднократна регистрация)"),
        "reconcile": sub.add_parser("reconcile", help="таксува ходовете без такса от шлюза"),
    }
    for name, sp in admin.items():
        sp.add_argument("--data", type=Path, default=Path("/srv/genesis/web"))
        if name in ("balance", "grant", "disable", "enable", "limits", "forget",
                    "reset-password"):
            sp.add_argument("email")
    admin["grant"].add_argument("credits", help="напр. 12.5 или -3")
    admin["grant"].add_argument("--note", default="")
    admin["limits"].add_argument("--turns-per-day", type=int)
    admin["limits"].add_argument("--max-tokens", type=int)
    admin["limits"].add_argument("--monthly-cap", help="кредити")
    admin["limits"].add_argument("--clear", action="store_true", help="обратно към подразбирането")
    admin["invite"].add_argument("--count", type=int, default=1)
    admin["invite"].add_argument("--credits", default="0", help="подарени кредити при регистрация")
    admin["invite"].add_argument("--note", default="")
    admin["invite"].add_argument("--public-url", default="")
    admin["forget"].add_argument("--jobs", type=Path, default=Path("/srv/jobs"))
    admin["reconcile"].add_argument("--gateway-usage", type=Path, required=True)
    admin["reconcile"].add_argument("--prices", type=Path, default=billing.PRICES)
    srv = sub.add_parser("serve")
    srv.add_argument("--data", type=Path, default=Path("/srv/genesis/web"))
    srv.add_argument("--jobs", type=Path, default=Path("/srv/jobs"))
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8080)
    srv.add_argument("--workers", type=int, default=2, help="контейнери наведнъж")
    srv.add_argument("--seconds", type=int, default=launch.Limits.seconds)
    srv.add_argument("--env-file", help="API ключовете (KEY=value на ред)")
    srv.add_argument("--runtime", help="напр. runsc (gVisor)")
    srv.add_argument("--gateway-usage", type=Path,
                     help="шлюз за моделите: JSONL на шлюза (ключовете не влизат в контейнера)")
    srv.add_argument("--insecure-cookie", action="store_true",
                     help="само за локален тест по http://")
    srv.add_argument("--trust-proxy", action="store_true",
                     help="IP от последния адрес в X-Forwarded-For (зад Caddy/nginx)")
    srv.add_argument("--trust-cloudflare", action="store_true",
                     help="IP от CF-Connecting-IP (само зад Cloudflare Tunnel)")
    srv.add_argument("--billing", action="store_true",
                     help="плащане с кредити (иска --gateway-usage)")
    srv.add_argument("--prices", type=Path, default=billing.PRICES,
                     help="цените (JSON), по подразбиране cloud/web/prices.json")
    srv.add_argument("--turns-per-day", type=int, default=TURNS_PER_DAY,
                     help="ходове на човек на ден (UTC), важи и без плащане")
    srv.add_argument("--max-tokens-per-turn", type=int, default=launch.TASK_BUDGET,
                     help="таван на токените на ход в шлюза")
    srv.add_argument("--monthly-cap", default=str(MONTHLY_CAP // MICRO),
                     help="месечен таван на харченето в кредити (с плащане)")
    srv.add_argument("--public-url", default="",
                     help="https://адресът на услугата (за Stripe; иначе GENESIS_PUBLIC_URL)")
    srv.add_argument("--legal", type=Path,
                     help="JSON с данните на продавача за правните страници (/legal/…)")
    srv.add_argument("--keep-days", type=int, default=0,
                     help="след колко дни без ход разговорът и файловете му се трият "
                          "(0 = никога; поверителността обещава срок — СРОК_РАЗГОВОРИ)")
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    # README-то казва „никога и двете“, а кодът приемаше и вярваше на
    # CF-Connecting-IP — зад Caddy клиентът си го пише сам и спирачката на
    # входа не спираше нищо (одит 2026-10-11: 12 × 401, нито един 429).
    if a.cmd == "serve" and a.trust_proxy and a.trust_cloudflare:
        print("--trust-proxy и --trust-cloudflare са взаимно изключващи се — избери едното",
              file=sys.stderr)
        return 2
    store = Store(a.data / "web.db")
    if a.cmd == "add-user":
        password = secrets.token_urlsafe(12)
        try:
            store.add_user(a.email, password)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        print(f"{a.email.strip().lower()}  парола: {password}")
        return 0
    if a.cmd != "serve":
        return _admin(a, store)
    try:
        monthly_cap = billing.parse_credits(a.monthly_cap)
    except ValueError as e:
        print(f"--monthly-cap: {e}", file=sys.stderr)
        return 2
    prices = None
    if a.billing:
        if not a.gateway_usage:
            print("плащането иска --gateway-usage: без шлюза токените ги казва кодът в контейнера",
                  file=sys.stderr)
            return 2
        try:
            prices = billing.load_prices(a.prices)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
    try:
        stripe = billing.StripeConfig.from_env(os.environ)
        if stripe is not None:
            if prices is None:
                raise ValueError("Stripe ключовете са зададени, а плащането не е (--billing)")
            public = a.public_url or os.environ.get("GENESIS_PUBLIC_URL", "")
            stripe = dataclasses.replace(stripe, public_url=billing.check_public_url(
                public, allow_http=a.insecure_cookie))
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    legal_values: dict[str, str] = {}
    if a.legal:
        try:
            legal_values = legal.load_values(a.legal)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
    gateway = None
    if a.gateway_usage:
        if not a.env_file:
            print("--gateway-usage иска --env-file с GATEWAY_SECRET", file=sys.stderr)
            return 2
        try:
            gateway = launch.Gateway.from_keys_file(Path(a.env_file), a.gateway_usage)
            if prices is not None:
                billing.check_models(prices, gateway.models)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
    app = App(store, a.jobs, workers=a.workers, limits=launch.Limits(seconds=a.seconds),
              env_file=a.env_file, runtime=a.runtime, secure_cookie=not a.insecure_cookie,
              trust_proxy="cloudflare" if a.trust_cloudflare else a.trust_proxy, gateway=gateway,
              recover=False, prices=prices, turns_per_day=a.turns_per_day,
              max_tokens_per_turn=a.max_tokens_per_turn, monthly_cap=monthly_cap, stripe=stripe,
              legal_values=legal_values, keep_days=max(0, a.keep_days))
    try:
        server = make_server(app, a.host, a.port)
    except OSError as e:
        # Портът е зает (друг `serve` върви): нищо от неговото не се пипа.
        print(f"{a.host}:{a.port} не може да се заеме: {e}", file=sys.stderr)
        app.pool.shutdown(wait=False)
        return 1
    app.recover()
    if app.keep_days:
        threading.Thread(target=app.expire_loop, name="expire", daemon=True).start()
    # systemd спира услугата със SIGTERM; без обработчик процесът умираше
    # веднага и контейнерите оставаха (деплой одит 2026-10-11).
    signal.signal(signal.SIGTERM, _interrupt)
    print(f"genesis web: http://{a.host}:{server.server_address[1]}", flush=True)
    try:
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    finally:
        server.server_close()
        app.shutdown()
    return 0


def _interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    sys.exit(main())
