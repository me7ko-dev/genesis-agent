"""„Какво има в items.json?“, „обясни какво прави shop.js“ — накратко, сметнато от файла.

Жив qwen3:4b, 2027-01-02: 60 записа се четоха 75 s и отговорът беше с измислена закономерност в цените;
за shop.js с 50 еднакви функции — „f0 до f39“, 49 s."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from genesis_agent.file_facts import _CHANGE, _number, _shown, _table
from genesis_agent.line_check import _js_functions
from genesis_agent.notifier import redact
from genesis_agent.table_check import _unseen

_ASK = re.compile(r"\b(?:какво\s+(?:има|съдържа|е|прави|правят|пише)|опиши|обясни|обобщи|разкажи|what\s+(?:is|does|do)|what's|describe|explain|summari[sz]e)\b", re.IGNORECASE)
_ANY = re.compile(r"(?<![\w./\\-])[\w./-]*\w\.(?:csv|tsv|json|py|jsx?|mjs|cjs|tsx?)\b", re.IGNORECASE)
# Въпрос за част от файла („какво прави total в shop.js“, „какво е средното“) си има свои подсказки.
_PLAIN = re.compile(r"\b(?:какво|има|съдържа|прави|правят|пише|опиши|обясни|обобщи|разкажи|накратко|кратко|ми|го|я|в|във|е|и|за|какъв|каква|файл(?:а|ът|ове)?|код(?:а|ът)?|съдържанието|данните|данни|вътре|просто|моля|"
                    r"what|is|does|do|s|in|the|this|file|code|describe|explain|summari[sz]e|briefly|short(?:ly)?|contents?|data|it|me|of|inside|please|and)\b", re.IGNORECASE)
_LONG_ROWS, _LONG_LINES, _MOST_LINES = 12, 80, 90


def overview_hint(request: str, workspace: Path) -> list[str]:
    names = list(dict.fromkeys(_ANY.findall(request or "")))
    if len(names) != 1 or not _ASK.search(request) or _CHANGE.search(request) or re.search(r"\w", _PLAIN.sub(" ", request.replace(names[0], " "))):
        return []
    name = names[0]
    fact = _data(name, workspace) if Path(name).suffix.lower() in (".csv", ".tsv", ".json") else _code(name, workspace)
    return [fact] if fact and redact(fact) == fact else []


def _data(name: str, workspace: Path) -> str:
    mark, rows = _table(name, workspace)
    if len(rows) - 1 <= _LONG_ROWS or any(len(r) != len(rows[0]) for r in rows):
        return ""
    parts = []
    for i, head in enumerate(rows[0][:12]):
        cells = [r[i].strip() for r in rows[1:]]
        full = [c for c in cells if c]
        numbers = [v for c in full if (v := _number(c, mark == ";")) is not None]
        kinds = list(dict.fromkeys(full))
        empty = f", празни {len(cells) - len(full)}" if len(full) < len(cells) else ""
        if full and len(numbers) == len(full):
            said = f"числа от {_shown(min(numbers))} до {_shown(max(numbers))}"
        elif len(kinds) <= 6 and len(kinds) < len(full):
            said = ", ".join(f"{k[:40]} ({full.count(k)})" for k in kinds)
        else:
            said = f"{len(kinds)} различни, напр. {', '.join(k[:40] for k in kinds[:2])}"
        parts.append(f"{head.strip()} — {said}{empty}")
    more = f"; и още {len(rows[0]) - 12} колони" if len(rows[0]) > 12 else ""
    return (f"Сметнато от Genesis: в {name} има {len(rows) - 1} записа с {len(rows[0])} полета: {'; '.join(parts)}{more}. "
            "Това стига за отговора — файлът няма нужда да се чете; не добавяй закономерности, които не са тук.")


def _blocks(name: str, text: str) -> list[tuple[str, int, int]] | None:
    """(име, начало, край) в знаци на функциите и класовете от най-горното ниво."""
    if not name.lower().endswith(".py"):
        return [(k, a, b) for k, (a, b, _) in _js_functions(text).items()]
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    starts = [0]
    for ln in text.split("\n"):
        starts.append(starts[-1] + len(ln) + 1)
    return [(n.name, starts[min([n.lineno, *(d.lineno for d in n.decorator_list)]) - 1], starts[n.end_lineno or n.lineno] - 1)
            for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]


def _code(name: str, workspace: Path) -> str:
    from genesis_agent import sandbox
    path = workspace / name
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or path.stat().st_size > 1_000_000 or sandbox.file_secret_reason(path):
            return ""
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""
    total = len(text.splitlines())
    blocks = _blocks(name, text) if total > _LONG_LINES else None
    if not blocks:
        return ""
    alike: dict[str, list[tuple[str, int, int]]] = {}
    for b in blocks:
        # f1 … f50 с едно и също тяло, само числото е друго.
        alike.setdefault(re.sub(r"\d+", "#", text[b[1]:b[2]]), []).append(b)
    out, at = [], 0
    first = {group[0][1]: group for group in alike.values()}
    for b in blocks:
        out.append(text[at:b[1]])
        group = first.get(b[1])
        if group and len(group) < 3:
            out += [text[x[1]:x[2]] + "\n" for x in group]
        elif group:
            out.append(f"{text[b[1]:b[2]]}\n(… и още {len(group) - 1} такива, само числото е друго: {group[1][0]} … {group[-1][0]})\n")
        at = b[2]
    shown = re.sub(r"\n{3,}", "\n\n", "".join([*out, text[at:]])).strip()
    if len(shown.splitlines()) > min(_MOST_LINES, total * 2 // 3):
        return ""
    return f"{name} е {total} реда с {len(blocks)} функции/класа. Ето го целия, само повторенията са събрани — няма нужда да го четеш:\n{shown}\n"


def brief_overview(request: str, result: str, workspace: Path) -> str:
    """Прочетен въпреки „няма нужда“: същото кратко вместо целия файл. Поиска ли го пак, получава го."""
    head = result.partition("\n")[0]
    names = list(dict.fromkeys(_ANY.findall(request or "")))
    if not head.startswith("[READ_FILE") or "|" in head or len(names) != 1 or not re.search(rf"(?:^|[\s/\\]){re.escape(Path(names[0]).name)}\]", head) \
            or not (hint := overview_hint(request, workspace)):
        return result
    _unseen(workspace, names)
    return f"{head}\n{hint[0]}\n(За част от него: [READ_FILE: {names[0]} | 1 | 80].)"
