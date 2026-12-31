"""
genesis_agent.agent_core — споделеното ядро зад ВСЕКИ пълноценен фронтенд (design note, 2026-07-27): терминал, GTK чат, и новия Jarvis гласов агент.

Извадено от genesis_agent/gui/genesis_gui.py (по-рано дефинирано САМО там) при строежа на
Jarvis фронтенда — иначе гласовото приложение трябваше да копира ~150 реда
tool-loop логика буквално, точно дублирането, което проектът изрично избягва
("не дублирай логика, фронтендите делят едно ядро" — виж genesis_gui.py
header comment). Сега GTK чатът И Jarvis викат СЪЩИЯ `run_tool_loop`.

Нула GTK/аудио зависимости тук — чист Python + genesis_agent ядрото, за да може
Jarvis да го internal-но ползва без да тегли GTK, и обратно.
"""
from __future__ import annotations

import json
import logging
import os
import re
import traceback
from collections import deque
from collections.abc import Callable
from datetime import date
from pathlib import Path

from genesis_agent.config import TOOL_ROUND_CAP
from genesis_agent.tool_schemas import load_tool_arguments

log = logging.getLogger("genesis.agent_core")

PROJECT_ROOT = Path(__file__).resolve().parent.parent

MIN_SIZE_B = 32          # само модели ≥32B за интерактивен чат (като терминала)
COMPACT_THRESHOLD = 16
COMPACT_KEEP_RECENT = 10
# Твърдият таван на живата история. Компресията (compact_chat_history) е
# ПРЕВАНТИВНА и обикновено се задейства далеч преди него — това е последната
# преграда, не основният механизъм.
# 200, не 30 (2026-10-11): deque(maxlen=30) изхвърляше по едно съобщение
# отпред на всеки рунд след ~14-ия — префиксът към модел с кеш се сменяше
# всеки път. Безплатните модели пак получават най-много 30 (budget.request_window).
HISTORY_MAXLEN = 200


def restored_history(saved: list[dict], system_prompt: str,
                     maxlen: int = HISTORY_MAXLEN, image_store: Path | None = None) -> deque:
    """Заредена от диска сесия → живата `messages` структура на фронтенда.

    Съществува, защото `deque(maxlen=N)` изхвърля от ПРЕДНИЯ край (bug fix,
    2026-08-12). Наивното `deque([system_msg] + saved, maxlen=30)` изглежда
    правилно и работи за къси сесии, но при 30+ запазени реплики изхвърля
    точно системното съобщение, което току-що е сложено отпред — а с него
    env_facts и брифинга за работата, тоест моделът тихо остава без
    инструкции за целия остатък от сесията. Освен това
    Brain.compact_chat_history проверява `messages[0]["role"] == "system"` и
    иначе спира да компресира изобщо, така че историята после расте
    несъкратена до твърдия таван.

    Системният промпт се подава отделно (а не се чете от файла) нарочно:
    той носи СВЕЖИ env_facts/брифинг за текущата сесия, не онези отпреди
    седмица.
    """
    # Резюмето от компресията е system съобщение, но е ПАМЕТТА на разговора, не
    # старият промпт — пази се (одит 2026-10-07: всяка сесия над 16 съобщения е
    # компресирана, и възстановяването ѝ губеше целия по-ранен контекст).
    # Старият системен промпт е само първото съобщение. Другите system съобщения
    # (`[Резултат]` от текстовите тагове, бележки на пазачите) са част от
    # разговора — махаха се и `/history`, `genesis -c` губеха прочетеното и
    # изпълненото (одит 2026-10-09).
    rest = saved[1:] if saved and saved[0].get("role") == "system" else list(saved)
    summaries = [m for m in rest if m.get("role") == "system"
                 and str(m.get("content", "")).startswith("## Резюме на по-ранния разговор")][-1:]
    body = [m for m in rest if not any(m is x for x in summaries)]
    tail = body[-(maxlen - 1 - len(summaries)):]
    while tail and tail[0].get("role") == "tool":
        tail = tail[1:]       # резултат без извикването си е невалидна история
    # Картинките са записани като препратки (vision.for_disk, 2026-10-15) —
    # обратно в картинки; изтритата става бележка, разговорът пак се зарежда.
    from genesis_agent import vision
    tail = vision.from_disk(tail, image_store)
    return deque([{"role": "system", "content": system_prompt}, *summaries, *tail], maxlen=maxlen)


def bounded_history(messages, maxlen: int | None) -> deque:
    """Живата история обратно под тавана си — след хода, не по време на него.

    По време на хода историята е без таван (run_turn, run_tool_loop): deque с
    maxlen изхвърляше отпред посред задачата — първо системния промпт, после
    самата заявка на оператора. Измерено 2026-09-30: в 13 от 210 bench
    разговора ollama оттам нататък отговаряше празно за 0.3 s (без нито едно
    user съобщение той само „зарежда“ модела — done_reason=load, prompt=0),
    всичко отиваше на 8× по-бавния NVIDIA, а той работеше без задачата.
    Тук: системният промпт остава, после най-новото; без tool резултат,
    чието извикване е отрязано."""
    msgs = list(messages)
    if not maxlen or len(msgs) <= maxlen:
        return deque(msgs, maxlen=maxlen)
    head = msgs[:1] if msgs[0].get("role") == "system" else []
    tail = msgs[len(head):][-(maxlen - len(head)):]
    while tail and tail[0].get("role") == "tool":
        tail = tail[1:]
    return deque(head + tail, maxlen=maxlen)


def env_facts(workspace: str = "") -> str:
    """Реалните пътища на машината, инжектирани в системния промпт (design note, 2026-07-27).

    Открито при жив тест: помолен да сложи файл "на десктопа", моделът писа в
    измислена sandbox директория, която НЕ СЪЩЕСТВУВА. Нямаше откъде да
    знае home директорията на потребителя, затова я измисли (думата "sandbox" е
    навсякъде в промпта, вероятно оттам). Записът беше отказан, файлът се озова
    в repo-то вместо на десктопа.

    Това не е нещо, което моделът бива да отгатва или да пита за него — то е
    фиксиран факт за машината, който струва ~60 токена. Пътищата за папките се
    четат от XDG (user-dirs.dirs), защото на локализирана система "Desktop"
    може да е "Работен плот" — жестоко закованото `~/Desktop` би било грешно.
    """
    # Path.home() ignores $HOME on Windows (it reads USERPROFILE instead), so
    # an explicit HOME override — the standard way to redirect a program's
    # home directory, including in this project's own tests — silently had
    # no effect there. Respect HOME when set, on every platform.
    home = Path(os.environ["HOME"]) if os.environ.get("HOME") else Path.home()
    dirs = {"DESKTOP": home / "Desktop", "DOWNLOAD": home / "Downloads",
            "DOCUMENTS": home / "Documents", "PICTURES": home / "Pictures",
            "MUSIC": home / "Music", "VIDEOS": home / "Videos"}
    try:
        cfg = home / ".config" / "user-dirs.dirs"
        for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r'\s*XDG_(\w+)_DIR\s*=\s*"(.+)"\s*$', line)
            if m and m.group(1) in dirs:
                dirs[m.group(1)] = Path(m.group(2).replace("$HOME", str(home)))
    except OSError:
        pass  # без XDG конфигурация остават разумните подразбирания

    # USERNAME преди USER: на Windows `USER` не е зададен, така че този ред
    # казваше буквално "(потребител: unknown)" на всяка сесия там — точно вида
    # факт, който функцията съществува да НЕ оставя на модела да отгатва.
    user = os.environ.get("USER") or os.environ.get("USERNAME") or home.name or "unknown"
    # Датата също е факт, не догадка: на живо моделът кръсти архив
    # `...-20260812.zip` на 2026-09-23. Системните промптове се сглобяват в
    # началото на сесия, така че денят не се сменя под краката на кеша.
    lines = [f"- Днес: {date.today().isoformat()}",
             f"- Домашна директория: {home}   (потребител: {user})"]
    for label, key in (("Десктоп", "DESKTOP"), ("Изтегляния", "DOWNLOAD"),
                       ("Документи", "DOCUMENTS"), ("Снимки", "PICTURES")):
        p = dirs[key]
        lines.append(f"- {label}: {p}" + ("" if p.is_dir() else "   (НЕ съществува)"))
    if workspace:
        lines.append(f"- Работна директория (относителните пътища са спрямо нея): {workspace}")
    return ("## СРЕДАТА (реални пътища на тази машина — НЕ ги отгатвай)\n"
            + "\n".join(lines)
            + "\nАко ти трябва път извън изброените, провери с LIST_DIR преди да пишеш в него.")


class Core:
    """Зарежда конфигурация + мозък + памет. Мек внос: липсваща зависимост
    връща error вместо traceback в невидим терминал/systemd лог."""

    def __init__(self) -> None:
        self.ok = False
        self.error = ""
        self.system_prompt = ""
        self.briefing = ""
        self.tools = None
        self.provider = ""
        self.model = ""
        self.pin_model: tuple[str, str] | None = None
        # Изричен офлайн режим (LocalModePicker в GUI-то) — None = обичайният
        # облак-пръв ред; иначе Ollama tag, форсиран през genesis_agent.brain.set_local_only
        # (споделено с терминала, виж /local_model_max и /local_model_normal там).
        self.local_only_model: str | None = None
        try:
            import yaml

            from genesis_agent.paths import CONFIG_PATH as cfg_path
            cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
            self.cfg = cfg

            for envf in cfg.get("env_files", []):
                self._load_env(Path(envf).expanduser())

            import sys
            if str(PROJECT_ROOT) not in sys.path:
                sys.path.insert(0, str(PROJECT_ROOT))
            import genesis_skills

            self.skills = genesis_skills
            workspace = cfg.get("workspace", {}).get("path") or str(PROJECT_ROOT)
            genesis_skills.set_workspace(workspace)
            self.workspace = workspace

            from genesis_agent.tool_schemas import FULL_TOOLS, fit_system_prompt

            self.tools = FULL_TOOLS
            self.system_prompt = fit_system_prompt(cfg.get(
                "system_prompt", "You are Genesis, an autonomous AI coding agent."
            ))
            self.system_prompt += "\n\n" + env_facts(workspace)
            try:
                from genesis_agent.project_instructions import prompt_section
                instructions = prompt_section(workspace)
                if instructions:
                    self.system_prompt += "\n\n" + instructions
            except Exception:
                log.debug("инструкциите на проекта не се добавиха към промпта", exc_info=True)
            self.provider = cfg.get("models", {}).get("default_provider", "")
            self.model = ""

            try:
                from genesis_agent import workspace_memory as wm

                self.wm = wm
                self.briefing = wm.briefing() or ""
                if self.briefing:
                    self.system_prompt += (
                        "\n\n## СЪСТОЯНИЕ НА РАБОТАТА (от предишни сесии)\n" + self.briefing
                    )
            except Exception:
                log.debug("workspace_memory не се зареди", exc_info=True)
                self.wm = None  # type: ignore[assignment]

            # Знаниев граф (GraphRAG-style, design note 2026-07-29) — допълва
            # briefing-а, не го заменя: threads/decisions отговарят "какво
            # предстои", графът отговаря "какво с какво е свързано и в какво
            # състояние е". Same fail-open convention, отделен try — провал
            # тук не бива да маха работещия briefing по-горе.
            try:
                from genesis_agent import knowledge_graph as kgraph

                graph_text = kgraph.graph_briefing(workspace=str(workspace))
                if graph_text:
                    self.system_prompt += (
                        "\n\n## ЗНАНИЕВ ГРАФ (entities/relations/states)\n" + graph_text
                    )
            except Exception:
                log.debug("знаниевият граф не се добави към промпта", exc_info=True)

            try:
                from genesis_agent import conversation_memory as cm

                self.conv_mem = cm
            except Exception:
                log.debug("conversation_memory не се внася", exc_info=True)
                self.conv_mem = None  # type: ignore[assignment]

            self.ok = True
        except Exception:  # noqa: BLE001 — следата се пази цяла в self.error
            self.error = traceback.format_exc()

    @staticmethod
    def _load_env(path: Path) -> None:
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                line = line.removeprefix("export ")
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip("'\"")
                if k and k not in os.environ:
                    os.environ[k] = v
        except OSError:
            pass

    def remember(self, role: str, content: str) -> None:
        if not self.conv_mem or not content:
            return
        try:
            self.conv_mem.add_message(role, content)
        except Exception:
            log.debug("съобщението не се записа в паметта на разговора", exc_info=True)

    def complete(self, messages: list) -> tuple:
        """Едно обръщение към мозъка. Връща (text, tool_calls, provider, model)."""
        from genesis_agent.brain import Brain, set_local_only

        set_local_only(self.local_only_model)
        brain = Brain(min_size_b=MIN_SIZE_B, pin_model=self.pin_model)
        reply = brain.complete(list(messages), tools=self.tools)
        cur = brain.current or {}
        return (
            reply.raw_text or "",
            getattr(reply, "tool_calls", None),
            cur.get("provider", ""),
            cur.get("model", ""),
        )

def _diff_for_write(skills, args: dict) -> str | None:
    """Unified diff за предстоящ WRITE_FILE (design note, 2026-07-28) — четем
    СТАРОТО съдържание ПРЕДИ dispatch_tool_call презапише файла, за да могат
    фронтендите да покажат какво реално се променя, вместо голия
    "✓ записани N символа" статус, който `_tool_write_file` връща на модела.
    Използва `skills._resolve()` (същата path-логика като реалния запис,
    вкл. workspace-relative разрешаване) — да няма разминаване между това
    какво показваме и какво реално се пише. Best-effort: никога не хвърля,
    UI преглед не бива да чупи истинския tool loop."""
    path = args.get("path")
    new_content = args.get("content")
    if not path or new_content is None:
        return None
    try:
        import difflib

        from genesis_agent.code_edit import decode_text, displayable

        target = skills._resolve(path)
        # Старият файл се чете като в READ_FILE (ревю 2026-10-11): с utf-8 +
        # replace cp1251 файл показваше всеки кирилски ред за променен
        # („-�������“ / „+Здравей“), а на диска се сменя един ред.
        # BOM-ът остава, както в READ_FILE, а на новото съдържание се слага,
        # както го прави самият запис: махнат само от старото, всеки преглед
        # на BOM файл показваше ред 1 за променен (ревю 2026-10-11, трета вълна).
        old_content = ""
        if target.is_file():
            old_content = (displayable(decode_text(target.read_bytes())[0])
                           .replace("\r\n", "\n"))
            # exact=true пише без BOM (2026-10-11) — прегледът показва махането.
            exact = str(args.get("exact", "")).strip().lower() in ("true", "1", "yes")
            if (old_content.startswith("\ufeff") and not new_content.startswith("\ufeff")
                    and not exact):
                new_content = "\ufeff" + new_content
        if old_content == new_content:
            return None
        diff = difflib.unified_diff(
            old_content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{path}", tofile=f"b/{path}",
        )
        return "".join(diff) or None
    except Exception:
        log.debug("diff-ът не се изчисли", exc_info=True)
        return None


def _is_question(result: str) -> bool:
    """Разпознава резултат от ASK_USER. Маркерът се внася лениво, за да остане
    agent_core вносим и когато мостът genesis_skills липсва (тестове)."""
    try:
        from genesis_skills import ASK_USER_MARKER
    except Exception:
        log.debug("genesis_skills не се внася — маркерът по подразбиране", exc_info=True)
        ASK_USER_MARKER = "__GENESIS_ASK_USER__"
    return bool(result) and ASK_USER_MARKER in result


def _clean_question(result: str) -> str:
    """Маха вътрешния маркер, преди въпросът да се покаже/изговори."""
    try:
        from genesis_skills import ASK_USER_MARKER
    except Exception:
        log.debug("genesis_skills не се внася — маркерът по подразбиране", exc_info=True)
        ASK_USER_MARKER = "__GENESIS_ASK_USER__"
    return result.replace(ASK_USER_MARKER, "").strip()


# Универсален BG превод на текста, който потребителят РЕАЛНО чете (design
# note, 2026-08-11): без значение дали английският идва от самия модел
# (coding модели са по-силни на английски, виж config.yaml supports_tools
# филтъра) или е ехо от нещо, което вече е било на английски по-рано в
# разговора — крайният текст пред потребителя винаги минава през тази
# проверка. Историята, изпращана обратно към модела (messages/core.remember),
# НЕ се пипа — само това, което вижда човекът.
_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")
_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)


def _looks_like_english(text: str) -> bool:
    """Евтина евристика (regex, без LLM повикване) — превод се задейства
    само когато реално има смисъл. Ако вече има кирилица някъде извън код
    блоковете, приемаме текста за (поне частично) български и не пипаме —
    по-добре пропуснат превод, отколкото развален двуезичен текст."""
    if not text:
        return False
    stripped = _CODE_FENCE_RE.sub(" ", text)  # код е винаги латиница, не броим
    if _CYRILLIC_RE.search(stripped):
        return False
    return len(re.findall(r"[a-zA-Z]", stripped)) >= 20


def _to_user_text(text: str) -> str:
    """Превежда `text` на български за показване, ако е предимно английски.
    Никога не хвърля — при провал (преводачът недостъпен, модел не е
    инсталиран и т.н.) връща оригинала непроменен, fail-open като навсякъде
    другаде в проекта."""
    if not _looks_like_english(text):
        return text
    try:
        from genesis_agent.translator import translate_en_to_bg
        return translate_en_to_bg(text)
    except Exception:
        log.debug("преводът към български се провали — оригиналът", exc_info=True)
        return text


def _translate_last_user_message_to_en(messages: list) -> None:
    """Обратната посока: превежда ПОСЛЕДНОТО user съобщение на английски
    ПРЕДИ да стигне до модела (design note, 2026-08-11) — coding моделите са
    по-силни на английски (виж translator.py). Мутира messages[-1] на място;
    не добавя ново съобщение. Потребителят пак е писал на български в
    терминала/чата — echo-то е на фронтенда, отделно от това, което се праща
    към модела. Никога не пипа user съобщение, което вече не съдържа
    кирилица (вече английски, или код/числа) — по-добре пропуснат превод,
    отколкото развален изпратен towards модела текст. Fail-open."""
    if not messages:
        return
    last = messages[-1]
    if last.get("role") != "user":
        return
    content = last.get("content")
    if not isinstance(content, str) or not _CYRILLIC_RE.search(content):
        return
    try:
        from genesis_agent.translator import translate_bg_to_en
        last["content"] = translate_bg_to_en(content)
    except Exception:
        log.debug("преводът към английски се провали — оригиналът", exc_info=True)


def run_tool_loop(
    core: Core,
    messages: list,
    *,
    on_assistant: Callable[[str, str, str], None],
    on_tool_result: Callable[[str, str, str | None], None],
    on_status: Callable[[str], None] | None = None,
    round_cap: int = TOOL_ROUND_CAP,
) -> list | deque:
    """Пълният агентен цикъл: complete → (native tool_calls | текстови тагове)
    → изпълни → повтори, докато моделът спре да вика инструменти или се удари
    в тавана. После компресия (Brain.compact_chat_history) + auto_capture на
    предкомпресираната история — същата логика, която терминалът и GTK чатът
    вече ползват поотделно (сега само тук, веднъж).

    on_assistant(text, provider, model)  — извиква се на всеки текстов отговор.
    on_tool_result(name, result, extra)  — извиква се на всеки изпълнен tool.
        `extra` е `None` освен за WRITE_FILE през native tool-calling, където
        носи unified diff текст (design note, 2026-07-28) — фронтенди, които
        не го ползват (Jarvis — говори резултата, не показва diff), просто
        игнорират третия аргумент.
    on_status(text)                     — по избор, кратки статус съобщения.

    Хвърля само ако Core.complete() хвърли; извикващият решава как да покаже
    грешка (всеки фронтенд има собствен error-widget/глас).
    """
    from genesis_agent import claim_check
    from genesis_agent.budget import clip_for_context
    from genesis_agent.code_check import MismatchCheck, RunCheck
    from genesis_agent.page_check import FinalCheck
    from genesis_agent.repeat_guard import RepeatGuard

    _status = on_status or (lambda _s: None)
    limit = getattr(messages, "maxlen", None)
    if limit:
        messages = list(messages)  # без таван до края на хода — виж bounded_history
    rounds = 0
    # Таванът на рундовете ограничава цената на въртенето на място, но не го
    # разпознава — виж genesis_agent.repeat_guard за защо това стана по-скъпо,
    # откакто таванът е 25.
    guard = RepeatGuard()
    spinning = ""
    malformed_tag_retries = 0
    completion_claim_retries = 0
    promise_retries = 0
    # Какво РЕАЛНО е изпълнено в тази реплика — сверява се срещу това, което
    # моделът твърди накрая (claim_check). Само броячът на рундове не стига:
    # един `LIST_DIR` прави rounds=1 и с това "оправдава" твърдение за
    # инсталация, която никога не е текла.
    executed: list[tuple[str, str]] = []
    # Уеб страниците от хода — в браузър, когато моделът каже „готово“ (page_check).
    page_check = FinalCheck()
    # .py, записан и непуснат след последната промяна (code_check).
    # Заявката преди превода: буквалните думи от нея („ред ОБЩО“) се сверяват с кода.
    run_check = RunCheck(next((str(m.get("content") or "") for m in reversed(messages)
                               if m.get("role") == "user"), ""),
                         getattr(core.skills, "_WORKSPACE", None))
    # Разминаване в изхода на собствената проверка (code_check, 2026-11-05).
    mismatch = MismatchCheck()

    _translate_last_user_message_to_en(messages)
    text, tool_calls, prov, model = core.complete(messages)
    while True:
        if prov:
            _status(f"{prov} · {model}")
        if text.strip():
            on_assistant(_to_user_text(text), prov, model)
        msg: dict = {"role": "assistant", "content": text}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        messages.append(msg)
        core.remember("assistant", text or f"[повикани {len(tool_calls or [])} tool(-а)]")

        if tool_calls:
            _status("изпълнява инструменти…")
            asked = ""
            repeat_note = ""
            for tc in tool_calls:
                fn = tc.get("function", {}) or {}
                name = fn.get("name", "")
                try:
                    args = load_tool_arguments(fn.get("arguments"))
                except (json.JSONDecodeError, TypeError):
                    args = {}
                if asked:
                    # След ASK_USER нищо от същия рунд не тръгва, преди човекът
                    # да отговори — същото като терминала и текстовите тагове
                    # (bug fix, 2026-10-11). Измерено: [ASK_USER „Да трия ли?“,
                    # RUN_CMD rm -rf build] тук пускаше и командата. Заместителят
                    # пази двойката извикване/резултат цяла; on_tool_result не
                    # се вика — неизпълненото не е резултат (capability_report
                    # иначе би го броил за доказателство).
                    messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                     "name": name,
                                     "content": f"[{name}] не е изпълнено — чака "
                                                "отговора на оператора."})
                    continue
                diff = _diff_for_write(core.skills, args) if name == "WRITE_FILE" else None
                result = core.skills.dispatch_tool_call(name, args or fn.get("arguments") or {})
                page_check.observe(result)
                run_check.observe(result)
                mismatch.observe(result)
                entry = claim_check.counts_as_executed(
                    name, " ".join(str(v) for v in args.values()), result)
                if entry:
                    executed.append(entry)
                on_tool_result(name, result, diff)
                messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                 "name": name,
                                 "content": clip_for_context(result)})
                verdict = guard.observe(name, args, result)
                if verdict.stop:
                    spinning = verdict.note
                elif verdict.note:
                    repeat_note = verdict.note
                # Само ASK_USER пита: прочетен файл с маркера в него не е въпрос.
                if name == "ASK_USER" and _is_question(result):
                    asked = result
            if asked:
                # Агентът е попитал → цикълът СПИРА и контролът се връща на
                # човека. Без това ASK_USER би бил безсмислен: моделът пита и
                # веднага сам продължава да гадае, точно поведението, което
                # инструментът съществува да спре.
                on_assistant(_to_user_text(_clean_question(asked)), prov, model)
                _status("чака отговор")
                break
            if spinning:
                # Същият извик, същият резултат, трети пореден път — нищо ново
                # не може да дойде от още рундове. Спираме СЕГА и казваме защо,
                # вместо да догорим до тавана и да завършим с "достигнат таван".
                on_assistant(_to_user_text(spinning), prov, model)
                _status("спряно — въртене на място")
                break
            if repeat_note:
                messages.append({"role": "system", "content": repeat_note})
            rounds += 1
            if rounds >= round_cap:
                on_assistant(f"Достигнат таван от {round_cap} инструмент-рунда. "
                             "Продължи с ново съобщение.", "", "")
                break
            _status("анализира…")
            text, tool_calls, prov, model = core.complete(messages)
            continue

        # Текстови тагове — за модели без native tool-calling в тази ротация.
        results = core.skills.parse_and_execute_tools(text)
        for r in results:
            page_check.observe(r)
            run_check.observe(r)
            mismatch.observe(r)
        # Името на инструмента стои в самия резултат (`[RUN_CMD: ...]`).
        # Извличането живее в claim_check, за да не се дублира между
        # фронтендите — иначе промяна във формата ги обезоръжава наведнъж.
        executed.extend(claim_check.executed_from_text_results(results))
        if not results:
            # Празен резултат означава две различни неща и трябва да ги
            # различим: моделът реално приключи, ИЛИ моделът се опита да
            # викне tool но обърка синтаксиса ([INSTALL:...] вместо познат
            # таг, липсващ [END_WRITE] и т.н.) — второто иначе тихо се
            # третира като финален отговор (git история: "Fix local model
            # narrating tool use without ever executing" — същият бъг клас,
            # закърпен на друго място, не в корена).
            import genesis_skills as _gs
            if malformed_tag_retries < 2 and _gs.looks_like_attempted_tool_tag(text):
                malformed_tag_retries += 1
                # Отрязаният WRITE_FILE получава „раздели записа“, не „грешен
                # синтаксис“ (одит 2026-10-22) — текстът е общ с терминала.
                messages.append({"role": "system", "content": _gs.malformed_tag_note(text)})
                _status("проверява формат на tool tag…")
                text, tool_calls, prov, model = core.complete(messages)
                continue
            # config.yaml system_prompt казва изрично "NEVER report an action
            # as done unless a tool result above actually shows it happening",
            # но досега това беше само промпт текст — нищо в кода не
            # проверяваше дали слаб модел го спазва. rounds == 0 тук значи, че
            # НИКАКЪВ tool не се е изпълнил в тази реплика до момента — ако
            # текстът твърди завършено действие въпреки това, е неподкрепено
            # твърдение (git история: "Fix Genesis handing work back instead
            # of doing it" — същият клас бъг).
            #
            # Проверката е по ВИД на твърдението, не по броя рундове (виж
            # claim_check.py): `rounds == 0` пропускаше точно интересния случай
            # — един безобиден LIST_DIR прави rounds=1 и оттам "инсталирах
            # пакета" минаваше без нито една инсталационна команда.
            if page_check.due():
                _status("проверява страницата в браузър…")
                page_note, page_line = page_check.check()
                if page_line:
                    on_tool_result("проверка в браузър", page_line, None)
                if page_check.passed:
                    executed.append(("BROWSE", "page_check"))
                if page_note:
                    messages.append({"role": "system", "content": page_note})
                    _status("оправя според браузъра…")
                    text, tool_calls, prov, model = core.complete(messages)
                    continue
            if run_check.due():
                messages.append({"role": "system", "content": run_check.note()})
                _status("пробва кода…")
                text, tool_calls, prov, model = core.complete(messages)
                continue
            if mismatch.due(text):
                messages.append({"role": "system", "content": mismatch.note()})
                _status("сверява разминаването…")
                text, tool_calls, prov, model = core.complete(messages)
                continue
            promise = claim_check.unfinished_promise(text)
            if promise and promise_retries < 1:
                promise_retries += 1
                messages.append({"role": "system", "content": claim_check.promise_nudge(promise)})
                _status("продължава…")
                text, tool_calls, prov, model = core.complete(messages)
                continue
            unsupported = claim_check.unsupported_claims(text, executed)
            if unsupported and completion_claim_retries < 1:
                completion_claim_retries += 1
                messages.append({
                    "role": "system",
                    "content": claim_check.nudge_text(unsupported),
                })
                _status("проверява дали действието наистина е изпълнено…")
                text, tool_calls, prov, model = core.complete(messages)
                continue
            break
        for r in results:
            on_tool_result("инструмент", r, None)
        text_note = ""
        for r in results:
            v = guard.observe_text_result(r)
            if v.stop:
                spinning = v.note
            elif v.note:
                text_note = v.note
        asked = next((r for r in results if _is_question(r)), "")
        if asked:
            on_assistant(_to_user_text(_clean_question(asked)), prov, model)
            _status("чака отговор")
            break
        if spinning:
            on_assistant(_to_user_text(spinning), prov, model)
            _status("спряно — въртене на място")
            break
        if text_note:
            messages.append({"role": "system", "content": text_note})
        rounds += 1
        if rounds >= round_cap:
            # Същото съобщение като в native клона по-горе. Без него текстовият
            # път спираше НЯМО: последното, което човекът е видял, е репликата
            # с tool таговете — тоест разказ за започната работа — и нищо след
            # нея. Прекъсната работа изглеждаше точно като завършена, а този
            # клон обслужва моделите БЕЗ native tool-calling, тоест по-слабите
            # и безплатните — там таванът се удря най-често.
            on_assistant(f"Достигнат таван от {round_cap} инструмент-рунда. "
                         "Продължи с ново съобщение.", prov, model)
            break
        messages.append({
            "role": "system",
            "content": "[Резултат]:\n" +
                       "\n\n".join(clip_for_context(r) for r in results) +
                       "\n\nАко това вече изпълнява заявката напълно — дай КРАТКО "
                       "финално обобщение БЕЗ нови tool тагове. Викай нов tool САМО "
                       "ако наистина има следваща реална стъпка. Ако команда е отказана "
                       "(SANDBOX DECLINED), но друг резултат вече доказва целта — не "
                       "настоявай за отказаната.",
        })
        text, tool_calls, prov, model = core.complete(messages)

    before_len = len(messages)
    pre_compact = [m for m in messages if m.get("role") in ("user", "assistant")]
    from genesis_agent.brain import Brain

    messages = Brain.compact_chat_history(
        messages, threshold=COMPACT_THRESHOLD, keep_recent=COMPACT_KEEP_RECENT
    )
    if len(messages) < before_len and core.wm:
        try:
            core.wm.auto_capture(pre_compact)
        except Exception:
            log.debug("auto_capture след компресията се провали", exc_info=True)
        try:
            from genesis_agent import knowledge_graph as kgraph

            # Преглед 2026-11-05: преписът е kgraph.transcript, не "\n".join на
            # всичко — с отговори от ~2-4K знака извличането виждаше само
            # първите и последните едно-две съобщения и 12-21 от 29 факта от
            # средата не стигаха до графа (измерено през този цикъл).
            kgraph.compact_and_graph_memory(
                kgraph.transcript(pre_compact),
                workspace=str(getattr(core, "workspace", "") or "") or None)
        except Exception:
            log.debug("знаниевият граф след компресията се провали", exc_info=True)
        _status(f"история компресирана ({before_len} → {len(messages)})")

    return bounded_history(messages, limit) if limit else messages
