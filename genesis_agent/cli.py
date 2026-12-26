#!/usr/bin/env python3
"""
genesis_agent.cli — the `genesis` command.

    genesis                 start the terminal chat (default)
    genesis -c              continue the last conversation in this workspace
    genesis -r [N]          pick an earlier conversation in this workspace (/resume)
    genesis -p "..."        one turn without the chat, answer on stdout (--output-format json, --plan)
    genesis doctor          is everything around the agent in place (--models probes them)
    genesis setup           configure API keys
    genesis mission "..."   run one autonomous mission and print the result
    genesis fix PATH "..."  fix a bug in an existing project (tests + diff)
    genesis export [PATH]   zip the project + a hand-over report (tests run now)
    genesis skills          library status
    genesis models          the model chain; `--refresh` re-scans, `--check` probes each
    genesis models --free-quota  read OpenRouter's daily free counter (no inference)
    genesis update          is there a newer commit on the installed branch
    genesis budget [N]      token usage today + last N days (default 7)
    genesis serve           use Genesis from your phone (Android / iOS app)
    genesis api             local text-only OpenAI-compatible endpoint (127.0.0.1:8770)
    genesis --version
"""
from __future__ import annotations

import sys

# Едно място за номера — беше на три (pyproject 0.1.0, __init__ 0.2.0, тук
# 0.1.0), а `--version` печаташе третото. Версия, която не съвпада със себе
# си, е по-лоша от липсваща: тя изглежда като отговор.
from genesis_agent import __version__

USAGE = __doc__.split("    genesis", 1)[0].strip() + "\n\n" + "\n".join(
    line for line in (__doc__ or "").splitlines() if line.startswith("    genesis")
)


def _project_root():
    """The directory the top-level modules import from — checkout or install."""
    from pathlib import Path
    return Path(__file__).resolve().parent.parent


def _chat() -> int:
    # Run as a module, not from a file path: an installed copy has the module
    # importable but no .py sitting next to the package in every layout.
    sys.path.insert(0, str(_project_root()))
    import runpy
    runpy.run_module("genesis_terminal_agent", run_name="__main__", alter_sys=True)
    return 0


_FIX_USAGE = """Употреба:
  genesis fix <път-до-проекта> "описание на бъга" [опции]
  genesis fix --revert <път-до-проекта>

Опции:
  --maxcoding        най-силните БЕЗПЛАТНИ модели за код (по-бавно, повече квота,
                     нула разход) — същото като /maxcoding в чата
  --max              платените модели отпред (иска ANTHROPIC_API_KEY / OPENAI_API_KEY /
                     DEEPSEEK_API_KEY); без такъв ключ пада на --maxcoding
  --test "команда"   как се пускат тестовете (по подразбиране се разпознава сам)
  --rounds N         таван на рундовете (по подразбиране 8)
  --no-diff          не печатай диффа накрая
  --checkpoint       снимка на проекта преди промените; `--revert` я връща

Опциите може да са преди или след пътя; описание, което съдържа `--`, сложи в
кавички или след `--`.
Снимка се прави само с `--checkpoint` (и сама, ако в git има некомитнати промени).
Проект в git се връща с `git checkout -- <файловете>` — накрая се казва кои.
"""


def _models(args: list[str]) -> int:
    """`genesis models [--refresh] [--check]` — какво реално ще бъде извикано и в какъв ред."""
    if "--free-quota" in args:
        if args != ["--free-quota"]:
            print("--free-quota се пуска самостоятелно, без --refresh или --check.")
            return 2
        from genesis_agent.free_quota import run
        return run()

    from genesis_agent import free_models, model_check
    from genesis_agent.paths import CONFIG_PATH, config_problem, strict_free_cloud

    # Одит 2026-10-22: с табулация в config.yaml `genesis models` печаташе
    # „Верига: 0 модела“ и съвет за `--refresh`, а `--check` — „0/0 отговарят“,
    # и двете с код 0, докато чатът отказваше да тръгне. Причината — с ред и
    # колона — и код 1.
    problem = config_problem(CONFIG_PATH, sections=("models",))
    if problem:
        print(f"config.yaml не става ({CONFIG_PATH}): {problem}\n"
              "Докато не се поправи, чатът не тръгва, а веригата е без моделите от него — "
              "`genesis doctor` проверява файла.")
        return 1

    if "--check" in args:
        if strict_free_cloud():
            print(model_check.STRICT_CHECK_DISABLED)
            return 1
        models = model_check.configured_models()
        print(f"Проверявам {len(models)} модела от config.yaml (по една малка заявка)…\n")
        print(model_check.format_report(model_check.run_check(models)))
        return 0

    if "--refresh" in args:
        count, message = free_models.refresh()
        print(message)
        if not count:
            return 1

    from genesis_agent.agent_core import MIN_SIZE_B
    from genesis_agent.brain import _load_chain
    chain = _load_chain()

    # Броят се РЕАЛНИТЕ членове на веригата, не се вади дължината на кеша:
    # `_load_chain` дедуплицира срещу config.yaml и филтрира по познати
    # доставчици, така че изваждането подценяваше ръчните записи с всеки
    # застъпен модел — а при силно застъпване стигаше до отрицателно число,
    # което `max(..., 0)` показваше като „≈0 ръчно проверени" до верига,
    # която е почти изцяло ръчна.
    discovered = {(m.get("provider"), m.get("model")) for m in free_models.cached()}
    auto = sum(1 for c in chain if (c["provider"], c["model"]) in discovered)
    print(f"\nВерига: {len(chain)} модела "
          f"({len(chain) - auto} ръчно проверени + {auto} автоматично открити)\n")

    checked = model_check.last_results()
    unsized = 0
    for i, c in enumerate(chain, 1):
        size = f"{c['size_b']:g}B" if c["size_b"] else "?"
        tools = "tools" if c["supports_tools"] else "text-tags"
        # Модел без размер в името се изхвърля от всеки контекст, който
        # филтрира по размер (чат: ≥32B). Без този знак `genesis models`
        # изброява модели, които работещият агент никога не вика.
        skipped = "" if c["size_b"] >= MIN_SIZE_B else "  ← не и в чат"
        seen = checked.get((c["provider"], c["model"]))
        if seen and seen.get("status") != "ok":
            skipped += f"  [{model_check.LABELS.get(seen['status'], seen['status'])}]"
        if not c["size_b"]:
            unsized += 1
        print(f"  {i:>2}. {c['provider']:<13} {c['model']:<52} {size:>6}  {tools}{skipped}")

    if unsized:
        print(f"\n{unsized} модела не обявяват размер в името си и затова не влизат "
              f"в контекстите с праг (чат иска ≥{MIN_SIZE_B:g}B). Мисиите и "
              "по-ниските прагове ги ползват.")

    dead = sorted(model_check.dead_models())
    if dead:
        print("\nПрескачат се (мъртви при последната `--check`): "
              + ", ".join(f"{p}/{m}" for p, m in dead))
    check_age = model_check.age_days()
    if check_age is None or check_age > model_check.STALE_DAYS:
        print("\nМоделите не са проверявани скоро — `genesis models --check` (чатът го прави сам веднъж седмично).")

    age = free_models.cache_age_days()
    if age is None:
        print("\nБезплатните модели не са сканирани още — пусни `genesis models --refresh`.")
    elif age > 7:
        print(f"\nСписъкът с безплатни е отпреди {age:.0f} дни — той се мени всеки месец; "
              "`genesis models --refresh` го обновява.")
    return 0


def _fix(args: list[str]) -> int:
    """`genesis fix` — поправка на бъг в съществуващ проект."""
    if not args or args[0] in ("-h", "--help"):
        print(_FIX_USAGE)
        return 0 if args else 2

    from genesis_agent.repo_agent import format_outcome, repair, restore_checkpoint

    if args[0] == "--revert":
        if len(args) < 2:
            print("Кой проект да върна? `genesis fix --revert <път>`")
            return 2
        result = restore_checkpoint(args[1])
        print(result)
        return 1 if result.startswith("❌") else 0

    # Одит 2026-10-11: непозната опция (`--chekpoint`, `--max-coding`) или
    # `--rounds` без стойност ставаха част от описанието на бъга — без грешка и
    # без поисканата снимка; опция ПРЕДИ пътя ставаше „проектът“. Сега проектът е
    # първият аргумент, който не е опция; непознатото е грешка, както в
    # `genesis export`; след `--` всичко е текст на задачата.
    project: str | None = None
    rest = list(args)
    task_parts: list[str] = []
    test_command: str | None = None
    max_rounds, quality, show_diff, checkpoint = 8, None, True, False
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--":
            task_parts += rest[i + 1:]
            break
        if a in ("--test", "--rounds") and i + 1 >= len(rest):
            print(f"{a} иска стойност.\n\n{_FIX_USAGE}")
            return 2
        if a == "--checkpoint":
            checkpoint = True
        elif a == "--max":
            quality = "max"
        elif a in ("--maxcoding", "--coding"):
            quality = "coding"
        elif a == "--no-diff":
            show_diff = False
        elif a == "--test" and i + 1 < len(rest):
            i += 1
            test_command = rest[i]
        elif a == "--rounds" and i + 1 < len(rest):
            i += 1
            try:
                max_rounds = max(1, int(rest[i]))
            except ValueError:
                print(f"--rounds иска число, не {rest[i]!r}")
                return 2
        # Аргумент с интервал е описание в кавички, не опция (преглед
        # 2026-10-11: „--verbose не работи“ в кавички беше отказвано, а
        # грешката съветваше да го сложиш в кавички).
        elif a.startswith("--") and not any(c.isspace() for c in a):
            print(f"Непозната опция: {a}  (текст с `--` в описанието: сложи го в кавички "
                  f"или след `--`)\n\n{_FIX_USAGE}")
            return 2
        elif project is None:
            project = a
        else:
            task_parts.append(a)
        i += 1

    task = " ".join(task_parts).strip()
    if project is None:
        print(f"Липсва пътят до проекта.\n\n{_FIX_USAGE}")
        return 2
    if not task:
        print("Липсва описание на бъга.\n")
        print(_FIX_USAGE)
        return 2

    out = repair(project, task, test_command=test_command,
                 max_rounds=max_rounds, quality=quality, checkpoint=checkpoint)
    print("\n" + format_outcome(out, show_diff=show_diff))
    return 0 if out.success else 1


# Одит 2026-10-22: setup, models, skills, update и чатът не гледаха аргументите
# си — `genesis setup --help` пускаше съветника за ключове, `genesis models
# --chek` (печатна грешка) тихо печаташе веригата вместо да проверява, `genesis
# -c --bogus` отваряше чата; всичко с код 0. Сега като doctor/export/fix:
# -h/--help печата употребата (0), непознатото е грешка (2).
_CHAT_COMMANDS = ("chat", "-c", "--continue", "-r", "--resume")
_SUB_OPTIONS: dict[str, tuple[str, ...]] = {
    "setup": (), "skills": (), "update": (),
    "models": ("--refresh", "--check", "--free-quota"),
    "chat": ("-c", "--continue", "-r", "--resume"),
}
_SUB_USAGE = {
    "setup": "Употреба: genesis setup\n  пита за API ключовете един по един, проверява всеки и ги "
             "записва в ~/.genesis/.env",
    "skills": "Употреба: genesis skills\n  състоянието на библиотеката с умения",
    "update": "Употреба: genesis update\n  има ли по-нов комит на инсталирания клон (само пита, "
              "не обновява — командата за обновяване се печата)",
    "models": "Употреба: genesis models [--refresh] [--check] | genesis models --free-quota\n"
              "  без опции   веригата от модели — какво ще бъде извикано и в какъв ред\n"
              "  --refresh   сканира наново безплатните модели на доставчиците\n"
              "  --check     по една малка заявка до всеки модел от config.yaml\n"
              "  --free-quota  само дневният брояч на OpenRouter :free, без заявка към модел",
    "chat": "Употреба: genesis [-c | --continue] [-r | --resume [N]]\n"
            "  -c, --continue   продължава последния разговор в тази папка\n"
            "  -r, --resume     избор на по-ранен разговор в тази папка (N — направо номерът му)",
}


def _check_args(cmd: str, argv: list[str]) -> int | None:
    """None — аргументите са познати и командата тръгва; иначе кодът за изход."""
    sub = "chat" if cmd in _CHAT_COMMANDS else cmd
    allowed = _SUB_OPTIONS[sub]
    prev = argv[0] if argv else ""
    for a in argv[1:]:
        if a in ("-h", "--help"):
            print(_SUB_USAGE[sub])
            return 0
        resume_pick = sub == "chat" and a.isdigit() and prev in ("-r", "--resume")
        if a not in allowed and not resume_pick:
            print(f"Непозната опция: {a}\n\n{_SUB_USAGE[sub]}")
            return 2
        prev = a
    return None


def main(argv: list[str] | None = None) -> int:
    from genesis_agent.paths import ensure_utf8_streams
    ensure_utf8_streams()
    from genesis_agent.debug_log import install_from_env
    install_from_env()  # GENESIS_DEBUG=1 → ~/.genesis/debug.log
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "chat"

    if cmd in ("-h", "--help", "help"):
        print(USAGE)
        return 0

    if cmd in ("-V", "--version", "version"):
        from genesis_agent.version_info import describe
        print(describe(__version__))
        return 0

    if cmd in _SUB_OPTIONS or cmd in _CHAT_COMMANDS:
        refused = _check_args(cmd, argv)
        if refused is not None:
            return refused

    if cmd in ("-p", "--print"):
        sys.path.insert(0, str(_project_root()))
        from genesis_agent.headless import run as headless_run
        return headless_run(argv[1:])

    if cmd == "doctor":
        from genesis_agent.doctor import main as doctor_main
        return doctor_main(argv[1:])

    if cmd == "setup":
        from genesis_agent.setup_wizard import run
        return run()

    if cmd == "mission":
        goal = " ".join(argv[1:]).strip()
        # `--help` не е цел: пускаше истинска мисия с цел „--help“ (одит 2026-10-09).
        if goal in ("-h", "--help", "help"):
            print('Употреба: genesis mission "напиши функция, която ..." — една автономна '
                  "мисия: пише код, пуска го, проверява го и го пази като умение.")
            return 0
        if not goal:
            print('Употреба: genesis mission "напиши функция, която ..."')
            return 2
        from genesis_agent.autonomous_loop import run_autonomous_loop
        out = run_autonomous_loop(goal)
        print(f"\n{'✅ успех' if out.success else '❌ провал'} — {out.rounds} рунда")
        if getattr(out, "skill_path", ""):
            print(f"умение: {out.skill_path}")
        return 0 if out.success else 1

    if cmd == "skills":
        from genesis_agent.skill_loader import format_skill_list
        print(format_skill_list())
        return 0

    if cmd == "update":
        # Само ПИТА. Обновяването не се пуска оттук нарочно: pipx подменя
        # точно този изпълним файл, а на Windows работещ .exe не може да бъде
        # заменен — командата щеше да се проваля най-често там, където е
        # най-нужна. Затова печатаме реда, който се пуска в чист терминал.
        from genesis_agent.version_info import update_report
        print(update_report(version=__version__))
        return 0

    if cmd == "budget":
        from genesis_agent import budget
        days = 7
        if len(argv) > 1:
            try:
                days = max(1, int(argv[1]))
            except ValueError:
                print(f"`genesis budget` иска число дни, не {argv[1]!r}")
                return 2
        print(budget.format_report(budget.today_totals(), title="Днес"))
        print()
        print(budget.format_report(budget.range_totals(days), title=f"Последните {days} дни"))
        # Сборът с ANTHROPIC_API_KEY от началото (2026-10-22, предплатен
        # кредит) — по него работи таванът GENESIS_ANTHROPIC_MAX_USD.
        from genesis_agent import anthropic_spend
        if anthropic_spend.total_usd() or anthropic_spend.cap_setting()[1]:
            print()
            print(f"Anthropic (API ключ): {anthropic_spend.summary()}")
        return 0

    if cmd == "models":
        return _models(argv[1:])

    if cmd == "fix":
        return _fix(argv[1:])

    if cmd == "export":
        from genesis_agent.deliver import main as export_main
        return export_main(argv[1:])

    if cmd in ("gui", "voice"):
        # Махнати на 2026-09-23 — Genesis е само терминален. Изрично съобщение,
        # защото „Непозната команда" би звучало като счупена инсталация.
        print(f"`genesis {cmd}` е махнат — Genesis вече е само терминален. Пусни `genesis`.")
        return 2

    if cmd == "serve":
        sys.path.insert(0, str(_project_root()))
        from genesis_agent.remote_server import serve
        return serve(argv[1:])

    if cmd == "api":
        # Изключение от „само терминал“, одобрено 2026-10-06: текст за играта
        # на същата машина, без инструменти (виж genesis_agent/llm_api.py).
        from genesis_agent.llm_api import serve as serve_api
        return serve_api(argv[1:])

    if cmd in ("chat", "-c", "--continue", "-r", "--resume"):
        # -c и -r стигат до чата през sys.argv (runpy сменя само argv[0]).
        return _chat()

    print(f"Непозната команда: {cmd}\n")
    print(USAGE)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
