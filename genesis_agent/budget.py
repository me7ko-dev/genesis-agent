#!/usr/bin/env python3
"""
genesis_agent.budget — token/call observability слой.

Единствената обща дупка във всичко построено в тази сесия (мисии, ensemble,
self-modify, 24/7 цикъл): всички минават през Brain.complete(),
но никой досега не четеше 'usage' полето от API отговора. Този модул го
пази — просто JSONL лог, никакви external dependencies, никога не хвърля.

Употреба:
    from genesis_agent.budget import record_usage, today_totals, daily_totals
    record_usage(provider="huggingface", model="Qwen2.5-Coder-32B-Instruct",
                 prompt_tokens=120, completion_tokens=340)
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterator
from datetime import date, datetime, timezone
from typing import Any

log = logging.getLogger("genesis.budget")

from genesis_agent.config import (
    CACHE_HISTORY_MAX_CHARS,
    CACHE_TRIM_CHUNK,
    DATA_DIR,
    ELIDE_OLD_WRITES,
    ELIDE_WRITE_ROUNDS,
    FRESH_TOOL_RESULTS,
    STALE_TOOL_RESULT_MAX_CHARS,
    TOOL_RESULT_MAX_CHARS,
)
from genesis_agent.vision import content_chars, is_attachment

LOG_PATH = DATA_DIR / "budget_log.jsonl"

# Маркерът, с който текстовият tool път (genesis_skills.parse_and_execute_tools
# → "[Резултат]:\n...") инжектира резултати като system съобщение. Native
# пътят ги слага като role="tool"; и двата трябва да минават през бюджета,
# иначе половината фронтенди го заобикалят тихо.
_TEXT_RESULT_PREFIX = "[Резултат]:"
# Инструкцията, която терминалът добавя след текстовите резултати. Държи се тук,
# за да може budget_history да я махне от СТАРИТЕ резултати (2026-10-11): 444
# знака в края изяждаха опашката на middle-out свиването — от изхода на pytest
# оставаха 286 знака срещу 728 при native, и всеки стар резултат я плащаше пак.
# Нужна е само на последния рунд.
# Работата е първа, обобщението — второ (2026-12-31, жив qwen3:4b-instruct след
# две четения): дотук текстът почваше с „ако е изпълнено — дай обобщение БЕЗ
# тагове“ и 0 от 3 опита продължаваха с редакцията, един с измислено „всички
# тестове са преминали“; с този ред — 4 от 4, и за 20 s вместо 150.
TEXT_RESULT_FOLLOWUP = (
    "\n\nПрочетеното още не променя нищо. Ако от заявката остава работа (редакция, "
    "запис, команда, тест) — извикай следващия инструмент СЕГА с таг, не го описвай. "
    "Само ако всичко поискано вече се вижда като изпълнено в резултат по-горе — дай "
    "кратко финално обобщение без тагове. "
    "ВАЖНО: ако някоя команда е отказана от оператора (SANDBOX DECLINED), "
    "но ДРУГ резултат по-горе вече доказва, че целта е постигната (напр. "
    "командата вече работи правилно) — не настоявай за отказаната команда, "
    "просто отчети успех с наличните доказателства.")

# Под този размер дедупликацията не си струва — препратката е по-дълга от
# самото съдържание ("✓ записано", "OK", кратък git status).
_DEDUP_MIN_CHARS = 200

# Държи се на едно място, защото clip_for_context() сравнява СПЕСТЕНОТО срещу
# дължината на самата бележка: две копия на този текст биха се разминали.
_CLIP_NOTICE_TEMPLATE = ("\n\n… [отрязани {cut} символа от средата — "
                         "операторът вижда пълния изход] …\n\n")
_DEDUP_NOTICE = ("[идентичен резултат — същото съдържание стои по-долу в този "
                 "разговор; не го извиквай пак, вече го имаш]")
# Когато и по-новото копие е старо и свито (2026-10-11): READ_FILE от 6 650
# знака стигаше до модела само като 2 074, а бележката забраняваше повторно
# четене — EDIT_FILE иска точния текст, моделът трябваше да гадае.
_DEDUP_NOTICE_CLIPPED = ("[идентичен резултат — по-новото копие по-долу също е "
                         "съкратено; ако ти трябва цялото, извикай пак]")


def clip_for_context(text: str, limit: int | None = None,
                     notice: str = _CLIP_NOTICE_TEMPLATE) -> str:
    """Реже ЕДИН tool резултат до config.TOOL_RESULT_MAX_CHARS, преди да влезе
    в историята на разговора. Операторът вижда пълния изход както винаги —
    конзолата и GUI-то не минават оттук; пести се само контекстът на модела.

    Защо изобщо: до момента целият изход на един tool влизаше в messages и
    оттам се препращаше пак на ВСЕКИ следващ рунд, докато не изпадне от
    прозореца. Един `cat` на голям лог или шумен `pip install` така се плаща
    по десет пъти. record_usage() по-долу го МЕРИ; това е другата половина —
    да го ограничи.

    Реже средата, не края: началото казва какво е тръгнало да се прави, краят
    носи изхода, който решава нещо (traceback, "Successfully installed",
    последните редове на лога). Средата на дълъг изход е точно частта, която
    никой не чете. Обичайното `text[:limit]` изхвърля именно грешката накрая и
    после моделът гадае защо е паднало.

    `notice` — друга бележка (с `{cut}`): докладът на под-агент не е изход,
    който операторът вижда цял (одит 2026-10-22).
    """
    if limit is None:
        limit = TOOL_RESULT_MAX_CHARS
    if limit <= 0 or len(text) <= limit:
        return text
    cut = len(text) - limit
    # Бележката за отрязването сама е ~90 символа, така че за текст малко над
    # тавана "свиването" произвеждаше ПО-ДЪЛЪГ низ от оригинала — плащаше се
    # повече за по-малко съдържание, и то мълчаливо. Свиваме само когато реално
    # спестява (намерено от tests/test_stress_invariants.py, не на око).
    if cut <= len(notice) + 16:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return (
        text[:head]
        + notice.format(cut=cut)
        + text[-tail:]
    )


def _without_followup(content: str) -> str:
    return content.removesuffix(TEXT_RESULT_FOLLOWUP)


def _is_tool_result(msg: dict) -> bool:
    """Съобщение, което носи ИЗХОД от инструмент — по който и от двата пътя."""
    if msg.get("role") == "tool":
        return True
    return (msg.get("role") == "system"
            and str(msg.get("content", "")).startswith(_TEXT_RESULT_PREFIX))


# Колко съобщения тръгват към модела — колкото беше deque(maxlen=30) на
# фронтендите. Досега таванът беше самият deque и режеше отпред посред хода:
# системния промпт, после заявката (виж request_window).
MAX_SENT_MESSAGES = 30


def request_window(messages, limit: int = MAX_SENT_MESSAGES) -> list[dict]:
    """Най-много `limit` съобщения към модела — без да се губи задачата.

    Водещите system съобщения и последното user съобщение (заявката, по която
    се работи) остават винаги; от останалото — най-новото, от цял рунд (без
    tool резултат, чието извикване е отрязано). 2026-09-30: без user
    съобщение ollama само „зарежда“ модела (done_reason=load, prompt=0) и
    отговаря празно — 13 от 210 bench разговора минаха на 8× по-бавния
    NVIDIA до края си, а той продължаваше без задачата."""
    msgs = list(messages)
    if limit <= 0 or len(msgs) <= limit:
        return msgs
    lead = 0
    while lead < len(msgs) and msgs[lead].get("role") == "system":
        lead += 1
    # Картинката от VIEW_IMAGE е user съобщение, но не е задачата (2026-10-15).
    users = [i for i in range(lead, len(msgs)) if msgs[i].get("role") == "user"
             and not is_attachment(msgs[i])]
    task = users[-1] if users else None
    pinned = msgs[:lead] + ([msgs[task]] if task is not None else [])
    before = msgs[lead:task] if task is not None else []
    after = msgs[task + 1:] if task is not None else msgs[lead:]
    room = max(limit - len(pinned), 0)
    after = _whole_rounds(after[-room:] if room else [])
    room -= len(after)
    before = _whole_rounds(before[-room:] if room > 0 else [])
    return msgs[:lead] + before + ([msgs[task]] if task is not None else []) + after


def cache_history(messages, *, max_chars: int | None = None,
                  chunk: int | None = None) -> list[dict]:
    """Историята за доставчик с prompt caching — само допълвана, както в Claude Code.

    Без свиване на стари резултати и без прозорец, който се плъзга с по едно:
    и двете сменят префикса на всеки рунд и кешът не се чете (виж
    config.CACHE_HISTORY_MAX_CHARS). Докато историята е под тавана, тя се
    праща непокътната. Над него отпадат най-старите съобщения след задачата —
    кратно на `chunk` (освен ако парчето би изяло последния рунд, виж долу),
    изчислено наново от самата история, без състояние. Броят на отпадналите само расте с допълването, затова между два
    скока префиксът е същият. Водещите system съобщения и последното user
    съобщение (задачата) остават винаги, както в request_window.
    """
    max_chars = CACHE_HISTORY_MAX_CHARS if max_chars is None else max_chars
    chunk = CACHE_TRIM_CHUNK if chunk is None else max(chunk, 1)
    msgs = list(messages)

    def size(items: list[dict]) -> int:
        # Картинката се брои като ~1.5K токена, не като base64 (2026-10-15).
        return sum(content_chars(m.get("content")) + len(str(m.get("tool_calls") or ""))
                   for m in items)

    if max_chars <= 0 or size(msgs) <= max_chars:
        return msgs
    lead = 0
    while lead < len(msgs) and msgs[lead].get("role") == "system":
        lead += 1
    head, body = msgs[:lead], msgs[lead:]
    users = [i for i, m in enumerate(body) if m.get("role") == "user" and not is_attachment(m)]
    task = users[-1] if users else None

    def fits(drop: int) -> bool:
        # Задачата е преди всичко отпаднало след нея — ако отпадне с парчето,
        # стои първа след system и редът остава хронологичен.
        pinned = [body[task]] if task is not None and task < drop else []
        return size(head) + size(pinned) + size(body[drop:]) <= max_chars

    # Последният цял рунд след задачата (извикването + резултатите му) не
    # отпада никога, както в request_window (одит 2026-10-22): парче от 20
    # прескачаше тялото — 4 четения по 40K или 10 рунда по 12.5K при тавана от
    # 120 000 → тръгваха само [system, задача], моделът не виждаше собственото
    # си последно извикване и го повтаряше.
    last = next((i for i in range(len(body) - 2, -1, -1)
                 if (task is None or i > task) and body[i].get("role") == "assistant"
                 and _is_tool_result(body[i + 1])), len(body))
    drop = 0
    while drop < last and not fits(drop):
        drop += chunk
    if drop > last:
        # Парчето прескача последния рунд: най-малкото отрязване до него, което
        # се събира. Префиксът и така се мени, докато сме в тази зона.
        drop = next((d for d in range(drop - chunk + 1, last + 1) if fits(d)), last)
    if drop >= last and last < len(body) and not fits(drop):
        # И последният рунд сам е над тавана: свитият изглед на всички.
        return budget_history(msgs)
    pinned = [body[task]] if task is not None and task < drop else []
    return head + pinned + _whole_rounds(body[drop:])


def _whole_rounds(tail: list[dict]) -> list[dict]:
    while tail and tail[0].get("role") == "tool":
        tail = tail[1:]
    return tail


# Маркерът за изпуснато съдържание (B.12, 2026-10-11). Сглобява се, вместо да
# стои буквално: genesis_skills._before_tool отказва запис, който го съдържа
# (слаб модел в текстов режим вижда WRITE_FILE({..., content: <маркер>}) и го
# копира като „код“), а Genesis редактира и собствения си код — буквален низ
# тук би блокирал всяко самопоправяне на този файл.
ELIDED_TAG = "genesis:" + "elided"
ELIDED_MARK = "⟦" + ELIDED_TAG
# Какво е „копие на маркера“ (ревю 2026-10-11): голото ASCII име се срещаше в
# легитимни команди и бележки — търсене за него, commit съобщение, .md, която
# го описва — и пазачът ги отказваше с подвеждащото „прочети файла“. Хваща се
# само формата, която _elide_old_writes слага: „⟦“ + името, или името + брой
# символи (същото, без скобата — heredoc в команда, сдъвкан до ASCII).
_ELIDED_COPY = re.compile(re.escape(ELIDED_MARK) + "|" + re.escape(ELIDED_TAG) + r"\s+\d+(?:\s|$)")
_ELIDE_KEYS = ("content", "old", "new")
_ELIDE_MIN_CHARS = 300


def carries_elided_mark(text: str) -> bool:
    """Дали текстът носи маркера, който _elide_old_writes слага на мястото на
    съдържанието (а не само назовава името му)."""
    return bool(_ELIDED_COPY.search(text))


def _norm_path(path: str) -> str:
    p = posixpath.normpath(path.replace("\\", "/"))
    return p.removeprefix("./")


def _function_of(tc: Any) -> dict:
    fn = tc.get("function") if isinstance(tc, dict) else None
    return fn if isinstance(fn, dict) else {}


def _parse_args(raw: Any) -> dict | None:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    try:
        args = json.loads(raw)
    except ValueError:  # отрязан JSON (виж brain._has_cut_tool_arguments) — не се пипа
        return None
    return args if isinstance(args, dict) else None


def _elide_old_writes(messages: list[dict], k: int) -> list[dict]:
    """Съдържанието на стари WRITE_FILE/EDIT_FILE аргументи → кратък маркер.

    Защо: файлът, който моделът е написал, пътува в аргументите на неговото
    извикване и се праща наново на всеки рунд, докато не изпадне от прозореца.
    bench_history (2026-10-11, seed 7) до рунд ~15 — 48% от заявката. Изпуска
    се, когато (а) по-късен WRITE_FILE пише същия път (старото вече не е
    текущо), или (б) извикването е на ≥ k рунда назад. Пътища, различни само
    по изписване, не се смятат за същия файл — безопасен пропуск.

    Само в изпратеното копие: входът не се мутира; ролите, id-тата, броят
    извиквания и tool съобщенията остават същите, тоест сдвояването при всеки
    доставчик (OpenAI, Anthropic tool_use/tool_result, текстов режим) е
    непокътнато. Текущият рунд не се пипа никога (k ≥ 2)."""
    k = max(int(k), 2)
    rounds = [i for i, m in enumerate(messages)
              if isinstance(m, dict) and m.get("role") == "assistant"
              and isinstance(m.get("tool_calls"), list) and m["tool_calls"]]
    if len(rounds) < 2:
        return list(messages)
    # Последният индекс, на който се пише всеки път — „по-късен запис“.
    last_write: dict[str, tuple[int, int]] = {}
    for i in rounds:
        for j, tc in enumerate(messages[i]["tool_calls"]):
            fn = _function_of(tc)
            args = _parse_args(fn.get("arguments"))
            if fn.get("name") == "WRITE_FILE" and args and isinstance(args.get("path"), str):
                last_write[_norm_path(args["path"])] = (i, j)
    out = list(messages)
    for age, i in enumerate(reversed(rounds)):
        if age == 0:
            continue
        msg = messages[i]
        calls = []
        changed = False
        for j, tc in enumerate(msg["tool_calls"]):
            fn = _function_of(tc)
            raw = fn.get("arguments")
            args = _parse_args(raw)
            path = args.get("path") if args else None
            if (args and fn.get("name") in ("WRITE_FILE", "EDIT_FILE") and isinstance(path, str)
                    and (age >= k or last_write.get(_norm_path(path), (i, j)) > (i, j))):
                new_args = {key: (f"{ELIDED_MARK} {len(v)} символа — НЕ е съдържание; "
                                  f"текущият вид: READ_FILE {path}⟧"
                                  if key in _ELIDE_KEYS and isinstance(v, str)
                                  and len(v) >= _ELIDE_MIN_CHARS else v)
                            for key, v in args.items()}
                if new_args != args:
                    packed: Any = (new_args if isinstance(raw, dict)
                                   else json.dumps(new_args, ensure_ascii=False))
                    tc = {**tc, "function": {**fn, "arguments": packed}}
                    changed = True
            calls.append(tc)
        if changed:
            out[i] = {**msg, "tool_calls": calls}
    return out


# Без системния промпт (него local_context го скъсява отделно): ~2600 токена, побира се и в 4096 с отговора; над това старото се свива, както за всички.
LOCAL_KEEP_CHARS = 6000


def budget_history(messages, *, fresh: int | None = None,
                   stale_limit: int | None = None) -> list[dict]:
    """Свива СТАРИТЕ tool резултати точно преди заявката тръгне към модела.

    Това е другата половина на clip_for_context() и същинската икономия.
    clip_for_context пази историята от абсурдни размери на входа, но не решава
    основния разход: един tool резултат се праща наново на ВСЕКИ следващ рунд,
    докато не изпадне от прозореца. На рунд 10 първият `pytest` изход се плаща
    за десети път, макар моделът да е реагирал на него още на рунд 2 — оттам
    нататък от него е нужно само "какво беше пуснато и как завърши".

    Затова: последните `fresh` резултата остават както са (моделът работи
    върху тях СЕГА), всичко по-старо пада до `stale_limit`. Свиването е
    същото middle-out — началото казва какво е било пуснато, краят как е
    завършило; изяжда се средата, която на този етап никой не чете.

    Никога не мутира входа и никога не пипа system промпта, ролите или
    tool_call_id-тата — връща нов списък с нови dict-ове само за съобщенията,
    които реално се свиват. Извикващият (Brain.complete) праща резултата;
    неговата собствена история остава пълна, за да може операторът да я
    запише/прегледа непокътната.
    """
    fresh = FRESH_TOOL_RESULTS if fresh is None else fresh
    stale_limit = STALE_TOOL_RESULT_MAX_CHARS if stale_limit is None else stale_limit
    msgs = list(messages)
    # Първо, за да важи и за ранните изходи по-долу (B.12, изключено по
    # подразбиране — виж config.ELIDE_OLD_WRITES).
    if ELIDE_OLD_WRITES:
        msgs = _elide_old_writes(msgs, ELIDE_WRITE_ROUNDS)
    if stale_limit <= 0:
        return request_window(msgs)

    # Локалният модел чете само новото, докато старото е непипнато. Махнатото указание от първия
    # резултат го караше да препрочете 1028 от 1626 токена: 12–15 s на ход (жив qwen3:4b, 2027-01-02).
    if os.environ.get("GENESIS_LOCAL_ONLY") == "1" and sum(len(str(m.get("content", ""))) for m in msgs[1:] if isinstance(m, dict)) <= LOCAL_KEEP_CHARS:
        return request_window(msgs)

    result_idx = [i for i, m in enumerate(msgs) if isinstance(m, dict) and _is_tool_result(m)]
    stale = set(result_idx[:-fresh] if fresh > 0 else result_idx)

    # Дедупликация: моделът често пуска ЕДНО И СЪЩО нещо по няколко пъти в
    # една сесия — препрочита същия файл преди да го редактира, пуска същия
    # `pytest` след всяка поправка, повтаря `git status`. Всяко копие досега
    # се плащаше отделно и на всеки следващ рунд. Пазим НАЙ-НОВОТО срещу всяко
    # съдържание (то е това, върху което се работи) и заменяме по-старите
    # копия с един ред препратка. Кратките резултати се пропускат — при тях
    # препратката би била по-дълга от самото съдържание.
    latest_of: dict[str, int] = {}
    for i in result_idx:
        content = str(msgs[i].get("content", ""))
        if len(content) >= _DEDUP_MIN_CHARS:
            latest_of[content] = i
    duplicates = {i for i in result_idx
                  if latest_of.get(str(msgs[i].get("content", ""))) not in (None, i)}
    if not stale and not duplicates:
        return request_window(msgs)

    out = []
    for i, m in enumerate(msgs):
        if i in duplicates:
            content = str(m.get("content", ""))
            kept = latest_of[content]
            clipped = kept in stale and len(_without_followup(content)) > stale_limit
            m = {**m, "content": _DEDUP_NOTICE_CLIPPED if clipped else _DEDUP_NOTICE}
        elif i in stale:
            content = str(m.get("content", ""))
            if m.get("role") == "system" and content.endswith(TEXT_RESULT_FOLLOWUP):
                content = _without_followup(content)
                m = {**m, "content": content}
            if len(content) > stale_limit:
                m = {**m, "content": clip_for_context(content, limit=stale_limit)}
        out.append(m)
    return request_window(out)


# Над това историята за доставчик с кеш по префикс пак се свива както за
# всички: ~100K токена кирилица, под прозореца на Claude (200K) с място за отговор.
CACHE_STABLE_MAX_CHARS = 300_000
# Прозорецът се мести на скокове: с отрязване по едно съобщение началото на
# историята се сменяше на всеки ход и кешът не съвпадаше никога.
CACHE_STABLE_WINDOW_STEP = 10


def cache_stable_history(messages, *, limit: int = MAX_SENT_MESSAGES,
                         step: int = CACHE_STABLE_WINDOW_STEP,
                         max_chars: int = CACHE_STABLE_MAX_CHARS) -> list[dict] | None:
    """Историята за `claude -p`: каквото е пратено веднъж, не се пипа.

    budget_history свива всеки стар резултат с напредването на хода — байтове
    в средата на историята се сменят между заявките. Кешът на Anthropic е
    съвпадение по префикс, тоест след първата промяна всичко се записва
    наново (1.25× цената на входа) вместо да се прочете (0.1×). Мерено
    2026-10-12, orders-api с абонамента: 5-и и 6-и ход записват по 25–30K и
    четат само системния промпт. Тук: без свиване на старите резултати и
    прозорец, който се мести на стъпки от `step` съобщения.

    None, когато историята е над `max_chars` — тогава важи budget_history."""
    msgs = list(messages)
    excess = len(msgs) - limit
    if limit > 0 and excess > 0:
        drop = -(-excess // max(step, 1)) * max(step, 1)
        msgs = request_window(msgs, max(len(msgs) - drop, 1))
    if sum(content_chars(m.get("content")) for m in msgs) > max_chars:
        return None
    return msgs


# Слушатели на текущия процес (`genesis -p --output-format json`): всеки запис
# отива и в тях. Лога не става за това — в него пишат и други процеси (чатът,
# bench-ът) едновременно, а „кои записи са от този ход“ не личи от него.
_collectors: list[list[dict]] = []


@contextlib.contextmanager
def collect() -> Iterator[list[dict]]:
    """Записите на record_usage, докато трае блокът — моделите и токените на
    един ход, точно както доставчикът ги е отчел (2026-10-15)."""
    bucket: list[dict] = []
    _collectors.append(bucket)
    try:
        yield bucket
    finally:
        with contextlib.suppress(ValueError):
            _collectors.remove(bucket)


def record_usage(*, provider: str, model: str, prompt_tokens: int,
                  completion_tokens: int, context: str = "",
                  cached_read_tokens: int = 0,
                  cached_write_tokens: int = 0,
                  cost_usd: float | None = None,
                  audio_seconds: float = 0.0) -> None:
    """Append-only запис. Безопасно — никога не хвърля (логването не бива
    да чупи мисии).

    `cached_*` идват от доставчици с prompt caching (Anthropic ги връща като
    `cache_read_input_tokens`/`cache_creation_input_tokens`). Стоят отделно от
    `prompt_tokens`, защото се таксуват различно — прочитането от кеша е
    порядък по-евтино от същите токени, изпратени наново. Нула при доставчик
    без кеш е нормално; нула при повтарящи се заявки към Anthropic значи, че
    префиксът се разваля някъде.
    """
    try:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "provider": provider,
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "cached_read_tokens": cached_read_tokens,
            "cached_write_tokens": cached_write_tokens,
            "context": context[:120],
        }
        # Цена само когато е известна: `claude` CLI я казва сам (total_cost_usd),
        # за Anthropic API я смята brain по таблицата в anthropic_spend
        # (2026-10-22); непознат модел → без цена, не грешна.
        if cost_usd is not None:
            entry["cost_usd"] = float(cost_usd)
        # Говор → текст (genesis_agent.voice, 2026-10-15): таксува се по
        # секунди аудио, не по токени — Groq Whisper има отделен лимит
        # (секунди на час/ден), който `genesis budget` иначе не показва.
        if audio_seconds:
            entry["audio_seconds"] = round(float(audio_seconds), 2)
        for bucket in tuple(_collectors):   # копие: друга нишка може да затвори своя блок
            bucket.append(entry)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        log.debug("разходът не се записа в бюджетния лог", exc_info=True)


def _read_entries():
    if not LOG_PATH.exists():
        return
    try:
        with LOG_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception as e:
                    log.debug("budget: пропускам развален JSONL ред: %s", e, exc_info=True)
                    continue
                # Валиден JSON, но не запис (`7`, `[...]`) сриваше `genesis budget`.
                if isinstance(entry, dict):
                    yield entry
    except OSError as e:
        log.debug("budget: не мога да прочета %s: %s", LOG_PATH, e)
        return


def _add_audio(totals: dict, prov: str, entry: dict) -> None:
    """Секундите аудио — само ако ги има, за да не се мени видът на
    отчета за всички, които не ползват глас."""
    seconds = entry.get("audio_seconds")
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return
    totals["audio_seconds"] = round(totals.get("audio_seconds", 0.0) + seconds, 2)
    stats = totals["by_provider"][prov]
    stats["audio_seconds"] = round(stats.get("audio_seconds", 0.0) + seconds, 2)


def _add_cost(totals: dict, prov: str, entry: dict) -> None:
    """Доларите — само където записът ги носи (2026-10-22: Anthropic API по
    таблицата с цени, `claude` CLI по неговата сметка). Без такива записи
    отчетът остава какъвто беше."""
    cost = entry.get("cost_usd")
    # NaN/inf от повреден ред (json.loads ги приема) правеха целия отчет
    # „Разход: $nan“ (ревю 2026-10-22).
    if (isinstance(cost, bool) or not isinstance(cost, (int, float))
            or not math.isfinite(cost) or cost <= 0):
        return
    totals["cost_usd"] = round(totals.get("cost_usd", 0.0) + cost, 6)
    stats = totals["by_provider"][prov]
    stats["cost_usd"] = round(stats.get("cost_usd", 0.0) + cost, 6)


def _count(entry: dict, key: str) -> int:
    value = entry.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0
    return int(value)


def _add_entry(totals: dict, e: dict) -> None:
    """Един ред от лога в сбора. Одит 2026-11-10: ред с валиден JSON, но с
    `"prompt_tokens": null`, числов `ts` или списък за `provider` (ръчно пипнат
    или повреден лог) събаряше `genesis budget` с TypeError — а обещанието е нули."""
    prov = e.get("provider", "?")
    if not isinstance(prov, str):
        prov = "?"
    totals["calls"] += 1
    for key in ("prompt_tokens", "completion_tokens", "total_tokens",
                "cached_read_tokens", "cached_write_tokens"):
        totals[key] += _count(e, key)
    totals["by_provider"][prov]["calls"] += 1
    totals["by_provider"][prov]["total_tokens"] += _count(e, "total_tokens")
    _add_audio(totals, prov, e)
    _add_cost(totals, prov, e)


def daily_totals(day: date | None = None) -> dict:
    """Обобщение за конкретен ден (по подразбиране днес, UTC — записите се
    пазят с UTC timestamp, сравнение с локална дата дава грешен резултат
    точно около границата на деня): calls/tokens общо + разбивка по
    доставчик. Безопасно — при повреден/липсващ лог връща нули."""
    day = day or datetime.now(timezone.utc).date()
    day_str = day.isoformat()
    # Смесени стойности (броячи + вложена разбивка), затова Any.
    totals: dict[str, Any] = {
        "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "cached_read_tokens": 0, "cached_write_tokens": 0,
        "by_provider": defaultdict(lambda: {"calls": 0, "total_tokens": 0})}
    for e in _read_entries():
        ts = e.get("ts", "")
        if not isinstance(ts, str) or not ts.startswith(day_str):
            continue
        _add_entry(totals, e)
    totals["by_provider"] = dict(totals["by_provider"])
    return totals


def today_totals() -> dict:
    return daily_totals(datetime.now(timezone.utc).date())


def range_totals(days: int = 7) -> dict:
    """Обобщение за последните N дни (по подразбиране седмица, UTC)."""
    from datetime import timedelta
    totals: dict[str, Any] = {
        "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "cached_read_tokens": 0, "cached_write_tokens": 0,
        "by_provider": defaultdict(lambda: {"calls": 0, "total_tokens": 0})}
    # Таван: `genesis budget 1000000` гърмеше с OverflowError (преди година 1).
    days = max(1, min(int(days), 36_500))
    cutoff = datetime.now(timezone.utc).date() - timedelta(days=days - 1)
    for e in _read_entries():
        ts = e.get("ts", "")
        try:
            d = date.fromisoformat(ts[:10])
        except (ValueError, TypeError):
            log.debug("budget: невалиден timestamp в лог реда: %r", ts)
            continue
        if d < cutoff:
            continue
        _add_entry(totals, e)
    totals["by_provider"] = dict(totals["by_provider"])
    return totals


def format_report(totals: dict, *, title: str) -> str:
    """Човешки ред за `genesis budget` — досега тези числа излизаха само през
    `python -m genesis_agent.budget` (суров JSON, нищо в USAGE-а на `genesis`).

    Показва изрично каква част от prompt токените са дошли от кеша:
    `record_usage`-ната бележка казва, че нула кеш-четения при повтарящи се
    заявки към Anthropic значи развален префикс — но никой път досега не
    печаташе тази цифра, за да се провери на око.
    """
    lines = [f"=== {title} ==="]
    if not totals["calls"]:
        lines.append("Няма записани обръщения.")
        return "\n".join(lines)
    lines.append(f"Обръщения: {totals['calls']}   "
                 f"Токени: {totals['total_tokens']} "
                 f"(prompt {totals['prompt_tokens']} + completion {totals['completion_tokens']})")
    read, write = totals["cached_read_tokens"], totals["cached_write_tokens"]
    if read or write:
        prompt = totals["prompt_tokens"] or 1
        pct = 100 * read / prompt
        lines.append(f"Кеш: {read} прочетени ({pct:.0f}% от prompt), {write} записани")
    if totals.get("audio_seconds"):
        lines.append(f"Глас → текст: {totals['audio_seconds']:.0f} s аудио")
    if totals.get("cost_usd"):
        lines.append(f"Разход: ${totals['cost_usd']:.4f} (където цената е известна)")
    for prov, stats in sorted(totals["by_provider"].items(),
                              key=lambda kv: -kv[1]["total_tokens"]):
        audio = f"  {stats['audio_seconds']:>6.0f} s аудио" if stats.get("audio_seconds") else ""
        usd = f"  ${stats['cost_usd']:.4f}" if stats.get("cost_usd") else ""
        lines.append(f"  {prov:<13} {stats['calls']:>4} обръщения  {stats['total_tokens']:>8} токена{audio}{usd}")
    return "\n".join(lines)


if __name__ == "__main__":
    print("=== Днес ===")
    print(json.dumps(today_totals(), indent=2, ensure_ascii=False))
    print("\n=== Последните 7 дни ===")
    print(json.dumps(range_totals(7), indent=2, ensure_ascii=False))
