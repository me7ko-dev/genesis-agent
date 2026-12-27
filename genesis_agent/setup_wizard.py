#!/usr/bin/env python3
"""
genesis_agent.setup_wizard — first-run configuration.

    genesis setup

Asks for one key at a time, tests each one against the real endpoint before
saving, and writes `~/.genesis/.env` with mode 600. Every provider is optional:
you can finish with a single key and add more later by running setup again.

Deliberately not silent about failures. A key that does not work is worth
knowing about now, not on your first mission.
"""
from __future__ import annotations

import datetime
import getpass
import os
import sys
from pathlib import Path

import requests

from genesis_agent.paths import (
    ENV_FILE,
    ensure_genesis_home,
    read_env_files,
    strict_free_cloud,
)


def _write_private(path: Path, text: str | bytes) -> None:
    """
    Write a file that only its owner can read — private from the first byte.

    Writing and then calling chmod(600) leaves a window in which the file
    exists with the default umask (usually 644) while already holding the API
    keys. The window is short, but on a shared machine "short" is not the same
    as "closed", and getting it right costs one extra argument.
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(text if isinstance(text, bytes) else text.encode("utf-8"))
    path.chmod(0o600)  # an existing file keeps its old mode through O_CREAT


# How many dated .env backups to keep. Every run of `genesis setup` writes one,
# and each is a full copy of every API key in the file. They were never pruned,
# so a user who ran setup a dozen times had a dozen complete copies of their
# secrets sitting in ~/.genesis forever. The backups are worth having — the
# point of writing one is that a mistake stays recoverable — but "recoverable"
# needs the last few, not all of them.
_KEEP_BACKUPS = 5


def _prune_backups(directory: Path, keep: int = _KEEP_BACKUPS) -> None:
    """Изтрива най-старите `.env.backup-*`, оставя последните `keep`.

    Имената носят дата (`.env.backup-YYYYMMDD-HHMMSS`), затова азбучното
    подреждане Е хронологично — не разчитаме на mtime, който копирането между
    машини не запазва. Никога не хвърля: неуспешно почистване не бива да
    проваля настройка, която иначе е минала.
    """
    try:
        backups = sorted(directory.glob(".env.backup-*"))
    except OSError:
        return
    for old in backups[:-keep] if keep > 0 else backups:
        try:
            old.unlink()
        except OSError:
            pass

# (env var, display name, where to get it, base_url, a model to smoke-test with)
#
# The probe model is only ever used to make ONE request during setup — it is
# not the model the agent runs on (that chain lives in config.yaml). Providers
# retire models regularly, so `_test_key` treats a 404/410 here as "the probe
# is stale", never as "your key is bad".
PROVIDERS: list[tuple[str, str, str, str, str]] = [
    ("HF_TOKEN", "HuggingFace",
     "https://huggingface.co/settings/tokens",
     "https://router.huggingface.co/v1", "Qwen/Qwen2.5-Coder-32B-Instruct"),
    ("OPENROUTER_API_KEY", "OpenRouter",
     "https://openrouter.ai/keys",
     "https://openrouter.ai/api/v1", "inclusionai/ling-3.0-flash:free"),
    ("OLLAMA_API_KEY", "Ollama Cloud",
     "https://ollama.com/settings/keys",
     "https://ollama.com/v1", "gpt-oss:120b-cloud"),
    ("GROQ_API_KEY", "Groq",
     "https://console.groq.com/keys",
     "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    ("NVIDIA_API_KEY", "NVIDIA NIM",
     "https://build.nvidia.com/",
     "https://integrate.api.nvidia.com/v1", "meta/llama-3.3-70b-instruct"),
]


# Платени доставчици (design note, 2026-07-30). Отделен списък, отделен въпрос,
# отделно предупреждение: за разлика от всичко по-горе, тези харчат пари на
# заявка. Ключ тук НЕ променя нищо от само себе си — моделите влизат във
# веригата само при `GENESIS_QUALITY=max` (или `genesis fix --max`).
PAID_PROVIDERS: list[tuple[str, str, str, str, str]] = [
    # Пробата на ключа върви на първия модел от premium_models (2026-12-26:
    # claude-opus-5-6) — 16 токена, част от цента.
    ("ANTHROPIC_API_KEY", "Anthropic (Claude)",
     "https://console.anthropic.com/settings/keys",
     "native://anthropic", "claude-opus-5-6"),
    ("OPENAI_API_KEY", "OpenAI",
     "https://platform.openai.com/api-keys",
     "https://api.openai.com/v1", "gpt-5.5"),
    ("DEEPSEEK_API_KEY", "DeepSeek",
     "https://platform.deepseek.com/api_keys",
     "https://api.deepseek.com/v1", "deepseek-chat"),
]


def _test_anthropic_key(key: str, model: str) -> tuple[bool, str]:
    """Anthropic не е OpenAI-съвместим — собствена проба през Messages API."""
    if not key.isascii():
        return False, _NOT_LATIN
    try:
        import anthropic
    except ImportError:
        return False, ("липсва пакетът `anthropic` — инсталирай го с "
                       "`pip install anthropic`, за да се ползва този ключ")
    try:
        anthropic.Anthropic(api_key=key, timeout=30.0).messages.create(
            model=model, max_tokens=16,
            messages=[{"role": "user", "content": "say ok"}],
        )
    except anthropic.AuthenticationError:
        return False, "ключът е отхвърлен (401) — грешен или изтекъл"
    except anthropic.NotFoundError:
        return True, f"ключът работи (модел {model} не съществува — обнови config.yaml)"
    except anthropic.PermissionDeniedError as e:
        return False, f"403 — няма достъп: {e}"
    except anthropic.RateLimitError:
        return True, "ключът работи (в момента е rate-limited)"
    except anthropic.APIStatusError as e:
        # И 402 billing_error, не само старият 400 (2026-10-22, anthropic_spend).
        from genesis_agent.anthropic_spend import is_credit_error
        if is_credit_error(f"HTTP_{e.status_code}: {e}") or (
                e.status_code == 400 and "credit" in str(e).lower()):
            return False, "няма кредит по сметката"
        return False, f"HTTP {e.status_code}: {str(e)[:120]}"
    except anthropic.APIConnectionError:
        return False, "мрежова грешка — не можах да достигна доставчика"
    return True, "работи"


def _test_key(base_url: str, key: str, model: str) -> tuple[bool, str]:
    """
    Is this key usable? Returns (ok, human-readable reason).

    A real completion is the authority, because that is the request the agent
    actually makes. `GET /models` is tempting as an auth check and is a trap:
    measured across these six providers, four of them answer it with 200 even
    when the key is deliberate garbage. Trusting it hands out green checkmarks
    for expired keys.

    /models is still useful for one narrow job — telling "your key is bad"
    apart from "the model I probed with no longer exists" — so it is consulted
    only on a 404/410, and only for providers that actually authenticate it.
    """
    if not key.isascii():
        return False, _NOT_LATIN

    def _probe() -> requests.Response | None:
        try:
            return requests.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {key}",
                         "Content-Type": "application/json"},
                json={"model": model,
                      "messages": [{"role": "user", "content": "say ok"}],
                      "max_tokens": 5},
                timeout=30,
            )
        except (requests.RequestException, UnicodeError):
            return None

    r = _probe()
    if r is None:
        return False, "мрежова грешка — не можах да достигна доставчика"

    if r.status_code == 200:
        return True, "работи"
    if r.status_code == 401:
        return False, "ключът е отхвърлен (401) — грешен или изтекъл"
    if r.status_code == 403:
        return False, ("403 — блокиран достъп. Ключът може да е наред, но "
                       "доставчикът не обслужва твоя регион (пробвай с VPN)")
    if r.status_code == 402:
        return False, "402 — валиден ключ, но акаунтът няма кредит/плащане"
    if r.status_code == 429:
        return True, "ключът е валиден · квотата е изчерпана в момента"
    if r.status_code in (404, 410):
        # Ambiguous on its own: a dead key and a retired model look the same.
        try:
            m = requests.get(f"{base_url}/models",
                             headers={"Authorization": f"Bearer {key}"}, timeout=15)
            if m.status_code in (401, 403):
                return False, "ключът е отхвърлен"
        except requests.RequestException:
            pass
        return True, f"ключът минава · тестовият модел {model} вече не съществува"
    return False, f"HTTP {r.status_code}: {r.text[:90]}"


_NOT_LATIN = "ключът съдържа знаци извън латиницата — пиши го на латинска подредба"
# Кавички (и „умните“ от Word/чат), невидими знаци от копиране.
_QUOTES = "\"'\u201c\u201d\u201e\u2018\u2019\u00ab\u00bb`"
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00a0"))


def _clean_key(raw: str) -> str:
    """Ключът, както е поставен, без обвивката около него.

    Одит 2026-10-11: ключ с кавички, нулева ширина или писан на кирилица
    сриваше `genesis setup` с UnicodeEncodeError (заглавката на заявката е
    latin-1) и всички вече въведени ключове се губеха. Тук се маха обвивката;
    останалото извън ASCII `_test_key` отказва с човешко изречение."""
    key = raw.translate(_INVISIBLE).strip().removeprefix("export ").strip()
    name, sep, rest = key.partition("=")
    if sep and name.strip().replace("_", "").isalnum() and name.strip().isupper():
        key = rest.strip()      # поставено цяло `GROQ_API_KEY=gsk_…`
    return key.strip(_QUOTES + " ")


def _masked(key: str) -> str:
    """`hf_…3456` — достатъчно, за да познаеш поставения ключ, без да го издаваш."""
    return f"{key[:3]}…{key[-4:]}" if len(key) >= 12 else f"… ({len(key)} знака)"


def _prompt_key(text: str) -> str:
    """Ключ от потребителя — в терминал без ехо.

    Одит 2026-10-22 (pty): с input() всеки ключ се виждаше на екрана, докато се
    поставя — в скролбека, при споделен екран, в запис на терминала, — а
    модулът иначе пази ключовете (0600 от първия байт, чистене на копията).
    Подканата се печата през stdout (UTF-8 от ensure_utf8_streams), а getpass
    чете без ехо; после — маскирано потвърждение какво е поставено. Без
    терминал (stdin от тръба, тестовете) остава input()."""
    isatty = getattr(sys.stdin, "isatty", None)
    if not (isatty and isatty()):
        return _clean_key(_prompt(text))
    print(text, end="", flush=True)
    try:
        key = _clean_key(getpass.getpass(""))
    except (EOFError, KeyboardInterrupt):
        print("\nПрекратено.")
        sys.exit(1)
    if key:
        print(f"    ({_masked(key)})")
    return key


def _prompt(text: str) -> str:
    try:
        return input(text).strip()
    except (EOFError, KeyboardInterrupt):
        print("\nПрекратено.")
        sys.exit(1)


def _existing(var: str) -> str:
    return os.environ.get(var) or read_env_files(var) or ""


def _source(var: str) -> str:
    """Откъде идва действащата стойност: "" (няма), "env", или пътя на .env файла."""
    if os.environ.get(var):
        return "env"
    from genesis_agent.paths import ENV_FILES, env_value
    for envf in ENV_FILES:
        p = Path(envf)
        try:
            for line in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
                k, sep, v = line.strip().removeprefix("export ").partition("=")
                if sep and k.strip() == var and env_value(v):
                    return str(p)
        except OSError:
            continue
    return ""


def _overridden_warning(var: str) -> str:
    """Предупреждение, когато записът в ENV_FILE няма да се ползва: действащата
    стойност идва от променлива на средата или от .env на проекта, които имат
    предимство (одит 2026-10-07: „✅ Записано“, а Genesis продължаваше със
    стария, отнет ключ)."""
    src = _source(var)
    if not src or Path(src) == ENV_FILE:
        return ""
    where = f"променливата на средата {var}" if src == "env" else src
    return (f"    ⚠️  Действащият ключ идва от {where} — той има предимство пред {ENV_FILE}. "
            "Смени го там (или го махни), иначе новият няма да се ползва.")


def _keep(collected: dict[str, str], var: str, value: str) -> None:
    """Запазен ключ, който живее другаде (среда, .env на проекта), не се копира
    тихо в глобалния файл — остава, където е."""
    src = _source(var)
    if not src or Path(src) == ENV_FILE:
        collected[var] = value


def _strict_setup() -> int:
    """Configure the eligible cloud key without issuing unverified inference."""
    var = "OPENROUTER_API_KEY"
    print("  Строг безплатен режим: настройвам само OpenRouter без проверка чрез модел.")
    print("  Другите ключове и настройки остават непроменени.")
    print("  Вземи ключ от: https://openrouter.ai/keys")
    current = _existing(var)
    key = _prompt_key("    OpenRouter — Enter запази наличния ключ · или въведи нов: "
                      if current else "    OpenRouter — OPENROUTER_API_KEY = ")
    if not key:
        if not current:
            print("  Няма зададен OpenRouter ключ. Не променям настройки.")
            return 1
        print("  Наличният ключ остава непроверен и непроменен.")
    elif not key.isascii():
        print(f"  {_NOT_LATIN}; не записвам непроверен ключ.")
        return 1
    else:
        _save_keys({var: key})
        warning = _overridden_warning(var)
        if warning:
            print(warning)
        print("  Ключът е записан без проверка чрез модел.")
    print("  Обнови каталога: genesis models --refresh")
    print("  Провери лимита само за четене: genesis models --free-quota")
    print("  Това не доказва, че има наличен безплатен модел в момента.")
    return 0


def run() -> int:
    print("\n  ⚡ Genesis Agent — настройка\n")
    if strict_free_cloud():
        return _strict_setup()
    print("  Всеки ключ е по избор. Един е достатъчен, за да тръгнеш.")
    print("  Enter без нищо = пропусни този доставчик.")
    print("  Ключовете се записват в:", ENV_FILE)
    print()

    collected: dict[str, str] = {}
    working = 0

    for var, name, url, base_url, model in PROVIDERS:
        current = _existing(var)

        if current:
            # An existing key is TESTED, not assumed good. A wizard that prints
            # a checkmark next to a dead key is worse than one that says
            # nothing — it is the reason you stop checking.
            print(f"  {name}  —  ключ вече има, проверявам…", end=" ", flush=True)
            ok, why = _test_key(base_url, current, model)
            print("✅" if ok else "❌", why)
            if ok:
                # Working key: keep it unless the user deliberately replaces it.
                key = _prompt_key("    [Enter] запази · или въведи нов ключ: ")
                if not key:
                    _keep(collected, var, current)
                    working += 1
                    print("    запазен\n")
                    continue
            else:
                # Broken key: replacing is the obvious move, so make that the
                # default and require a deliberate choice to keep it.
                print(f"    Вземи нов от: {url}")
                key = _prompt_key("    Нов ключ (Enter = остави счупения): ")
                if not key:
                    _keep(collected, var, current)
                    print("    оставен непроменен — този доставчик няма да работи\n")
                    continue
        else:
            print(f"  {name}  —  вземи ключ от: {url}")
            key = _prompt_key(f"    {var} = ")
            if not key:
                print("    (пропуснат)\n")
                continue

        print("    проверявам…", end=" ", flush=True)
        ok, why = _test_key(base_url, key, model)
        print("✅" if ok else "❌", why)
        if ok:
            collected[var] = key
            working += 1
        elif key.isascii():   # ключ на кирилица би сринал всяка заявка — не се пише
            keep = _prompt("    Да го запиша ли въпреки това? [y/N] ").lower()
            if keep.startswith("y"):
                collected[var] = key
        if var in collected and collected[var] != current:
            warning = _overridden_warning(var)
            if warning:
                print(warning)
        print()

    # ── Платени доставчици (по избор) ─────────────────────────────────────
    print("  ── Платени модели (по избор) ──")
    print("  Безплатната верига стига за повечето неща. За най-трудното —")
    print("  например поправка на бъг в чужд проект — платен модел е")
    print("  забележимо по-добър. ⚠️  Тези ключове ХАРЧАТ ПАРИ на заявка.")
    print("  Включват се САМО с `GENESIS_QUALITY=max` или `genesis fix --max`;")
    print("  без този флаг нищо не се променя и нищо не се харчи.")
    existing_paid = [v for v, *_ in PAID_PROVIDERS if _existing(v)]
    default_yes = bool(existing_paid)
    prompt = "  Да настроя ли платен ключ? [Y/n] " if default_yes else "  Да настроя ли платен ключ? [y/N] "
    answer = _prompt(prompt).lower()
    want_paid = (not answer.startswith("n")) if default_yes else answer.startswith("y")
    if want_paid:
        print()
        for var, name, url, base_url, model in PAID_PROVIDERS:
            current = _existing(var)
            if current:
                print(f"  {name}  —  ключ вече има, проверявам…", end=" ", flush=True)
                ok, why = (_test_anthropic_key(current, model)
                           if base_url.startswith("native://")
                           else _test_key(base_url, current, model))
                print("✅" if ok else "❌", why)
                key = _prompt_key("    [Enter] запази · или въведи нов ключ: ")
                if not key:
                    # Ключ от средата на шела не се копира тихо във файла — както
                    # при безплатните (одит 2026-10-09).
                    _keep(collected, var, current)
                    print()
                    continue
            else:
                print(f"  {name}  —  вземи ключ от: {url}")
                key = _prompt_key(f"    {var} = ")
                if not key:
                    print("    (пропуснат)\n")
                    continue
            print("    проверявам…", end=" ", flush=True)
            ok, why = (_test_anthropic_key(key, model) if base_url.startswith("native://")
                       else _test_key(base_url, key, model))
            print("✅" if ok else "❌", why)
            if ok or (key.isascii()
                      and _prompt("    Да го запиша ли въпреки това? [y/N] ").lower().startswith("y")):
                collected[var] = key
            print()
    else:
        # Съществуващ платен ключ се пренася, а не се трие мълчаливо.
        for var in existing_paid:
            _keep(collected, var, _existing(var))
        print()

    if not collected:
        print("  Нито един ключ не е зададен. Genesis може да работи и само с")
        print("  локален Ollama модел, но без ключ облачната верига е празна.")
        print("  Пусни `genesis setup` пак, когато имаш ключ.\n")
        return 1

    _save_keys(collected)
    print(f"  {working} работещи доставчика.\n")
    print("  Пусни агента:   genesis\n")
    return 0


def _save_keys(collected: dict[str, str]) -> None:
    # ── Write ─────────────────────────────────────────────────────────────
    ensure_genesis_home()

    # Anything already in the file that this wizard does not manage is carried
    # over verbatim. Overwriting with only what we collected silently deleted
    # unrelated settings — running setup to add one key must never cost you
    # another.
    preserved: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, _, v = s.partition("=")
            k = k.strip().removeprefix("export ").strip()
            if k and k not in collected and v.strip():
                preserved[k] = v.strip()

        # A dated copy before every write, so a mistake here is recoverable.
        backup = ENV_FILE.with_name(f".env.backup-{datetime.datetime.now():%Y%m%d-%H%M%S}")
        # Байт по байт: .env с коментар в cp1251 сриваше setup СЛЕД всички
        # въпроси и нищо не се записваше (одит 2026-10-09).
        _write_private(backup, ENV_FILE.read_bytes())
        _prune_backups(ENV_FILE.parent)
        print(f"  предишният файл е запазен като {backup.name}")

    lines = ["# Genesis Agent — written by `genesis setup`.",
             "# Keep this file private. It is never committed.",
             "#",
             "# Format is strict:  NAME=value   (no spaces around =).",
             "# Comments go on their own line, starting with #.",
             ""]
    lines += [f"{k}={v}" for k, v in collected.items()]
    if preserved:
        lines += ["", "# Kept from the previous file (not managed by setup):"]
        lines += [f"{k}={v}" for k, v in preserved.items()]
    _write_private(ENV_FILE, "\n".join(lines) + "\n")

    # chmod(0o600) is a real, enforced permission on POSIX. On Windows it is
    # a no-op — NTFS has no POSIX mode bits — so claiming "600" there would
    # be a false promise; the file is only as private as the user's own
    # profile/ACLs, same as any other file under %USERPROFILE%.
    perms = ("права 600 — само ти можеш да го четеш" if sys.platform != "win32"
             else "защитен от твоя Windows профил, както всеки друг файл в него")
    print(f"  ✅ Записано в {ENV_FILE} ({perms})")


if __name__ == "__main__":
    raise SystemExit(run())
