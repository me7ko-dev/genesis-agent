#!/usr/bin/env python3
"""
genesis_skills.py — Мостът между genesis_terminal_agent.py и genesis_agent/ ядрото.

Терминалният агент праща отговора на LLM тук; ние извличаме тул-таговете и ги
изпълняваме — но всяко реално изпълнение минава през genesis_agent.sandbox (SAFE/
CONFIRM/BLOCKED бариерата) и се записва в genesis_agent.memory / episodic_memory.

Поддържани тагове (както са описани в config.yaml system_prompt):
    [READ_FILE: /път/до/файл]  или  [READ_FILE: /път | offset | limit]  (диапазон от редове)
    [GLOB: шаблон]  или  [GLOB: шаблон | /път]  — намира файлове по ИМЕ (rglob), не по съдържание
    [WRITE_FILE: /път/до/файл]съдържание[END_WRITE]
    [RUN_CMD: команда]                 (или: RUN_CMD: bash -c '...')
    [WEB_SEARCH: заявка]
    [LIST_DIR: /път/до/директория]
    [USE_SKILL: име_или_заявка]опционален Python driver, вика функциите на умението директно по име[END_USE_SKILL]
    [DELEGATE: описание на задача]
    [BROWSE: url]                      — зарежда страница (истински headless браузър)
    [BROWSER_READ]                     — препрочита текущата страница
    [BROWSER_CLICK: индекс_или_текст]  — клик (CONFIRM; BLOCKED за плащане/поръчка)
    [BROWSER_TYPE: индекс_или_текст | текст]  — попълва поле (BLOCKED за пароли/карти)

Публичен интерфейс (какъвто genesis_terminal_agent.py очаква):
    set_workspace(path)
    parse_and_execute_tools(response_text) -> list[str]
"""

from __future__ import annotations

import ast
import bisect
import difflib
import json
import logging
import operator
import os
import re
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from itertools import pairwise
from pathlib import Path

# Уверяваме се, че genesis_agent/ пакетът е импортируем (мостът стои в root-а).
_PROJECT_ROOT = Path(__file__).resolve().parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from genesis_agent import sandbox
from genesis_agent.code_edit import (
    decode_text,
    displayable,
    encode_text,
    has_raw_bytes,
    read_text_any,
)
from genesis_agent.item_check import new_block, new_item
from genesis_agent.line_check import js_function, one_line_changed
from genesis_agent.patch_text import PatchError, looks_like_patch, patch_calls
from genesis_agent.tool_schemas import (
    ARGUMENT_ALIASES,
    FULL_TOOLS,
    blank_thinking,
    block_between,
    clean_command,
    clean_path,
    css_rules,
    edit_list,
    ends_with_fenced_call,
    fix_arguments,
    grown_block,
    html_element,
    load_tool_arguments,
    lost_lines,
    new_branch,
    new_rows,
    normalize_block_closers,
    open_block_tag,
    same_outline,
    search_replace_blocks,
    split_on_ruler,
    text_tool_calls,
    unescaped_json,
    unfenced_content,
    unknown_tool_names,
    whole_definition,
    whole_file,
    whole_in_new,
    without_old_copy,
)

log = logging.getLogger("genesis.skills")

# Паметта/уеб търсенето са meko-опционални — ако липсва зависимост (напр.
# scikit-learn), мостът пак работи, само без логване/търсене.
try:
    from genesis_agent.memory import memory_record_episode
except Exception:  # pragma: no cover
    log.debug("паметта не се зареди — епизодите не се записват", exc_info=True)
    memory_record_episode = None  # type: ignore

try:
    from genesis_agent import web_search
except Exception:  # pragma: no cover
    log.debug("web_search не се зареди", exc_info=True)
    web_search = None  # type: ignore

try:
    from genesis_agent import browser as _browser_mod
except Exception:  # pragma: no cover
    log.debug("браузърът не се зареди", exc_info=True)
    _browser_mod = None  # type: ignore


# ─────────────────────────────────────────────────────────────────────────────
# Състояние
# ─────────────────────────────────────────────────────────────────────────────

_WORKSPACE = _PROJECT_ROOT

# Пътища, за които моделът вече е видял РЕАЛНОТО съдържание в тази сесия —
# чрез READ_FILE, или защото самият той току-що го записа/редактира (design
# note, 2026-08-11). Пази WRITE_FILE от тихо унищожаване на файл, чието
# съдържание моделът никога не е видял: досега единствената защита беше ред в
# промпта ("EDIT_FILE, NOT WRITE_FILE... only for a file you are genuinely
# creating") — точно класът бъг, който проектът навсякъде другаде (malformed
# tag, unverified completion claim, tautological assert, stall nudge) вече
# третира като механизъм, а не молба към модела. Нарочно НЯМА bypass флаг:
# цената на "прочети първо" е един евтин tool call, а изключение би обезсмислило
# гаранцията точно за случая, в който тя има значение.
_SEEN_PATHS: set[Path] = set()
# Одит 2026-10-22, две дупки в същата гаранция:
# - „видян“ значеше и отрязан READ_FILE: 250-редов файл се показва до ред 153,
#   а WRITE_FILE с показаното минаваше с ✓ и редове 153–250 изчезваха (мерено;
#   същото след диапазон от 5 реда). Затова „видян“ = видян ЦЯЛ — с едно четене
#   или с части, които заедно покриват всички редове (_PARTLY_SEEN).
# - файл, променен СЛЕД четенето (редакторът на потребителя, форматер в
#   RUN_CMD, друг агент), се презаписваше със старото копие на модела без
#   предупреждение (мерено: редът на потребителя изчезна). Затова пазим
#   (mtime_ns, размер) от момента, в който моделът го видя или записа.
# Път в _SEEN_PATHS без запис в _SEEN_STAMPS (добавен отвън) не се проверява.
_SEEN_STAMPS: dict[Path, tuple[int, int]] = {}
# {път: ((mtime_ns, размер), редове общо, [(от, до), …])} — видените цели редове.
_PARTLY_SEEN: dict[Path, tuple[tuple[int, int], int, list[tuple[int, int]]]] = {}


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _mark_seen(path: Path, stamp: tuple[int, int] | None = None) -> None:
    """Моделът видя (или сам записа) ЦЕЛИЯ файл в това му състояние."""
    resolved = path.resolve()
    _SEEN_PATHS.add(resolved)
    stamp = stamp or _file_stamp(resolved)
    if stamp:
        _SEEN_STAMPS[resolved] = stamp
    _PARTLY_SEEN.pop(resolved, None)


def _note_partial_view(path: Path, stamp: tuple[int, int], total: int,
                       spans: list[tuple[int, int]]) -> None:
    """Видени цели редове `spans` от `total`; покрият ли всички — файлът е видян."""
    resolved = path.resolve()
    if resolved in _SEEN_PATHS:
        if _SEEN_STAMPS.get(resolved, stamp) == stamp:
            return                      # вече видян цял в същото състояние
        _SEEN_PATHS.discard(resolved)   # видян цял, но преди промяната
        _SEEN_STAMPS.pop(resolved, None)
    old = _PARTLY_SEEN.get(resolved)
    merged: list[tuple[int, int]] = []
    for a, b in sorted((old[2] if old and old[:2] == (stamp, total) else []) + spans):
        if merged and a <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    if merged and merged[0][0] <= 1 and merged[0][1] >= total:
        _mark_seen(path, stamp)
    elif merged:
        _PARTLY_SEEN[resolved] = (stamp, total, merged)


def _unseen_reason(path: Path) -> str:
    """Защо WRITE_FILE не бива да презапише съществуващия `path` ("" = може)."""
    resolved = path.resolve()
    if resolved in _SEEN_PATHS:
        known = _SEEN_STAMPS.get(resolved)
        if known is None or known == _file_stamp(resolved):
            return ""
        return ("Файлът е променен, след като го видя (от потребителя, команда или друг "
                "агент) — WRITE_FILE би върнал старото ти копие и промяната би изчезнала. "
                "Прочети го отново с READ_FILE или ползвай EDIT_FILE.")
    part = _PARTLY_SEEN.get(resolved)
    if part:
        shown = ", ".join(f"{a}-{b}" for a, b in part[2])
        return (f"Видял си само редове {shown} от {part[1]} — WRITE_FILE презаписва ЦЯЛОТО "
                "съдържание и останалите редове биха изчезнали. Ползвай EDIT_FILE за "
                "промяната или прочети и останалите редове (READ_FILE с offset/limit).")
    return ("Файлът вече съществува и не си го чел в тази сесия — WRITE_FILE презаписва "
            "ЦЯЛОТО му съдържание. Прочети го първо с READ_FILE (за да видиш какво ще "
            "загубиш), или по-добре ползвай EDIT_FILE за частична промяна.")

# Докато работи под-агент (genesis_agent.agents): името му и инструментите,
# които има. Проверява се в общата бариера _before_tool — и за текстовите
# тагове, и за native извикванията, — а не само в списъка схеми, който моделът
# вижда: модел, който напише таг извън списъка си, иначе би го изпълнил.
_AGENT_SCOPE: tuple[str, frozenset[str]] | None = None


def _agent_scope() -> tuple[str, frozenset[str]] | None:
    return _AGENT_SCOPE


def _set_agent_scope(scope: tuple[str, frozenset[str]] | None) -> None:
    global _AGENT_SCOPE
    _AGENT_SCOPE = scope


# „Стоп“ на оператора (бутонът на телефона) за текущия ход. Проверява се преди
# ВСЕКИ инструмент — и в под-агентите, и по двата пътя. Дотогава се гледаше
# само веднъж на рунд: след „Стоп“ рундът довършваше всичките си записи, а
# под-агентът — всичките си 15 рунда (одит 2026-10-09).
_CANCEL: Callable[[], bool] | None = None


def _set_cancel(check: Callable[[], bool] | None) -> None:
    global _CANCEL
    _CANCEL = check
    # И за вече работеща команда, не само преди следващия инструмент (2026-10-11).
    sandbox.cancel_check = check


def _cancelled() -> bool:
    try:
        return bool(_CANCEL and _CANCEL())
    except Exception:
        log.debug("проверката за спиране се провали", exc_info=True)
        return False


def set_workspace(path) -> None:
    """Задава работната директория (вика се от genesis_terminal_agent.py)."""
    global _WORKSPACE
    _WORKSPACE = Path(path)
    _SEEN_PATHS.clear()
    _SEEN_STAMPS.clear()
    _PARTLY_SEEN.clear()
    try:  # паметта за работата (нишки, решения) е на същата папка
        from genesis_agent import workspace_memory
        workspace_memory.set_workspace(path)
    except Exception:
        log.debug("паметта за работата не смени папката", exc_info=True)


def _resolve(path_str: str) -> Path:
    """Разрешава път — относителните са спрямо workspace-а."""
    return _resolve_noted(path_str)[0]


def _resolve_noted(path_str: str, *, redirect: bool = True) -> tuple[Path, str]:
    """Като _resolve, но абсолютен път с правописна грешка в пътя до
    workspace-а се пренасочва в него — и бележката го казва на модела.

    NEXT_STEPS В.9: моделът пише `...\\Projects\\genittest\\egn.py` при
    workspace `...\\Projects\\genitest`; sandbox-ът правилно спира записа
    извън workspace-а, но рундът се губи, а следващият често повтаря същото.
    Пренасочва се САМО когато папката с грешката не съществува и всяка част
    до нея е буквена грешка на частта от workspace-а (виж _is_typo) — не
    `genitest2` или `genitest-old`, които може да са нарочна съседна папка.

    `redirect=False` (запис и редакция): пътят остава какъвто е — записът
    извън workspace-а пита както винаги, а бележката казва кой е вероятният
    път. Одит 2026-10-07: workspace `api-v1`, WRITE_FILE `…/api-v2/app.py` се
    пренасочваше и ПРЕЗАПИСВАШЕ `api-v1/app.py` без въпрос — запис по догадка
    не бива да минава покрай потвърждението.
    """
    p = Path(path_str.strip()).expanduser()
    if not p.is_absolute():
        return _WORKSPACE / p, ""
    fixed = _typo_into_workspace(p)
    if fixed is None:
        return p, ""
    if not redirect:
        return p, (f"\n[път] {p} изглежда като workspace-а с правописна грешка — "
                   f"вероятно имаше предвид {fixed}. Пиши пътищата спрямо workspace-а "
                   "(относителни).")
    return fixed, (f"\n[път] {p} не съществува — това е workspace-ът с правописна "
                   f"грешка, ползван е {fixed}. Пиши пътищата спрямо workspace-а "
                   "(относителни), не абсолютни.")


def _is_typo(a: str, b: str) -> bool:
    """Две имена на папки, които са една и съща с буквена грешка.

    Разлика само в регистъра, или разстояние ≤2 (вмъкване, изтриване, замяна,
    размяна на съседни) при имена от ≥4 знака. НЕ е грешка, ако едното е
    продължение на другото (`app` → `app2`, `site` → `site-old`): това е друга
    папка със смисъл, а не изпусната буква.
    """
    if a == b:
        return True
    # Различни числа са различни неща, не грешка: `api-v1`/`api-v2`,
    # `report2025`/`report2026`, `proj1`/`proj2`.
    if re.sub(r"\D", "", a) != re.sub(r"\D", "", b):
        return False
    if a.lower() == b.lower():
        return True
    if min(len(a), len(b)) < 4:
        return False
    la, lb = a.lower(), b.lower()
    if la.startswith(lb) or lb.startswith(la) or la.endswith(lb) or lb.endswith(la):
        return False
    return _edit_distance(la, lb, limit=2) <= min(2, max(len(a), len(b)) // 4)


def _edit_distance(a: str, b: str, limit: int) -> int:
    """Damerau-Levenshtein (с размяна на съседни), спира над `limit`."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[-1]


def _typo_into_workspace(p: Path) -> Path | None:
    """Пътят в workspace-а, който `p` очевидно е имал предвид — или None."""
    if p.exists():
        return None
    try:
        ws = _WORKSPACE.resolve()
    except OSError:
        return None
    anchor = p.parent
    while not anchor.exists():
        if anchor.parent == anchor:
            return None
        anchor = anchor.parent
    try:
        ws_rest = ws.relative_to(anchor.resolve()).parts
        rest = p.relative_to(anchor).parts
    except (ValueError, OSError):
        return None
    if not ws_rest or len(rest) <= len(ws_rest):
        return None
    if not all(_is_typo(a, b) for a, b in zip(rest, ws_rest)):
        return None
    return ws.joinpath(*rest[len(ws_rest):])


# Папки, в които „може би имаше предвид“ не търси: огромни и никога не са
# мястото, където моделът мисли, че е файлът му.
_SKIP_DIRS = {".git", ".hg", ".venv", "venv", "node_modules", "__pycache__",
              ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build"}


def _did_you_mean(path: Path, *, limit: int = 3) -> str:
    """Подсказка за липсващ файл: същото име другаде в workspace-а или
    близко име в същата папка. Празно, ако няма нищо правдоподобно.

    Без нея „Файлът не съществува“ води до GLOB/LIST_DIR рунд само за да се
    намери, че файлът е в `src/`, или че се казва `utils.py`, а не `util.py`.
    """
    import difflib
    import os
    if ".git" in path.parts:
        from genesis_agent.claim_check import GIT_COMMANDS
        return f" Папката .git не се чете като файлове: {GIT_COMMANDS}."
    found: list[str] = []
    try:
        ws = _WORKSPACE.resolve()
        seen = 0
        for dirpath, dirnames, filenames in os.walk(ws):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            seen += len(filenames)
            if path.name in filenames:
                cand = Path(dirpath) / path.name
                if cand != path:
                    found.append(str(cand.relative_to(ws)))
            if seen > 5000 or len(found) >= limit:
                break
        # Съседите се изброяват само в workspace-а и никога в папка с ключове:
        # „Може би: ~/.ssh/id_ed25519_work_github?“ издаваше имената им.
        parent_ok = (path.parent.is_dir() and path.parent.resolve().is_relative_to(ws)
                     and not sandbox.sensitive_path_reason(path.parent.as_posix() + "/"))
        if len(found) < limit and parent_ok:
            names = [e.name for e in path.parent.iterdir()][:2000]
            for n in difflib.get_close_matches(path.name, names, n=limit, cutoff=0.75):
                cand = path.parent / n
                rel = str(cand.relative_to(ws)) if cand.is_relative_to(ws) else str(cand)
                if rel not in found:
                    found.append(rel)
    except OSError:
        return ""
    if not found:
        # Имената се налучкваха едно след друго (жив qwen3:4b, 2027-01-01:
        # main.py, a/config.py, b/settings.py → „няма такова нещо в проекта“).
        few = _few_files(_WORKSPACE)
        return (f" Файловете в проекта: {few}. Прочети нужния от тях или търси с [SEARCH_CODE: дума]."
                if few else "")
    return " Може би: " + ", ".join(found[:limit]) + "?"


def _few_files(root: Path, cap: int = 40) -> str:
    """Всички файлове под `root`, ако са малко; иначе празно. Тайните — не."""
    names: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            at = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")
                                 and not sandbox.sensitive_path_reason((at / d).as_posix() + "/"))
            names += [(at / f).relative_to(root).as_posix() for f in sorted(filenames)
                      if not f.startswith(".") and not sandbox.file_secret_reason(at / f)]
            if len(names) > cap or len(dirnames) > cap:
                return ""
    except (OSError, ValueError):
        return ""
    return ", ".join(names)


def _sensitive_root_refusal(tool: str, root: Path) -> str | None:
    """Отказът, ако този КОРЕН е чувствителен — иначе None.

    Общо за SEARCH_CODE и GLOB, защото са две имена на един и същ въпрос:
    „покажи ми какво има там". Измерено преди това, в режим „deny":
    `SEARCH_CODE PRIVATE-KEY-BODY | ~/.ssh` връщаше самия ред от `id_rsa`.
    Не имена — СЪДЪРЖАНИЕ, тоест същото, което READ_FILE вече отказва.

    Разделителят накрая е нужен, защото образецът пази `.ssh/` и `.aws/` с
    наклонена черта — виж sandbox.sensitive_path_reason.
    """
    sensitive = sandbox.sensitive_path_reason(root.as_posix() + "/")
    if not sensitive:
        return None
    verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, [sensitive])
    allowed, reason = sandbox._decide(f"{tool} {root}", verdict, sandbox.get_policy())
    return None if allowed else f"[{tool}] {reason}"


def _strip_one_newline(part: str) -> str:
    """Маха ЕДИН водещ и ЕДИН завършващ нов ред от част на EDIT_FILE блок.

    Само по един: тагът и разделителят са на собствени редове, така че точно
    един \\n от всяка страна принадлежи на синтаксиса, а не на кода. По-агресивен
    strip() би изял отстъпа на първия ред и anchor-ът никога не би съвпаднал.

    Новият ред може да е и CRLF (одит 2026-10-22): с `\\r\\n` в отговора котвата
    започваше с `\\n` и свършваше с `\\r` — „Anchor-ът не е намерен“ срещу
    обикновен LF файл, докато native EDIT_FILE и текстовият WRITE_FILE го приемат.
    """
    part = part.removeprefix("\r\n") if part.startswith("\r\n") else part.removeprefix("\n")
    part = part.removesuffix("\r\n") if part.endswith("\r\n") else part.removesuffix("\n")
    return part


def _log_episode(goal: str, outcome: str, tags: list[str]) -> None:
    if memory_record_episode is None:
        return
    try:
        memory_record_episode(goal=goal, outcome=outcome[:2000],
                              skill_path="genesis_skills.bridge", tags=tags)
    except Exception:
        # логването никога не бива да чупи изпълнението
        log.debug("епизодът не се записа", exc_info=True)


# ─────────────────────────────────────────────────────────────────────────────
# Реализация на отделните тулове
# ─────────────────────────────────────────────────────────────────────────────

def _tool_read_file(arg: str, offset=None, limit=None) -> str:
    """Чете файл. Без offset/limit: първите 8000 символа (старото поведение,
    непроменено за малки файлове). С тях: конкретен диапазон от РЕДОВЕ.

    Защо изобщо: твърдото отрязване на 8000 символа означаваше, че всичко
    след тази граница беше буквално невидимо за модела — а EDIT_FILE изисква
    точен anchor от СЪЩЕСТВУВАЩИЯ текст. За файл над ~150 реда моделът не
    можеше НИКОГА да построи валидна редакция отвъд началото, независимо
    колко пъти опиташе. Текстовият таг приема двата параметъра pipe-разделени
    (както BROWSER_TYPE/TASK_UPDATE): `[READ_FILE: път | offset | limit]`.
    """
    parts = [p.strip() for p in arg.split("|")] if "|" in arg else [arg]
    path_str = parts[0]
    if offset is None and len(parts) > 1 and parts[1]:
        offset = parts[1]
    if limit is None and len(parts) > 2 and parts[2]:
        limit = parts[2]
    try:
        offset_i = int(offset) if offset not in (None, "") else None
    except (TypeError, ValueError):
        offset_i = None
    try:
        limit_i = int(limit) if limit not in (None, "") else None
    except (TypeError, ValueError):
        limit_i = None

    path, redirect = _resolve_noted(path_str)
    # Четенето на ключове минава през СЪЩОТО решение като `cat ~/.genesis/.env`
    # (design note, 2026-09-20). Дотук не минаваше през нищо: shell пътят беше
    # с гейт, а инструментът — не, тоест по-лесният път беше отворен. А
    # съдържанието не остава на машината: то влиза в историята и се праща на
    # следващия доставчик във веригата, който при тази конфигурация е чужда,
    # безплатна услуга. SECURITY.md обещава точно обратното.
    sensitive = sandbox.file_secret_reason(path)
    if sensitive:
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, [sensitive])
        allowed, reason = sandbox._decide(f"READ_FILE {path}", verdict, sandbox.get_policy())
        if not allowed:
            return f"[READ_FILE] {reason}"
    # Преди четенето: на Windows папка дава PermissionError, не IsADirectoryError,
    # и моделът виждаше „Permission denied“ (CI на Windows, 2026-10-07).
    if path.is_dir():
        return f"[READ_FILE] {path} е папка, не файл — ползвай LIST_DIR."
    # Одит 2026-10-11: READ_FILE четеше ЦЕЛИЯ файл, за да покаже 8000 знака.
    # FIFO в workspace-а висеше вечно (Ctrl-C затваря чата), /dev/zero изяждаше
    # паметта, а лог от 300 MB струваше ~600–800 MB RSS — и с offset/limit.
    # Затова: само обикновен файл (както mentions._read) и четене на парчета.
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return f"[READ_FILE] Файлът не съществува: {path}.{_did_you_mean(path)}"
    except OSError as e:
        return f"[READ_FILE] Грешка: {e}"
    if not stat.S_ISREG(st.st_mode):
        return (f"[READ_FILE] {path} не е обикновен файл (FIFO, устройство или сокет) — "
                "не се чете: четенето би чакало вечно или нямало край.")
    try:
        with open(path, "rb") as fh:
            head = fh.read(_READ_HEAD)
            whole = len(head) >= st.st_size
            # Двоичен файл (PNG, zip, sqlite) излизаше като 8000 знака боклук
            # (одит 2026-10-11); @mentions вече го отказваше по същия признак.
            # UTF-16/32 с BOM носят NUL, но са текст — decode_text ги чете.
            text, encoding = decode_text(head, partial=not whole)
            if not whole and encoding in ("utf-8", "cp1251", "cp1252") and st.st_size <= _STYLE_PROBE:
                # Кодирането — по целия файл, както SEARCH_CODE и WRITE_FILE
                # (ревю 2026-10-11): ASCII в първите 32 KB и cp1251 след тях
                # даваше „�“ в READ_FILE с offset, а SEARCH_CODE — текста.
                # И обратно (2026-10-15): latin-1 начало и UTF-8 след него е
                # UTF-8 файл — „cp1252“ тук значеше, че READ→WRITE пише „é“
                # от началото като C3 A9.
                whole_enc = decode_text(head + fh.read())[1]
                fh.seek(len(head))
                if whole_enc != encoding:
                    encoding = whole_enc
                    text = head.decode(encoding, "surrogateescape")
            if head.startswith(b"SQLite format 3\x00") and (tables := _sqlite_tables(path)):
                return f"[READ_FILE] {path} е база SQLite, не текст.{tables}"
            if encoding in ("utf-8", "cp1251", "cp1252") and b"\x00" in head[:8192]:
                return (f"[READ_FILE] {path} е двоичен файл ({st.st_size} байта, "
                        f"{path.suffix or 'без разширение'}) — не се показва. За "
                        "съдържанието ползвай RUN_CMD с подходящ инструмент "
                        "(file, unzip -l, sqlite3).")
            # Частен ключ под невинно име (`id_deploy`): гейтът по-горе гледа
            # само името и ключът стигаше до модела — и в EXPLORE, без въпрос
            # (одит 2026-10-22, мерено). @-споменаванията вече го спираха по
            # съдържание (mentions.has_private_key); тук — същото решение като .env.
            from genesis_agent.mentions import has_private_key
            # Вече питано по името (`~/.ssh/id_rsa`) — не пита втори път.
            if not sensitive and has_private_key(text):
                verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM,
                                              [f"частен ключ в съдържанието на {path.name}"])
                allowed, reason = sandbox._decide(f"READ_FILE {path}", verdict,
                                                  sandbox.get_policy())
                if not allowed:
                    return f"[READ_FILE] {reason}"
            enc_note = "" if encoding == "utf-8" else f"  (кодиране {encoding})"
            if offset_i is not None or limit_i is not None:
                return _read_range(fh, path, encoding, offset_i, limit_i,
                                   enc_note, redirect)
            total_lines = None
            if not whole and st.st_size <= _COUNT_LINES_MAX:
                total_lines = head.count(b"\n") + _count_rest(fh)
    except OSError as e:
        return f"[READ_FILE] Грешка: {e}"
    # Кодирането се разпознава (code_edit.decode_text) и се казва в заглавието:
    # cp1251 файл се показваше като „�������“, а моделът копираше това в
    # WRITE_FILE и кирилицата изчезваше от диска (одит 2026-10-11).
    # Самотен `\r` (стар Mac) остава `\r`: превърнат в `\n`, READ→WRITE
    # пренаписваше байтовете на файла (WRITE_FILE връща само чист CRLF), а
    # диапазонът, SEARCH_CODE и прегледът преди WRITE_FILE виждаха един ред
    # (ревю 2026-10-11, трета вълна) — един изглед за всички е по-важен.
    text = displayable(text).replace("\r\n", "\n")
    stamp = (st.st_mtime_ns, st.st_size)
    if whole and not text.strip("\ufeff"):
        text = "(празен файл)"
    if len(text) <= 8000 and whole:
        _mark_seen(path, stamp)
    else:
        if whole:
            # Последният `\n` не започва нов ред (одит 2026-10-22): 2000-редов
            # файл излизаше „2001 реда“, а диапазонът на същия — „от 2000“.
            total_lines = text.count("\n") + (not text.endswith("\n"))
        shown_whole = text[:8000].count("\n")     # редовете, показани до края си
        if total_lines and shown_whole:
            _note_partial_view(path, stamp, total_lines, [(1, shown_whole)])
        lines_note = f", {total_lines} реда" if total_lines else ""
        text = (text[:8000]
                + f"\n… [отрязано, общо {st.st_size} байта{lines_note} — "
                  f"за конкретен диапазон: READ_FILE: {path_str} | offset | limit]")
    _log_episode(f"READ_FILE {path}", "прочетен", ["tool", "read_file"])
    return f"[READ_FILE: {path}]{enc_note}\n{text}{redirect}"


# Началото на файла, което READ_FILE чете по подразбиране: 8000 знака са
# най-много 32000 байта (UTF-32), така че отрязването е по знаци, не по байтове.
_READ_HEAD = 32_768
# Над това броят на редовете в бележката не се смята — само байтовете.
_COUNT_LINES_MAX = 512 * 1024 * 1024
# Таван за едно парче от ред: минифициран файл от един ред не влиза цял в паметта.
_LINE_PIECE = 1 << 20
# Колко знака от един ред показва диапазонът на READ_FILE (както Read на Claude
# Code): по-дългият се реже сам, а редовете след него остават видими.
_LINE_CLIP = 2000


def _count_rest(fh) -> int:
    """Редовете в остатъка на `fh` — на парчета, без да се делят."""
    n, last = 0, b"\n"
    while chunk := fh.read(_LINE_PIECE):
        n += chunk.count(b"\n")
        last = chunk[-1:]
    return n + (last != b"\n")


def _iter_lines(fh):
    """Редовете от началото като байтове — делени САМО по `\n` (както rg и
    EDIT_FILE), с най-много _LINE_PIECE байта от всеки."""
    fh.seek(0)
    while piece := fh.readline(_LINE_PIECE):
        line = piece
        while not piece.endswith(b"\n"):
            piece = fh.readline(_LINE_PIECE)
            if not piece:
                break
        yield line


def _read_range(fh, path: Path, encoding: str, offset_i: int | None,
                limit_i: int | None, enc_note: str, redirect: str) -> str:
    """READ_FILE с offset/limit, без да държи файла в паметта.

    Номерата са по `\n`, както в SEARCH_CODE и EDIT_FILE: str.splitlines()
    броеше и \f, \x1c, U+2028 за край на ред, и READ_FILE ред 5 беше друг ред
    (одит 2026-10-11). UTF-16/32 не се делят по байт `\n` — тях ги декодираме
    цели (рядкост, и таванът е _STYLE_PROBE).
    """
    start = max(0, (offset_i or 1) - 1)
    end = start + limit_i if limit_i else None
    picked: list[str] = []
    size = 0
    total = 0
    wide = encoding.startswith("utf-") and encoding != "utf-8"
    if wide:
        fh.seek(0)
        text = decode_text(fh.read(_STYLE_PROBE), partial=True)[0]
        lines = [ln + "\n" for ln in text.split("\n")]
        if lines and lines[-1] == "\n":
            lines.pop()
        source = iter([ln.encode(encoding) for ln in lines])
    else:
        source = _iter_lines(fh)
    # Одит 2026-10-22: редовете се събираха, докато размерът не мине 8000, а
    # бележка имаше само при len(chunk) > 8000 — първи ред от 7994 знака и
    # редове 2–4 изчезваха без дума, а заглавието казваше „редове 1-4 от 4“;
    # диапазон 100–299 спираше на ред 176 със заглавие „100-299“. Сега: само
    # цели редове, дълъг ред се реже сам (следващите пак се виждат), а
    # заглавието и бележката казват последния ПОКАЗАН ред и следващия offset.
    st = os.fstat(fh.fileno())
    last_shown = start
    truncated = False
    clipped: list[int] = []
    for raw in source:
        total += 1
        if total <= start:
            continue
        if end is not None and total > end:
            # Останалите редове само се броят — на парчета, без декодиране.
            total += sum(1 for _ in source) if wide else _count_rest(fh)
            break
        if truncated:
            continue
        line = displayable(raw.decode(encoding, "surrogateescape"))
        line = line.removesuffix("\n").removesuffix("\r")
        # Един поискан ред (limit 1) се показва до тавана на отговора (ревю
        # 2026-10-22): с 2000 знака навсякъде ред от 3000 не се виждаше цял с
        # никой READ_FILE (преди се виждаше), а файлът му никога не ставаше
        # „видян цял“ за WRITE_FILE — бележката сочеше четене, което пак реже.
        clip = 8000 if limit_i == 1 else _LINE_CLIP
        cut = len(line) > clip
        if cut:
            whole_hint = (f" — целият: READ_FILE: {path} | {total} | 1"
                          if clip < 8000 and len(line) <= 8000 else "")
            line = line[:clip] + f" … [редът е отрязан: {len(line)} знака{whole_hint}]"
        entry = f"{total:>5}\t{line}"
        if picked and size + len(entry) + 1 > 8000:
            truncated = True
            continue
        if cut:
            clipped.append(total)
        picked.append(entry)
        size += len(entry) + 1
        last_shown = total
    if start >= total:
        return (f"[READ_FILE: {path}] Файлът има {total} реда — offset {start + 1} е след "
                f"края. Прочети без offset или с offset ≤ {max(total, 1)}.{redirect}")
    # Видените цели редове — за пазача на WRITE_FILE (виж _PARTLY_SEEN).
    # UTF-16/32 над _STYLE_PROBE не се броят докрай, затова не се отчитат.
    if not wide or st.st_size <= _STYLE_PROBE:
        spans: list[tuple[int, int]] = []
        first = start + 1
        for n in [*clipped, last_shown + 1]:
            if n > first:
                spans.append((first, n - 1))
            first = n + 1
        if spans:
            _note_partial_view(path, (st.st_mtime_ns, st.st_size), total, spans)
    # Номерирани редове (както `cat -n`) — тук, за разлика от режима по
    # подразбиране, точната позиция е ЦЯЛАТА цел на извикването: моделът
    # е поискал точно този диапазон, защото гради EDIT_FILE anchor или
    # обяснява нещо на потребителя по конкретен ред.
    chunk = "\n".join(picked)
    if truncated:
        nxt = last_shown + 1
        rest = f" | {end - last_shown}" if end is not None else ""
        chunk += (f"\n… [отрязано: диапазонът е над 8000 символа, показани са редове "
                  f"{start + 1}-{last_shown}. Продължи с offset {nxt}: "
                  f"READ_FILE: {path} | {nxt}{rest}]")
    _log_episode(f"READ_FILE {path}", "прочетен (диапазон)", ["tool", "read_file"])
    return (f"[READ_FILE: {path}]  (редове {start + 1}-{last_shown} от {total}){enc_note}\n"
            + chunk + redirect)


# Колко от съществуващ файл се чете, за да се познае кодирането му преди
# WRITE_FILE — колкото и таванът на SEARCH_CODE (по-голям файл е генериран).
_STYLE_PROBE = 2_000_000


# Буквални `\n` вместо нови редове (bench_all 2026-10-12, код f8f08d7): gpt-oss
# и nemotron понякога пишат кода с текста „\n“ там, където е новият ред — 8 .py
# файла в 4 проекта (предния ден 0). Записът минаваше с „✓“: ruff го няма в PATH
# на лаптопа и проверката по-долу тихо се пропуска; pytest падаше при събирането
# и faktura-excel свърши 0/1, а моделът четеше теста, не счупения файл. Поправя
# се само когато без поправката файлът не е Python, а с нея е; иначе моделът
# поне научава веднага кой ред не е наред.
_LITERAL_NEWLINES_MIN = 3


def _literal_newlines_outside_strings(code: str) -> str:
    """`\\n` извън низовете → нов ред. Извън низ `\\` е само продължение на реда,
    затова там буквалното „\\n“ е изгубен нов ред; в низа (`r"[^\\n]+"`) е код —
    заместване навсякъде чупеше точно него (faktura-excel-1/extract.py)."""
    out: list[str] = []
    i, n = 0, len(code)
    quote = ""        # отвореният низ: ', ", ''' или """
    while i < n:
        ch = code[i]
        if quote:
            if ch == "\\":
                out.append(code[i:i + 2])
                i += 2
                continue
            if code.startswith(quote, i):
                out.append(quote)
                i += len(quote)
                quote = ""
                continue
            if ch == "\n" and len(quote) == 1:   # незатворен низ свършва с реда
                quote = ""
            out.append(ch)
            i += 1
            continue
        for lost in ("\\r\\n", "\\n"):
            if code.startswith(lost, i):
                out.append("\n")
                i += len(lost)
                break
        else:
            if ch == "#":                       # коментарът — до истинския или изгубения ред
                end = min((j for j in (code.find("\n", i), code.find("\\n", i)) if j >= 0), default=n)
                out.append(code[i:end])
                i = end
                continue
            if ch in "'\"":
                quote = ch * 3 if code.startswith(ch * 3, i) else ch
                out.append(quote)
                i += len(quote)
                continue
            out.append(ch)
            i += 1
    return "".join(out)


def _python_write_check(path: Path, content: str) -> tuple[str, str]:
    """(съдържанието за запис, бележка към резултата) за .py файл."""
    from genesis_agent.code_edit import syntax_error
    err = syntax_error(path, content)
    if not err:
        return content, ""
    if content.count("\\n") >= _LITERAL_NEWLINES_MIN:
        for fixed in (_literal_newlines_outside_strings(content),
                      content.replace("\\r\\n", "\n").replace("\\n", "\n")):
            if not syntax_error(path, fixed):
                return fixed, ("\n⚠ Новите редове бяха написани буквално като \\n — поправени "
                               f"преди записа (без поправката: {err}). Пиши истински нови редове.")
    return content, (f"\n⚠ Записаният файл не е валиден Python: {err}. Поправи го в "
                     "този файл, преди да пускаш тестовете.")


def _autofix_note(before: str, after: str) -> str:
    """Кои редове ruff --fix смени — за да знае моделът какво е на диска."""
    if before == after:
        return ""
    new_lines = after.splitlines()
    changed = [f"  L{j + 1}: {new_lines[j].strip()}"
               for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(
                   None, before.splitlines(), new_lines).get_opcodes()
               if tag != "equal" for j in range(j1, j2)]
    shown = "\n".join(changed[:5]) + (f"\n  … и още {len(changed) - 5}" if len(changed) > 5 else "")
    return ("\nRuff поправи автоматично (на диска е поправеното; exact=true пише без поправки):\n"
            + (shown or "  (премахнати редове)"))


_ADDS = re.compile(r"\s*(?:моля\s+|please\s+)?(?:добави|сложи|впиши|допиши|вмъкни|add|append|insert)\b", re.IGNORECASE)


def _shrunk_reason(path: Path, content: str) -> str:
    """„Добави“, а от файла остава само новото парче: отказ. Жив qwen3:4b, 2027-01-02, „добави в app.yml
    под server workers: 4“ — записа само блока server, 60 настройки изчезнаха, а отговорът беше „готово“."""
    if REMOVAL_ASKED or not _ADDS.match(ASKED_ABOUT):
        return ""
    try:
        was = [ln.strip() for ln in read_text_any(path).splitlines() if ln.strip()]
    except (OSError, ValueError):
        return ""
    now = {ln.strip() for ln in content.splitlines() if ln.strip()}
    gone = [ln for ln in was if ln not in now]
    # Много останали редове или нов файл със същата дължина е преработка, не изгубен файл.
    if len(was) < 20 or len(gone) * 2 < len(was) or len(content.splitlines()) * 2 > len(was):
        return ""
    return (f"Така от файла изчезват {len(gone)} от {len(was)} реда, а заявката е да се добави. ФАЙЛЪТ НЕ Е ПРОМЕНЕН. Прати само блока с новия ред: "
            f"[EDIT_FILE: {path.name}], старият вид на блока, ред ---GENESIS-REPLACE-WITH---, новият вид, [END_EDIT].")


def _tool_write_file(arg: str, content: str, exact: bool = False) -> str:
    path, redirect = _resolve_noted(arg, redirect=False)
    if not arg.strip() or path.is_dir():
        # Иначе write_text върху папка → „Permission denied“, а моделът го
        # чете като защитена папка и спира да пита (виж load_tool_arguments).
        return (f"[WRITE_FILE] ❌ Няма име на файл: path е „{arg}“ ({path} е папка). "
                "Дай пълния път до файла, напр. faktura/extract.py.")
    # FIFO, устройство или сокет: write_bytes() чакаше вечно (одит 2026-10-22,
    # мерено — над 5 s, докато READ_FILE вече отказваше), а is_file() е False
    # за тях и пазачът по-долу дори не гледаше. Същият отказ като READ_FILE.
    try:
        st = os.stat(path)
    except OSError:
        st = None
    if st is not None and not stat.S_ISREG(st.st_mode):
        return (f"[WRITE_FILE] {path} не е обикновен файл (FIFO, устройство или сокет) — "
                "не се записва: записът би чакал вечно.")
    # WRITE_FILE презаписва ЦЕЛИЯ файл. Върху нещо, което моделът никога не е
    # видяло в тази сесия, това е сляпо унищожаване на неизвестно съдържание —
    # досега единствената спирачка беше промпт текст ("EDIT_FILE, NOT
    # WRITE_FILE"), а не нещо, което кодът реално проверява (design note,
    # 2026-08-11, виж _SEEN_PATHS по-горе). Нарочно БЕЗ bypass: цената на
    # "прочети първо" е един евтин READ_FILE tool call. Видян само отчасти или
    # променен след четенето — също отказ (одит 2026-10-22).
    if st is not None:
        unseen = _unseen_reason(path)
        if unseen:
            return f"[WRITE_FILE: {path}] ❌ {unseen}"
        if shrunk := _shrunk_reason(path, content):
            return f"[WRITE_FILE: {path}] ❌ {shrunk}"
    # Управляващ файл на Genesis (hooks/MCP/доверие/commands/agents)? Тези
    # файлове пускат програми извън sandbox-а или решават кое е доверено;
    # проектните са ВЪТРЕ в workspace-а, затова проверката „извън workspace"
    # не ги пазеше, а shell гейтът вече питаше за `printf > .genesis/hooks.json`
    # — по-слабият път решаваше (одит 2026-10-15). Същата бариера като shell.
    control = sandbox.control_path_reason(path)
    if control:
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, [control])
        allowed, reason = sandbox._decide(f"WRITE_FILE {path}", verdict, sandbox.get_policy())
        if not allowed:
            return f"[WRITE_FILE] {reason}"
    # Файл, който се пуска при старт (.git/hooks/*, ~/.bashrc) — същото като
    # `cat > .git/hooks/pre-commit` в шела (2026-11-15): вътре в проекта е, а
    # кодът тръгва при следващия git на оператора, извън Genesis.
    startup = sandbox.startup_path_reason(path)
    if startup:
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, [startup])
        allowed, reason = sandbox._decide(f"WRITE_FILE {path}", verdict, sandbox.get_policy())
        if not allowed:
            return f"[WRITE_FILE] {reason}"
    # Пишем ли извън workspace-а? Това е операция за потвърждение.
    try:
        inside = path.resolve().is_relative_to(_WORKSPACE.resolve())
    except (ValueError, OSError):
        inside = False
    if not inside:
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM,
                                      [f"запис извън workspace: {path}" + redirect.replace("\n", " ")])
        allowed, reason = sandbox._decide(f"WRITE_FILE {path}", verdict, sandbox.get_policy())
        if not allowed:
            return f"[WRITE_FILE] {reason}{redirect or _workspace_note(path)}"
    # Ruff pre-check преди диска, само за .py (design note, 2026-07-29): не
    # блокираме записа при unfixable проблеми (моделът изрично поиска точно
    # това съдържание) — но ако ruff го оправи автоматично, пишем ФИКСНАТАТА
    # версия, и ВИНАГИ показваме находките в резултата, за да се самокоригира
    # моделът в следващия рунд вместо да чака sandbox изпълнение да ги хване.
    lint_note = ""
    if path.suffix == ".py":
        content, syntax_note = _python_write_check(path, content)
        from genesis_agent.code_validate import (
            latin_only,
            self_division,
            validate_code_with_ruff,
        )
        # Одит 2026-10-22 (мерено): `x is 1` излизаше на диска като `x == 1` и с
        # exact=true, без дума в резултата — следващият EDIT_FILE с текста на
        # модела за anchor падаше „Anchor-ът не е намерен“. exact пише точно
        # даденото; иначе поправените редове се казват.
        ok, detail = validate_code_with_ruff(content, fix=not exact)
        if ok and detail:
            lint_note = _autofix_note(content, detail)
            content = detail
        elif not ok and not exact and (with_import := _with_test_import(path, content, detail)):
            content, lint_note = with_import
        elif not ok:
            lint_note = f"\n{detail}"
        lint_note = syntax_note + lint_note + _where_defined(path, lint_note, content) + self_division(content) \
            + latin_only(content, path.parent) + _copied_under_test(path, content)
    else:
        # JSON/YAML/TOML: редът на грешката още тук, не при `npm install` (2026-11-05).
        from genesis_agent.code_validate import data_note
        plain = unescaped_json(content) if path.suffix.lower() == ".json" and not exact else ""
        content = plain or content
        lint_note = data_note(path, content) + (' (махнати са чертите пред кавичките: \\" → ")' if plain else "")
    # Всеки ред с два интервала накрая е Markdown пренос, не съдържание (жив
    # qwen3:4b, 2026-12-31): в CSV последната колона ставаше „age  “.
    filled = [ln for ln in content.splitlines() if ln.strip()]
    # В names.txt — „Ана  “ (2027-01-01). Не в код: там интервалите може да са в низ.
    if not exact and path.suffix.lower() in (".csv", ".tsv", ".txt", ".list", ".lst", ".log") and len(filled) > 1 \
            and all(ln.endswith("  ") for ln in filled):
        content = re.sub(r"[ ]+(?=\r?$)", "", content, flags=re.MULTILINE)
        lint_note += " (махнати са интервалите в края на всеки ред; exact=true ги пази)"
    # Само последният ред: „Дора,18,Варна  “ (2027-01-01) — щом във файла той е без интервали.
    elif not exact and path.suffix.lower() in (".csv", ".tsv", ".txt", ".list", ".lst", ".log") and len(filled) > 1 \
            and filled[-1].endswith("  ") and not any(ln.endswith(" ") for ln in filled[:-1]) \
            and path.is_file() and filled[-1].rstrip(" ") in read_text_any(path).splitlines():
        content = re.sub(r"[ ]+(\r?\n)?$", r"\1", content)
    # Съществуващ файл се записва в СВОЕТО кодиране (одит 2026-10-11): cp1251
    # файл, минал през READ→WRITE, излизаше с U+FFFD на мястото на всяка буква.
    encoding = "utf-8"
    kept: list[str] = []
    if path.is_file():
        try:
            with open(path, "rb") as fh:
                original, encoding = decode_text(fh.read(_STYLE_PROBE), partial=True)
        except OSError:
            original = ""
        if has_raw_bytes(original) and "\ufffd" in content:
            return (f"[WRITE_FILE: {path}] ❌ Файлът има байтове, които не са текст в "
                    f"{encoding}, а в READ_FILE се виждат като „\ufffd“ — записът би ги "
                    "заменил завинаги. Ползвай EDIT_FILE за частична промяна: тя ги пази.")
        # Краищата на редовете и BOM-ът също са на файла (одит 2026-10-11):
        # READ_FILE показва LF, моделът пише LF, и CRLF .bat излизаше изцяло с
        # LF и без BOM — дифф на всеки ред и счупени GOTO етикети. Чист CRLF
        # файл остава CRLF; смесеният получава LF, както EDIT_FILE го прави.
        # Ревю 2026-10-11: така „обърни run.sh в LF“ / „махни BOM-а“ не ставаше
        # с никой файлов инструмент, а WRITE_FILE отчиташе ✓ с файла непроменен.
        # `exact` пише точно даденото, а запазеното се казва в резултата.
        if not exact:
            crlf = original.count("\r\n")
            if crlf and crlf == original.count("\n") and content.replace("\r\n", "").count("\n"):
                content = content.replace("\r\n", "\n").replace("\n", "\r\n")
                kept.append("CRLF краищата")
            if original.startswith("\ufeff") and not content.startswith("\ufeff"):
                content = "\ufeff" + content
                kept.append("BOM-ът")
    enc_note = (f" (запазени {' и '.join(kept)} на файла; exact=true пише точно "
                "даденото — напр. за LF или без BOM)") if kept else ""
    try:
        data = encode_text(content, encoding)
    except UnicodeEncodeError as e:
        # Ревю 2026-10-11: отказът караше модела да маха „é“ от „Café“ и
        # файл не можеше да се обърне в UTF-8. Съдържание, което не влиза в
        # старото кодиране, не е върнат обратно сбъркан текст от READ_FILE
        # (той е в старото кодиране), така че UTF-8 не губи нищо.
        try:
            data = encode_text(content, "utf-8")
        except UnicodeEncodeError as e2:
            # Самотен сурогат (половин емоджи от JSON, `\ud83d`) няма място и в
            # UTF-8: без това излизаше суровата английска грешка на кодека от
            # dispatch_tool_call (ревю 2026-10-11, трета вълна).
            return (f"[WRITE_FILE: {path}] ❌ Знакът {content[e2.start:e2.end]!r} не е "
                    "текст в никое кодиране (половин емоджи?) — махни го или го замени. "
                    "ФАЙЛЪТ НЕ Е ПРОМЕНЕН.")
        enc_note += (f" (файлът беше {encoding}, а {content[e.start:e.end]!r} няма място "
                    "в него — записан е като UTF-8)")
    before = ""
    try:
        if path.suffix == ".py" and path.is_file():
            before = read_text_any(path)
        # Старата таблица, пратена пак, получаваше само „✓“ и ходът свършваше с
        # „размених колоните“ (жив qwen3:4b, 2027-01-01).
        if path.is_file() and path.read_bytes().rstrip() == data.rstrip():
            enc_note += " — СЪЩОТО съдържание като преди, нищо не е сменено" + _changed_before(path)
        else:
            CHANGED_NOW.add(path.resolve())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as e:
        return f"[WRITE_FILE] Грешка: {e}"
    _mark_seen(path)
    _log_episode(f"WRITE_FILE {path}", f"записани {len(content)} символа",
                 ["tool", "write_file"])
    from genesis_agent.web_check import web_note
    orphans = _orphans_note(path, before, content)
    return (f"[WRITE_FILE: {path}] ✓ записани {len(content)} символа{enc_note}{orphans}{lint_note}"
            f"{_scaffold_tests(path)}{web_note(path)}{redirect}")


_PYTEST_CONFIGS = (("pytest.ini", ""), ("pyproject.toml", "[tool.pytest"),
                   ("setup.cfg", "[tool:pytest]"), ("tox.ini", "[pytest]"))


def _scaffold_tests(path: Path) -> str:
    """Първият тест в подпапка на проект без pytest настройка → празен
    conftest.py в корена, за да вижда тестът модулите от корена.

    NEXT_STEPS Г.10: проектът за ЕГН загуби 4 рунда по импорти, преди
    подсказката в RUN_CMD (_import_path_hint) да се появи — тя идва чак СЛЕД
    падналия pytest. Тук се слага преди първото пускане. Само ако коренът няма
    conftest.py и никаква pytest настройка: в съществуващ проект пътят вече е
    решен по някакъв начин и не е наша работа да го сменяме.
    """
    if path.suffix != ".py" or not (path.name.startswith("test_") or path.name.endswith("_test.py")):
        return ""
    try:
        root = _WORKSPACE.resolve()
        rel = path.resolve().relative_to(root)
    except (ValueError, OSError):
        return ""
    if len(rel.parts) < 2 or rel.parts[0] in _SKIP_DIRS:
        return ""
    # Проектът е папката над `tests/` — `egn/tests/test_egn.py` → `egn/`, не
    # коренът на workspace-а (там conftest-ът не помага на `pytest` в `egn/`).
    idx = next((i for i, part in enumerate(rel.parts[:-1]) if part in ("tests", "test")), 0)
    project = root.joinpath(*rel.parts[:idx])
    test_dir = rel.parts[idx]
    conftest = project / "conftest.py"
    if conftest.exists():
        return ""
    for name, section in _PYTEST_CONFIGS:
        cfg = project / name
        try:
            if cfg.is_file() and (not section or section in cfg.read_text(encoding="utf-8", errors="replace")):
                return ""
        except OSError:
            return ""
    # Скелето е част от хода за /undo (e2e 2026-10-11): измерено — WRITE_FILE
    # egn/tests/test_egn.py, после /undo триеше двата файла на модела, а
    # egn/conftest.py, създаден тук, оставаше сирак в проекта.
    from genesis_agent import edit_history
    edit_history.record(conftest)
    try:
        conftest.write_text(
            "# Коренът на проекта е в sys.path на pytest, за да се внасят модулите\n"
            "# от корена в tests/ без sys.path хакове.\n", encoding="utf-8")
    except OSError:
        return ""
    finally:
        edit_history.forget_if_unchanged(conftest)
    _mark_seen(conftest)
    where = conftest.relative_to(root).as_posix()
    return (f"\n[скеле] Създаден е празен {where} — тестовете в {test_dir}/ внасят "
            "модулите до него директно (`from x import y`), без sys.path хакове.")


def _workspace_note(path: Path) -> str:
    """Измислена папка (жив qwen3:4b, 2026-12-31): /tmp/tmpind34w40 вместо
    работната — отказът не казваше коя е тя и моделът се предаде."""
    if path.parent.is_dir():
        return ""
    return (f"\n[път] Папката {path.parent} не съществува. Работната папка е {_WORKSPACE} — "
            f"пиши само „{path.name}“, без папката отпред.")


def _module_names(text: str) -> set[str]:
    try:
        return {n.name for n in ast.parse(text).body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    except (SyntaxError, ValueError, RecursionError):
        return set()


def _orphans_note(path: Path, before: str, after: str) -> str:
    """Файловете, които още ползват преименувана или махната функция.

    Жив qwen3:4b, 2026-12-31: „преименувай calc навсякъде“ смени само util.py и
    каза, че другите „са променени автоматично“ — проектът не се внасяше."""
    now = _module_names(after)
    gone = sorted(_module_names(before) - now) if now or not after.strip() else []
    if not gone or path.suffix != ".py":
        return ""
    from genesis_agent.repo_map import search_code
    module = re.escape(path.parent.name if path.name == "__init__.py" else path.stem)
    uses = re.compile(rf"^\s*(?:from|import)\b.*\b{module}\b", re.MULTILINE)
    lines: list[str] = []
    for name in gone[:5]:
        try:
            hits = search_code(rf"\b{re.escape(name)}\b", _WORKSPACE, "*.py", max_results=40, top=_WORKSPACE)
        except (ValueError, OSError):
            continue
        by_file: dict[Path, list[int]] = {}
        for h in hits:
            by_file.setdefault(Path(h.path), []).append(h.line)
        for file, at in by_file.items():
            full = file if file.is_absolute() else _WORKSPACE / file
            try:
                if full.resolve() == path.resolve() or sandbox.file_secret_reason(full) \
                        or not uses.search(read_text_any(full)):
                    continue
                shown = full.resolve().relative_to(_WORKSPACE.resolve()).as_posix()
            except (OSError, ValueError):
                continue
            lines.append(f"  {name} — {shown}, ред {', '.join(map(str, at[:8]))}")
    if not lines:
        return ""
    return ("\n⚠ Вече го няма тук, но другаде още се ползва (НЕ е променено автоматично, "
            "ще гръмне при пускане):\n" + "\n".join(lines[:15]) + "\nПоправи и тези файлове.\n")


def _tool_edit_file(path_arg: str, old: str, new: str, replace_all: bool = False) -> str:
    """Закотвена замяна в СЪЩЕСТВУВАЩ файл (виж genesis_agent/code_edit.py).

    Минава през същата CONFIRM бариера като WRITE_FILE при запис извън
    workspace-а — редакцията е по-малка по обхват, но не е по-малко реална.
    """
    path, redirect = _resolve_noted(path_arg, redirect=False)
    # Същата бариера като при READ_FILE, по същата причина — и намерена по
    # същия начин: `EDIT_FILE` връща unified diff, а диффът носи КОНТЕКСТНИ
    # редове. Редакция на `.env` с произволна котва връща в отговора реда
    # `OPENROUTER_API_KEY=...`, който никой не е искал да вижда. Гейтът на
    # READ_FILE пазеше едната врата; тази водеше към същото съдържание.
    sensitive = sandbox.file_secret_reason(path)
    if sensitive:
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, [sensitive])
        allowed, reason = sandbox._decide(f"EDIT_FILE {path}", verdict, sandbox.get_policy())
        if not allowed:
            return f"[EDIT_FILE] {reason}"
    # Управляващ файл на Genesis — същата бариера като при WRITE_FILE и shell
    # (одит 2026-10-15): редакция на доверен hooks.json пак би развалила
    # подписа, но записът не бива да минава без потвърждение.
    control = sandbox.control_path_reason(path)
    if control:
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, [control])
        allowed, reason = sandbox._decide(f"EDIT_FILE {path}", verdict, sandbox.get_policy())
        if not allowed:
            return f"[EDIT_FILE] {reason}"
    # Файл, който се пуска при старт (.git/hooks/*, ~/.bashrc) — същото като
    # `cat > .git/hooks/pre-commit` в шела (2026-11-15): вътре в проекта е, а
    # кодът тръгва при следващия git на оператора, извън Genesis.
    startup = sandbox.startup_path_reason(path)
    if startup:
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, [startup])
        allowed, reason = sandbox._decide(f"EDIT_FILE {path}", verdict, sandbox.get_policy())
        if not allowed:
            return f"[EDIT_FILE] {reason}"
    try:
        inside = path.resolve().is_relative_to(_WORKSPACE.resolve())
    except (ValueError, OSError):
        inside = False
    if not inside:
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM,
                                      [f"редакция извън workspace: {path}" + redirect.replace("\n", " ")])
        allowed, reason = sandbox._decide(f"EDIT_FILE {path}", verdict, sandbox.get_policy())
        if not allowed:
            return f"[EDIT_FILE] {reason}{redirect or _workspace_note(path)}"

    from genesis_agent.code_edit import edit_file
    # Успешна редакция брои файла за видян (виж test_write_file_allowed_on_
    # existing_file_after_successful_edit) — но не и ако моделът го е видял само
    # отчасти или преди чужда промяна (ревю 2026-10-22): READ_FILE до ред 153,
    # EDIT на ред 10, после WRITE_FILE с показаното — и редове 154–250
    # изчезваха с ✓ (мерено), точно дупката, която _PARTLY_SEEN затваря.
    resolved = path.resolve()
    counts_as_seen = not _unseen_reason(path) or (resolved not in _SEEN_PATHS
                                                  and resolved not in _PARTLY_SEEN)
    try:
        before = read_text_any(path) if path.is_file() else ""
    except (OSError, ValueError):
        before = ""
    lost = ""
    if old.strip() and old.strip() == before.replace("\r\n", "\n").strip():
        # Целият файл наведнъж: „добави линк под h1“ изтри съседния параграф, а
        # резултатът беше само ✓ (жив qwen3:4b, 2027-01-01).
        gone = [] if REMOVAL_ASKED else lost_lines(_without_asked(path, old, new), new)
        if gone:
            from genesis_agent.claim_check import LOST_LINES
            lost = (f"\n{LOST_LINES}" + " ┊ ".join(ln[:120] for ln in gone[:8]) +
                    "\nАко заявката не иска да се махнат, върни ги СЕГА с EDIT_FILE.")
    res = edit_file(path, old, new, replace_all=replace_all)
    if not res.ok:
        _log_episode(f"EDIT_FILE {path}", f"отказана: {res.detail[:200]}",
                     ["tool", "edit_file", "rejected"])
        hint = _did_you_mean(path) if not path.exists() else ""
        return f"[EDIT_FILE: {path}] ❌ {res.detail}{hint}{redirect}"
    # Новото състояние след собствената редакция — иначе следващият WRITE_FILE
    # се отказваше като „променен след четенето“ (2026-10-22).
    if counts_as_seen:
        _mark_seen(path)
    CHANGED_NOW.add(path.resolve())
    _log_episode(f"EDIT_FILE {path}", res.detail, ["tool", "edit_file"])
    # Диффът се връща на модела нарочно: така следващият рунд вижда какво РЕАЛНО
    # се е променило, вместо да разчита на спомена си какво е искал да промени.
    diff = res.diff if len(res.diff) <= 4000 else res.diff[:4000] + "\n… [диффът е отрязан]"
    # Check-only ruff (design note, 2026-08-11): WRITE_FILE вече получаваше lint
    # обратна връзка, EDIT_FILE — не, макар да е ПРЕДПОЧИТАНИЯТ инструмент.
    # Нарочно без --fix тук (виж code_validate.lint_note) — auto-fix би пипнал
    # части от файла отвъд самата редакция, което чупи обещанието на EDIT_FILE.
    ruff_note = orphans = ""
    if path.suffix == ".py":
        try:
            from genesis_agent.code_validate import latin_only, lint_note, self_division
            after = path.read_text(encoding="utf-8", errors="replace")
            ruff_note = lint_note(after)
            ruff_note += _where_defined(path, ruff_note, after) + self_division(after) \
                + latin_only(after, path.parent) + _copied_under_test(path, after)
            orphans = _orphans_note(path, before, after)
        except OSError:
            pass
    else:
        try:
            from genesis_agent.code_validate import data_note
            ruff_note = data_note(path, path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    from genesis_agent.web_check import web_note
    return f"[EDIT_FILE: {path}] {res.detail}{lost}{orphans}\n{diff}{ruff_note}{web_note(path)}{redirect}"


_SEARCH_CAP = 60    # SEARCH_CODE показва толкова; repo_map._DEFAULT_MAX_RESULTS
_GLOB_CAP = 200


def _project_top(root: Path) -> Path | None:
    """Workspace-ът, ако `root` е под него — дълбочината за пропуснатите
    папки се мери от корена на проекта (`src/env/` е код, `env/` в корена — venv)."""
    try:
        return _WORKSPACE if root.absolute().is_relative_to(_WORKSPACE.absolute()) else None
    except (OSError, ValueError):
        return None


def _skipped_note(root: Path, top: Path | None) -> str:
    """„ (не търсих в: node_modules/, build/ — …)“ или празно. Одит 2026-10-22:
    празният отговор казваше „низът наистина го няма“ и когато търсенето
    изобщо не е влизало там, където е."""
    from genesis_agent.repo_map import skipped_here
    names = skipped_here(root, top) if root.is_dir() else []
    if not names:
        return ""
    return (f" (не търсих в: {', '.join(names[:8])} — зависимости/артефакти; "
            "ако трябва там, подай папката като path)")


def _tool_search_code(arg: str, path: str = "", glob: str = "") -> str:
    pattern = arg.strip()
    if not pattern:
        return "[SEARCH_CODE] Празен шаблон."
    from genesis_agent.repo_map import search_code
    # Абсолютен glob или с `..` (ревю 2026-10-22): rg отговаряше „наистина го
    # няма“, Python пътят — „Грешка: Non-relative patterns are unsupported“, а
    # `[SEARCH_CODE: x | /път/*.py]` намираше. Както него: буквалната част е
    # папката (и минава през пазача по-долу, като при GLOB), името — филтърът.
    if glob and (Path(glob).is_absolute() or ".." in Path(glob).parts):
        parts = (Path(path) / glob).parts if path else Path(glob).parts
        cut = next((i for i, p in enumerate(parts) if any(ch in p for ch in "*?[{")),
                   len(parts) - 1)
        path, glob = str(Path(*parts[:cut])) if cut else "", parts[-1]
    # Шаблон, подаден като път (`site/**/*.html`): 2026-09-28 моделът получи
    # два пъти „няма такъв път“ и загуби два рунда. Частта до първия `*`/`?`
    # е папката, останалото — филтърът по име.
    if path and not glob and any(ch in path for ch in "*?"):
        parts = Path(path.strip()).parts
        cut = next(i for i, p in enumerate(parts) if any(ch in p for ch in "*?"))
        path, glob = str(Path(*parts[:cut])) if cut else "", parts[-1]
    root = _resolve(path) if path else _WORKSPACE
    refusal = _sensitive_root_refusal("SEARCH_CODE", root)
    if refusal:
        return refusal
    cap = _SEARCH_CAP
    top = _project_top(root)
    try:
        # Едно повече от показаното: така личи, че има още (одит 2026-10-22 —
        # „60 съвпадения“ изглеждаше като всичко, а бяха 80).
        hits = search_code(pattern, root, glob or None, max_results=cap + 1, top=top)
    except (ValueError, FileNotFoundError) as e:
        return f"[SEARCH_CODE: {pattern}] {e}"
    more = len(hits) > cap
    hits = hits[:cap]
    # Отделен от корена въпрос: единично чувствително попадение в иначе
    # нормална папка (`credentials.json` до кода). Решението е ЕДНО за всички
    # такива попадения — не по едно на ред — и е същото, което пази READ_FILE.
    # В режим „allow" операторът вече е казал да; безусловното криене там
    # правеше инструмента негоден за работа, която той е одобрил.
    # Скритото попадение се БРОИ на глас: премълчаното значи „низът го няма",
    # а е точно обратното, и моделът строи план върху грешен извод.
    sensitive_hits = [h for h in hits if sandbox.file_secret_reason(h.path)]
    hidden: list = []
    if sensitive_hits:
        reasons = sorted({sandbox.file_secret_reason(h.path) or "" for h in sensitive_hits})
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, reasons)
        allowed, _ = sandbox._decide(f"SEARCH_CODE съвпадения в {len(sensitive_hits)} "
                                     "чувствителни файла", verdict, sandbox.get_policy())
        if not allowed:
            hidden = sensitive_hits
            hits = [h for h in hits if not sandbox.file_secret_reason(h.path)]
    if not hits and hidden:
        return (f"[SEARCH_CODE: {pattern}] {len(hidden)} съвпадения, всички в "
                "чувствителни файлове (ключове/тайни) — съдържанието им не се показва.")
    if not hits:
        skipped = _skipped_note(root, top)
        if skipped:
            return (f"[SEARCH_CODE: {pattern}] Няма съвпадения в {root}{skipped}. "
                    "В претърсеното низът наистина го няма.")
        return (f"[SEARCH_CODE: {pattern}] Няма съвпадения в {root}. "
                "Това означава, че низът наистина го няма — не предполагай, че е скрит.")
    lines = [f"[SEARCH_CODE: {pattern}] {len(hits)} съвпадения в {root}"]
    lines += [f"  {h.path}:{h.line}: {h.text.strip()}" for h in hits]
    if hidden:
        lines.append(f"  (+{len(hidden)} в чувствителни файлове — съдържанието "
                     "им не се показва)")
    if more:
        lines.append(f"  (показани първите {cap} — има още; стесни шаблона или подай path/glob)")
    _log_episode(f"SEARCH_CODE {pattern}", f"{len(hits)} съвпадения", ["tool", "search_code"])
    return "\n".join(lines)


def _tool_glob(arg: str) -> str:
    """[GLOB: шаблон] или [GLOB: шаблон | път] — намира файлове по ИМЕ
    (напр. '**/*.tsx', 'test_*.py'), за разлика от SEARCH_CODE, което търси
    в СЪДЪРЖАНИЕТО. Ползва Path.rglob под капака (repo_map.find_files)."""
    parts = [p.strip() for p in arg.split("|")] if "|" in arg else [arg.strip(), ""]
    pattern, path = parts[0], (parts[1] if len(parts) > 1 else "")
    if not pattern:
        return "[GLOB] Празен шаблон."
    from genesis_agent.repo_map import _GLOB_SCAN_CAP, find_files_counted, split_glob
    given = _resolve(path) if path else _WORKSPACE
    try:
        # Абсолютен шаблон или с `..` носи собствен корен — пазачът гледа ТОЙ
        # (одит 2026-10-22: `GLOB ../.ssh/*` изреждаше имената на ключовете).
        root = split_glob(pattern, given)[0]
    except ValueError as e:
        return f"[GLOB: {pattern}] {e}"
    refusal = _sensitive_root_refusal("GLOB", root)
    if refusal:
        return refusal
    top = _project_top(root)
    try:
        hits, total = find_files_counted(pattern, given, _GLOB_CAP, top=top)
    except (ValueError, FileNotFoundError) as e:
        return f"[GLOB: {pattern}] {e}"
    # Имената в чувствителна папка — същото решение като `LIST_DIR ~/.ssh`,
    # какъвто и да е пътят дотам (`GLOB .ssh/* | ~`). Скритите се броят на глас.
    sensitive = [h for h in hits if sandbox.sensitive_path_reason((root / h).parent.as_posix() + "/")]
    hidden = 0
    if sensitive:
        reasons = sorted({sandbox.sensitive_path_reason((root / h).parent.as_posix() + "/") or ""
                          for h in sensitive})
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, reasons)
        allowed, reason = sandbox._decide(f"GLOB {pattern} в {root}", verdict, sandbox.get_policy())
        if not allowed:
            hidden = len(sensitive)
            hits = [h for h in hits if h not in sensitive]
            if not hits:
                return f"[GLOB] {reason}"
    if not hits:
        empty = root.is_dir() and not any(root.iterdir())
        return (f"[GLOB: {pattern}] Няма файлове по този шаблон в {root}{_skipped_note(root, top)}."
                + (" Папката е празна — създай нужните файлове с WRITE_FILE." if empty else ""))
    _log_episode(f"GLOB {pattern}", f"{len(hits)} файла", ["tool", "glob"])
    lines = [f"[GLOB: {pattern}] {len(hits)} файла в {root}"] + [f"  {h}" for h in hits]
    if hidden:
        lines.append(f"  (+{hidden} в чувствителни папки — имената им не се показват)")
    if total > len(hits) + hidden:
        more = f"поне {total}" if total >= _GLOB_SCAN_CAP else str(total)
        lines.append(f"  (показани {len(hits)} от {more} — най-новите по mtime; стесни шаблона)")
    return "\n".join(lines)


def _tool_repo_map(arg: str = "") -> str:
    from genesis_agent.repo_map import repo_map
    root = _resolve(arg) if arg.strip() else _WORKSPACE
    refusal = _sensitive_root_refusal("REPO_MAP", root)
    if refusal:
        return refusal
    try:
        out = repo_map(root)
    except OSError as e:
        return f"[REPO_MAP] Грешка: {e}"
    _log_episode(f"REPO_MAP {root}", "картиран", ["tool", "repo_map"])
    return out


# `pip install` на вече инсталирани пакети (bench sales-report, 2026-10-11):
# моделът започна с `python -m pip install pytest`, sandbox-ът без оператор
# отказа, моделът попита „да инсталираме ли?“ и пускът свърши без нито един
# файл — а pytest си беше там. Само прости имена: версия, -U, -r, -e или път
# значат „искам друго“ и минават през sandbox-а както винаги.
_PIP_INSTALL = re.compile(r"^(?:(?P<py>\"[^\"]+\"|\S+)\s+-m\s+pip|pip3?)\s+install\s+(?P<rest>.+)$",
                          re.IGNORECASE)
_PIP_QUIET_FLAGS = frozenset({"-q", "--quiet", "--user", "--disable-pip-version-check",
                              "--no-input", "--no-warn-script-location"})
_VERSIONS_PROBE = ("import importlib.metadata as m, sys\n"
                   "print(', '.join(f'{n} {m.version(n)}' for n in sys.argv[1:]))")
_PIP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9,._-]+\])?$")


def _already_installed(command: str) -> str:
    """Резултат „вече е инсталиран“, ако командата е pip install само на пакети,
    които Python-ът на командата вече има; иначе празен низ (пускай нормално)."""
    m = _PIP_INSTALL.match(command.strip())
    if not m:
        return ""
    words = [w.strip('"') for w in re.findall(r'"[^"]*"|\S+', m.group("rest"))]
    names = [w for w in words if w not in _PIP_QUIET_FLAGS]
    if not names or not all(_PIP_NAME.match(n) for n in names):
        return ""
    import shutil
    import subprocess
    py = (m.group("py") or "").strip('"')
    try:
        if not py:
            from genesis_agent.paths import project_python
            exe = project_python(_WORKSPACE)
        else:
            exe = shutil.which(py, path=sandbox._build_env(sandbox.get_policy()).get("PATH")) or ""
        if not exe:
            return ""
        probe = subprocess.run(
            [exe, "-c", _VERSIONS_PROBE, *[re.sub(r"\[.*\]$", "", n) for n in names]],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
            check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    if probe.returncode != 0 or not probe.stdout.strip():
        return ""
    _log_episode(f"RUN_CMD {command}", "вече инсталирано", ["tool", "run_cmd"])
    return (f"[RUN_CMD: {command}]  (rc=0)\nВече е инсталирано ({probe.stdout.strip()}) "
            f"в {exe} — pip не е пускан. Продължи със задачата.")


def _tool_run_cmd(arg: str) -> str:
    command = arg.strip()
    installed = _already_installed(command)
    if installed:
        return installed
    res = sandbox.run_shell(command, cwd=_WORKSPACE)
    if res.blocked:
        _log_episode(f"RUN_CMD {command}", f"отказан: {res.stderr}", ["tool", "run_cmd", "blocked"])
        # Security alert през notifier — блокирана опасна операция.
        try:
            from genesis_agent.notifier import notify, redact
            # redact ПРЕДИ рязането (одит 2026-10-31): срез на 300-ния знак
            # между `https://me:парола` и `@` оставяше адрес без `@`, който
            # маскирането в notify() вече не познава — паролата заминаваше цяла.
            # Причината също: може да цитира команда (декодиран -EncodedCommand).
            notify(f"🛡️ **Genesis Sandbox** блокира опасна команда:\n`{redact(command)[:300]}`\n"
                   f"{redact(res.stderr)[:200]}")
        except Exception:
            log.debug("известието за блокирана команда не тръгна", exc_info=True)
        return f"[RUN_CMD: {command}]\n{res.stderr}"
    out = res.stdout.strip()
    err = res.stderr.strip()
    parts = [f"[RUN_CMD: {command}]  (rc={res.returncode})"]
    if out:
        parts.append(out[:6000])
    if err:
        parts.append("stderr:\n" + err[:2000])
    hint = _import_path_hint(out + "\n" + err, Path(_WORKSPACE)) or _missing_package_hint(out + "\n" + err) \
        or ("" if res.ok else _missing_sqlite_hint(command) or _not_imported_in_command(command, err)
                              or _too_many_args(command, err)) or _copied_in_command(command)
    if hint:
        parts.append(hint)
    if res.ok and not (out + err).strip():
        parts.append(_no_tests_hint(command))
    _log_episode(f"RUN_CMD {command}", "ok" if res.ok else f"rc={res.returncode}",
                 ["tool", "run_cmd"])
    return "\n".join(p for p in parts if p)


_PY_FILE_RUN_RE = re.compile(r"(?:^|&&|;)\s*(?:\S*[/\\])?(?:python[\d.]*|py)(?:\.exe)?\s+(?:-\w\s+)*"
                             r"[\"']?(?P<file>[^\s\"';&|]+\.py)[\"']?\s*$", re.IGNORECASE)


def _no_tests_hint(command: str) -> str:
    """`python test_x.py` върху файл с pytest тестове: дефинира ги и излиза с
    rc=0, без да пусне нито един (жив qwen3:4b, 2026-12-31: файлът нямаше внос
    на тестваната функция, а rc=0 мина за „всички тестове минават“)."""
    m = _PY_FILE_RUN_RE.search(command)
    if not m:
        return ""
    try:
        tree = ast.parse(read_text_any(_resolve(m["file"])))
    except (OSError, ValueError, SyntaxError, RecursionError):
        return ""
    tests = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")
             or isinstance(n, ast.ClassDef) and n.name.startswith("Test")]
    quiet = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Assign, ast.AnnAssign)
    # Извикване, цикъл или `if __name__` в края може и да пуска тестовете.
    if not tests or not all(isinstance(n, quiet) or (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
                            for n in tree.body):
        return ""
    from genesis_agent.claim_check import NO_TESTS_RAN
    from genesis_agent.code_check import PYTHON
    return f"{NO_TESTS_RAN}: {m['file']} само ги дефинира. Пусни ги с: {PYTHON} -m pytest -q {m['file']}"


def _stdlib_import(name: str, code: str, path: Path) -> str:
    """Готовата редакция за забравен `import os`; "" — не е модул от стандартната библиотека.

    Жив qwen3:4b, 2027-01-01: след „Undefined name `os`“ прати още два пъти същия файл."""
    if name not in sys.stdlib_module_names or not re.search(rf"\b{name}\.\w", code):
        return ""
    line = f"import {name}"
    if name == "datetime" and re.search(r"\bdatetime\.(?:now|today|strptime|fromisoformat|utcnow)\(", code):
        line = "from datetime import datetime"
    try:
        body = ast.parse(code).body
    except (SyntaxError, ValueError, RecursionError):
        return ""
    first = next((n for n in body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
                  and not (isinstance(n, ast.ImportFrom) and n.module == "__future__")), None)
    rows = code.splitlines()
    at = min([first.lineno, *(d.lineno for d in getattr(first, "decorator_list", []))]) if first else 0
    if not at or rows.count(rows[at - 1]) != 1 or code.count(rows[at - 1]) != 1:
        return f"  `{name}` е модул: добави отгоре: {line}"
    try:
        shown = path.resolve().relative_to(_WORKSPACE.resolve()).as_posix()
    except (OSError, ValueError):
        shown = str(path)
    gap = "" if isinstance(first, (ast.Import, ast.ImportFrom)) else "\n"
    return (f"  `{name}` е модул и вносът му липсва. Прати точно това:\n[EDIT_FILE: {shown}]\n{rows[at - 1]}\n"
            f"{_EDIT_SEPARATOR}\n{line}\n{gap}{rows[at - 1]}\n{_END_EDIT}")


def _where_defined(path: Path, note: str, code: str = "") -> str:
    """`F821 Undefined name` на нещо, което си стои в съседен файл → готовият внос."""
    lines = []
    for name in dict.fromkeys(re.findall(r"Undefined name `(\w+)`", note)):
        found = []
        for other in sorted(path.parent.glob("*.py"))[:200]:
            if other.name == path.name or sandbox.file_secret_reason(other):
                continue
            try:
                if name in _module_names(read_text_any(other)):
                    found.append(other.stem)
            except (OSError, ValueError):
                continue
        if len(found) == 1 and found[0].isidentifier():
            lines.append(f"  `{name}` е в {found[0]}.py — добави отгоре: from {found[0]} import {name}")
        elif not found and (ready := _stdlib_import(name, code, path)):
            lines.append(ready)
    return "\n" + "\n".join(lines[:8]) if lines else ""


def _with_test_import(path: Path, code: str, detail: str) -> tuple[str, str] | None:
    """Тест без вноса на това, което проверява: (с вноса, бележка).

    Жив qwen3:4b, 2027-01-01: бележката „добави отгоре: from fl import flatten“ струваше
    цял нов запис на теста — 58 s. Само ако липсват единствено вносове от съседен файл."""
    from genesis_agent.code_check import is_test_file
    if not is_test_file(path.name) or set(re.findall(r"\b[A-Z]{1,4}\d{3}\b", detail)) != {"F821"}:
        return None
    lines = re.findall(r"добави отгоре: (from \w+ import \w+)", _where_defined(path, detail, code))
    if len(lines) != len(set(re.findall(r"Undefined name `(\w+)`", detail))) or not lines:
        return None
    try:
        body = ast.parse(code).body
    except (SyntaxError, ValueError, RecursionError):
        return None
    at, rows = 0, code.split("\n")
    for i, n in enumerate(body):
        if (i == 0 and isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)) \
                or isinstance(n, ast.ImportFrom) and n.module == "__future__":
            at = n.end_lineno or n.lineno
    while at < len(rows) and not rows[at].strip():
        at += 1
    gap = [] if rows[at].startswith(("import ", "from ")) else ["", ""]
    return "\n".join([*rows[:at], *lines, *gap, *rows[at:]]), f"\n(добавен е липсващият внос: {'; '.join(lines)})"


def _only_module_with(name: str, folders: tuple[Path, ...], skip: Path | None = None) -> str:
    """Единственият модул (не тест) в папките, който дефинира `name`; "" — няма или са няколко."""
    from genesis_agent.code_check import is_test_file
    found = set()
    for folder in dict.fromkeys(folders):
        for other in sorted(folder.glob("*.py"))[:200]:
            if (skip and other.resolve() == skip.resolve()) or is_test_file(other.name) or other.name == "conftest.py" \
                    or sandbox.file_secret_reason(other):
                continue
            try:
                if name in _module_names(read_text_any(other)):
                    found.add(other.stem)
            except (OSError, ValueError):
                continue
    return module if len(found) == 1 and (module := found.pop()).isidentifier() else ""


def _not_imported_in_command(command: str, output: str) -> str:
    """`python3 -c "print(greet('Ана'))"` без импорт: готовата команда.

    Жив qwen3:4b, 2027-01-01: от NameError извади „средата не може да пуска Python“."""
    name = re.search(r"NameError: name '(\w+)' is not defined", output or "")
    start = re.match(r"""(\s*python[\d.]*\s+-c\s+)(["'])(?=\S)""", command)
    if not name or not start:
        return ""
    frames = re.findall(r'File "([^"]+)", line (\d+)', output)
    if frames and frames[-1][0] != "<string>":
        return _defined_too_late(Path(frames[-1][0]), name[1], int(frames[-1][1]))
    if module := _only_module_with(name[1], (Path(_WORKSPACE),)):
        line, where = f"from {module} import {name[1]}", f"`{name[1]}` е в {module}.py"
    elif (Path(_WORKSPACE) / f"{name[1]}.py").is_file():
        line, where = f"import {name[1]}", f"`{name[1]}` е файлът {name[1]}.py"
    elif line := _import_used_by(name[1], command):
        where = f"`{name[1]}` не е внесен в командата"
    else:
        return ""
    fixed = f"{start[0]}{line}; {command[start.end():]}"
    # `import x; for …` не е валиден Python — тогава само импортът.
    whole = "\n" not in command and not re.match(r"(?:for|while|if|with|def|class|try|async)\b", command[start.end():])
    return f"⚠ {where}, липсва импортът. " + (f"Пусни точно: [RUN_CMD: {fixed}]" if whole else f"Добави отпред: {line}")


def _too_many_args(command: str, output: str) -> str:
    """`flatten([[1, 2], [3]], [4])` при flatten(xs): списъкът е без външните си скоби.

    Жив qwen3:4b, 2027-01-01: от TypeError извади „модулът не се поддържа в средата“ и тръгна
    да преименува fl.py на fl.py — до края на времето."""
    name = re.search(r"TypeError: (\w+)\(\) takes 1 positional argument but (\d+) were given", output or "")
    start = re.match(r"""(\s*python[\d.]*\s+-c\s+)(["'])(?P<code>.*)\2\s*$""", command)
    module = _only_module_with(name[1], (Path(_WORKSPACE),)) if name and start else ""
    if not name or not start or not module:
        return ""
    try:
        made = next(n for n in ast.parse(read_text_any(Path(_WORKSPACE) / f"{module}.py")).body
                    if isinstance(n, ast.FunctionDef) and n.name == name[1])
        code = start["code"]
        calls = [n for n in ast.walk(ast.parse(code)) if isinstance(n, ast.Call) and len(n.args) == int(name[2]) and not n.keywords
                 and (n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")) == name[1]]
    except (OSError, StopIteration, SyntaxError, ValueError, RecursionError):
        return ""
    said = f"⚠ {module}.py: {name[1]}({ast.unparse(made.args)}) приема един аргумент, а командата подава {name[2]}. Файлът е наред."
    if len(calls) != 1 or not any(isinstance(a, ast.List) for a in calls[0].args) or not code.isascii():
        return said
    first, last = calls[0].args[0].col_offset, calls[0].args[-1].end_col_offset or 0
    fixed = f"{start[1]}{start[2]}{code[:first]}[{code[first:last]}]{code[last:]}{start[2]}"
    return f"{said} Ако е един списък, липсват външните му скоби. Пусни точно: [RUN_CMD: {fixed}]"


def _defined_too_late(path: Path, name: str, row: int) -> str:
    """NameError в самия файл: името стои по-надолу. „Липсва импортът“ пращаше
    `from point import Point` три пъти, докато времето изтече (жив qwen3:4b, 2027-01-01)."""
    try:
        if not path.resolve().is_relative_to(Path(_WORKSPACE).resolve()) or sandbox.file_secret_reason(path):
            return ""
        at = next((n.lineno for n in ast.parse(read_text_any(path)).body
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name), 0)
    except (OSError, SyntaxError, ValueError, RecursionError):
        return ""
    return (f"⚠ `{name}` се ползва в {path.name} на ред {row}, а е дефиниран по-надолу, на ред {at}. "
            f"Премести го над ред {row}.") if at > row else ""


def _import_used_by(name: str, command: str) -> str:
    """Вносът на `name` от файла, който командата пробва (`date` за d.age)."""
    for module in dict.fromkeys(re.findall(r"[A-Za-z_]\w*", command)):
        path = Path(_WORKSPACE) / f"{module}.py"
        try:
            if not path.is_file() or sandbox.file_secret_reason(path):
                continue
            tree = ast.parse(read_text_any(path))
        except (OSError, SyntaxError, ValueError, RecursionError):
            continue
        for n in tree.body:
            if isinstance(n, (ast.Import, ast.ImportFrom)) and not getattr(n, "level", 0):
                for a in n.names:
                    if (a.asname or a.name) == name:
                        n.names = [a]
                        return ast.unparse(n)
    return ""


def _copied_in_command(command: str) -> str:
    """`python -c "def days(…): …"`: проверката пуска преписаната функция, не файла.

    Жив qwen3:4b, 2027-01-01: m.py връщаше 29 за февруари, а копието в командата — 28."""
    if not re.search(r"\bpython[\d.]*\b.*\s-c\s", command.split("\n", 1)[0]):
        return ""
    for name in dict.fromkeys(re.findall(r"^[\"']?\s*def (\w+)\(", command.split("-c", 1)[1].lstrip(), re.MULTILINE)):
        if module := _only_module_with(name, (Path(_WORKSPACE),)):
            # Само „from s import total“ струваше още 42 s, докато се сети за командата (същия ден).
            start = re.match(r"""\s*(python[\d.]*\s+-c\s+(["']))""", command)
            call = re.search(rf"(?:;|\n)\s*(print\({name}\([^;\n]*\)\))\s*[\"']\s*$", command)
            ready = f"[RUN_CMD: {start[1]}from {module} import {name}; {call[1]}{start[2]}]" if start and call else f"from {module} import {name}"
            return f"⚠ `{name}` в командата е копие и не казва нищо за {module}.py. Пусни истинската: {ready}"
    return ""


def _copied_under_test(path: Path, code: str) -> str:
    """Тест, който си носи копие на функцията, вместо да внесе истинската.

    Жив qwen3:4b, 2027-01-01, „напиши тестове за slug“: test_text.py започваше със
    собствено `def slug` — тестовете минават и когато text.py е счупен."""
    from genesis_agent.code_check import is_test_file
    if path.suffix != ".py" or not is_test_file(path.name):
        return ""
    try:
        tree = ast.parse(code).body
    except (SyntaxError, ValueError, RecursionError):
        return ""
    own = [n for n in tree if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
           and not n.name.lower().startswith("test") and not n.decorator_list]
    rows, out = code.splitlines(), []
    for n in own[:5]:
        if not (module := _only_module_with(n.name, (path.parent, Path(_WORKSPACE)), path)):
            continue
        try:
            shown = path.resolve().relative_to(_WORKSPACE.resolve()).as_posix()
        except (OSError, ValueError):
            shown = str(path)
        text = "\n".join(rows[n.lineno - 1:n.end_lineno])
        out.append(f"\n⚠ `{n.name}` тук е копие: тестовете не проверяват {module}.py. Прати точно това:\n"
                   f"[EDIT_FILE: {shown}]\n{text}\n{_EDIT_SEPARATOR}\nfrom {module} import {n.name}\n{_END_EDIT}")
    return "".join(out)


def _import_path_hint(output: str, root: Path) -> str:
    """Подсказка, когато pytest не вижда модул, който си стои в корена.

    Измерено 2026-09-25 (проект за ЕГН): тестовете в tests/ не намираха egn.py
    от корена, моделът опита четири пъти по различен начин (~4 рунда) и накрая
    сложи sys.path хак в самия тест. Стандартното решение е един празен
    conftest.py — механизъм тук, а не ред в промпта, защото кой модел ще се
    падне във веригата не се знае.
    """
    m = re.search(r"No module named '([\w.]+)'", output)
    if not m or (root / "conftest.py").exists():
        return ""
    name = m.group(1).split(".")[0]
    if not ((root / f"{name}.py").is_file() or (root / name / "__init__.py").is_file()):
        return ""
    return (f"[подсказка] `{name}` е в корена на проекта, но pytest не го вижда от tests/. "
            "Решение: празен conftest.py в корена (или `pythonpath = .` в pytest.ini) — "
            "не sys.path хакове в тестовете.")


def _sqlite_command(db: str, sql: str) -> str:
    """Заявка без програмата sqlite3 — Python я носи вградена; "" — не може да се цитира сигурно."""
    from genesis_agent.code_check import PYTHON
    db = db.replace("\\", "/")
    if re.search(r"[\"'$`]", db) or re.search(r"[\"$`\\]|'''", sql):
        return ""
    return (f"{PYTHON} -c \"import sqlite3; "
            f"print(*sqlite3.connect('{db}').execute('''{sql.strip().rstrip(';')} '''), sep=chr(10))\"")


def _sqlite_tables(path: Path) -> str:
    """Таблиците и колоните на базата и готова команда за заявка; "" — не се отваря.

    Жив qwen3:4b, 2027-01-01: „сумата на поръчките за София в shop.db“ стигна до
    `sqlite3: not found` и свърши времето. immutable: без -wal/-shm до файла."""
    import sqlite3
    from contextlib import closing
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=2)) as db:
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
                                              "AND name NOT LIKE 'sqlite_%' ORDER BY name LIMIT 30")]
            shown = []
            for name in names:
                quoted = name.replace('"', '""')
                columns = db.execute(f'PRAGMA table_info("{quoted}")').fetchall()
                shown.append(f"  {name}({', '.join(f'{c[1]} {c[2]}'.strip() for c in columns[:40])})")
    except (sqlite3.Error, OSError, ValueError):
        return ""
    if not shown:
        return " Няма таблици."
    try:
        rel = path.resolve().relative_to(_WORKSPACE.resolve()).as_posix()
    except (OSError, ValueError):
        rel = str(path)
    ready = _sqlite_command(rel, f"SELECT * FROM {names[0]} LIMIT 5")
    return " Таблици:\n" + "\n".join(shown) + (f"\nЗаявка (смени само SELECT-а): [RUN_CMD: {ready}]" if ready else "")


_SQLITE_RUN_RE = re.compile(r"""(?:^|&&|;)\s*sqlite3(?:\.exe)?\s+(?:-\w+\s+)*(?P<a>["']?)(?P<db>[^\s"']+)(?P=a)"""
                            r"""\s+(?P<q>["'])(?P<sql>.+)(?P=q)\s*;?\s*$""", re.IGNORECASE | re.DOTALL)


def _missing_sqlite_hint(command: str) -> str:
    """`sqlite3 shop.db "SELECT …"` без инсталирана програма → същата заявка през Python."""
    import shutil
    m = _SQLITE_RUN_RE.search(command)
    if not m or shutil.which("sqlite3"):
        return ""
    sql = m["sql"]
    if sql.lstrip().startswith("."):
        sql = "SELECT name, sql FROM sqlite_master"
    ready = _sqlite_command(m["db"], sql)
    return f"[подсказка] Програмата sqlite3 я няма тук, но Python я има вградена: [RUN_CMD: {ready}]" if ready else ""


def _missing_package_hint(output: str) -> str:
    """`No module named 'docx'` → точното име в PyPI (`python-docx`) и с кой
    Python да се инсталира. Без нея моделът гадае `pip install docx` (друг,
    стар пакет) или инсталира в Python-а на Genesis, не на проекта."""
    if "No module named" not in output:
        return ""
    try:
        from genesis_agent.paths import project_python
        from genesis_agent.py_deps import missing_module_hint
        py = project_python(_WORKSPACE)
        return missing_module_hint(output, Path(_WORKSPACE), f'"{py}"' if " " in py else py)
    except Exception:
        log.debug("подсказката за липсващ модул не се построи", exc_info=True)
        return ""


# Маркер, по който агентният цикъл разпознава "агентът чака отговор" и спира,
# вместо да продължи да гадае. Проверява се в genesis_agent/agent_core.py.
ASK_USER_MARKER = "__GENESIS_ASK_USER__"


def _tool_ask_user(question: str, options=None) -> str:
    """Питане при неяснота (design note, 2026-07-27).

    Нищо не се изпълнява — този инструмент СПИРА цикъла. Реалното "изчакване"
    е връщането на контрола към човека: фронтендът показва въпроса, а
    следващото съобщение на потребителя е отговорът. Затова тук няма input() —
    той би увиснал в GUI/systemd, където няма кой да пише в stdin.
    """
    q = (question or "").strip()
    if not q:
        return "[ASK_USER] Празен въпрос — формулирай какво точно ти е неясно."
    lines = [f"{ASK_USER_MARKER}❓ {q}"]
    if options:
        if isinstance(options, str):
            options = [options]
        for i, opt in enumerate(options, 1):
            lines.append(f"   {i}. {opt}")
    _log_episode(f"ASK_USER {q[:120]}", "изчаква отговор", ["tool", "ask_user"])
    return "\n".join(lines)


def _tool_web_search(arg: str) -> str:
    query = arg.strip()
    if web_search is None:
        return f"[WEB_SEARCH: {query}] web_search модулът не е наличен."
    try:
        results = web_search.search(query, max_results=5)
    except Exception as e:
        log.debug("WEB_SEARCH се провали", exc_info=True)
        return f"[WEB_SEARCH: {query}] Грешка: {e}"
    if not results:
        return f"[WEB_SEARCH: {query}] Няма резултати."
    lines = [f"[WEB_SEARCH: {query}]"]
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r.get('title','')}\n   {r.get('url','')}\n   {r.get('snippet','')}")
    _log_episode(f"WEB_SEARCH {query}", f"{len(results)} резултата", ["tool", "web_search"])
    return "\n".join(lines)


def _tool_research(arg: str) -> str:
    """Grounded research: за разлика от WEB_SEARCH (сурови snippet-и), тук
    отговорът се извлича ОТДЕЛНО от всеки източник и се cross-check-ва —
    вместо моделът просто да "повярва" на първия snippet."""
    try:
        from genesis_agent.research import grounded_research
    except Exception as e:
        log.debug("research не се зареди", exc_info=True)
        return f"[RESEARCH] research модулът не е наличен: {e}"
    return grounded_research(arg.strip())


def _outside_note(path: Path) -> str:
    """Чужда папка вместо работната (жив qwen3:4b, 2026-12-31): „премести .txt
    файловете“ → списък на друга папка → „няма .txt файлове“."""
    try:
        if path.resolve().is_relative_to(_WORKSPACE.resolve()):
            return ""
    except (OSError, ValueError):
        return ""
    return f"\n[път] Това е ИЗВЪН работната папка ({_WORKSPACE}). Файловете на проекта: [LIST_DIR: .]"


def _tool_list_dir(arg: str) -> str:
    path, redirect = _resolve_noted(arg)
    if not path.is_dir():
        if sandbox.sensitive_path_reason(path) or sandbox.sensitive_path_reason(path.as_posix() + "/"):
            return f"[LIST_DIR] Не е директория: {path}"
        if path.is_file():
            return f"[LIST_DIR] {path} е файл, не папка — ползвай READ_FILE."
        return f"[LIST_DIR] Не е директория: {path}.{_did_you_mean(path)}{_outside_note(path)}"
    # Изброяването на `~/.ssh` не дава съдържание, но дава ИМЕНАТА на ключовете
    # — първата стъпка на всяко "кое има смисъл да прочета". Същият пазач,
    # който вече стои на READ_FILE и EDIT_FILE (design note, 2026-09-20);
    # измерено преди това: `LIST_DIR ~/.ssh` изброяваше `id_rsa` дори в
    # режим "deny".
    #
    # Разделителят накрая НЕ е козметика: образецът пази `\.ssh/` и `\.aws/`
    # със наклонена черта, защото е писан за shell команди, в които пътят до
    # файл винаги я носи. Директория, подадена без нея, не съвпада с нищо.
    sensitive = sandbox.sensitive_path_reason(path.as_posix() + "/")
    if sensitive:
        verdict = sandbox.RiskVerdict(sandbox.RiskLevel.CONFIRM, [sensitive])
        allowed, reason = sandbox._decide(f"LIST_DIR {path}", verdict, sandbox.get_policy())
        if not allowed:
            return f"[LIST_DIR] {reason}"
    try:
        entries = sorted(path.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
    except OSError as e:
        return f"[LIST_DIR] Грешка: {e}"
    lines = [f"[LIST_DIR: {path}]{redirect}{_outside_note(path)}"]
    if not entries:
        # Само заглавието, без нито един ред, моделът чете като „инструментът
        # не отговори“ и пита отново. Измерено 2026-09-28 (bench_projects):
        # 3 от първите 6 пуска — groq gpt-oss-120b вика LIST_DIR три пъти върху
        # новата празна папка, пазачът за повторения спира хода и не е написан
        # нито ред код (0/1 скрити).
        lines.append("  (папката е празна — няма файлове за четене; създай нужните с WRITE_FILE)")
        return "\n".join(lines)
    # Не `e` — точно това име държи изключението по-горе.
    for entry in entries[:200]:
        marker = "📁" if entry.is_dir() else "📄"
        lines.append(f"  {marker} {entry.name}")
    if any(e.is_dir() for e in entries) and not _outside_note(path):
        few = _few_files(path)
        if "/" in few:
            lines.append(f"  (с подпапките: {few})")
    if len(entries) > 200:
        # Съкратеният списък е азбучен, значи цели буквени "опашки" изчезват —
        # в папка с 2157 .md файла `skills.json` (буква "s") просто не се
        # показва. Наблюдавано на живо: агентът заключи "няма skills.json",
        # което е грешно, и построи цял план върху грешния извод. Затова при
        # отрязване даваме и обобщение по разширение + редките типове изцяло:
        # то веднага показва, че ИМА .json файл, дори да не е в първите 200.
        from collections import Counter
        files = [e for e in entries if e.is_file()]
        by_ext = Counter((e.suffix.lower() or "(без разширение)") for e in files)
        summary = ", ".join(f"{n}× {ext}" for ext, n in by_ext.most_common(8))
        lines.append(f"  … още {len(entries) - 200} записа (списъкът е ОТРЯЗАН, азбучно)")
        lines.append(f"  Общо {len(entries)} записа. По тип: {summary}")
        rare = [e.name for ext, n in by_ext.items() if n <= 3
                for e in files if (e.suffix.lower() or "(без разширение)") == ext]
        if rare:
            lines.append("  Редки/единични файлове (виждат се изцяло): " + ", ".join(sorted(rare)[:20]))
    return "\n".join(lines)


def _tool_browse(arg: str) -> str:
    if _browser_mod is None:
        return "[BROWSE] browser модулът не е наличен (Playwright не е инсталиран)."
    _log_episode(f"BROWSE {arg.strip()}", "навигация", ["tool", "browser"])
    return _browser_mod.navigate(arg)


def _tool_browser_read(_arg: str = "") -> str:
    if _browser_mod is None:
        return "[BROWSER_READ] browser модулът не е наличен."
    return _browser_mod.read()


def _tool_browser_click(arg: str) -> str:
    if _browser_mod is None:
        return "[BROWSER_CLICK] browser модулът не е наличен."
    res = _browser_mod.click(arg)
    _log_episode(f"BROWSER_CLICK {arg.strip()}",
                 "declined" if "DECLINED" in res or "BLOCKED" in res else "ok",
                 ["tool", "browser", "click"])
    return res


def _tool_browser_type(arg: str) -> str:
    if _browser_mod is None:
        return "[BROWSER_TYPE] browser модулът не е наличен."
    res = _browser_mod.type_text(arg)
    _log_episode(f"BROWSER_TYPE {arg.split('|')[0].strip()}",
                 "declined" if "DECLINED" in res or "BLOCKED" in res else "ok",
                 ["tool", "browser", "type"])
    return res


def _tool_use_skill(name_arg: str, driver: str) -> str:
    """Реално изпълнение на съществуващо умение (не просто регенерация от нула)."""
    try:
        from genesis_agent.skill_loader import use_skill
    except Exception as e:
        log.debug("skill_loader не се зареди", exc_info=True)
        return f"[USE_SKILL] skill_loader модулът не е наличен: {e}"
    result = use_skill(name_arg, driver)
    _log_episode(f"USE_SKILL {name_arg.strip()}", result[:300], ["tool", "use_skill"])
    return result


def _tool_remember(arg: str) -> str:
    """Записва траен факт в workspace паметта. Формат:
        [REMEMBER: решение | какво е решено | защо]
        [REMEMBER: предпочитание | тема | стойност]
    Досега Genesis нямаше НИКАКЪВ начин да запише нещо за потребителя — можеше само
    да чете инжектираното при старт."""
    try:
        from genesis_agent import workspace_memory as wm
    except Exception as e:
        log.debug("workspace_memory не се зареди", exc_info=True)
        return f"[REMEMBER] workspace_memory не е наличен: {e}"
    parts = [p.strip() for p in arg.split("|")]
    kind = parts[0].lower() if parts else ""
    if kind.startswith(("предпочитание", "preference", "pref")):
        if len(parts) < 3:
            return "[REMEMBER] Формат: [REMEMBER: предпочитание | тема | стойност]"
        return wm.set_preference(parts[1], parts[2])
    if kind.startswith(("решение", "decision")):
        if len(parts) < 2:
            return "[REMEMBER] Формат: [REMEMBER: решение | какво | защо]"
        return wm.add_decision(parts[1], parts[2] if len(parts) > 2 else "")
    # Без изричен вид — третираме целия текст като решение (по-полезно от отказ).
    return wm.add_decision(arg.strip())


def _tool_task_add(arg: str) -> str:
    """[TASK_ADD: заглавие | следваща стъпка]"""
    try:
        from genesis_agent import workspace_memory as wm
    except Exception as e:
        log.debug("workspace_memory не се зареди", exc_info=True)
        return f"[TASK_ADD] workspace_memory не е наличен: {e}"
    parts = [p.strip() for p in arg.split("|")]
    return wm.add_thread(parts[0], parts[1] if len(parts) > 1 else "")


def _tool_task_update(arg: str) -> str:
    """[TASK_UPDATE: id | статус | следваща стъпка]  (статус: open/blocked/done)"""
    try:
        from genesis_agent import workspace_memory as wm
    except Exception as e:
        log.debug("workspace_memory не се зареди", exc_info=True)
        return f"[TASK_UPDATE] workspace_memory не е наличен: {e}"
    parts = [p.strip() for p in arg.split("|")]
    return wm.update_thread(parts[0],
                            parts[1] if len(parts) > 1 else "",
                            parts[2] if len(parts) > 2 else "")


def _tool_task_list(arg: str = "") -> str:
    """[TASK_LIST] или [TASK_LIST: all|open|blocked|done]"""
    try:
        from genesis_agent import workspace_memory as wm
    except Exception as e:
        log.debug("workspace_memory не се зареди", exc_info=True)
        return f"[TASK_LIST] workspace_memory не е наличен: {e}"
    status = (arg or "open").strip().lower() or "open"
    rows = wm.list_threads(status, 30)
    if not rows:
        return f"[TASK_LIST] Няма нишки със статус «{status}»."
    lines = [f"[TASK_LIST: {status}]"]
    for t in rows:
        nxt = f" → СЛЕДВА: {t['next_step']}" if t["next_step"] else ""
        lines.append(f"  #{t['id']} [{t['status']}] {t['title']}{nxt}")
    return "\n".join(lines)


def _tool_delegate(arg: object) -> str:
    # Празна или нетекстова цел не пуска мисия (одит 2026-10-31): {}, „   “ и
    # `[DELEGATE: ]` пускаха 8 платени рунда с цел „“, а {"goal": null} връщаше
    # „'NoneType' object has no attribute 'strip'“.
    goal = arg.strip() if isinstance(arg, str) else ""
    if not goal:
        return "[DELEGATE] Празна цел — опиши задачата, която да изпълни под-агентът."
    try:
        from genesis_agent.delegate import delegate_task, wait_all
    except Exception as e:
        log.debug("delegate не се зареди", exc_info=True)
        return f"[DELEGATE: {goal}] delegate модулът не е наличен: {e}"
    # Стопът на ТОЗИ ход (не _cancelled — finally на run_turn го маха) спира и
    # под-агента; wait_all го спира и при Ctrl-C (одит 2026-10-31).
    task = delegate_task(goal, agent="autonomous", timeout=600, should_stop=_CANCEL)
    wait_all([task], timeout=600)
    _log_episode(f"DELEGATE {goal}", task.status.value, ["tool", "delegate"])
    if task.status.value == "cancelled":
        detail = task.error or "⏹ Спряно от оператора — мисията спира и нищо не записва."
    else:
        detail = task.result or task.error or "(без резултат)"
    return f"[DELEGATE: {goal}]  статус={task.status.value}\n{detail}"


# ─────────────────────────────────────────────────────────────────────────────
# Парсване
# ─────────────────────────────────────────────────────────────────────────────

# WRITE_FILE е специален (има тяло до [END_WRITE]); останалите са едноредови.
# Кой затварящ таг е краят на тялото, решава _find_blocks (виж там).
# Регистър на таговете (design note, 2026-12-16): малките локални модели
# понякога пишат [List_DIR: .]; разпознаваме името независимо от регистъра.
_WRITE_OPEN_RE = re.compile(r"\[(?a:WRITE_FILE):\s*(?P<path>[^\]]+)\]", re.IGNORECASE)
_END_WRITE = "[END_WRITE]"
_WRITE_CLOSE_RE = re.compile(r"\[END_WRITE(?:_FILE)?\]", re.IGNORECASE | re.ASCII)
# USE_SKILL е също двучастен — умение + опционален driver код до [END_USE_SKILL].
_USE_SKILL_RE = re.compile(
    r"\[(?a:USE_SKILL):\s*(?P<name>[^\]]+)\](?P<body>.*?)\[(?a:END_USE_SKILL)\]",
    re.DOTALL | re.IGNORECASE)
# ...но driver кодът е опционален, така че `[USE_SKILL: име]` САМ по себе си е
# валидната минимална форма (виж skill_loader.use_skill: празен driver = зареди
# умението и пусни self-test-а). Отделен pattern за нея — той се прилага само
# върху тагове, които затвореният вариант по-горе НЕ е consume-нал, и хваща
# точно самия таг, за да не изяде останалата част от отговора.
_BARE_USE_SKILL_RE = re.compile(r"\[(?a:USE_SKILL):\s*(?P<name>[^\]\n]+)\]", re.IGNORECASE)
# Текстове, с които skill_loader.use_skill сигнализира, че НИЩО не е тръгнало
# (няма достатъчно близко умение, или файлът не се зарежда). Държат се тук,
# защото само викащият знае дали да добави съвет за синтаксис отгоре.
_USE_SKILL_FAILURES = ("Няма достатъчно близко умение", "Грешка при зареждане",
                       "не е наличен")
# EDIT_FILE е тричастен — файл + anchor + замяна. Разделителят е дълъг и
# нетипичен нарочно: и двете половини са СУРОВ код, така че всичко по-късо
# (--- или ===) рано или късно се среща вътре в самия код и реже редакцията
# на грешното място.
_EDIT_SEPARATOR = "---GENESIS-REPLACE-WITH---"
_EDIT_OPEN_RE = re.compile(r"\[(?a:EDIT_FILE):\s*(?P<path>[^\]]+)\]", re.IGNORECASE)
_END_EDIT = "[END_EDIT]"
_EDIT_CLOSE_RE = re.compile(r"\[END_EDIT(?:_FILE)?\]", re.IGNORECASE | re.ASCII)
# Таг, който парсерът би изпълнил (за _find_blocks: има ли такъв в спорна част).
_BLOCK_OPEN_RE = re.compile(r"\[(?:WRITE_FILE|EDIT_FILE|USE_SKILL):", re.IGNORECASE | re.ASCII)


@dataclass(frozen=True)
class _Block:
    start: int
    end: int
    path: str
    body: str
    ambiguous: bool = False


def _closes_line(text: str, pos: int) -> bool:
    """Нищо освен интервали след `pos` до края на реда."""
    nl = text.find("\n", pos)
    return not text[pos:nl if nl >= 0 else len(text)].strip()


def _ends_block(text: str, pos: int) -> bool:
    """Затварящият таг, свършващ на `pos`, прилича на истински край: редът
    свършва с него или продължава със следващ таг. Споменат в текста („блокът
    свършва с [END_WRITE].“, в `кавички`) е посред изречение."""
    nl = text.find("\n", pos)
    rest = text[pos:nl if nl >= 0 else len(text)].strip()
    tag = _ATTEMPTED_TAG_RE.match(rest)
    return not rest or bool(tag and (tag["name"].isupper() or tag["name"].upper() in _KNOWN_TAG_NAMES))


def _nests(text: str, start: int, end: int, close_re: re.Pattern) -> bool:
    """Отварящ таг в тялото, който започва вложен пример: в началото на ред
    или със затварящ таг по-нататък на същия ред. Иначе е споменат —
    регекс `\\[WRITE_FILE:…` в код, „ползвай [WRITE_FILE: път]“ в текст — и
    без свой край не бива да държи блока отворен до края на отговора."""
    line_start = text.rfind("\n", 0, start) + 1
    nl = text.find("\n", end)
    return not text[line_start:start].strip() or bool(close_re.search(text, end, nl if nl >= 0 else len(text)))


def _runs_tool(text: str) -> bool:
    # Таг в ``` или `код` не се изпълнява (_quoted_spans), затова не прави края
    # спорен — README с пример `[RUN_CMD: pytest]` в ограда се отказваше (ревю на
    # сливането 2026-10-22).
    cut = 0
    parts = []
    for s, e in _quoted_spans(text, []):
        parts.append(text[cut:s])
        cut = e
    text = "".join(parts) + text[cut:]
    return bool(_SIMPLE_RE.search(text) or _BLOCK_OPEN_RE.search(text)
                or _BROWSER_READ_RE.search(text) or _REPO_MAP_RE.search(text)
                or _TASK_LIST_RE.search(text))


def _find_blocks(text: str, open_re: re.Pattern, close_re: re.Pattern,
                 skip: Callable[[int], bool] | None = None,
                 first_only: bool = False) -> list[_Block]:
    """Блоковете WRITE_FILE/EDIT_FILE — с края, който наистина им е.

    Одит 2026-10-22: тялото свършваше на ПЪРВИЯ затварящ таг. README или
    CLAUDE.md, които показват синтаксиса (`[WRITE_FILE: път]…[END_WRITE]`),
    се записваха отрязани с ✓, а останалото от файла се четеше като отговор
    на модела — `[RUN_CMD: touch pwned.txt]` от съдържанието се ИЗПЪЛНЯВАШЕ
    (мерено; така работи абонаментът claude_cli, с текстови тагове). Сега:
    - пример с отварящ и затварящ таг вътре е влагане и се прескача;
    - затварящ таг посред изречение (_ends_block) затваря само вложен
      пример — външния блок не, това е споменаване в съдържанието;
    - няколко истински края преди следващия блок от същия вид: краят е
      последният; ако между тях има инструмент, не е ясно кой е — блокът е
      спорен, отказва се и нищо отвътре не се изпълнява;
    - без истински край — първият „слаб“ край на ниво 1 (таг, после текст на
      същия ред), а без такъв — първият затварящ таг, както преди; ако между
      първия и последния слаб край има инструмент — спорно, отказ. Ревю
      2026-10-22: `[END_WRITE]. Сега b:` и после `[WRITE_FILE: b.txt]` на нов
      ред четеше втория блок като вложен пример — a.txt се записваше с целия
      текст и ✓, а b.txt изобщо не (мерено; старият парсер пишеше двата).
      Същото на един ред (`[END_WRITE] и тестът: [WRITE_FILE: t.py]`, тялото
      на нов ред) е спорно и се отказва — така пише и споменаване в текст.
    Мерено върху 14-те файла на репото, които съдържат таговете (.md,
    тестовете, самият genesis_skills.py), всеки като тяло на един WRITE_FILE:
    старият парсер изпълняваше инструменти от съдържанието на 6 (до 24 от
    един файл), този — на нито един.
    """
    tokens = sorted([(m.start(), m.end(), m) for m in open_re.finditer(text)
                     if not (skip and skip(m.start()))]
                    + [(m.start(), m.end(), None) for m in close_re.finditer(text)],
                    key=lambda t: t[0])
    blocks: list[_Block] = []
    i = 0
    while i < len(tokens):
        start, body_start, opener = tokens[i]
        if opener is None:
            i += 1
            continue
        depth = 1
        first_close: int | None = None     # първият затварящ таг изобщо
        weak: list[int] = []               # слабите краища на ниво 1 (таг, после текст)
        split: int | None = None           # слаб край, след който на същия ред почва блок
        closes: list[int] = []        # истинските краища на ниво 0 — кандидатите
        j = i + 1
        while j < len(tokens):
            if tokens[j][2] is not None:
                if depth == 0:
                    break                 # следващият блок от същия вид
                if _nests(text, tokens[j][0], tokens[j][1], close_re):
                    depth += 1
                elif (depth == 1 and weak and _closes_line(text, tokens[j][1])
                      and "\n" not in text[tokens[weak[-1]][1]:tokens[j][0]]):
                    # `[END_WRITE] и тестът: [WRITE_FILE: t.py]`, тялото — на нов
                    # ред: слабият край може да е истинският, а може и да е
                    # споменат в съдържанието. Не може да се реши → спорно.
                    split = weak[-1]
            else:
                if first_close is None:
                    first_close = j
                if _ends_block(text, tokens[j][1]):
                    depth = max(depth - 1, 0)
                    if depth == 0:
                        closes.append(j)
                elif depth > 1:
                    depth -= 1            # затваря вложен пример (`…[END_WRITE]`)
                elif depth == 1:
                    weak.append(j)
            j += 1
        if not closes:
            if len(weak) > 1 and _runs_tool(text[tokens[weak[0]][1]:tokens[weak[-1]][0]]):
                closes = [weak[0], weak[-1]]     # инструмент между два възможни края → спорно
            elif weak:
                closes = [weak[0]]
            elif first_close is not None:
                closes = [first_close]           # вложен пример без край
            else:
                break                     # незатворен — и след него няма блок
        elif split is not None:
            closes = [split, *closes]
        if len(closes) > 1:
            # Затварящ таг в ограда/`код` в тялото е пример, не край (ревю на
            # сливането 2026-10-22): `[END_WRITE]` в ``` СЛЕД истинския край
            # ставаше краят и файлът получаваше опашката на отговора. Ако всички
            # са в код — както преди.
            fenced = [(body_start + a, body_start + b)
                      for a, b in _quoted_spans(text[body_start:], [])]
            kept = [c for c in closes if not any(a <= tokens[c][0] < b for a, b in fenced)]
            closes = kept or closes
        ambiguous = len(closes) > 1 and any(
            _runs_tool(text[tokens[a][1]:tokens[b][0]]) for a, b in pairwise(closes))
        end_tok = closes[-1]
        blocks.append(_Block(start, tokens[end_tok][1], opener.group("path"),
                             text[body_start:tokens[end_tok][0]], ambiguous))
        if first_only:
            break
        i = end_tok + 1
    return blocks


def _find_all(text: str, needle: str) -> list[int]:
    out, at = [], text.find(needle)
    while at >= 0:
        out.append(at)
        at = text.find(needle, at + len(needle))
    return out


def _ambiguous_block(kind: str, path: str) -> str:
    closer = _END_WRITE if kind == "WRITE_FILE" else _END_EDIT
    return (f"[{kind}: {path.strip()}] ❌ Съдържанието съдържа {closer} и не е ясно кой "
            "затваря блока, а между тях има инструменти. Нищо от блока не е изпълнено и "
            f"файлът не е пипнат. Сложи истинския {closer} сам на последния ред, а в "
            "съдържанието не оставяй такъв таг в края на ред.")


def _without_markdown_breaks(text: str, path: str) -> str:
    """Python без двата интервала на Markdown в края на редовете.

    Жив qwen3:4b, 2027-01-01: `print(x)  ` на последния ред правеше от непроменен
    файл „✓ 1 замяна“ и моделът решаваше, че функцията вече е преместена. Само
    ако кодът остава същият: в многоредов низ интервалите са съдържание."""
    if Path(path.strip()).suffix.lower() not in (".py", ".pyi"):
        return text
    plain = re.sub(r"(?<=\S)  (?=\r?$)", "", text, flags=re.MULTILINE)
    if plain == text:
        return text
    import ast
    try:
        return plain if ast.dump(ast.parse(plain)) == ast.dump(ast.parse(text)) else text
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return text


# Заявката иска нещо да се махне: „върни ги СЕГА“ след вярна редакция пращаше модела
# да премисля 100 s (жив qwen3:4b, 2027-01-01, „махни повтарящите се имена“).
REMOVAL_ASKED = False
ASKED_ABOUT = ""        # заявката на хода
CHANGED_NOW: set[Path] = set()      # файловете, сменени в този ход


def _changed_before(path: Path) -> str:
    """Към „същото е“: промяната я има, направена е по-рано в хода. Жив qwen3:4b, 2027-01-02:
    след вярна редакция прати и целия файл, прочете „нищо не е сменено“ като грешка и я обяснява 102 s."""
    return (" СЕГА, защото промяната ти отпреди малко е записана и файлът вече е точно такъв. Това не е грешка: "
            "ако заявката е изпълнена, не го пращай пак, а отговори; иначе прати само липсващото") if path.resolve() in CHANGED_NOW else ""


def _without_asked(path: Path, old: str, new: str) -> str:
    """Старият текст без функциите, за които е самата заявка: техните редове се сменят по поръчка.

    Жив qwen3:4b, 2027-01-01, „flatten да работи и с вложени списъци“: „⚠ Вече ги няма: out += x,
    върни ги СЕГА“ — точно редът, заради който е заявката. При „добави“ нищо не бива да
    изчезва и там си остава предупреждение."""
    if path.suffix != ".py" or re.search(r"\b(?:добав\w*|add|insert|вмъкн\w*|docstring\w*|коментар\w*|comments?)\b", ASKED_ABOUT, re.IGNORECASE):
        return old
    try:
        made = ast.parse(old.replace("\r\n", "\n")).body
    except (SyntaxError, ValueError, RecursionError):
        return old
    words, kept = set(re.findall(r"[A-Za-z_]\w*", ASKED_ABOUT)), _module_names(new)
    rows = old.replace("\r\n", "\n").split("\n")
    for n in made:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in words & kept:
            rows[n.lineno - 1:n.end_lineno] = [""] * ((n.end_lineno or n.lineno) - n.lineno + 1)
    return "\n".join(rows)


def _whole_from_edit(path: str, body: str) -> tuple[str, str] | str | None:
    """EDIT_FILE без стар текст: (стар, нов), когато е ясно какво заменя; низ — отказ."""
    suffix = Path(path.strip()).suffix.lower()
    python = suffix in (".py", ".pyi")
    file = _resolve_noted(path.strip(), redirect=False)[0]
    try:
        source = read_text_any(file).replace("\r\n", "\n") if path.strip() and file.is_file() else ""
    except (OSError, ValueError):
        source = ""
    if not source:
        return None
    if body.strip() == source.strip():
        # „Няма какво да се променя“ малкият модел четеше като „готово“ (2027-01-01, 5 заявки).
        if before := _changed_before(file):
            return f"Точно това вече е във файла — нищо не е сменено{before}."
        return (f"Точно това вече е във файла — нищо не е сменено. Ако заявката още не е изпълнена, прати "
                f"[WRITE_FILE: {path.strip()}] с редовете, както трябва да станат, и [END_WRITE].")
    # Черта може да е бил разделителят на самия модел: тогава не е „вече там“, а неясно.
    if body.strip().count("\n") and not re.search(r"^[=\-]{3,}\s*$", body, re.MULTILINE) and (at := f"\n{source}\n".find(f"\n{body.strip(chr(10)).rstrip()}\n")) >= 0:
        # Добавена функция, пратена пак, за да „махне“ старата до нея: „липсва разделителят“, пак
        # същото (жив qwen3:4b, 2027-01-02). Редовете са там; другото се маха изрично.
        line = f"\n{source}"[:at + 1].count("\n")
        return (f"Точно това вече е във файла (от ред {line}) — нищо не е сменено. За да махнеш друго оттам, прати "
                f"[WRITE_FILE: {path.strip()}] с целия файл, както трябва да остане, и [END_WRITE].")
    # Целият файл презаписва — само ако е прочетен, като при WRITE_FILE.
    seen = not _unseen_reason(file)
    body = without_old_copy(body, source) if python else body
    whole = same_outline(body, source) if python and seen else None
    whole = whole or (whole_definition(body, source) or new_branch(body, source) if python else None)
    if not whole and suffix in (".css", ".scss", ".less"):
        whole = css_rules(body, source)
    if not whole and suffix in (".html", ".htm"):
        whole = html_element(body, source)
    if not whole and suffix in (".csv", ".tsv"):
        whole = new_rows(body, source, ASKED_ABOUT)
    if not whole and suffix == ".json":
        whole = new_item(body, source, ASKED_ABOUT)
    if not whole and suffix in (".html", ".htm", ".md"):
        whole = new_block(body, source, ASKED_ABOUT, suffix == ".md")
    if not whole and seen:
        whole = whole_file(body, source, json_file=suffix == ".json", python=python,
                           table=suffix in (".csv", ".tsv"))
    # В списък „блокът“ може да е и откъс с нов ред между два познати.
    if not whole and suffix in (".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".env", ".properties"):
        whole = grown_block(body, source, ASKED_ABOUT)
    if not whole and suffix in (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"):
        whole = js_function(body, source)
    if not whole and suffix in (".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".env", ".properties", ".md", ".txt"):
        whole = one_line_changed(body, source, ASKED_ABOUT)
    return whole or (None if python or suffix in (".json", ".txt", ".md", ".csv", ".tsv", ".log", ".list", ".lst")
                     else block_between(body, source))


def _not_twice(path: str, old: str, new: str) -> tuple[str, str] | None:
    """Целият файл на мястото на един свой ред → целият файл, не два пъти същото."""
    file = _resolve_noted(path.strip(), redirect=False)[0]
    try:
        source = read_text_any(file).replace("\r\n", "\n") if path.strip() and file.is_file() else ""
    except (OSError, ValueError):
        return None
    new = new.replace("\r\n", "\n")
    if not source or _unseen_reason(file) or not whole_in_new(old.replace("\r\n", "\n"), new, source):
        return None
    return source, new.strip("\n") + ("\n" if source.endswith("\n") else "")


def _broken_python(path: str, body: str) -> str:
    """Целият файл или функция с изпусната скоба: пречи тя, а не липсващият разделител.

    Жив qwen3:4b, 2027-01-02: `float(r['sum'])['name'])` без една скоба, „липсва разделителят“ —
    и прати същото втори път (2 от 2). Каже ли се редът, няма какво да се гадае."""
    if Path(path.strip()).suffix.lower() not in (".py", ".pyi"):
        return ""
    new = re.sub(r"\A\s*```[\w-]*\n|\n```\s*\Z", "", body.replace("\r\n", "\n")).strip("\n") + "\n"
    try:
        source = read_text_any(_resolve_noted(path.strip(), redirect=False)[0]).replace("\r\n", "\n")
        ast.parse(source)
    except (OSError, SyntaxError, ValueError, RecursionError):
        return ""
    first = new.split("\n", 1)[0].rstrip()
    if not first or first[0].isspace() or first not in [ln.rstrip() for ln in source.split("\n")]:
        return ""                           # откъс: сам по себе си и не трябва да е цяла програма
    try:
        ast.parse(new)
    except SyntaxError as e:
        row = new.split("\n")[(e.lineno or 1) - 1].strip() if (e.lineno or 1) <= new.count("\n") else ""
        return (f"Новият код не е верен Python: {e.msg} — ред {e.lineno}: `{row[:160]}`. ФАЙЛЪТ НЕ Е ПРОМЕНЕН. "
                f"Поправи точно този ред и прати пак [EDIT_FILE: {path.strip()}] с целия код и {_END_EDIT}.")
    except (ValueError, RecursionError):
        pass
    return ""


def _split_edit_body(body: str, path: str = "") -> tuple[str, str] | str:
    """(стар, нов) от тялото на EDIT_FILE — или защо не може.

    Одит 2026-10-22: делеше се на ПЪРВИЯ разделител. Редакция на файл, който
    сам съдържа разделителя (документация на таговете), сменяше грешния текст
    и файлът излизаше повреден с ✓ (мерено). Няколко разделителя: истинският
    е единственият сам на ред; ако няма точно един такъв — отказ, без запис.
    """
    # Интервали след самия таг: „+  “ влизаше като първи ред на calc.py.
    body = re.sub(r"\A[ \t]+(?=\r?\n)", "", body)
    # Всеки ред с два интервала накрая е Markdown пренос (жив qwen3:4b, 2027-01-01:
    # „TIMEOUT = 30  “ отиваше във файла; при CSV — от 2026-12-31).
    filled = [ln for ln in body.splitlines() if ln.strip()]
    if len(filled) > 1 and all(ln.endswith("  ") for ln in filled) \
            and Path(path.strip()).suffix.lower() not in (".md", ".markdown", ".mdx"):
        body = re.sub(r"[ ]+(?=\r?$)", "", body, flags=re.MULTILINE)
    count = body.count(_EDIT_SEPARATOR)
    if not count:
        body = _without_markdown_breaks(body, path)
        # Целият docker-compose.yml в тройни кавички, два пъти поред (жив qwen3:4b, 2027-01-01).
        if (quoted := re.fullmatch(r'\s*"""\r?\n?(.*?)\s*"""\s*', body, re.DOTALL)) and '"""' not in quoted[1] \
                and Path(path.strip()).suffix.lower() not in (".py", ".pyi"):
            body = quoted[1] + "\n"
        ruled = split_on_ruler(path, body) if path else None
        whole = ruled or _whole_from_edit(path, body)
        if whole:
            return whole
        file = _resolve_noted(path.strip(), redirect=False)[0]
        if path.strip() and file.is_file() and file.resolve() not in _PARTLY_SEEN and _unseen_reason(file):
            # Измислен нов main.py, непрочетен: четири пъти пращаше същото (жив qwen3:4b, 2027-01-01).
            return (f"Липсва разделителят {_EDIT_SEPARATOR}, а файлът не е прочетен (или е сменен след това). ФАЙЛЪТ НЕ Е "
                    f"ПРОМЕНЕН. Първо виж какво има в него: [READ_FILE: {path.strip()}] — после прати пак:\n"
                    f"[EDIT_FILE: {path.strip()}]\nточният стар текст\n{_EDIT_SEPARATOR}\nновият текст\n{_END_EDIT}")
        if broken := _broken_python(path, body):
            return broken
        return (f"Липсва разделителят {_EDIT_SEPARATOR} между стария и новия текст. ФАЙЛЪТ НЕ Е ПРОМЕНЕН — "
                f"прати пак:\n[EDIT_FILE: път]\nточният стар текст\n{_EDIT_SEPARATOR}\nновият текст\n{_END_EDIT}\n"
                "Или целия нов файл: [WRITE_FILE: път], съдържанието, [END_WRITE].")
    if count == 1:
        old_part, new_part = body.split(_EDIT_SEPARATOR, 1)
        # Празен стар текст, а новият е целият файл (жив qwen3:4b, 2027-01-01:
        # „махни повторенията от names.txt“ — верният списък беше отказан).
        if not old_part.strip() and isinstance(whole := _whole_from_edit(path, new_part), tuple):
            return whole
        # Новият текст и от двете страни на разделителя: „Anchor-ът не е намерен“, после 111 s
        # обяснение защо не става, а правилото за s.css беше вярно (жив qwen3:4b, 2027-01-02).
        if old_part.strip() and old_part.strip() == new_part.strip() and isinstance(whole := _whole_from_edit(path, new_part), tuple):
            return whole
        # Интервали след разделителя са край на неговия ред, не ред от новия текст.
        new_part = re.sub(r"\A[ \t]+(?=\r?\n)", "", new_part)
        return _not_twice(path, old_part, new_part) or (old_part, new_part)
    own = [i for i in _find_all(body, _EDIT_SEPARATOR)
           if (i == 0 or body[i - 1] == "\n") and _closes_line(body, i + len(_EDIT_SEPARATOR))]
    if len(own) == 1:
        return body[:own[0]], body[own[0] + len(_EDIT_SEPARATOR):]
    return (f"Разделителят {_EDIT_SEPARATOR} се среща {count} пъти и не е ясно кой дели "
            "стария от новия текст. ФАЙЛЪТ НЕ Е ПРОМЕНЕН — сложи истинския разделител сам "
            "на ред, а в текста не оставяй друг такъв сам на ред.")
# Аргументът може да носи скоби до две нива: `app/[id]/page.tsx` (Next.js),
# `sys.argv[1:]`, `[ -f x ]`. С `[^\]]+` (до 2026-10-07) всичко се режеше на
# първата `]` — файлът „не съществуваше“, а командата падаше с незатворени кавички.
_BRACKETS = r"\[(?:[^\[\]]|\[[^\[\]]*\])*\]"
_SIMPLE_ARG = r"(?:[^\[\]]|" + _BRACKETS + r")"
# Some models end RUN_CMD/RUN_BG with [END_CMD], especially after a heredoc.
# Try the ordinary closer first. The fallback stops before a file or skill block.
_COMMAND_ARG = r"(?:(?!(?a:\[(?:END_CMD\]|(?:WRITE_FILE|EDIT_FILE|USE_SKILL):)))" + _SIMPLE_ARG + r")"
# Кавичките в `python -c "…"` казват къде свършва командата и когато скобите вътре не излизат:
# `print(f([1, [2]], 7]]))` не се разпознаваше като таг и моделът не виждаше грешката си
# (жив qwen3:4b, 2027-01-01, три еднакви опита).
_QUOTED_ARG = r"""python[\d.]*[ \t]+-c[ \t]+(?:"(?:[^"\\\n]|\\.)*"|'[^'\n]*')"""
_SIMPLE_RE = re.compile(
    r"\[(?P<tool>(?a:(?P<command>RUN_CMD|RUN_BG)|READ_FILE|WEB_SEARCH|LIST_DIR|DELEGATE|RESEARCH|"
    r"BROWSE|ASK_USER|SEARCH_CODE|REPO_MAP|GLOB|BROWSER_CLICK|BROWSER_TYPE|REMEMBER|"
    r"TASK_ADD|TASK_UPDATE|TASK_LIST|BG_OUTPUT|BG_KILL|MCP|EXPLORE|WEB_FETCH|AGENT|TODO_WRITE|VIEW_IMAGE)):"
    rf"\s*(?:(?(command)(?P<quoted_arg>{_QUOTED_ARG})\]|(?!))"
    rf"|(?P<arg>{_SIMPLE_ARG}+)\]"
    rf"|(?(command)(?P<command_arg>{_COMMAND_ARG}+)\[(?a:END_CMD)\]|(?!)))",
    re.IGNORECASE,
)
# REPO_MAP без аргумент = текущият workspace (както BROWSER_READ/TASK_LIST).
_REPO_MAP_RE = re.compile(r"\[REPO_MAP\]", re.IGNORECASE | re.ASCII)
# BROWSER_READ е без аргумент — отделен pattern.
_BROWSER_READ_RE = re.compile(r"\[BROWSER_READ\]", re.IGNORECASE | re.ASCII)
# TASK_LIST без аргумент — най-честата форма ([TASK_LIST] = отворените нишки).
_TASK_LIST_RE = re.compile(r"\[TASK_LIST\]", re.IGNORECASE | re.ASCII)

_SIMPLE_DISPATCH: dict[str, Callable[..., str]] = {
    "READ_FILE": _tool_read_file,
    "RUN_CMD": _tool_run_cmd,
    "ASK_USER": _tool_ask_user,
    "WEB_SEARCH": _tool_web_search,
    "LIST_DIR": _tool_list_dir,
    "DELEGATE": _tool_delegate,
    "RESEARCH": _tool_research,
    "SEARCH_CODE": _tool_search_code,
    "REPO_MAP": _tool_repo_map,
    "GLOB": _tool_glob,
    "BROWSE": _tool_browse,
    "BROWSER_CLICK": _tool_browser_click,
    "BROWSER_TYPE": _tool_browser_type,
    "REMEMBER": _tool_remember,
    "TASK_ADD": _tool_task_add,
    "TASK_UPDATE": _tool_task_update,
    "TASK_LIST": _tool_task_list,
    "RUN_BG": lambda arg: _tool_run_bg(arg),
    "BG_OUTPUT": lambda arg="": _background().output(arg),
    "BG_KILL": lambda arg: _background().kill(arg),
    "MCP": lambda arg: _mcp().call_text_tag(arg),
    "EXPLORE": lambda arg: _tool_explore(arg),
    "WEB_FETCH": lambda arg: _tool_web_fetch(arg),
    "AGENT": lambda arg: _tool_agent(*(part.strip() for part in arg.partition("|")[::2])),
    "TODO_WRITE": lambda arg: _todos().write(arg),
    "VIEW_IMAGE": lambda arg: _tool_view_image(arg),
}


def _tool_view_image(path: str) -> str:
    """Картинка от работната папка към модела в следващата заявка (2026-10-15).
    Пътищата — като READ_FILE (genesis_agent.vision.load_image)."""
    from genesis_agent import vision
    resolved, redirect = _resolve_noted(str(path).strip())
    return vision.view_image(str(resolved), Path(_WORKSPACE)) + redirect


def _tool_agent(name: str, task: str) -> str:
    """Собствен под-агент от .genesis/agents/ — задачата в отделен разговор."""
    from genesis_agent import agents
    return agents.run(name, task, Path(_WORKSPACE))


def _todos():
    from genesis_agent import todos
    return todos


def _tool_web_fetch(url: str) -> str:
    from genesis_agent.web_fetch import web_fetch
    return web_fetch(url)


def _tool_explore(question: str) -> str:
    """Под-агент, който само чете — отговорът без файловете в историята."""
    from genesis_agent.explore import explore
    return explore(question, str(_WORKSPACE))


def _mcp():
    from genesis_agent import mcp_client
    return mcp_client


def _background():
    from genesis_agent import background
    return background


def _tool_run_bg(arg: str) -> str:
    """Фонова команда (dev сървър, watcher) — същата бариера като RUN_CMD."""
    return _background().start(arg, cwd=Path(_WORKSPACE))


_READONLY_RE = re.compile(
    r"\[(?P<tool>(?a:READ_FILE|WEB_SEARCH|LIST_DIR|RESEARCH)):\s*(?P<arg>[^\]]+)\]",
    re.IGNORECASE,
)
_READONLY_DISPATCH = {
    "READ_FILE": _tool_read_file,
    "WEB_SEARCH": _tool_web_search,
    "RESEARCH": _tool_research,
    "LIST_DIR": _tool_list_dir,
}


def _safe_tool(name: str, fn: Callable[..., str], *args) -> str:
    """Изпълнява един тул и превръща изключението в текст вместо да го пуска нагоре.

    Огледало на гаранцията, която `dispatch_tool_call` (native пътят) вече дава
    изрично. tool_schemas.py описва двата пътя като различаващи се САМО по
    формата на извикването — но при грешка се разминаваха дълбоко (bug fix,
    2026-08-12): native връщаше "[TOOL] Грешка при изпълнение: ...", а
    текстовият пускаше изключението през parse_and_execute_tools и то отнасяше
    и вече УСПЕЛИТЕ резултати от същата реплика (един провалил се RESEARCH
    изяждаше READ_FILE и LIST_DIR резултатите до него).

    Има значение кой път пострадва: текстовите тагове са пътят на моделите БЕЗ
    native function-calling, тоест на слабия/локалния резервен слой — точно там,
    където устойчивостта трябва да е по-голяма, а не по-малка.
    """
    args = _clean_args(name, args)
    payload = _text_args(name, args)
    blocked = _before_tool(name, payload)
    if blocked:
        return blocked
    try:
        out = fn(*args)
    except Exception as e:
        log.debug("инструментът %s гръмна", name, exc_info=True)
        out = f"[{name}] Грешка при изпълнение: {e}"
    return _after_tool(name, payload, out)


def _clean_args(name: str, args: tuple) -> tuple:
    """Аргументите на таг без обвивката около тях — както fix_arguments при
    native пътя, преди режим план и hooks (2026-12-30)."""
    if not args or not isinstance(args[0], str):
        return args
    if name in ("WRITE_FILE", "EDIT_FILE", "READ_FILE", "LIST_DIR"):
        path = clean_path(args[0])
        lines = _line_suffix(path) if name == "READ_FILE" and len(args) == 1 else None
        if lines:
            return (" | ".join(str(p) for p in lines if p is not None),)
        if name == "WRITE_FILE" and len(args) > 1:
            return (path, unfenced_content(path, args[1]), *args[2:])
        return (path, *args[1:])
    if name in ("RUN_CMD", "RUN_BG"):
        return (clean_command(args[0]), *args[1:])
    return args


_LINES_SUFFIX_RE = re.compile(
    r"(?P<path>.+?)(?:\s*,\s*(?P<offset>\d+)(?:\s*,\s*(?P<limit>\d+))?"
    r"|(?::|#)L?(?P<first>\d+)(?:-L?(?P<last>\d+))?)", re.DOTALL)


def _line_suffix(path: str) -> tuple[str, int, int | None] | None:
    """`a.py:10-20`, `a.py#L10-L20`, `a.py, 10, 5` → (път, offset, limit). Само
    ако такъв файл няма, а без опашката има: моделите пишат редовете така и
    получаваха „не съществува“ (проба 2026-12-30)."""
    m = _LINES_SUFFIX_RE.fullmatch(path.strip())
    if not m:
        return None
    try:
        if _resolve_noted(path)[0].exists() or not _resolve_noted(m["path"])[0].is_file():
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    if m["offset"]:
        return m["path"], int(m["offset"]), int(m["limit"]) if m["limit"] else None
    first = int(m["first"])
    return m["path"], first, max(1, int(m["last"]) - first + 1) if m["last"] else None


def _text_args(name: str, args: tuple) -> dict:
    """The text-tag arguments in the shape the native path has (for hooks)."""
    if name == "EDIT_FILE" and len(args) >= 3:
        return {"path": str(args[0]).strip(), "old": args[1], "new": args[2]}
    if name == "READ_FILE" and args:  # hooks виждат пътя без ` | offset | limit`
        parts = [p.strip() for p in str(args[0]).split("|")]
        return {"path": parts[0], **{k: v for k, v in zip(("offset", "limit"), parts[1:]) if v}}
    if name in ("WRITE_FILE", "EDIT_FILE", "LIST_DIR", "VIEW_IMAGE") and args:
        return {"path": str(args[0]).strip(), **({"content": args[1]} if name == "WRITE_FILE"
                                                  and len(args) > 1 else {})}
    if name in ("RUN_CMD", "RUN_BG") and args:
        return {"command": str(args[0])}
    if name == "WEB_FETCH" and args:  # hooks виждат {url} и по двата пътя
        return {"url": str(args[0]).strip()}
    return {"arg": " | ".join(str(a) for a in args)}


def _hook_view(name: str, args: dict) -> tuple[str, dict]:
    """Как hooks виждат извикването: `[RUN_BG: …]` е RUN_CMD във фона —
    hook с matcher RUN_CMD не бива да се заобикаля с другото име (одит 2026-10-08)."""
    if name == "RUN_BG":
        return "RUN_CMD", {"command": args.get("arg", args.get("command", "")), "background": True}
    if name == "MCP":
        # `[MCP: github.create_issue | {...}]` — за hooks същото като native
        # `mcp__github__create_issue`: matcher mcp__github__.* се заобикаляше
        # с текстовия таг (одит 2026-10-08).
        head, _, raw = str(args.get("arg", "")).partition("|")
        from genesis_agent import mcp_client
        found = mcp_client._find(head.strip())
        server, _, tool = head.strip().partition(".")
        qualified = found[1].qualified if found else \
            f"mcp__{mcp_client._safe(server)}__{mcp_client._safe(tool)}"
        try:
            parsed = load_tool_arguments(raw.strip()) if raw.strip() else {}
        except (ValueError, TypeError):
            parsed = {"arg": raw.strip()}
        return qualified, parsed if isinstance(parsed, dict) else {"arg": raw.strip()}
    if name == "EXPLORE" and "arg" in args:
        return name, {"question": args["arg"]}
    if name == "AGENT" and "arg" in args:
        agent, _, task = str(args["arg"]).partition("|")
        return name, {"agent": agent.strip(), "task": task.strip()}
    return name, args


def _before_tool(name: str, args: dict) -> str | None:
    """One gate for both paths (text tags and native calls): plan mode, the
    operator's PreToolUse hooks, and the /undo snapshot of a file about to
    change. Never raises — and fails CLOSED: an error in the gate refuses the
    tool (it used to be swallowed and the tool ran past a hook that had
    just blocked it — audit 2026-10-08)."""
    if _cancelled():
        return f"[{name}] ⏹ Спряно от оператора — не е изпълнено."
    try:
        hook_name, hook_args = _hook_view(name, args)
        scope = _AGENT_SCOPE
        if scope is not None and hook_name not in scope[1] and name not in scope[1]:
            return (f"[{name}] ⛔ Под-агентът „{scope[0]}“ няма този инструмент. "
                    f"Има: {', '.join(sorted(scope[1])) or 'никакви'}.")
        from genesis_agent import plan_mode
        refusal = plan_mode.refusal(name, args)
        if refusal:
            return refusal
        from genesis_agent import hooks
        blocked = hooks.pre_tool(hook_name, hook_args)
        if blocked:
            return blocked
    except Exception as e:
        log.debug("проверката преди %s се провали — не е изпълнен", name, exc_info=True)
        return f"[{name}] ⛔ Проверката преди инструмента се провали ({e}) — не е изпълнен."
    elided = _copies_elided_mark(name, args)
    if elided:
        return elided
    if name in ("WRITE_FILE", "EDIT_FILE") and args.get("path"):
        try:
            from genesis_agent import edit_history
            edit_history.record(_resolve_noted(str(args["path"]), redirect=False)[0])
        except Exception:
            log.debug("снимката за /undo преди запис не стана", exc_info=True)
    elif _may_change_files(name, args):
        # Команда, умение, MCP: пипат файлове, които никой не е назовал —
        # снимка на проекта преди и след тях, за /undo (2026-10-09).
        try:
            from genesis_agent import edit_history
            if name == "RUN_BG" or (name == "RUN_CMD" and str(args.get("background", "")).strip()
                                    .lower() in ("true", "1", "yes")):
                # Фонова: пише и след края на хода — снимка не помага. Ходът се
                # маркира в background.start, когато процесът наистина тръгне.
                pass
            else:
                # Командите и уменията минават през sandbox: снимката — когато
                # процесът тръгне, след одобрението (одит 2026-10-09).
                edit_history.before_command(Path(_WORKSPACE),
                                            at_exec=name in ("RUN_CMD", "USE_SKILL"))
        except Exception:
            log.debug("снимката за /undo преди команда не стана", exc_info=True)
    return None


def _copies_elided_mark(name: str, args: dict) -> str | None:
    """Отказва запис, който носи маркера за изпуснато от историята (B.12).

    budget._elide_old_writes заменя съдържанието на стари записи в изпратеното
    копие с маркер; в текстов режим слаб модел вижда
    WRITE_FILE({path, content: <маркер>…}) и може да го препише като „код“ —
    файлът би станал един ред бележка. Пазачът е в кода, не в промпта, и е
    винаги включен, независимо от GENESIS_ELIDE_OLD_WRITES (2026-10-11): двата
    пътя (native и текстови тагове) стигат дотук с нормализирани аргументи.
    RUN_CMD/RUN_BG също — heredoc в команда е същият запис по друг път.
    Хваща се формата на маркера, не голото му име (budget.carries_elided_mark)
    — иначе търсене или commit съобщение, които го назовават, се отказваха."""
    if name in ("WRITE_FILE", "EDIT_FILE"):
        text = str(args.get("content", "")) + str(args.get("new", ""))
    elif name in ("RUN_CMD", "RUN_BG"):
        text = str(args.get("command", "")) + str(args.get("arg", ""))
    else:
        return None
    from genesis_agent.budget import carries_elided_mark
    if not carries_elided_mark(text):
        return None
    target = args.get("path") or args.get("command") or args.get("arg") or ""
    return (f"[{name}: {str(target)[:120]}] ⛔ Това е маркер за изпуснато от историята, "
            f"не съдържание — прочети файла с READ_FILE и напиши истинския код.")


def _may_change_files(name: str, args: dict) -> bool:
    from genesis_agent import plan_mode
    if name in plan_mode.READ_ONLY_TOOLS or name in ("BG_KILL", "REMEMBER", "TASK_ADD",
                                                     "TASK_UPDATE", "TODO_WRITE"):
        return False
    if name.startswith(("BROWSE", "BROWSER_")):
        return False
    if name.startswith("mcp__"):
        try:
            from genesis_agent import mcp_client
            return not mcp_client.is_read_only(name)
        except Exception:
            log.debug("MCP не каза дали %s само чете — смятаме, че пише", name, exc_info=True)
            return True
    return True


def _after_tool(name: str, args: dict, result: str) -> str:
    try:
        from genesis_agent import hooks
        hook_name, hook_args = _hook_view(name, args)
        out = hooks.post_tool(hook_name, hook_args, result)
    except Exception:
        log.debug("куките след %s се провалиха", name, exc_info=True)
        out = result
    # СЛЕД PostToolUse hooks: `ruff format` след EDIT_FILE иначе изглеждаше
    # като чужда промяна и /undo оставяше файла (одит 2026-10-09).
    if name in ("WRITE_FILE", "EDIT_FILE") and args.get("path"):
        try:  # отказан/неуспешен запис не е промяна за /undo
            from genesis_agent import edit_history
            edit_history.forget_if_unchanged(_resolve_noted(str(args["path"]), redirect=False)[0])
        except Exception:
            log.debug("/undo не забрави непроменения файл", exc_info=True)
    elif _may_change_files(name, args) and not (
            name == "RUN_BG" or (name == "RUN_CMD" and str(args.get("background", "")).strip()
                                 .lower() in ("true", "1", "yes"))):
        try:  # какво промени командата — само между двете снимки
            from genesis_agent import edit_history
            edit_history.after_command()
        except Exception:
            log.debug("промените от командата не се записаха за /undo", exc_info=True)
    return out


def parse_and_execute_readonly_tools(response_text: str) -> list[str]:
    """
    Изпълнява САМО безопасните read-only инструменти (READ_FILE/WEB_SEARCH/
    LIST_DIR). За автономния цикъл — Brain-ът може да събере
    информация по време на мисия, без риск от RUN_CMD/WRITE_FILE/DELEGATE.
    Връща списък от резултати.
    """
    if not response_text:
        return []
    results: list[tuple[int, str]] = []
    for m in _READONLY_RE.finditer(response_text):
        tool = m.group("tool").upper()
        results.append((m.start(), _safe_tool(tool, _READONLY_DISPATCH[tool], m.group("arg"))))
    results.sort(key=lambda t: t[0])
    return [r for _, r in results]


# Claude (през `claude -p`, 2026-10-12) понякога пише ПЪРВИЯ инструмент в
# своя собствен XML формат, а останалите — с нашите тагове. Измерено на 30
# сурови отговора от bench (vat/eik/iban ×2): 6 започваха с
# `<invoke name="WRITE_FILE">път</parameter>` / `<invoke name="RUN_CMD">pwd</invoke>`;
# всеки струваше рунд („първият ми WRITE_FILE беше с грешен синтаксис“), а
# отговор САМО с XML не съдържаше `[TAG:` — нямаше подкана и ходът свършваше
# без нито един инструмент (vat-check 0/1). Превръщат се само имената на
# нашите инструменти; всичко друго остава текст.
_XML_TOOLS = ("WRITE_FILE|EDIT_FILE|READ_FILE|RUN_CMD|RUN_BG|LIST_DIR|SEARCH_CODE|GLOB|"
              "REPO_MAP|WEB_SEARCH|WEB_FETCH|ASK_USER|EXPLORE|TODO_WRITE|BG_OUTPUT|BG_KILL")
_XML_BLOCK_OPEN_RE = re.compile(
    r'<invoke name="(?P<tool>WRITE_FILE|EDIT_FILE)">\s*'
    r'(?:<parameter name="(?:path|file_path)">)?\s*(?P<path>[^\n<\]]+?)\s*'
    r'(?:</parameter>|</invoke>)?[ \t]*\n'
    r'(?:\s*<parameter name="(?:content|body)">)?')
_XML_BLOCK_CLOSE_RE = re.compile(
    r"\n?[ \t]*</(?:parameter|invoke)>\s*(?=(?ai:\[END_(?:WRITE|EDIT)(?:_FILE)?\]))")
# Стойността не минава през друг `<invoke` (одит 2026-10-22): незатворен
# `<invoke name="RUN_CMD">…pytest -q` стигаше до `</invoke>` на СЛЕДВАЩИЯ
# READ_FILE — той не тръгваше, а XML-ът му отиваше в shell командата
# („Syntax error: newline unexpected“). Незатвореният остава текст.
# Само друго извикване (`<invoke name="`) спира стойността, не всяко
# `<invoke` (ревю 2026-10-22: `grep -n "<invoke" x.py` иначе не тръгваше).
_XML_VALUE = r'(?:(?!<invoke name=").)*?'
# Съдържанието на запис/редакция е данни и МОЖЕ да съдържа <invoke> (ревю
# 2026-10-22, измерено): тест с `'<invoke name="RUN_CMD">echo … >> log.txt</invoke>'`
# в content спираше външния WRITE_FILE — файлът не се записваше, а вътрешният
# RUN_CMD се ИЗПЪЛНЯВАШЕ (преди поправката по-горе: запис, нищо пуснато).
_XML_CONTENT_KEYS = "content|body|text|old_string|old_str|old|new_string|new_str|new"
_XML_SIMPLE_RE = re.compile(
    r'<invoke name="(?P<tool>' + _XML_TOOLS + r')">\s*'
    r'(?:<parameter name="\w+">)?(?P<arg>' + _XML_VALUE + r')\s*(?:</parameter>\s*)?</invoke>',
    re.DOTALL)
_XML_TAIL_RE = re.compile(r"\s*</parameter>\s*</invoke>\s*\]")
_XML_WRAPPER_RE = re.compile(r"</?function_calls>\s*")


# Пълното XML извикване с именувани параметри (2026-10-12, bench_fix с
# claude_cli: 0/13 — в `genesis fix` Claude пише ВСЯКА редакция така:
# `<invoke name="EDIT_FILE"><parameter name="path">…</parameter>
# <parameter name="old_string">…</parameter><parameter name="new_string">…`;
# формата с един аргумент горе не го хваща и редакцията не се изпълняваше).
_XML_FULL_INVOKE_RE = re.compile(
    r'<invoke name="(?P<tool>' + _XML_TOOLS + r')">'
    r'(?P<params>(?:\s*(?:<parameter name="(?:' + _XML_CONTENT_KEYS + r')">.*?'
    r'|<parameter name="[\w-]+">' + _XML_VALUE + r')</parameter>)+)\s*</invoke>',
    re.DOTALL)
_XML_PARAM_RE = re.compile(r'<parameter name="(?P<key>[\w-]+)">(?P<value>.*?)</parameter>', re.DOTALL)
_XML_ARG_ALIASES = {"file_path": "path", "filepath": "path", "filename": "path",
                    "old_string": "old", "old_str": "old", "new_string": "new", "new_str": "new",
                    "cmd": "command", "text": "content", "body": "content", "query": "pattern"}
# Главният аргумент на едноредовия таг на всеки инструмент.
_XML_MAIN_ARG = {"READ_FILE": "path", "LIST_DIR": "path", "REPO_MAP": "path", "GLOB": "pattern",
                 "SEARCH_CODE": "pattern", "RUN_CMD": "command", "RUN_BG": "command",
                 "WEB_SEARCH": "query", "WEB_FETCH": "url", "ASK_USER": "question",
                 "EXPLORE": "question", "TODO_WRITE": "todos", "BG_OUTPUT": "id", "BG_KILL": "id"}


# Стойност, която скобовият регекс не би върнал цяла (одит 2026-10-22):
# XML-ът се превръщаше в `[RUN_CMD: стойност]` и се парсваше пак, а той спира
# на първата несдвоена `]` — `echo "a]b"` тръгваше като `echo "a`, а
# `grep -c "[" a.txt` изобщо не тръгваше. Такава стойност отива в `slots`, а
# тагът носи само номера ѝ; parse_and_execute_tools я взима оттам дословно.
_XML_SLOT_RE = re.compile(r"\x00(\d+)\x00")


def _xml_tag(tool: str, value: str, slots: list[str] | None) -> str:
    tag = f"[{tool}: {value}]"
    # Слотът се чете само от едноредовите тагове (ревю 2026-10-22): отварящият
    # `[WRITE_FILE: път]` на `<invoke name="WRITE_FILE">a.py</invoke>…[END_WRITE]`
    # получаваше път „\x000\x00“ и записът падаше като „извън workspace“.
    if slots is None or tool not in _SIMPLE_DISPATCH:
        return tag
    m = _SIMPLE_RE.fullmatch(tag)
    if m and value.lstrip() in (m["arg"], m["quoted_arg"]):
        return tag
    slots.append(value)
    return f"[{tool}: \x00{len(slots) - 1}\x00]"


def _xml_full_invoke(m: re.Match, slots: list[str] | None = None) -> str:
    tool = m.group("tool")
    args: dict[str, str] = {}
    for p in _XML_PARAM_RE.finditer(m.group("params")):
        key = p.group("key")
        args[_XML_ARG_ALIASES.get(key, key) if not (tool == "WEB_SEARCH" and key == "query")
             else key] = p.group("value")
    path = args.get("path", "").strip()
    if tool == "EDIT_FILE" and path and "old" in args and "new" in args:
        return f"[EDIT_FILE: {path}]\n{args['old']}\n{_EDIT_SEPARATOR}\n{args['new']}\n[END_EDIT]"
    if tool == "WRITE_FILE" and path and "content" in args:
        return f"[WRITE_FILE: {path}]\n{args['content']}[END_WRITE]"
    main = args.get(_XML_MAIN_ARG.get(tool, ""), "") or (next(iter(args.values()), "") if len(args) == 1 else "")
    if not main:
        return m.group(0)        # непознат вид — остава текст и получава подканата за синтаксис
    if tool == "RUN_CMD" and str(args.get("background", "")).lower() in ("true", "1", "yes"):
        tool = "RUN_BG"
    return _xml_tag(tool, main.strip(), slots)


# Трета форма от същия bench_fix (3 от 50 отговора): `<tool_call>READ_FILE
# </tool_call><arg name="path">…</arg>` — свежда се до <invoke>, един път.
_XML_TOOL_CALL_RE = re.compile(
    r'<tool_call>\s*(?P<tool>' + _XML_TOOLS + r')\s*</tool_call>'
    r'(?P<args>(?:\s*<arg name="[\w-]+">.*?</arg>)+)', re.DOTALL)
_XML_ARG_RE = re.compile(r'<arg name="(?P<key>[\w-]+)">(?P<value>.*?)</arg>', re.DOTALL)


def _tool_call_as_invoke(m: re.Match) -> str:
    params = "".join(f'<parameter name="{a.group("key")}">{a.group("value")}</parameter>'
                     for a in _XML_ARG_RE.finditer(m.group("args")))
    return f'<invoke name="{m.group("tool")}">{params}</invoke>'


def _normalize_xml_tool_calls(text: str, slots: list[str] | None = None) -> str:
    """XML формата на Claude за нашите инструменти → нашите тагове.

    С `slots` (само от parse_and_execute_tools) стойност, която скобите не
    биха върнали цяла, се пази там — виж _xml_tag."""
    text = normalize_block_closers(text)
    if not any(mark in text for mark in ("<invoke", "</parameter>", "</invoke>", "<tool_call>")):
        return text
    text = _XML_WRAPPER_RE.sub("", text)
    text = _XML_TOOL_CALL_RE.sub(_tool_call_as_invoke, text)
    text = _XML_FULL_INVOKE_RE.sub(partial(_xml_full_invoke, slots=slots), text)
    text = _XML_BLOCK_OPEN_RE.sub(lambda m: f"[{m.group('tool')}: {m.group('path')}]\n", text)
    text = _XML_BLOCK_CLOSE_RE.sub("\n", text)
    text = _XML_TAIL_RE.sub("]", text)
    original = text

    def simple(m: re.Match) -> str:
        tool, arg = m.group("tool", "arg")
        tag = rf"\[(?ai:{tool})" + re.escape(f": {arg}]")
        # Същата команда и като XML, и като таг („<invoke name="RUN_CMD">pwd</invoke>
        # [RUN_CMD: pwd]“) — веднъж, не два пъти (команда със страничен ефект).
        if re.search(tag, original):
            return ""
        if tool in {"RUN_CMD", "RUN_BG"} and any(
            match["tool"].upper() == tool and arg in (match["command_arg"], match["quoted_arg"])
            for match in _SIMPLE_RE.finditer(original)
        ):
            return ""
        return _xml_tag(tool, arg, slots)

    return _XML_SIMPLE_RE.sub(simple, text)


# Таг в `код` или в ``` ограда е пример или цитат, не извикване (одит
# 2026-10-22). Измерено преди: „Genesis би изпълнил `[RUN_CMD: git stash]` …
# Не пускам нищо“ скриваше незакомитнатата работа на оператора; финалното
# резюме „командата `[RUN_CMD: echo ред >> log.txt]` добави ред“ я пускаше
# втори път (два реда в log.txt); WRITE_FILE пример в ``` създаваше файла.
# Промптът и без това казва „never inside ```code``` fences“. Ако моделът
# все пак е обвил истинско извикване, нищо не тръгва, а подканата за
# синтаксис му казва защо (looks_like_attempted_tool_tag, malformed_tag_note).
_BACKTICKS_RE = re.compile(r"`+")
_FENCE_CLOSE_RE = re.compile(r"^[ \t]*(`{3,})[ \t]*\r?$", re.MULTILINE)   # и CRLF отговор


def _quoted_spans(text: str, tags: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Участъците (start, end) на затворените ``` огради и на `кода` в ред.

    `tags` са (start, end) на кандидат-таговете: тялото или аргументът на таг,
    започнал ИЗВЪН такъв участък, е съдържание — ``` в README от WRITE_FILE или
    `date` в RUN_CMD не отварят нищо, иначе нечетен брой би скрил истинските
    тагове след тях. Незатворена ограда не се брои (както незатворен `)."""
    spans: list[tuple[int, int]] = []
    starts = sorted(tags, key=lambda t: (t[0], -t[1]))
    ti, pos, n = 0, 0, len(text)
    while pos < n:
        while ti < len(starts) and starts[ti][0] < pos:
            ti += 1
        b = text.find("`", pos)
        if ti < len(starts) and (b < 0 or starts[ti][0] < b):
            pos = max(pos + 1, starts[ti][1])     # таг извън код: прескачаме го цял
            continue
        if b < 0:
            break
        run = _BACKTICKS_RE.match(text, b)
        width = len(run.group(0)) if run else 1
        line_start = text.rfind("\n", 0, b) + 1
        line_end = text.find("\n", b)
        line_end = n if line_end < 0 else line_end
        # Ограда: ``` в началото на ред и без ` след тях (```js``` е код в ред).
        if (width >= 3 and not text[line_start:b].strip(" \t")
                and "`" not in text[b + width:line_end]):
            fence = next((c for c in _FENCE_CLOSE_RE.finditer(text, line_end)
                          if len(c.group(1)) >= width), None)
            if fence:
                spans.append((line_start, fence.end()))
                pos = fence.end()
                continue
        else:
            close = next((c for c in _BACKTICKS_RE.finditer(text, b + width, line_end)
                          if len(c.group(0)) == width), None)
            if close:
                spans.append((b, close.end()))
                pos = close.end()
                continue
        pos = b + width
    return spans


_MAX_OVERLAP_OPENERS = 200


_NATIVE_SLOT_RE = re.compile("\x01(\\d+)\x01")


def _take_native_calls(text: str) -> tuple[str, list[tuple[str, dict]]]:
    """Изважда извикванията в роден формат (tool_schemas.text_tool_calls), за да
    не се четат аргументите им като тагове. Пример в код и ред в тялото на
    WRITE_FILE/EDIT_FILE/USE_SKILL остават текст."""
    calls = text_tool_calls(text)
    if not calls:
        return text, []
    whole = calls[0][:2] == (0, len(text))    # цял отговор в ```json е извикване, не пример
    quoted = [] if whole else _quoted_spans(text, [c[:2] for c in calls])
    skills = [m.span() for m in _USE_SKILL_RE.finditer(text)]
    taken: list[tuple[str, dict]] = []
    out, cut = "", 0
    for start, end, name, args in calls:
        before = out + text[cut:start]
        if (any(s <= start < e for s, e in quoted) or open_block_tag(before)
                or any(s < start < e for s, e in skills)):
            continue
        out, cut = f"{before}\x01{len(taken)}\x01", end
        taken.append((name, args))
    return out + text[cut:], taken


def parse_and_execute_tools(response_text: str, results: list[str] | None = None) -> list[str]:
    """
    Извлича и изпълнява всички тул-тагове в реда, в който се появяват.
    Връща списък от резултати (по един низ на тул). Празен списък = няма тулове.

    Блоковите тагове (WRITE_FILE / EDIT_FILE / USE_SKILL) се събират ЗАЕДНО и
    се решава влагането ПРЕДИ който и да е от тях да се изпълни (bug fix,
    2026-09-20). Преди това всеки тип се обхождаше в отделен цикъл и пазачът
    `_inside_write` се прилагаше само върху едноредовите тагове — затова
    `[USE_SKILL: x]...[END_USE_SKILL]` или `[EDIT_FILE: ...]`, написани ВЪТРЕ в
    тялото на `[WRITE_FILE: doc.md]`, реално се изпълняваха. Тоест молба от рода
    на "запиши ми в README как се вика умение" изпълняваше умението вместо (и
    освен) да запише файла. Сега най-външният блок печели, а всичко вътре в него
    е текст, какъвто и да е типът му.

    `results` (2026-10-22): списък на викащия, в който всеки резултат влиза
    веднага след изпълнението си. При Ctrl-C посред таговете той държи
    свършеното, а прекъснатият и останалите тагове получават ред „прекъснато“ —
    дотогава KeyboardInterrupt отнасяше и резултата на вече записания файл.
    """
    if results is None:
        results = []
    if not response_text:
        return results
    actions, spans, text = _plan_actions(response_text)
    _run_actions(actions, results)
    # Измислен таг до истински се губеше мълчаливо: [MOVE_FILE: …] + [LIST_DIR: …]
    # → моделът видя само списъка и отчете преместени файлове (2026-12-31).
    if actions:
        results.extend(f"[{m[1]}: {m[2].strip()}] ❌ {_file_op_hint(m[1])}"
                       for m in _invented_file_ops(text, spans))
    return results


# Инструменти, каквито няма, но слабият модел ги вика за работа с файлове
# (жив qwen3:4b, 2026-12-31: CREATE_DIR, MOVE_FILE).
_FILE_OP_TAG_RE = re.compile(
    r"\[((?:CREATE|MAKE|MOVE|RENAME|COPY|DELETE|REMOVE)_(?:FILES?|DIR|DIRECTORY|FOLDER)|MKDIR)"
    r":[ \t]*([^\]\n]{1,300})\]", re.ASCII)


def _invented_file_ops(text: str, spans: list[tuple[int, int]]) -> list[re.Match]:
    taken = [*spans, *_quoted_spans(text, [])]
    return [m for m in _FILE_OP_TAG_RE.finditer(text)
            if not any(s <= m.start() < e for s, e in taken)][:5]


def _file_op_hint(name: str) -> str:
    if name == "CREATE_FILE":
        how = "[WRITE_FILE: път], съдържанието, [END_WRITE]"
    else:
        how = ("[RUN_CMD: mkdir sub && move a.txt sub] (и copy, ren, del)" if os.name == "nt" else
               "[RUN_CMD: mkdir -p sub && mv a.txt sub/] (и cp, rm)")
    return f"Няма инструмент {name} — НИЩО не е направено. Ползвай {how}."


_CALL_LEFTOVERS_RE = re.compile(
    r"</?tool_call>|<｜tool▁calls▁(?:begin|end)｜>|<\|tool_calls_section_(?:begin|end)\|>|"
    r"\[END_(?:WRITE|EDIT|CMD|USE_SKILL)\]|```\w*[ \t]*\n\s*```|(?:\*\*|__)[ \t]*(?:\*\*|__)")


def spoken_text(response_text: str) -> str:
    """Отговорът без извикванията, които ще се изпълнят. С модел на текстови
    тагове операторът виждаше преди всеки инструмент суровия `<tool_call>{…}` и
    целия файл от WRITE_FILE (проба 2026-12-30); native моделите нямат това.
    Пример в код или недовършен таг остава — той не е извикване."""
    actions, spans, text = _plan_actions(response_text) if response_text else ([], [], "")
    if not actions:
        return response_text
    out, at = [], 0
    for start, end in sorted(spans):
        if start >= at:
            out.append(text[at:start])
            at = end
    out.append(text[at:])
    return re.sub(r"\n{3,}", "\n\n", _CALL_LEFTOVERS_RE.sub("", "".join(out))).strip()


_Action = tuple[int, str, Callable[[], str]]


def _slash_closed(text: str) -> str:
    """`[WRITE_FILE: a]…[/WRITE_FILE]` → затворен с [END_WRITE], ако истински край няма никъде.

    Жив qwen3:4b, 2027-01-02: верният запис с два обекта беше отказан два пъти като „отрязан — раздели
    го“, и моделът го „раздели“: записа само първия."""
    for kind, end in (("WRITE_FILE", _WRITE_CLOSE_RE), ("EDIT_FILE", _EDIT_CLOSE_RE)):
        if f"[/{kind}]" in text and f"[{kind}:" in text and not end.search(text):
            text = text.replace(f"[/{kind}]", f"[END_{kind[:-5]}]")
    return text


def _plan_actions(response_text: str) -> tuple[list[_Action], list[tuple[int, int]], str]:
    """(действията по реда на писане, участъците им, текстът, към който сочат).
    Нищо не се изпълнява."""
    slots: list[str] = []
    response_text, native = _take_native_calls(_slash_closed(blank_thinking(response_text)))
    response_text = _normalize_xml_tool_calls(response_text, slots)

    # (позиция_в_текста, име, действие) — НИЩО не се изпълнява, докато не са
    # събрани всички тагове и не е решено влагането. После се изпълняват в
    # реда на позицията (bug fix, 2026-10-11). Дотук всяка група (блокове →
    # USE_SKILL → едноредови → BROWSER_READ …) се ИЗПЪЛНЯВАШЕ в свой проход и
    # само резултатите се сортираха: „[RUN_CMD: cp app.py app.bak]“ преди
    # „[WRITE_FILE: app.py]“ правеше копието СЛЕД презаписа (измерено:
    # app.bak = „PRICE = 0“), а върнатите резултати лъжеха модела, че копието
    # е първо. Същото за READ_FILE преди EDIT_FILE — четенето виждаше новото.
    actions: list[_Action] = []
    spans: list[tuple[int, int]] = []

    # Родните извиквания са сменени с `\x01N\x01` преди нормализацията (тя мести
    # позициите) — така пазят реда си спрямо таговете.
    for mark in _NATIVE_SLOT_RE.finditer(response_text):
        if int(mark[1]) < len(native):
            call_name, call_args = native[int(mark[1])]
            spans.append(mark.span())
            actions.append((mark.start(), call_name, partial(dispatch_tool_call, call_name, call_args)))

    # ── 1. Блокови тагове: събираме кандидатите, после решаваме влагането ────
    # (start, end, kind, match) за трите блокови типа, подредени по позиция.
    # Блок от ВСЕКИ отварящ таг, с припокриване (сливане 2026-10-22): краят го
    # решава _find_blocks (одитът на редакцията), а кой блок печели — най-външният
    # приет, не в код (одитът на разбора). „Ще ползвам `[WRITE_FILE: път]`, за
    # да…“ + истински запис: без припокриване примерът стигаше до общия
    # [END_WRITE] и поглъщаше истинския таг, а самият пример се прескача като
    # цитат → нищо не се записваше. Вложен кандидат пак се прескача, ако
    # външният е приет (_inside_block).
    # Над _MAX_OVERLAP_OPENERS отварящи тага от вид — един проход без
    # припокриване (както преди сливането): по блок от всеки таг е квадратично
    # (ревю на сливането 2026-10-22: 1000 тага — 162 s).
    block_candidates: list[tuple[int, int, str, re.Match | _Block]] = []
    for kind, open_re, close_re in (("WRITE_FILE", _WRITE_OPEN_RE, _WRITE_CLOSE_RE),
                                    ("EDIT_FILE", _EDIT_OPEN_RE, _EDIT_CLOSE_RE)):
        openers = list(open_re.finditer(response_text))
        if len(openers) > _MAX_OVERLAP_OPENERS:
            # Отварящ таг в код се прескача и тук, иначе пример поглъща истинския
            # блок след него (CI 2026-10-23). Участъците — без таговете, по-грубо
            # от _quoted_spans с кандидатите, но само за такъв дълъг отговор.
            pre = _quoted_spans(response_text, [])
            starts = [a for a, _ in pre]

            def _in_code(at: int, pre: list[tuple[int, int]] = pre,
                         starts: list[int] = starts) -> bool:
                k = bisect.bisect_right(starts, at) - 1
                return k >= 0 and at < pre[k][1]

            for blk in _find_blocks(response_text, open_re, close_re, _in_code):
                block_candidates.append((blk.start, blk.end, kind, blk))
            continue
        for opener in openers:
            at_opener = opener.start()
            first = _find_blocks(response_text, open_re, close_re,
                                 partial(operator.gt, at_opener), first_only=True)
            if first and first[0].start == at_opener:
                block_candidates.append((first[0].start, first[0].end, kind, first[0]))
    pos = 0
    while (m := _USE_SKILL_RE.search(response_text, pos)) is not None:
        block_candidates.append((m.start(), m.end(), "USE_SKILL", m))
        pos = m.start() + 1
    # Примерите в `код` и ``` огради — виж _quoted_spans.
    quoted = _quoted_spans(response_text, [(c[0], c[1]) for c in block_candidates] + [
        (m.start(), m.end()) for rx in (_BARE_USE_SKILL_RE, _SIMPLE_RE, _BROWSER_READ_RE,
                                        _REPO_MAP_RE, _TASK_LIST_RE)
        for m in rx.finditer(response_text)])
    # По-ранният старт печели; при равен старт — по-дългият блок е външният.
    block_candidates.sort(key=lambda c: (c[0], -c[1]))

    consumed_spans: list[tuple[int, int]] = []

    def _inside_block(pos: int) -> bool:
        return any(s <= pos < e for s, e in consumed_spans)

    def _quoted(pos: int) -> bool:
        return any(s <= pos < e for s, e in quoted)

    def _edit_action(path: str, body: str) -> str:
        if _EDIT_SEPARATOR not in body and looks_like_patch(body):
            return _apply_patch(body, clean_path(path.strip()))
        parts = _split_edit_body(body, path)
        if isinstance(parts, str):
            return f"[EDIT_FILE: {path.strip()}] ❌ {parts}"
        return _safe_tool("EDIT_FILE", _tool_edit_file, path,
                          _strip_one_newline(parts[0]), _strip_one_newline(parts[1]))

    for start, end, kind, cand in block_candidates:
        if _inside_block(start) or _quoted(start):
            continue  # вложен в вече приет блок или пример в код → текст, не тул
        consumed_spans.append((start, end))
        if isinstance(cand, _Block) and cand.ambiguous:
            actions.append((start, kind, partial(_ambiguous_block, kind, cand.path)))
        elif isinstance(cand, _Block) and kind == "WRITE_FILE":
            # Новият ред веднага след тага е синтаксис, не съдържание
            # (2026-10-12): моделите почти винаги го пишат, и всеки файл
            # започваше с празен ред — а `#!/bin/sh` на втори ред не е shebang.
            # Само един и само отпред; краят на файла остава какъвто е написан.
            actions.append((start, kind, partial(
                _safe_tool, "WRITE_FILE", _tool_write_file, cand.path,
                _without_markdown_breaks(
                    re.sub(r"\A[ \t]+(?=\r?\n)", "", cand.body).removeprefix("\r\n").removeprefix("\n"), cand.path))))
        elif isinstance(cand, _Block):
            # SEARCH/REPLACE вместо нашия разделител (Aider, Cline — 2026-12-30):
            # всеки блок е отделна редакция със свой резултат.
            pairs = [] if _EDIT_SEPARATOR in cand.body else search_replace_blocks(cand.body)
            if pairs:
                actions.extend((start, kind, partial(_safe_tool, "EDIT_FILE", _tool_edit_file, cand.path, a, b))
                               for a, b in pairs)
            else:
                actions.append((start, kind, partial(_edit_action, cand.path, cand.body)))
        else:  # USE_SKILL
            actions.append((start, kind, partial(
                _safe_tool, "USE_SKILL", _tool_use_skill, cand.group("name"), cand.group("body"))))

    # ── 1b. USE_SKILL БЕЗ затварящ [END_USE_SKILL] ──────────────────────────
    # Най-скъпият пропуск в целия парсер (bug fix, 2026-09-20). driver кодът е
    # ИЗРИЧНО опционален — `use_skill()` документира, че при празен driver само
    # зарежда умението и пуска self-test-а му — така че `[USE_SKILL: име]` сам
    # по себе си е напълно валидната минимална форма и точно тази форма моделът
    # пише най-често. Дотук тя не съвпадаше с НИЩО: `_USE_SKILL_RE` изисква
    # затварящия таг, а `_SIMPLE_RE` не познава USE_SKILL. Резултат: нула
    # изпълнени тула за реплика, която ВИДИМО вика умение. Викащият цикъл
    # (agent_core.run_tool_loop / терминалът) тогава хваща само
    # `looks_like_attempted_tool_tag`, праща "сгрешил си синтаксиса", моделът
    # пише същото пак — и рундовете изгарят, без нито един скил да е тръгнал.
    # Тук consume-ваме САМО самия таг (не остатъка от отговора), за да могат
    # другите тагове след него пак да се изпълнят.
    def _bare_skill_action(m: re.Match) -> str:
        out = _safe_tool("USE_SKILL", _tool_use_skill, m.group("name"), "")
        # Изпълнено е — но ако моделът е искал да ВИКА нещо от умението, нека
        # научи точния синтаксис, вместо да гадае пак следващия рунд. Само при
        # УСПЕШНО заредено умение: ако такова изобщо няма, синтаксисът на
        # driver кода е без значение и бележката е чист шум в контекста.
        if not any(marker in out for marker in _USE_SKILL_FAILURES):
            out += ("\n(Без driver код — блокът не беше затворен. За да извикаш функция "
                    "от умението: [USE_SKILL: име]<твоят код>[END_USE_SKILL].)")
        return out

    for m in _BARE_USE_SKILL_RE.finditer(response_text):
        if _inside_block(m.start()) or _quoted(m.start()):
            continue
        consumed_spans.append((m.start(), m.end()))
        actions.append((m.start(), "USE_SKILL", partial(_bare_skill_action, m)))

    # ── 2. Едноредови тулове — прескачаме тези вътре в блоков таг ───────────
    for m in _SIMPLE_RE.finditer(response_text):
        if _inside_block(m.start()) or _quoted(m.start()):
            continue
        tool = m.group("tool").upper()
        arg = next(a for a in (m["quoted_arg"], m["arg"], m["command_arg"]) if a is not None)
        slot = _XML_SLOT_RE.fullmatch(arg.strip())
        if slot and int(slot.group(1)) < len(slots):
            arg = slots[int(slot.group(1))]     # дословната XML стойност (виж _xml_tag)
        spans.append(m.span())
        actions.append((m.start(), tool, partial(
            _safe_tool, tool, _SIMPLE_DISPATCH[tool], arg)))

    # 3. BROWSER_READ — без аргумент. 3b. REPO_MAP без аргумент — картира
    # текущия workspace. 4. TASK_LIST без аргумент — показва отворените нишки.
    no_arg: tuple[tuple[str, re.Pattern, Callable[[], str]], ...] = (
        ("BROWSER_READ", _BROWSER_READ_RE, partial(_safe_tool, "BROWSER_READ", _tool_browser_read)),
        ("REPO_MAP", _REPO_MAP_RE, partial(_safe_tool, "REPO_MAP", _tool_repo_map, "")),
        ("TASK_LIST", _TASK_LIST_RE, partial(_safe_tool, "TASK_LIST", _tool_task_list, "open")))
    for name, rx, thunk in no_arg:
        for m in rx.finditer(response_text):
            if _inside_block(m.start()) or _quoted(m.start()):
                continue
            spans.append(m.span())
            actions.append((m.start(), name, thunk))

    # Изпълняваме по позиция в текста (sort е стабилен; позициите не се дублират).
    actions.sort(key=lambda a: a[0])
    return actions, spans + consumed_spans, response_text


def _run_actions(actions: list[_Action], results: list[str]) -> list[str]:
    asked = False
    for _i, (_pos, name, thunk) in enumerate(actions):
        if asked:
            # Таговете СЛЕД ASK_USER чакат отговора (bug fix, 2026-10-11).
            # Измерено: „[ASK_USER: Да презапиша ли notes.txt?]“ + WRITE_FILE
            # в същата реплика записваше файла, преди операторът да отговори.
            # Резултат-заместител вместо мълчание — моделът трябва да знае, че
            # не е направено.
            results.append(f"[{name}] не е изпълнено — чака отговора на оператора.")
            continue
        try:
            out = thunk()
        except KeyboardInterrupt:
            results.append(f"[{name}] прекъснато от оператора (Ctrl-C) — не е довършено.")
            results.extend(f"[{rest}] не е изпълнено — ходът е прекъснат от оператора."
                           for _p, rest, _t in actions[_i + 1:])
            raise
        results.append(out)
        if name == "ASK_USER" and ASK_USER_MARKER in out:
            asked = True
    return results


# Known names can be mixed case. Guesses about unknown names use the original
# uppercase convention. A Markdown link label is ordinary text.
_ATTEMPTED_TAG_RE = re.compile(
    r"\[(?P<name>[A-Z][A-Z_]{2,30})(?P<end>:|\](?!\())", re.IGNORECASE | re.ASCII)
# Не всяка дума в скоби е опит (одит 2026-10-22): верен финален отговор с
# `[ERROR]` / `[INFO]` (нива в лог), `[DONE]` или `os.environ[PATH]` получаваше
# „не намерих валиден tool таг“ — още едно платено обръщение и втори, различен
# отговор пред оператора (измерено: 2 обаждания вместо 1). Броят се: нашите
# имена (и в `код` — там не се изпълняват), близки до тях (READFILE, RUN_CMDS)
# и измислени с аргумент ([INSTALL: requests]) извън `код`.
_KNOWN_TAG_NAMES = frozenset(_SIMPLE_DISPATCH) | {
    "WRITE_FILE", "EDIT_FILE", "USE_SKILL", "BROWSER_READ", "REPO_MAP", "TASK_LIST",
    "END_WRITE", "END_WRITE_FILE", "END_EDIT", "END_EDIT_FILE", "END_USE_SKILL"}


_FIRST_TAG_RE = re.compile(r"\[([A-Z_]{3,}):\s*([^\]\n]{0,200})", re.IGNORECASE | re.ASCII)


def first_tool_tag(text: str) -> tuple[str, str] | None:
    """(ИМЕ, аргумент) на първия наш таг — за „започна“ на екрана. Само нашите
    имена: `[List_Dir: .]` тръгваше без знак към телефона (2026-12-22)."""
    for m in _FIRST_TAG_RE.finditer(text):
        if m[1].upper() in _KNOWN_TAG_NAMES:
            return m[1].upper(), m[2]
    for _s, _e, name, args in text_tool_calls(text):
        return name, str(next(iter(args.values()), ""))[:200]
    return None


def _near_known_tag(name: str) -> bool:
    # До 1 поправка за кратките имена: с 2 `[API]` беше „близко“ до MCP.
    def limit(k: str) -> int:
        return 1 if min(len(name), len(k)) < 7 else 2
    return any(_edit_distance(name, k, limit(k)) <= limit(k) for k in _KNOWN_TAG_NAMES)


# Редакция в чужд формат или `RUN_CMD(ls)` на свой ред: не се изпълнява (не е ясно
# пример ли е), но ходът свършваше тихо, сякаш е отговор (проба 2026-12-30).
_FOREIGN_FORMAT_RE = re.compile(
    r"^[ \t]*(?:<{5,9} ?SEARCH[ \t]*\r?$|\*\*\* Begin Patch[ \t]*\r?$|<(?:write_to_file|replace_in_file)>|"
    r"<(?:{0})>[ \t]*(?:\r?\n[ \t]*)?<\w+>|"
    r"Action: ?(?:{0})\b|(?:{0})\(.*\)[ \t]*\r?$|"
    # `RUN_CMD: ls` — само на последния ред: списък на инструментите е отговор.
    r"(?:{0}): ?\S.*\s*\Z)".replace("{0}", "READ_FILE|WRITE_FILE|EDIT_FILE|RUN_CMD|LIST_DIR|SEARCH_CODE"),
    re.MULTILINE)


def looks_like_attempted_tool_tag(response_text: str) -> bool:
    """True ако текстът съдържа нещо, което прилича на tool tag, но нито един
    истински таг не е разпознат от parse_and_execute_tools за него."""
    if not response_text:
        return False
    response_text = blank_thinking(response_text)
    # `<invoke name="…">`, останал след _normalize_xml_tool_calls, също е опит
    # за инструмент — иначе ходът свършваше тихо (2026-10-12, виж горе).
    if "<invoke name=" in response_text or "<tool_call>" in response_text \
            or "<function=" in response_text or ends_with_fenced_call(response_text):
        return True
    if _FOREIGN_FORMAT_RE.search(response_text):
        return True
    quoted = _quoted_spans(response_text, [])
    for m in _ATTEMPTED_TAG_RE.finditer(response_text):
        if m.start() and (response_text[m.start() - 1].isalnum() or response_text[m.start() - 1] in "_]"):
            continue  # Subscript, such as data[start:end].
        name = m["name"]
        if name.upper() in _KNOWN_TAG_NAMES:
            return True
        if not name.isupper() or any(s <= m.start() < e for s, e in quoted):
            continue
        if m.group("end") == ":" or _near_known_tag(name):
            return True
    return False


def _without_quotes(text: str) -> str:
    """Текстът без таговете в `код` и ограда — те не са извиквания."""
    cuts = [0, *(p for span in _quoted_spans(text, []) for p in span), len(text)]
    return "".join(text[a:b] for a, b in zip(cuts[::2], cuts[1::2]))


def unfinished_block(response_text: str) -> str:
    """WRITE_FILE/EDIT_FILE, отворен и незатворен в отговора; иначе празно."""
    return open_block_tag(_without_quotes(_slash_closed(blank_thinking(response_text or ""))))


def malformed_tag_note(response_text: str) -> str:
    """Системната бележка към модела, когато looks_like_attempted_tool_tag е True.

    Незатворен WRITE_FILE/EDIT_FILE (одит 2026-10-22) почти винаги е отрязан на
    изходния таван: „грешен синтаксис“ караше модела да пише същия голям файл
    пак и ходът свършваше без файл. Подсказката е като при native пътя
    (dispatch_tool_call, „Аргументите са отрязани“)."""
    text = response_text or ""
    # Таг, само споменат в `код` (ревю 2026-10-22): „създадох го с
    # `[WRITE_FILE: app.py]`“ не е отрязан запис — „раздели записа“ пращаше
    # модела да пише файла пак. Цитатите се махат, преди да се търси блокът.
    unquoted = _without_quotes(text)
    block = open_block_tag(unquoted)
    if block:
        end = "[END_WRITE]" if block == "WRITE_FILE" else "[END_EDIT]"
        # Само отварящият таг, без нито ред след него (жив qwen3:4b, 2026-12-31):
        # „отрязан е, раздели го“ го караше да прати същия празен таг пак.
        bare = re.search(rf"\[{block}:[ \t]*([^\]\n]+)\]\s*\Z", unquoted, re.IGNORECASE)
        if bare:        # и при EDIT_FILE: празният таг дойде два пъти поред (2027-01-01)
            return (f"[Система]: Файлът НЕ е записан — след тага няма съдържание. Прати всичко в един отговор:\n"
                    f"[WRITE_FILE: {bare[1].strip()}]\n(тук цялото съдържание на файла)\n[END_WRITE]")
        return (f"[Система]: Блокът [{block}: …] няма затварящ {end} — нищо не е "
                "изпълнено. Най-често отговорът е отрязан на изходния таван на модела "
                "(твърде голям файл). Раздели записа: по-малки файлове или WRITE_FILE с "
                "началото и EDIT_FILE за останалото — не пиши същия голям блок пак.")
    if _FOREIGN_FORMAT_RE.search(text) and not _ATTEMPTED_TAG_RE.search(text):
        return ("[Система]: Това не е формат, който се изпълнява — нищо не е променено. Команда: "
                "[RUN_CMD: ls]. Нов файл: [WRITE_FILE: път], съдържанието, [END_WRITE]. Редакция:\n"
                f"[EDIT_FILE: път]\nстарият текст\n{_EDIT_SEPARATOR}\nновият текст\n{_END_EDIT}\n"
                "Без ``` около тях. Ако беше само пример за потребителя, повтори отговора.")
    if ops := _invented_file_ops(text, []):
        return "[Система]: " + " ".join(dict.fromkeys(_file_op_hint(m[1]) for m in ops))
    unknown = unknown_tool_names(unquoted)
    if unknown:
        return (f"[Система]: Няма инструмент {', '.join(f'`{n}`' for n in unknown[:3])} — нищо не е "
                "изпълнено. Наличните са: " + ", ".join(t["function"]["name"] for t in FULL_TOOLS) + ".")
    return ("[Система]: В последния отговор не намерих валиден tool таг, но той изглежда "
            "като опит за такъв. Ако си искал да викнеш инструмент — използвай точния "
            "синтаксис [TAG: аргумент] (или [WRITE_FILE: път]...[END_WRITE] за файлове) "
            "без ` или ``` около него: таг в `код` или в ``` ограда е само текст и не се "
            "изпълнява. Ако вече си приключил — дай кратък финален отговор БЕЗ скоби във "
            "формат на таг.")


# ─────────────────────────────────────────────────────────────────────────────
# Native tool-calling dispatch
# ─────────────────────────────────────────────────────────────────────────────
# Същите _tool_* имплементации като регекс-таговете по-горе, но извикани със
# структурирани args (от истински OpenAI tool_calls JSON) вместо от парснат
# текст — за модели, потвърдени да поддържат native function-calling
# (config.yaml supports_tools). Двата пътя никога не се разминават в
# ПОВЕДЕНИЕ, само в това как аргументите стигат до тях.

def dispatch_tool_call(name: str, arguments) -> str:
    """Изпълнява един native tool_call. Никога не хвърля — грешка връща като низ,
    така че цикълът може да я подаде обратно на модела и той да опита пак.

    `arguments` приема и dict, и суровия JSON низ, който OpenAI API-то реално
    връща — всички текущи callers правят json.loads() сами, но подаването на
    низ иначе гърми с неясното "'str' object has no attribute 'get'"."""
    if isinstance(arguments, str):
        try:
            # apply_patch при OpenAI е със свободен текст, не с JSON.
            arguments = ({"patch": arguments} if name == "EDIT_FILE" and looks_like_patch(arguments)
                         else load_tool_arguments(arguments))
        except (ValueError, TypeError) as e:
            msg = f"[{name}] Невалидни аргументи (не са валиден JSON): {arguments[:200]}"
            # JSON, свършил посред низ/обект, е отрязан на изходния таван
            # (ревю 2026-10-11): Brain го връща, щом го отреже всеки модел, и
            # без тази подсказка моделът пращаше същия голям запис пак.
            if isinstance(e, json.JSONDecodeError) and (
                    e.msg.startswith("Unterminated string") or e.pos >= len(arguments.rstrip())):
                msg += ("\nАргументите са отрязани — по-дълги са от изходния таван на "
                        "модела. Раздели записа: по-малки файлове или WRITE_FILE с "
                        "началото и EDIT_FILE за останалото.")
            return msg
    if not isinstance(arguments, dict):
        arguments = {}
    if name == "EDIT_FILE" and "edits" in arguments:
        edits = edit_list(arguments)
        if edits:
            return _edit_in_turn([("EDIT_FILE", e) for e in edits], whole_lines=False)
    patched = _patch_argument(name, arguments)
    if patched:
        return _apply_patch(*patched)
    arguments, missing = fix_arguments(name, arguments)
    if name == "READ_FILE" and not arguments.get("offset"):
        lines = _line_suffix(str(arguments.get("path") or ""))
        if lines:
            arguments["path"], arguments["offset"] = lines[:2]
            if lines[2]:
                arguments["limit"] = lines[2]
    if missing:
        got = ", ".join(f"`{k}`" for k in arguments) or "нищо"
        return f"[{name}] ❌ Липсва задължителен аргумент `{missing}` (получих: {got}) — нищо не е изпълнено."
    blocked = _before_tool(name, arguments)
    if blocked:
        return blocked
    return _after_tool(name, arguments, _dispatch(name, arguments))


_PATCH_KEYS = ("patch", "input", "diff", "edit", "content", "new", "patch_text")
_PATCH_COMMAND_RE = re.compile(r"\s*apply_patch\b[^\n]*\n(?P<patch>\s*\*\*\* Begin Patch.*?\*\*\* End Patch)[^\n]*(?:\n\s*\w*\s*)?",
                               re.DOTALL)


def _patch_argument(name: str, args: dict) -> tuple[str, str] | None:
    """(пач, път) от apply_patch/EDIT_FILE с diff, или от `apply_patch <<'EOF'` в
    RUN_CMD — такава програма няма, моделите на OpenAI я помнят от Codex."""
    if name == "RUN_CMD":
        command = args.get("command")
        if isinstance(command, list) and len(command) == 2 and command[0] == "apply_patch":
            return (command[1], "") if looks_like_patch(command[1]) else None
        m = _PATCH_COMMAND_RE.fullmatch(command) if isinstance(command, str) else None
        return (m["patch"], "") if m else None
    if name != "EDIT_FILE" or any(k in args for k in ("old", *ARGUMENT_ALIASES["old"])):
        return None
    text = next((args[k] for k in _PATCH_KEYS if looks_like_patch(args.get(k))), None)
    if text is None:
        return None
    path = next((args[k] for k in ("path", *ARGUMENT_ALIASES["path"]) if args.get(k)), "")
    return text, clean_path(str(path))


def _apply_patch(text: str, path: str = "") -> str:
    try:
        calls = patch_calls(text, path)
    except PatchError as e:
        return f"[EDIT_FILE{': ' + path if path else ''}] ❌ Пачът не е приложен: {e} Нищо не е променено."
    return _edit_in_turn(calls)


def _patch_misfit(name: str, args: dict, path: Path) -> str:
    """Пачът е от цели редове: `foo` не бива да намери края на `xfoo`, а нов
    файл — да замести съществуващ."""
    if args.pop("new_file", False) and path.exists():
        return f"[WRITE_FILE: {path}] ❌ Файлът вече съществува, а пачът го добавя като нов — не е променен."
    if name == "EDIT_FILE" and path.is_file():
        try:
            text = read_text_any(path).replace("\r\n", "\n")
        except (OSError, ValueError):
            return ""
        old = str(args.get("old", ""))
        at = text.find(old)
        if at > 0 and text.count(old) == 1 and text[at - 1] != "\n":
            return (f"[EDIT_FILE: {path}] ❌ Редовете от пача ги няма като цели редове във файла. "
                    "Прочети го с READ_FILE и прати точните.")
    return ""


def _edit_in_turn(calls: list[tuple[str, dict]], whole_lines: bool = True) -> str:
    """Няколко редакции в едно извикване (MultiEdit, пач) — всяка през същите
    проверки. Спира на първия отказ и той е НАЙ-ОТГОРЕ: иначе ✓ на първата
    редакция скриваше, че другите не са станали."""
    done: list[str] = []
    for i, (name, args) in enumerate(calls, 1):
        path = _resolve_noted(str(args.get("path", "")), redirect=False)[0]
        stamp = _bytes_of(path)
        out = (_patch_misfit(name, args, path) if whole_lines else "") or dispatch_tool_call(name, args)
        if _bytes_of(path) == stamp:
            if len(calls) == 1:
                return out
            note = f"\nТова е редакция {i} от {len(calls)}."
            if done:
                note += f" Предишните {len(done)} СА записани — не ги пращай пак."
            if i < len(calls):
                note += f" Следващите {len(calls) - i} не са опитани."
            return "\n\n".join([out + note, *done])
        done.append(out)
    return "\n\n".join(done)


def _bytes_of(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None    # FIFO виси вечно
    except (OSError, ValueError):
        return None


def _dispatch(name: str, arguments: dict) -> str:
    try:
        if name == "READ_FILE":
            return _tool_read_file(arguments.get("path", ""),
                                   arguments.get("offset"), arguments.get("limit"))
        if name == "WRITE_FILE":
            return _tool_write_file(arguments.get("path", ""), arguments.get("content", ""),
                                    str(arguments.get("exact", "")).strip().lower()
                                    in ("true", "1", "yes"))
        if name == "EDIT_FILE":
            return _tool_edit_file(arguments.get("path", ""),
                                   arguments.get("old", ""),
                                   arguments.get("new", ""),
                                   # „false“ като низ е истина в Python: заменяше
                                   # всички съвпадения вместо отказ (одит 2026-10-09)
                                   str(arguments.get("replace_all", "")).strip().lower()
                                   in ("true", "1", "yes"))
        if name == "SEARCH_CODE":
            return _tool_search_code(arguments.get("pattern", ""),
                                     arguments.get("path", "") or "",
                                     arguments.get("glob", "") or "")
        if name == "REPO_MAP":
            return _tool_repo_map(arguments.get("path", "") or "")
        if name == "GLOB":
            pattern = arguments.get("pattern", "")
            path = arguments.get("path", "") or ""
            return _tool_glob(f"{pattern} | {path}" if path else pattern)
        if name == "RUN_CMD":
            # „false“ като низ е истина в Python — фонът само при изрично да (одит 2026-10-08)
            if str(arguments.get("background", "")).strip().lower() in ("true", "1", "yes"):
                return _tool_run_bg(arguments.get("command", ""))
            return _tool_run_cmd(arguments.get("command", ""))
        if name == "EXPLORE":
            return _tool_explore(str(arguments.get("question", "") or ""))
        if name == "AGENT":
            return _tool_agent(str(arguments.get("agent", "") or ""),
                               str(arguments.get("task", "") or ""))
        if name == "TODO_WRITE":
            # Без "todos" — отказ, не празен списък (проба 2026-10-12: липсващ
            # ключ мълчаливо изтриваше задачите). Друго име — само ако е списък.
            todo_list = arguments.get("todos")
            for alias in ("tasks", "items"):
                if todo_list is None and isinstance(arguments.get(alias), list):
                    todo_list = arguments[alias]
            return _todos().write(todo_list, native=True)
        if name == "WEB_FETCH":
            return _tool_web_fetch(str(arguments.get("url", "") or ""))
        if name.startswith("mcp__"):
            return _mcp().call(name, arguments)
        if name == "BG_OUTPUT":
            return _background().output(str(arguments.get("id", "") or ""))
        if name == "BG_KILL":
            return _background().kill(str(arguments.get("id", "") or ""))
        if name == "ASK_USER":
            return _tool_ask_user(arguments.get("question", ""),
                                  arguments.get("options"))
        if name == "WEB_SEARCH":
            return _tool_web_search(arguments.get("query", ""))
        if name == "RESEARCH":
            return _tool_research(arguments.get("question", ""))
        if name == "LIST_DIR":
            return _tool_list_dir(arguments.get("path", ""))
        if name == "VIEW_IMAGE":
            return _tool_view_image(str(arguments.get("path", "") or ""))
        if name == "USE_SKILL":
            return _tool_use_skill(arguments.get("name_or_query", ""), arguments.get("driver_code", "") or "")
        if name == "DELEGATE":
            return _tool_delegate(arguments.get("goal", ""))
        if name == "BROWSE":
            return _tool_browse(arguments.get("url", ""))
        if name == "BROWSER_READ":
            return _tool_browser_read()
        if name == "BROWSER_CLICK":
            return _tool_browser_click(arguments.get("index_or_text", ""))
        if name == "BROWSER_TYPE":
            idx = arguments.get("index_or_text", "")
            text = arguments.get("text", "")
            return _tool_browser_type(f"{idx} | {text}")
        # Памет за работата — структурираните аргументи тук са по-надеждни от
        # "|"-разделения текстов формат, затова викаме workspace_memory директно.
        if name in ("REMEMBER", "TASK_ADD", "TASK_UPDATE", "TASK_LIST"):
            from genesis_agent import workspace_memory as wm
            if name == "REMEMBER":
                kind = str(arguments.get("kind", "decision")).lower()
                if kind.startswith(("pref", "предпочит")):
                    value = str(arguments.get("value", "") or "")
                    # Схемата иска само kind и value, а празна тема се
                    # отказваше: моделът, спазил схемата, губеше извикването
                    # (одит 2026-10-22). Темата — първите думи на стойността.
                    topic = str(arguments.get("topic", "") or "").strip() \
                        or " ".join(value.split()[:8])[:60]
                    return wm.set_preference(topic, value)
                return wm.add_decision(arguments.get("value", "") or arguments.get("topic", ""),
                                       arguments.get("why", ""))
            if name == "TASK_ADD":
                return wm.add_thread(arguments.get("title", ""),
                                     arguments.get("next_step", ""))
            if name == "TASK_UPDATE":
                return wm.update_thread(arguments.get("id", ""),
                                        arguments.get("status", ""),
                                        arguments.get("next_step", ""))
            return _tool_task_list(arguments.get("status", "open"))
        return (f"[{name}] Непознат tool. Наличните са: "
                + ", ".join(t["function"]["name"] for t in FULL_TOOLS) + ".")
    except Exception as e:
        log.debug("инструментът %s гръмна", name, exc_info=True)
        return f"[{name}] Грешка при изпълнение: {e}"


# ─────────────────────────────────────────────────────────────────────────────
# Self-check
# ─────────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    set_workspace(_PROJECT_ROOT)
    demo = (
        "Ще прочета README и ще пусна команда.\n"
        "[READ_FILE: README.md]\n"
        "[RUN_CMD: echo мост-работи && python3 -c 'print(2**10)']\n"
        "[LIST_DIR: genesis_agent]\n"
        "[WRITE_FILE: .sandbox_run/bridge_selftest.txt]здравей от моста[END_WRITE]\n"
        "[RUN_CMD: rm -rf /]\n"  # трябва да е BLOCKED
    )
    for i, out in enumerate(parse_and_execute_tools(demo), 1):
        print(f"\n─── тул {i} ─────────────────────────────")
        print(out[:400])
