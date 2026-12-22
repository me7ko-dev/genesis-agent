"""The Skills Library — persist verified tools under skills/<slug>.md + skills.json index.

Writes the same format genesis_agent.skill_loader reads (YAML
frontmatter + fenced python block, indexed in skills/skills.json). Do not
reintroduce the old .py + metadata.json format here — skill_loader.py cannot
see it, which is exactly the split-brain that
scripts/unify_skills_format.py had to clean up once already.
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from genesis_agent import dna
from genesis_agent.config import PACKAGE_DIR, SKILLS_DIR
from genesis_agent.paths import get_setting

# `file_path` in skills.json is relative to this, not PROJECT_ROOT — see the
# comment on skill_loader.SKILLS_ROOT for why the two are not the same thing
# once Genesis is pip-installed rather than run from a checkout.
SKILLS_ROOT = SKILLS_DIR.parent

SKILLS_INDEX_NAME = "skills.json"

log = logging.getLogger("genesis.skills_manager")

# Заключване за паралелни записи — за да не си повредят skills.json.
_SAVE_LOCK = threading.Lock()


# Каквото slugify връща, когато от текста не остава нищо използваемо. Стои
# като константа, защото save_skill го разпознава, за да потърси име другаде.
SLUG_FALLBACK = "skill"

# Имена, които не описват нищо — почти всеки скрипт има `main`.
_UNINFORMATIVE_NAMES = frozenset({"main", "run", "test", "demo", "example", "solve"})


def slugify(text: str, max_len: int = 48) -> str:
    s = text.lower().strip()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    s = s.strip("_") or SLUG_FALLBACK
    return s[:max_len]


def english_name_from_code(code: str) -> str:
    """Име на умението, взето от собствения му код.

    Имената на уменията се пазят на английски, а целта идва на езика на
    оператора — за изцяло кирилска цел `slugify` не оставя нищо и всички
    такива умения се събират на `skill` + хеш суфикс. Идентификаторите в кода
    обаче са английски и описателни (`def cleanup_temp_files(...)`), защото
    моделите пишат кода на английски. Тоест името вече съществува в самото
    умение — просто не се четеше оттам.

    Връща празен низ, ако кодът не се парсва или няма подходящо име.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ""
    public: list[str] = []
    fallback: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if node.name.startswith("_"):
            continue
        (fallback if node.name.lower() in _UNINFORMATIVE_NAMES else public).append(node.name)
    chosen = (public or fallback)[:1]
    return chosen[0] if chosen else ""


def _index_path() -> Path:
    return SKILLS_DIR / SKILLS_INDEX_NAME


def ensure_skills_layout() -> None:
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    idx = _index_path()
    if not idx.exists():
        idx.write_text(
            json.dumps({"version": 1, "skills": []}, indent=2),
            encoding="utf-8",
        )


def _load_index() -> dict[str, Any]:
    """Индексът, или пресен празен, ако наличният е нечетим.

    `_save_index` по-долу описва защо това има значение: повреден индекс
    правеше всяко следващо `save_skill` да гърми, а библиотеката — невидима.
    Атомарният запис затвори най-честата причина (прекъснат запис), но не
    всички: ръчна редакция, повреда на носителя, или файл, останал повреден
    отпреди онзи фикс. Дотук `_load_index` вдигаше JSONDecodeError и агентът
    не можеше да запише нито едно умение повече, докато човек не оправи
    файла — при положение че .md файловете са напълно здрави.

    Повреденият файл се премества настрани, а не се изтрива: той е картата
    към умения, които още съществуват на диска, и някой може да я
    възстанови. Тихото връщане на празен индекс върху него би загубило
    точно това.
    """
    ensure_skills_layout()
    idx = _index_path()
    try:
        data = json.loads(idx.read_text(encoding="utf-8"))
    except OSError:
        # ВАЖНО: OSError не е повреда. Windows дава PermissionError, когато
        # друг процес (редактор, антивирус, бекъп) държи файла отворен, и
        # спасяването тогава би преместило напълно ЗДРАВ индекс настрани, а
        # следващият запис би направил загубата трайна. Преходната грешка се
        # оставя да се вдигне — извикващият ще опита пак.
        raise
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        try:
            kept = _free_corrupt_name(idx)
            idx.replace(kept)
            log.warning("skills.json е нечетим (%s) — запазен като %s, започва нов индекс",
                        e, kept.name)
        except OSError:
            log.warning("skills.json е нечетим (%s) и не можа да бъде преместен; "
                        "започва нов индекс", e)
        return {"version": "1.0", "skills": []}

    # Валиден JSON с грешна форма е също толкова фатален: `[]` или низ
    # минават през json.loads, после `.get("skills")` гърми при всяко
    # следващо извикване — точно поведението отпреди фикса, просто по
    # друг път дотам.
    if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
        try:
            kept = _free_corrupt_name(idx)
            idx.replace(kept)
            log.warning("skills.json е с неочаквана структура (%s) — запазен като %s",
                        type(data).__name__, kept.name)
        except OSError:
            log.warning("skills.json е с неочаквана структура и не можа да бъде преместен")
        return {"version": "1.0", "skills": []}
    return data


def _free_corrupt_name(idx: Path) -> Path:
    """Незаето име за повредения индекс.

    Фиксиран `.corrupt` изглежда достатъчен, но губи точно най-ценното: след
    първа повреда индексът се пресъздава празен, и ако после се повреди и
    ТОЙ, вторият (почти празен) би презаписал първия — картата към всички
    стари умения. Номерирането е евтино, а повредите са редки.
    """
    base = idx.with_name(f"{idx.name}.corrupt")
    if not base.exists():
        return base
    for n in range(2, 100):
        candidate = idx.with_name(f"{idx.name}.corrupt.{n}")
        if not candidate.exists():
            return candidate
    return base  # сто повреди: по-нататъшното номериране не носи нищо


def _save_index(data: dict[str, Any]) -> None:
    """Атомарен запис на индекса: пълен файл във временен, после os.replace.

    Директното `write_text` (както беше досега) отваря файла с O_TRUNC и после
    пише — ако процесът умре по средата (Ctrl-C, kill, спрян ток, пълен диск),
    `skills.json` остава отрязан. Последствието е несъразмерно на прозореца
    (design note, 2026-08-12): `_load_index` не лови JSONDecodeError, така че
    всяко следващо `save_skill` гърми, а `skill_loader.reload_skills_index` го
    лови и връща ПРАЗЕН индекс — цялата библиотека става невидима наведнъж.
    Самите .md файлове оцеляват, но индексът е картата към тях.

    `os.replace` е атомарен и на POSIX, и на Windows: или се вижда старият
    файл, или новият, никога полу-записан. Временният файл е в СЪЩАТА
    директория нарочно — преименуване между файлови системи не е атомарно.
    """
    idx = _index_path()
    payload = json.dumps(data, indent=2, ensure_ascii=False)
    tmp = idx.with_name(f".{idx.name}.tmp{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())  # без това replace може да изпревари данните
        os.replace(tmp, idx)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def list_skills() -> list[dict[str, Any]]:
    return list(_load_index().get("skills", []))


def _build_md(*, slug: str, description: str, triggers: list[str], code: str,
              last_updated: str, note: str) -> str:
    # Оградата е по-дълга от всяка поредица ` в кода (виж skill_loader.extract_code).
    longest = max((len(m) for m in re.findall(r"`{3,}", code)), default=2)
    fence = "`" * max(3, longest + 1)
    # Сглобяваше се на ръка с единични кавички: цел, съдържаща апостроф
    # ("don't repeat the user's work"), даваше НЕВАЛИДЕН YAML, а
    # skill_loader лови YAMLError и продължава с празни метаданни — тоест
    # умението се зарежда, но описанието и тригерите му изчезват и то не може
    # да бъде намерено никога. Тихо, без грешка. Кавичките са работа на YAML.
    meta = {
        "name": slug,
        "category": "autonomous",
        "description": description,
        "triggers": triggers,
        "version": "1.0",
        "author": "Genesis",
        "last_updated": last_updated,
    }
    frontmatter = "---\n" + yaml.safe_dump(
        meta, allow_unicode=True, sort_keys=False, default_flow_style=False) + "---\n"
    body = (
        f"\n## Описание\n{description}\n\n"
        f"## Python Код\n{fence}python\n{code.rstrip()}\n{fence}\n\n"
        f"## Pitfalls\n- {note}\n"
    )
    return frontmatter + body


def save_skill(
    *,
    slug: str,
    code: str,
    goal: str,
    verification_stdout: str = "",
    extra: dict[str, Any] | None = None,
    require_verified: bool | None = None,
) -> Path:
    """
    Write skills/<slug>.md and update skills.json — the format skill_loader.py
    actually reads.

    Всяко умение се проверява реално (genesis_agent.verifier) и получава verified печат
    в индекса. Ако require_verified е True (или env GENESIS_REQUIRE_VERIFIED=1) и
    умението не мине проверката → НЕ се записва и се вдига GenesisDNAError.
    """
    from genesis_agent.verifier import verify_skill

    # Само `\n`: на Windows write_text превръща всяко `\n` в `\r\n`, тоест
    # `\r\n` от кода ставаше `\r\r\n` във файла, при четене — празни редове,
    # и подписът никога не съвпадаше (CI на Windows, 2026-10-07).
    code = code.replace("\r\n", "\n").replace("\r", "\n")
    dna.validate_skill_payload(goal=goal, code=code)

    if require_verified is None:
        require_verified = get_setting("GENESIS_REQUIRE_VERIFIED") == "1"
    vres = verify_skill(code)
    if require_verified and not vres.verified:
        raise dna.GenesisDNAError(
            f"GENE-QUALITY: умението не мина верификация ({vres.method}: {vres.detail[:120]})"
        )

    ensure_skills_layout()
    base_slug = slugify(slug)
    if base_slug == SLUG_FALLBACK:
        # Целта не оставя нищо на латиница (обикновено: написана е на
        # български). Името се взима от кода, за да е английско И смислено,
        # вместо `skill_4f1a2b`. Намирането на български минава по тригерите
        # и описанието по-долу, не по името.
        derived = english_name_from_code(code)
        if derived:
            base_slug = slugify(derived)
    now = datetime.now(timezone.utc).isoformat()
    note = (verification_stdout or "")[:2000] or "Автоматично генерирано от autonomous_loop."

    # Критична секция — под lock, за да са безопасни паралелните записи И за да
    # решим финалния slug atomically с колизионната проверка по-долу.
    # И между процеси: две мисии едновременно губеха записи в индекса.
    from genesis_agent.file_lock import locked
    with _SAVE_LOCK, locked(_index_path()):
        idx = _load_index()
        skills: list[dict[str, Any]] = list(idx.get("skills", []))
        existing = next((s for s in skills if s.get("name") == base_slug), None)
        final_slug = base_slug
        if existing is not None and existing.get("description") != goal:
            # slugify() реже на 48 символа — различни цели с еднакъв дълъг общ
            # префикс (напр. шаблонните goal_engine теми) иначе биха се сблъскали
            # тук и втората тихо ще презапише .md файла и записа в индекса на
            # първата (реален случай, хванат при ръчно тестване 2026-07-26).
            # Дедупликираме само истински повторни записи на СЪЩАТА цел (напр.
            # deep_verifier re-verify) — различна цел получава disambiguated slug.
            suffix = hashlib.sha1(goal.encode("utf-8")).hexdigest()[:6]
            final_slug = f"{base_slug[:40]}_{suffix}"
            while any(s.get("name") == final_slug for s in skills):
                suffix = hashlib.sha1((goal + suffix).encode("utf-8")).hexdigest()[:6]
                final_slug = f"{base_slug[:40]}_{suffix}"

        md_path = SKILLS_DIR / f"{final_slug}.md"
        # Тригерите носят И оригиналната цел, дума по дума. Името е английско,
        # а операторът пише на български — без този ред българска заявка
        # няма с какво да съвпадне при умение с английско име.
        triggers = [final_slug.replace("_", " ")]
        goal_trigger = " ".join((goal or "").split())[:120]
        if goal_trigger and goal_trigger.lower() != triggers[0].lower():
            triggers.append(goal_trigger)
        md_path.write_text(
            _build_md(slug=final_slug, description=goal, triggers=triggers, code=code,
                       last_updated=now, note=note),
            encoding="utf-8",
        )

        # RSA-sign the code (design note, 2026-08-12): cryptography_utils.py
        # had a complete sign/verify implementation that nothing in the real
        # pipeline ever called — "verified" only ever meant "passed a sandbox
        # self-test at creation time", no protection against the .md file (or
        # this index entry) being edited afterwards. Signing NEW skills going
        # forward, checked in skill_loader.skill_view() before anything
        # executes their code — see that function for why old, unsigned
        # skills are deliberately left untouched rather than backfilled.
        # Fail-open on signing itself (missing `cryptography` package, key
        # generation hiccup, ...): an optional integrity upgrade must not
        # block saving a skill that would have saved fine yesterday.
        signature = ""
        # Подписва се САМО умение, което остава на тази машина. Умение в
        # ДОСТАВЯНАТА папка пътува до чужди машини, а там подписът е от ЧУЖД
        # ключ — проверката не може да различи „подписано от друг" от
        # „подправено" и отказва умението, обвинявайки потребителя в намеса.
        # Измерено с генериран собствен ключ: 11 доставени умения станаха
        # незаредими с точно това съобщение. Файловете в репото се пазят от
        # git; подписът пази другото — записаното локално, след това.
        if SKILLS_DIR != PACKAGE_DIR / "skills":
            try:
                from genesis_agent.cryptography_utils import sign_code
                from genesis_agent.skill_loader import extract_code
                # Sign the SAME string skill_view() will later verify against,
                # not the caller's raw `code` — _build_md above embeds
                # code.rstrip(), and skill_view()'s fence regex does a full
                # .strip() on read. Signing the unnormalized original meant any
                # skill whose code had trailing whitespace (routine for
                # LLM-generated code) got a signature that could never verify,
                # wrongly refusing an untouched skill as "tampered" (bug found
                # writing skills_api tests, 2026-09-18).
                # Подписва се точно това, което skill_view ще извади от записания
                # файл — не входът (CRLF, ``` в кода → различен низ при четене).
                written = extract_code(md_path.read_text(encoding="utf-8")) or ""
                # Подписва се само ако прочетеното е точно провереното.
                if written == code.replace("\r\n", "\n").strip():
                    signature = sign_code(written)
                else:
                    log.warning("умението %s: записаният код не съвпада с проверения — без подпис",
                                final_slug)
            except Exception:
                log.debug("умението не се подписа", exc_info=True)

        rel = str(md_path.relative_to(SKILLS_ROOT)).replace("\\", "/")
        entry: dict[str, Any] = {
            "name": final_slug,
            "category": "autonomous",
            "file_path": rel,
            "description": goal,
            "triggers": triggers,
            "version": "1.0",
            "last_updated": now,
            "verified": vres.verified,
            "verification": vres.as_dict(),
            "signature": signature,
        }
        if extra:
            entry["extra"] = extra

        replaced = False
        for i, s in enumerate(skills):
            if s.get("name") == final_slug:
                skills[i] = entry
                replaced = True
                break
        if not replaced:
            skills.append(entry)
        idx["skills"] = skills
        _save_index(idx)
    slug = final_slug

    # Автоматично индексиране за семантично търсене (извън lock-а — пише в
    # отделен embeddings.db, не в skills.json). Никога не чупи запазването.
    try:
        from genesis_agent.embeddings import index_skill
        index_skill(slug, f"{slug.replace('_', ' ')}. {goal}")
    except Exception:
        log.debug("умението не се индексира за embeddings", exc_info=True)

    return md_path

