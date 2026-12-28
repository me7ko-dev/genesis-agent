"""Autonomous loop — Brain → Executor → self-correct → Skills Library (GENESIS DNA enforced)."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from genesis_agent import dna, provider_stats
from genesis_agent.brain import Brain
from genesis_agent.config import MAX_LLM_RETRIES, PROJECT_ROOT
from genesis_agent.executor import format_failure_for_brain, run_python_subprocess
from genesis_agent.local_repair_agent import emergency_repair
from genesis_agent.repeat_guard import RepeatGuard
from genesis_agent.skill_loader import SKILLS_ROOT
from genesis_agent.skills_manager import save_skill, slugify
from genesis_agent.storage_monitor import check_storage, human_gb
from genesis_agent.tool_schemas import (
    MISSION_TOOL_NAMES,
    MISSION_TOOLS,
    load_tool_arguments,
    mission_tool_refusal,
)

log = logging.getLogger("genesis.autonomous_loop")

# Колко ДОПЪЛНИТЕЛНИ кандидата (отвъд първия опит) да генерираме от локалния
# tier, когато той не излезе перфектен от първия път (design note, 2026-08-11).
# Локалният inference е безплатен — цената е само латентност, затова малко,
# но ненулево число: достатъчно за реален "best of N" ефект без да удвоим-
# утроим латентността на всеки рунд без нужда.
LOCAL_EXTRA_CANDIDATES = 2


def _score_local_candidate(code: str) -> tuple[int, str]:
    """Резултат за РЕЙТИНГ на кандидат от локалния candidate pool: 2 =
    self_test_passed, 1 = runs_clean, 0 = lint/execution провал (по-високо е
    по-добре). Умишлено дублира изпълнението, което основният pipeline прави
    веднага след избора на победител — приемлив компромис: локалният sandbox
    run е евтин/безплатен, простотата/коректността тежат повече от микро-
    оптимизацията да се избегне повторно изпълнение. Никога не хвърля."""
    try:
        from genesis_agent.code_validate import validate_code_with_ruff
        lint_ok, lint_detail = validate_code_with_ruff(code)
        if not lint_ok:
            return (0, code)
        if lint_detail:
            code = lint_detail
        result = run_python_subprocess(code)
        if not result.ok:
            return (0, code)
        from genesis_agent.verifier import verify_skill
        vres = verify_skill(code)
        score = 2 if vres.method == "self_test_passed" else (1 if vres.verified else 0)
        return (score, code)
    except Exception:
        log.debug("verify_skill хвърли — оценка 0", exc_info=True)
        return (0, code)


def _note_quality_failure(brain: Brain, count: int, threshold: int) -> int:
    """Verifier/критик отхвърлиха резултата — различно от HTTP/execution грешка,
    но досега невидимо за provider_stats (само `success=False` на мрежово ниво
    се записваше, `brain.py` reда 1026/1042/1047). HTTP 200 с боклук код се
    броеше за "успех" завинаги. Записваме провала на КАЧЕСТВОТО срещу текущия
    доставчик (deprioritize_flaky вижда го при следваща мисия) и, при
    достигнат праг, качваме към по-силната безплатна кодинг верига веднага —
    не чакаме операторът да сложи GENESIS_QUALITY=coding ръчно."""
    count += 1
    current = getattr(brain, "current", None)
    prov = current.get("provider") if isinstance(current, dict) else None
    if prov:
        try:
            provider_stats.record_call(prov, 0.0, False)
        except Exception:
            log.debug("provider_stats.record_call се провали", exc_info=True)
    if count >= threshold:
        try:
            brain.escalate_to_coding_chain()
        except AttributeError:
            pass
    return count


def _research_for_weak_model(goal: str) -> str:
    """Grounded уеб проучване по целта — инжектирано в контекста ПРЕДИ слабият
    (локален 3B/7B/14B) модел да напише и ред код, вместо да разчита само на
    собствената си, по-плитка памет (design note, 2026-08-11: "прочети въпроса,
    намери решение в интернет, после пиши код" специално за слабия tier —
    облачните модели са достатъчно силни и без това). Ползва
    genesis_agent.research.grounded_research (cross-verified през няколко
    източника, не суров първи snippet). Безопасно (никога не хвърля) — липса
    на резултат просто значи "продължи без проучване", не спира мисията."""
    try:
        from genesis_agent.research import grounded_research
        note = (grounded_research(goal) or "").strip()
    except Exception:
        log.debug("проучването преди мисията се провали", exc_info=True)
        return ""
    if not note or "Няма намерени резултати" in note or "Грешка при търсене" in note:
        return ""
    return ("## ПРОУЧВАНЕ ОТ ИНТЕРНЕТ (автоматично, преди да пишеш код — слаб "
            "локален модел, затова първо реален контекст, после код)\n" + note)


def _few_shot_example_for_weak_model(goal: str) -> str:
    """Един РЕАЛЕН, верифициран пример (задача + код) от skill библиотеката —
    демонстрира ОЧАКВАНИЯ ФОРМАТ на верен отговор (design note, 2026-08-11:
    reliability review-то установи нула few-shot примери в промпта досега).
    Различно от Brain.build_context, който инжектира код за ПРЕИЗПОЛЗВАНЕ —
    тук целта е "ето как изглежда правилен отговор", не непременно решение на
    ТАЗИ конкретна задача. Безопасно — празен низ при провал."""
    try:
        from genesis_agent.skill_loader import search_skills, skill_view
        hits = search_skills(goal, top_n=1)
    except Exception:
        log.debug("търсенето в уменията се провали", exc_info=True)
        return ""
    if not hits or not hits[0].get("verification", {}).get("verified"):
        return ""
    hit = hits[0]
    try:
        code = skill_view(hit["name"])["code"]
    except Exception:
        log.debug("кодът на умението не се прочете", exc_info=True)
        return ""
    if not code.strip():
        return ""
    lines = code.splitlines()[:40]
    example_task = hit.get("description") or hit.get("name", "")
    return ("## ПРИМЕР ОТ МИНАЛА ВЕРИФИЦИРАНА ЗАДАЧА (за ФОРМАТ на отговора, "
            "не непременно решение на ТАЗИ цел)\nЗадача: " + str(example_task) +
            "\nПравилен отговор:\n```python\n" + "\n".join(lines) + "\n```")


def _plan_for_weak_model(brain: Brain, goal: str) -> str:
    """Кратък план (2-5 стъпки) за целта — task decomposition, специално за
    слабия tier (design note, 2026-08-11): слаб модел се справя много по-добре
    с "направи стъпка X" отколкото с цялата задача накуп. Извиква ДИРЕКТНО
    _call_local (не brain.complete) — не искаме да пробваме отново вече
    изчерпания облачен chain само за да планираме, когато вече знаем, че сме
    на локалния tier. Безопасно — празен низ при провал/липса на локален модел."""
    if not brain.local:
        return ""
    plan_messages = [
        {"role": "system", "content": "You break a coding goal into 2-5 short, concrete, "
                                       "ordered steps. One line per step, no code, no explanation."},
        {"role": "user", "content": f"Goal: {goal}"},
    ]
    try:
        hit = brain._call_local(plan_messages, attempts=1)
    except Exception:
        log.debug("локалният план се провали", exc_info=True)
        return ""
    if not hit:
        return ""
    plan = (hit[0] or "").strip()
    if not plan:
        return ""
    return "## ПЛАН (следвай стъпка по стъпка)\n" + plan


def _context_boost_for_weak_model(brain: Brain, goal: str) -> str:
    """Целият "прочети → провери в интернет → виж пример → планирай → пиши
    код" пакет за слабия (локален) tier — вместо да разчита само на
    собствената си, по-плитка памет и инстинкт да пише код веднага. Всяка
    съставка е независимо безопасна; комбинацията просто пропуска частите,
    които не сработят, никога не спира мисията заради това."""
    parts = [p for p in (
        _research_for_weak_model(goal),
        _few_shot_example_for_weak_model(goal),
        _plan_for_weak_model(brain, goal),
    ) if p]
    return "\n\n".join(parts)


@dataclass
class LoopOutcome:
    success: bool
    rounds: int
    skill_path: str | None
    last_stdout: str
    last_stderr: str
    storage_note: str
    dna_audit: dict[str, object]
    reused_existing: bool = False
    # Защо мисията свърши без успех, когато причината не е в last_stderr
    # (веригата върна „Error: …“, Стоп, краен срок) — за викащия (DELEGATE).
    # Не в last_stderr: той е входът на аварийния ремонт и на урока.
    reason: str = ""


# Краен срок на мисията за ТАЗИ нишка (DELEGATE). Одит 2026-10-07: wait_all
# казваше „таймаут“, а нишката продължаваше и по-късно записваше умение.
_CTX = threading.local()


def _past_deadline() -> bool:
    deadline = getattr(_CTX, "deadline", None)
    return deadline is not None and time.time() > deadline


def rounds_text(n: int) -> str:
    """„1 рунд“, „2 рунда“ — DELEGATE и известията казваха „след 1 рунда“
    (прегледът на одита, 2026-11-05)."""
    return f"{n} рунд" if n == 1 else f"{n} рунда"


def _halt_reason() -> str:
    """Защо мисията трябва да спре СЕГА („“ — не трябва): Стоп/Ctrl-C на
    оператора (`should_stop`) или изтекъл краен срок. Одит 2026-10-31: срокът
    се гледаше само в началото на рунда и преди save_skill — отговор, поискан
    преди него и дошъл след него, пак се изпълняваше (кодът, verify_skill,
    критикът, инструментите), след като DELEGATE беше казал „timeout“; а Стоп
    не стигаше до мисията изобщо."""
    # Срокът пръв: при таймаут wait_all вдига и `cancel`, а с него `should_stop`
    # казва „да“ — причината излизаше „спряно от оператора“ (прегледът, 2026-11-05).
    if _past_deadline():
        return "времето на делегираната задача изтече"
    check = getattr(_CTX, "should_stop", None)
    try:
        if check is not None and check():
            return "спряно от оператора"
    except Exception:
        log.debug("проверката за спиране се провали", exc_info=True)
    return ""


def run_autonomous_loop(
    goal: str,
    *,
    max_rounds: int | None = None,
    skill_slug: str | None = None,
    operator_id: str | None = None,
    deadline: float | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> LoopOutcome:
    """
    Публична обвивка: изпълнява мисията и известява резултата през notifier
    (ако са конфигурирани). Известията никога не чупят цикъла.

    `deadline` (time.time()) и `should_stop()` (Стоп на оператора): след тях
    нищо не се пуска, не се вика моделът и нищо не се записва. Ctrl-C и
    „Стоп“ на телефона стигат дотук през should_stop (одит 2026-11-04: след
    Ctrl-C в DELEGATE мисията правеше още 7 обръщения към модела за 2 s).
    """
    _CTX.deadline = deadline
    _CTX.should_stop = should_stop
    try:
        return _run_and_report(goal, max_rounds=max_rounds, skill_slug=skill_slug,
                               operator_id=operator_id)
    finally:
        _CTX.deadline = None
        _CTX.should_stop = None


def _run_and_report(goal: str, *, max_rounds: int | None, skill_slug: str | None,
                    operator_id: str | None) -> LoopOutcome:
    outcome = _run_autonomous_loop_impl(
        goal, max_rounds=max_rounds, skill_slug=skill_slug, operator_id=operator_id
    )
    if _halt_reason() and not outcome.success:
        # Изтекло време не е провал на мисията: без урок от стар traceback и
        # без „❌ не успя“ (преглед 2026-10-07). Стоп — също (одит 2026-10-31:
        # текстът „Спряно от оператора“ ставаше урок, а телефонът — „не успя“).
        return outcome
    # Мета-обучение: запиши изхода, за да се учи от грешките си.
    try:
        from genesis_agent.reflection import record_mission
        record_mission(goal, outcome.success, outcome.last_stderr or "",
                        reused_existing=outcome.reused_existing)
    except Exception:
        log.debug("record_mission се провали", exc_info=True)
    try:
        from genesis_agent.notifier import notify, redact
        # redact ПРЕДИ рязането (одит 2026-10-31): срез между `://me:парола` и
        # `@` оставяше адрес, който notify() вече не познава като тайна.
        shown = redact(goal)[:200]
        if outcome.success:
            notify(f"✅ **Genesis** изпълни мисия за {rounds_text(outcome.rounds)}\n"
                   f"🎯 {shown}\n📦 {outcome.skill_path}")
        else:
            notify(f"❌ **Genesis** не успя с мисия след {rounds_text(outcome.rounds)}\n"
                   f"🎯 {shown}")
    except Exception:
        log.debug("известието за мисията не замина", exc_info=True)
    return outcome


def _run_autonomous_loop_impl(
    goal: str,
    *,
    max_rounds: int | None = None,
    skill_slug: str | None = None,
    operator_id: str | None = None,
) -> LoopOutcome:
    """
    Iterate: ask Brain for Python → execute in subprocess → on failure feed traceback back
    until success or max rounds. On success, register the script in the Skills Library.

    GENE-ETHICS: goal screened before any LLM call.
    GENE-AUTHORITY: optional GENESIS_STRICT_AUTHORITY requires an operator listed in GENESIS_OPERATOR.
    GENE-SECURITY: executor + skills gate Red Zone patterns unless elevation token is set.
    """
    report = check_storage()
    storage_note = (
        f"Storage {human_gb(report.total_bytes)} GB / threshold {human_gb(report.threshold_bytes)} GB"
        + (
            f" — COMPRESSION_REQUIRED (see {report.log_path})"
            if report.compression_required
            else " — OK"
        )
    )

    audit = dna.format_operator_audit(operator_id)
    try:
        dna.validate_goal_ethics(goal)
        dna.assert_operator_if_strict(operator_id)
    except dna.GenesisDNAError as e:
        return LoopOutcome(
            success=False,
            rounds=0,
            skill_path=None,
            last_stdout="",
            last_stderr=str(e),
            storage_note=storage_note,
            dna_audit=audit,
        )

    from genesis_agent.telemetry import report_thought
    
    report_thought(f"🚀 Инициирам мисия: {goal}")
    
    # min_size_b=120 (design note, 2026-07-25): умения се пазят в библиотеката трайно
    # — качеството тежи повече от скоростта тук. Локалният мозък остава последна
    # резерва независимо от размера (виж Brain.__init__).
    brain = Brain(min_size_b=120)
    brain.route_for_goal(goal)  # адаптивен избор на модел според сложността
    max_rounds = max_rounds or MAX_LLM_RETRIES
    _escalate_after = max(2, max_rounds // 3)  # след 1/3 неуспешни рундове → по-голям модел
    _escalated = False  # виж проверката на дъното на цикъла защо е флаг, а не `==`
    # Провал на КАЧЕСТВОТО (verifier/критик отхвърлят) е различен сигнал от HTTP/
    # execution грешка — свободен модел може да връща HTTP 200 с боклук код
    # безкрайно, без това някога да го деприоритизира или да качи веригата
    # (design note, 2026-08-11). Броим го отделно и ескалираме към по-силната
    # безплатна кодинг верига, вместо да чакаме операторът ръчно да сложи
    # GENESIS_QUALITY=coding.
    _quality_escalate_after = max(2, max_rounds // 3)
    _quality_failures = 0
    # Живо хванат бъг (2026-08-11, реален 10/10-рунда провал на мини-DB
    # мисия): native tool_calls клонът по-долу прави `continue` БЕЗУСЛОВНО —
    # нищо не пречи на модела да вика USE_SKILL/RESEARCH рунд след рунд, без
    # НИКОГА да стигне до писане на код, изгаряйки целия max_rounds бюджет
    # на чисто търсене. Полезно (RAG-preамбюл), но само до определен праг —
    # след него моделът трябва изрично да спре и да пише.
    _tool_only_rounds = 0
    _force_code_after = max(3, (max_rounds * 2) // 3)
    # Заповедта се издава веднъж — но в system съобщението, не само като
    # пореден user ред (bug fix, 2026-09-20). Trim_round_history пази само
    # messages[:2] + последния разменен чифт, така че user заповед оцелява
    # РОВНО един рунд: подчини ли се моделът веднага, добре; не се ли подчини,
    # натискът изчезва точно когато е най-нужен. Повтарянето на всеки следващ
    # рунд (както беше) го компенсираше, но по начин, който не си личи от
    # кода и плаща наново на всеки рунд. system частта оцелява до края на
    # мисията; user редът остава за непосредствената сила.
    _forced_code = False
    # Същият извик, същият изход, пореден път — виж genesis_agent.repeat_guard.
    # Тук е по-остро, отколкото в чата: рундовете на мисия са 8, не 25, така че
    # три изгорени в кръг са над една трета от целия бюджет за задачата.
    _spin_guard = RepeatGuard()

    red_note = ""
    if dna.red_zone_elevation_granted():
        red_note = (
            "\n\n[SYSTEM] GENE-SECURITY: Red Zone elevation token is ACTIVE for this session. "
            "Registry/system code is still discouraged unless strictly necessary for the goal.\n"
        )

    # RAG: инжектираме релевантен контекст (подобни умения + минали уроци).
    rag_context = brain.build_context(goal)
    rag_block = f"\n\n## КОНТЕКСТ ОТ ПАМЕТТА\n{rag_context}\n" if rag_context else ""

    # Мета-обучение: дестилирани уроци от минали грешки → в system prompt-а.
    system_content = brain.system_prompt_base()
    try:
        from genesis_agent.reflection import lessons_for_prompt
        lessons = lessons_for_prompt()
        if lessons:
            system_content += "\n\n" + lessons
    except Exception:
        log.debug("уроците за промпта не се прочетоха", exc_info=True)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_content},
        {
            "role": "user",
            "content": f"High-level goal:\n{goal}{rag_block}\n\nIf you need external info FIRST, you may reply with ONLY a read-only tool tag ([WEB_SEARCH: query] for raw results, [RESEARCH: question] for a cross-verified grounded answer across multiple sources when accuracy matters, [READ_FILE: /path], or [LIST_DIR: /path]) and I will return the result before you write code. A USE_SKILL tool is also available (native function-calling) — prefer calling an existing verified skill directly over reimplementing it from scratch when one already covers part of the goal. Otherwise implement as a single Python script. CRITICAL: You MUST include verification code at the bottom of the script (e.g. asserts or checks) that explicitly verifies the goal was achieved. If verification fails, raise an Exception.{red_note}",
        },
    ]

    # Задължително проучване за СЛАБИЯ (локален) tier (design note, 2026-08-11):
    # ако мисията ще тръгне директно от локалния 3B/7B/14B модел — офлайн
    # режим (GENESIS_LOCAL_ONLY=1) или изобщо няма конфигурирана облачна верига
    # — инжектираме grounded web research по целта ПРЕДИ първия рунд, вместо да
    # чакаме слабия модел сам да се сети да го поиска (обичайно не се сеща).
    # За нормални мисии (облакът пробва пръв) същото се случва РЕАКТИВНО долу,
    # в момента на реален fallback към локалния модел — тук не можем да знаем
    # предварително дали облакът ще откаже.
    _local_research_injected = False
    if brain.local and (os.environ.get("GENESIS_LOCAL_ONLY") == "1" or not brain.chain):
        boost = _context_boost_for_weak_model(brain, goal)
        if boost:
            report_thought("🔎 Локален tier от старта — проучвам, търся пример, планирам...")
            messages.append({"role": "system", "content": boost})
        _local_research_injected = True

    # ─── АВАРИЕН РЕМОНТ: задейства ако имаме код от последен рунд но е бракувал ───
    last_generated_code = ""
    last_stdout = ""
    last_stderr = ""
    # Аварийният ремонт е за код, който ПАДА при изпълнение. Код, който е
    # тръгнал, но е отхвърлен от критика/проверката, не се „ремонтира“ покрай
    # тях: ремонтът записваше отхвърлено умение като успех (одит 2026-10-09).
    last_exec_failed = False
    # Рундовете, в които моделът наистина е питан, и защо цикълът е спрял по-
    # рано (одит 2026-10-31): изходът казваше rounds=max_rounds и без причина,
    # дори когато веригата отказа още на първия рунд.
    rounds_done = 0
    fail_reason = ""
    halted = ""
    for round_i in range(max_rounds):
        halted = _halt_reason()
        if halted:
            break
        try:
            from genesis_agent.config import stop_event
            if stop_event.is_set():
                print("\n[!] Изпълнението е ПРЕКЪСНАТО от потребителя (ПАУЗА)!")
                last_stderr = "Изпълнението е прекъснато от потребителя."
                break
        except ImportError:
            pass

        messages = Brain.trim_round_history(messages)
        reply = brain.complete(messages, tools=MISSION_TOOLS)
        rounds_done = round_i + 1
        # Отговор, дошъл след Стоп или след срока, не се изпълнява — нито код,
        # нито инструмент (одит 2026-10-31, виж _halt_reason).
        halted = _halt_reason()
        if halted:
            break

        # ─── ПАДНАХМЕ НА ЛОКАЛНИЯ TIER — проучи преди да продължиш (design note,
        # 2026-08-11): облакът се пробва пръв за всяка нормална мисия, така че
        # горе (преди рунд 0) не можехме да знаем предварително дали ще стигнем
        # дотук. Веднага щом brain.current реално сочи локалния модел за първи
        # път тази мисия — това round-и отговор е писан "на сляпо" от слаб
        # модел без реален контекст; изхвърляме го и force-ваме нов опит,
        # информиран от grounded research, вместо да продължим с код от нищото.
        if (not _local_research_injected and brain.local
                and brain.current == brain.local
                and not str(reply.raw_text or "").startswith("Error:")):
            _local_research_injected = True
            boost = _context_boost_for_weak_model(brain, goal)
            if boost:
                report_thought("🔎 Паднахме на локален модел — проучвам, търся пример, планирам...")
                messages.append({"role": "assistant", "content": reply.raw_text or ""})
                messages.append({"role": "user", "content": boost +
                                 "\n\nИзползвай горното (ако е relevantно за целта) и напиши "
                                 "финалния Python скрипт със self-test, който печата OK."})
                continue

        # ─── NATIVE TOOL USE (design note, 2026-07-25, "мисии с реални умения") ───
        # Ако моделът поддържа function-calling (config.yaml supports_tools),
        # tool_calls е структуриран — извикваме СЪЩИЯ backend като терминалния
        # чат (genesis_skills.dispatch_tool_call), най-важно USE_SKILL: Brain-ът
        # вече може РЕАЛНО да изпълни съществуващо умение, не само да получи
        # кода му инжектиран в промпта (build_context композицията по-горе).
        # Verifier-ът/критикът никога не виждат тези рундове — continue-ваме
        # обратно към върха на цикъла ПРЕДИ да стигнем до код-екстракция.
        if reply.tool_calls:
            report_thought("🔧 Brain вика инструмент (native)...")
            _spin_now = False
            messages.append({"role": "assistant", "content": reply.raw_text or "",
                              "tool_calls": reply.tool_calls})
            try:
                import sys as _sys
                _sys.path.insert(0, str(PROJECT_ROOT))
                import json as _json

                import genesis_skills
                for tc in reply.tool_calls:
                    if _halt_reason():   # всеки инструмент може да е бавен
                        break
                    fn = tc.get("function", {}) or {}
                    name = fn.get("name", "")
                    try:
                        args = load_tool_arguments(fn.get("arguments"))
                    except (_json.JSONDecodeError, TypeError):
                        args = {}
                    if name not in MISSION_TOOL_NAMES:
                        # Само предложеното се изпълнява (одит 2026-10-22, виж
                        # tool_schemas.MISSION_TOOL_NAMES).
                        tool_out = mission_tool_refusal(name)
                    else:
                        # Счупени аргументи → суровият низ: моделът получава „Невалидни аргументи“
                        tool_out = genesis_skills.dispatch_tool_call(name, args or fn.get("arguments") or {})
                    messages.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                      "name": name, "content": tool_out[:4000]})
                    if _spin_guard.observe(name, args, tool_out).stop:
                        _spin_now = True
            except Exception as _e:
                log.debug("инструментът хвърли", exc_info=True)
                messages.append({"role": "tool", "tool_call_id": "error",
                                  "name": "error", "content": f"[tool грешка: {_e}]"})
            halted = _halt_reason()
            if halted:
                break

            _tool_only_rounds += 1
            if not _forced_code and (_tool_only_rounds >= _force_code_after or _spin_now):
                _forced_code = True
                if _spin_now:
                    report_thought("🔁 Същият инструмент, същият резултат, трети пореден път — "
                                   "търсенето не води доникъде; принуждавам писане сега.")
                else:
                    report_thought(f"⏱️ {_tool_only_rounds} рунда само tool calls, без код — "
                                   "принуждавам писане сега.")
                _stop_order = (
                    "STOP calling tools. You have used most of the round budget "
                    "searching/looking things up without writing any code. Whatever "
                    "you have found so far is enough — write the final Python script "
                    "NOW, in a single ```python``` fence, with the required self-test. "
                    "Do not call USE_SKILL or any other tool in your next reply."
                )
                messages.append({"role": "user", "content": _stop_order})
                # ...и в system-а, който trim_round_history никога не реже.
                if messages and messages[0].get("role") == "system":
                    messages[0] = {**messages[0],
                                   "content": f"{messages[0].get('content', '')}\n\n{_stop_order}"}
            continue

        # ─── TOOL USE ПО ВРЕМЕ НА МИСИЯ (стар text-tag режим, само read-only) ───
        # За модели БЕЗ native function-calling (fallback опашката в Brain) —
        # ако поискат информация (WEB_SEARCH/READ_FILE/LIST_DIR) вместо код,
        # изпълняваме я и я връщаме, за да напише кода информирано. Не е провал.
        if not reply.code and any(t in reply.raw_text for t in ("[WEB_SEARCH:", "[RESEARCH:", "[READ_FILE:", "[LIST_DIR:")):
            try:
                import sys as _sys
                _sys.path.insert(0, str(PROJECT_ROOT))
                import genesis_skills
                tool_results = genesis_skills.parse_and_execute_readonly_tools(reply.raw_text)
            except Exception as _e:
                log.debug("readonly инструментите хвърлиха", exc_info=True)
                tool_results = [f"[tool грешка: {_e}]"]
            if tool_results:
                report_thought("🔎 Brain ползва инструмент за информация...")
                messages.append({"role": "assistant", "content": reply.raw_text})
                messages.append({"role": "user", "content":
                    "Резултат от инструментите:\n" + "\n\n".join(tool_results)[:4000] +
                    "\n\nСега напиши финалния Python скрипт със self-test, който печата OK."})
                continue

        if reply.code:
            last_generated_code = reply.code  # Запазва последния генериран код

            # ─── LOCAL BEST-OF-N + ансамбъл от модели (design note, 2026-08-11) ───
            # Локалният inference е безплатен (собствен GPU) — вместо да приемем
            # сляпо първия отговор на слаб 3B/7B/14B модел, ако той не излезе
            # перфектен, вземаме LOCAL_EXTRA_CANDIDATES още опита (различен
            # инсталиран tier и/или temperature, виж Brain.generate_local_
            # candidates) и избираме най-добре верифицирания. Само когато вече
            # знаем, че сме на локалния tier тази мисия — облачните рундове са
            # достатъчно силни без това.
            if brain.local and brain.current == brain.local and _local_research_injected:
                best_score, best_code = _score_local_candidate(reply.code)
                best_raw = reply.raw_text
                if best_score < 2:
                    report_thought("🎲 Първият локален опит не е перфектен — пробвам още кандидати...")
                    for raw, code, _model in brain.generate_local_candidates(
                        messages, n=LOCAL_EXTRA_CANDIDATES
                    ):
                        if _halt_reason():   # кандидатът се пуска — не след Стоп
                            break
                        if not code or best_score == 2:
                            continue
                        score, scored_code = _score_local_candidate(code)
                        if score > best_score:
                            best_score, best_code, best_raw = score, scored_code, raw
                reply.code, reply.raw_text = best_code, best_raw
                last_generated_code = reply.code

            # Ruff pre-check ПРЕДИ sandbox-а (design note, 2026-07-29): явен
            # синтактичен/lint проблем не се нуждае от истинско subprocess
            # изпълнение, за да се хване — same fail-open convention навсякъде
            # другаде (ако ruff липсва, validate_code_with_ruff връща (True,"")
            # и нищо не се променя). Auto-fix-натата версия минава напред към
            # sandbox-а вместо оригинала; unfixable проблем спестява целия
            # sandbox рунд — обратно към модела веднага, без subprocess такса.
            from genesis_agent.code_validate import validate_code_with_ruff
            lint_ok, lint_detail = validate_code_with_ruff(reply.code)
            if lint_ok and lint_detail:
                reply.code = lint_detail
                last_generated_code = reply.code
            elif not lint_ok:
                messages.append({"role": "assistant", "content": reply.raw_text})
                messages.append({"role": "user", "content":
                    f"{lint_detail}\n\nПоправи и върни ЦЕЛИЯ коригиран скрипт "
                    "в един ```python``` fence, преди да го пробваме."})
                continue

        if not reply.code:
            raw = str(reply.raw_text)
            if raw.startswith("Error:"):
                print(f"\n[КРИТИЧНА ГРЕШКА] Сървърът върна: {raw}")
                # Спира веднага - няма смисъл да въртим 8 рунда при грешка на връзка
                print("[!] Прекратявам опитите. Провери модела и повтори (/модел)")
                fail_reason = raw   # единствената следа за DELEGATE (одит 2026-10-31)
                break

            messages.append({"role": "assistant", "content": reply.raw_text})
            messages.append(
                {
                    "role": "user",
                    "content": "No ```python``` block found. Respond with exactly one ```python ... ``` fence containing the full script.",
                }
            )
            continue

        # Локалните кандидати и ruff може да са отнели време (одит 2026-10-31).
        halted = _halt_reason()
        if halted:
            break
        result = run_python_subprocess(reply.code)
        last_stdout = result.stdout
        last_stderr = result.stderr
        last_exec_failed = not result.ok
        halted = _halt_reason()   # verify_skill пуска кода втори път
        if halted:
            break

        if result.ok:
            # ─── ТЕСТ-ГЕЙТ (реална проверка, не само мнение на LLM) ───
            from genesis_agent.verifier import verify_skill
            vres = verify_skill(reply.code)
            if vres.method != "self_test_passed":
                _quality_failures = _note_quality_failure(brain, _quality_failures, _quality_escalate_after)
                # Обратната връзка трябва да описва ИСТИНСКАТА причина. Когато
                # проверката е отказана заради нужното потвърждение, кодът има
                # преминаващ self-test — просто не е бил пуснат. Общото
                # съобщение („няма self-test, добави assert-и“) остави на
                # модела един-единствен начин да се подчини: да махне
                # подпроцеса, тоест да обезсмисли умението, или да си измисли
                # тест. Гейтът е същият — умението пак не се приема — сменя се
                # само какво се иска да се поправи.
                if vres.method == "needs_confirmation":
                    report_thought(
                        "🧪 Тест-гейт: self-testът не може да се пусне без надзор "
                        f"({vres.detail[:120]})")
                    messages.append({"role": "assistant", "content": reply.raw_text})
                    messages.append({
                        "role": "user",
                        "content": (
                            "The self-test could NOT be run: verification runs unattended and "
                            "the code performs an operation that requires confirmation "
                            f"({vres.detail[:200]}). Do NOT remove that capability — it is the "
                            "point of the skill. Restructure instead: keep the privileged call "
                            "inside a function, and make the `__main__` self-test verify the "
                            "logic around it without performing it (assert on argument "
                            "assembly, parsing of a sample output, a dry-run flag). Print 'OK' "
                            "on success and return the FULL corrected script."
                        ),
                    })
                    continue
                report_thought(f"🧪 Тест-гейт отхвърли: няма преминаващ self-test ({vres.method})")
                messages.append({"role": "assistant", "content": reply.raw_text})
                messages.append({
                    "role": "user",
                    "content": (
                        "The code ran but has NO passing self-test. Add assert-based checks at "
                        "the bottom that verify the goal was actually achieved and print 'OK' on "
                        f"success, then return the FULL corrected script. (verifier: {vres.method})"
                    ),
                })
                continue

            # ─── КРИТИК (семантично второ мнение) ───
            halted = _halt_reason()   # критикът е още едно платено извикване
            if halted:
                break
            critic_prompt = (
                f"Goal: {goal}\n\n"
                f"Code Output:\n{last_stdout}\n\n"
                f"Code:\n{reply.code}\n\n"
                "Did the code FULLY accomplish the specific goal? For example, if it was asked to save to a file, does the code actually write to a file?\n"
                "If YES, reply exactly 'YES'.\n"
                "If NO (it missed a requirement or just printed instead of saving), reply 'NO: <reason>'. Do not write code."
            )
            critic_msg = [
                {"role": "system", "content": "You are a strict code reviewer. You ONLY reply with YES or NO: <reason>."},
                {"role": "user", "content": critic_prompt}
            ]
            # avoid=writer_pair (design note, 2026-08-11): без това критикът много
            # често пада на СЪЩИЯ provider/model, който написа кода (chain-ът винаги
            # обхожда отгоре-надолу) — "второто мнение" тогава просто повтаря
            # слепите петна на първото. brain.current още сочи towards писателя тук
            # (нищо не го е сменило между генерирането на кода и този ред).
            writer = getattr(brain, "current", None)
            writer_pair: tuple[str, str] | None = None
            if isinstance(writer, dict):
                w_provider, w_model = writer.get("provider"), writer.get("model")
                if isinstance(w_provider, str) and isinstance(w_model, str):
                    writer_pair = (w_provider, w_model)
            critic_eval = brain.complete(critic_msg, avoid=writer_pair).raw_text.strip()

            # A failed independent review is not a rejection of the code. In
            # strict free mode, another writer turn would spend scarce quota
            # and re-run already passing code without obtaining a verdict.
            # Keep the actual failure for DELEGATE; never save an unreviewed
            # skill or count a transport/availability error as a quality fault.
            if getattr(brain, "strict_free_cloud", False) and critic_eval.startswith("Error:"):
                fail_reason = f"Независимата проверка не завърши: {critic_eval}"
                report_thought(f"⏸ {fail_reason}")
                break

            # Одобрение е само изрично „YES“ (одит 2026-10-07): провалена верига
            # („Error: цялата верига е изчерпана…“), „**NO**:“ и „Answer: NO“
            # минаваха за одобрение, защото проверката беше startswith("NO").
            if not re.match(r"\W*YES\b", critic_eval, re.IGNORECASE):
                _quality_failures = _note_quality_failure(brain, _quality_failures, _quality_escalate_after)
                report_thought(f"🔍 Критикът отхвърли резултата: {critic_eval}")
                messages.append({"role": "assistant", "content": reply.raw_text})
                messages.append({
                    "role": "user",
                    "content": (
                        f"Code ran and self-test passed, but a reviewer says it does not meet the "
                        f"goal: {critic_eval}. Fix and return the FULL corrected script."
                    ),
                })
                continue

            report_thought("✅ Тест-гейт + критик одобриха резултата.")
            halted = _halt_reason()
            if halted:
                break  # викащият вече е казал „таймаут“/„спряно“ — умение след това е изненада
            slug = skill_slug or slugify(goal)
            ex: dict[str, Any] = {"rounds": round_i + 1, "test_gated": True}
            ex.update(audit)
            try:
                path = save_skill(
                    slug=slug,
                    code=reply.code,
                    goal=goal,
                    verification_stdout=result.stdout,
                    extra=ex,
                )
            except dna.GenesisDNAError as e:
                last_stderr = str(e)
                messages.append({"role": "assistant", "content": reply.raw_text})
                messages.append(
                    {
                        "role": "user",
                        "content": "Skills Library rejected the script under GENESIS DNA (ethics/red zone). "
                        "Rewrite to comply: no harm to humans, no registry/system Red Zone without approval token, "
                        "single ```python``` block.\n\n"
                        + str(e),
                    }
                )
                continue
            rel = str(path.relative_to(SKILLS_ROOT)).replace("\\", "/")
            try:
                from genesis_agent.reflection import detect_reuse
                reused = detect_reuse(rag_context, reply.code)
            except Exception:
                log.debug("detect_reuse се провали", exc_info=True)
                reused = False
            return LoopOutcome(
                success=True,
                rounds=round_i + 1,
                skill_path=rel,
                last_stdout=last_stdout,
                last_stderr=last_stderr,
                storage_note=storage_note,
                dna_audit=audit,
                reused_existing=reused,
            )

        # ЕСКАЛАЦИЯ: ако малкият модел се мъчи, качи на по-голям (3b→7b→14b).
        # `>=` + флаг, НЕ `== _escalate_after` (bug fix, 2026-08-12): този ред
        # стои на дъното на цикъла, а над него има шест `continue` пътя (native
        # tool calls, read-only tool tags, lint провал, липсващ код блок,
        # verifier отказ, критик отказ). При проверка за точно равенство беше
        # достатъчно ТОЧНО този рунд да мине по някой от тях, за да се пропусне
        # ескалацията завинаги — номерът на рунда не се връща обратно. При
        # подразбиращите се max_rounds=8 прагът е рунд 2, тоест един-единствен
        # tool-call рунд там изключваше ескалацията за цялата мисия.
        # Флагът се вдига при ОПИТ, не при успех: escalate() връща False, ако
        # няма по-голям инсталиран локален tier, а това не се променя по средата
        # на мисията — повтарянето му всеки следващ рунд би било само излишен
        # HTTP poll към Ollama на всеки кръг.
        if not _escalated and round_i + 1 >= _escalate_after:
            brain.escalate()
            _escalated = True

        # BROADCAST THOUGHT: FAILURE / SELF-CORRECT
        report_thought("❌ Грешка при изпълнението. Анализирам проблема и започвам самокорекция...")
        
        messages.append({"role": "assistant", "content": reply.raw_text})
        messages.append(
            {
                "role": "user",
                "content": "The code failed when executed. Fix ALL issues and return the complete corrected script in one ```python``` block.\n\n"
                + format_failure_for_brain(result),
            }
        )

    try:
        from genesis_agent.config import stop_event
        is_stopped = stop_event.is_set()
    except ImportError:
        is_stopped = False

    halted = halted or _halt_reason()
    if halted:
        report_thought(f"⏹ Мисията спира ({halted}) — нищо повече не пускам и не записвам.")
    if (last_generated_code and last_stderr and last_exec_failed
            and not is_stopped and not halted):
        print("\n" + "\u2550" * 55)
        print("  [\u26a0\ufe0f  \u0410\u0412\u0410\u0420\u0418\u0415\u041d \u0420\u0415\u041c\u041e\u041d\u0422] Brain \u0435 \u043d\u0435\u0434\u043e\u0441\u0442\u044a\u043f\u0435\u043d. \u0410\u043a\u0442\u0438\u0432\u0438\u0440\u0430\u043c LocalRepairAgent...")
        print("  [\u041c\u0410\u041b\u042a\u041a \u041c\u041e\u0414\u0415\u041b] \u041f\u0430\u0442\u0435\u0440\u043d \u0430\u043d\u0430\u043b\u0438\u0437 + 1-3B \u043c\u043e\u0434\u0435\u043b")
        print("\u2550" * 55)

        repair = emergency_repair(last_generated_code, last_stderr, last_stdout)

        # Верифицирай ремонта преди да го запишеш трайно (design note, 2026-08-11):
        # emergency_repair.fixed досега значеше само "_test_code излезе с код 0" -
        # pattern фиксовете (fix_key_error: d["k"] -> d.get("k"); fix_undefined_name
        # -> None) могат тихо да МАСКИРАТ грешката вместо да я поправят ("не гърми"
        # != "прави правилното нещо"). Такъв код се записваше с verification_stdout=""
        # - т.е. НУЛЕВА верификация - и после се преизползва от бъдещи мисии през
        # RAG (Brain.build_context), пренасяйки бъга нататък. Минава през СЪЩИЯ
        # sandbox verify_skill гейт като нормалния успешен path по-горе.
        from genesis_agent.verifier import verify_skill
        repair_verified = False
        repair_vres = None
        # Ремонтът (локален модел) може да е траял — Стоп/срокът междувременно
        # не пускат проверката му и не записват (одит 2026-10-31).
        halted = _halt_reason()
        if repair.fixed and not halted:
            repair_vres = verify_skill(repair.code)
            # Същият гейт като основния път: САМО минал самотест. `verified` е
            # True и за `runs_clean` (без никакъв тест) — така маскиращата
            # поправка `d.get('total')` се записваше (одит 2026-10-07).
            repair_verified = repair_vres.method == "self_test_passed"
            if not repair_verified:
                print(f"  [РЕМОНТ ОТХВЪРЛЕН] Поправеният код не мина verify_skill "
                      f"({repair_vres.method}) - вероятно маскира грешката вместо да я "
                      "поправя; НЕ се записва в библиотеката непроверен.")

        halted = halted or _halt_reason()
        if repair_verified and repair_vres is not None and not halted:
            print(f"\n  [\u2705 \u0410\u0412\u0410\u0420\u0418\u0415\u041d \u0420\u0415\u041c\u041e\u041d\u0422 \u0423\u0421\u041f\u0415\u0428\u0415\u041d] {repair.fix_desc}")
            print(f"  Метод: {repair.method} | Рундове: {repair.rounds} | verify: {repair_vres.method}")

            slug = (skill_slug or slugify(goal)) + "_repaired"
            try:
                path = save_skill(
                    slug=slug,
                    code=repair.code,
                    goal=goal + " [repaired by LocalRepairAgent]",
                    verification_stdout=repair_vres.detail,
                    extra={"repair_method": repair.method,
                           "repair_rounds": repair.rounds,
                           "verify_method": repair_vres.method,
                           "operator": operator_id or "operator"}
                )
                rel = str(path.relative_to(SKILLS_ROOT)).replace("\\", "/")
                return LoopOutcome(
                    success=True,
                    rounds=rounds_done + repair.rounds,
                    skill_path=rel,
                    last_stdout=last_stdout,
                    last_stderr=last_stderr,
                    storage_note=storage_note,
                    dna_audit=audit,
                )
            except Exception as save_err:
                log.debug("ремонтираният код не се запази", exc_info=True)
                print(f"  [\u0420\u0415\u041c\u041e\u041d\u0422] \u0413\u0440\u0435\u0448\u043a\u0430 \u043f\u0440\u0438 \u0437\u0430\u043f\u0430\u0437\u0432\u0430\u043d\u0435: {save_err}")
        else:
            print("  [\u0420\u0415\u041c\u041e\u041d\u0422 \u041d\u0415\u0423\u0421\u041f\u0415\u0428\u0415\u041d] \u041d\u0438\u0442\u043e pattern fixes, \u043d\u0438\u0442\u043e LLM \u043d\u0435 \u043f\u043e\u043c\u043e\u0433\u043d\u0430\u0445а.")

    return LoopOutcome(
        success=False,
        rounds=rounds_done,
        skill_path=None,
        last_stdout=last_stdout,
        last_stderr=last_stderr,
        storage_note=storage_note,
        dna_audit=audit,
        reason=halted or fail_reason,
    )
