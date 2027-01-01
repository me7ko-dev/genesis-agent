"""Сбор, средно и граници на числова колона — сметнати от файла, не наум.

Жив qwen3:4b, 2027-01-01: „общата сума на amount в sales.csv“ (30 реда) → изписа
верните събираеми и „= 1524.0“, а са 1965."""
from __future__ import annotations

import csv
import io
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

_STAT = re.compile(r"\b(?:сума\w*|сбор\w*|общо|средн\w*|най-(?:голям|малк|висок|ниск)\w*|максимал\w*|минимал\w*|"
                   r"sum|total|average|mean|max(?:imum)?|min(?:imum)?|highest|lowest|largest|smallest)\b", re.IGNORECASE)
# Условие („за София“, „над 10“) или групиране: сборът на всички редове би подвел.
_PART = re.compile(r"\b(?:за(?!\s+(?:цял|всички))|само|където|при|над|под|между|след|преди|без|всеки|всяк\w+|групир\w*|първ\w*|последн\w*|"
                   r"only|where|for|above|below|over|under|between|after|before|without|each|every|per|by|first|last)\b", re.IGNORECASE)
_CHANGE = re.compile(r"\b(?:напиши|направи|добави|създай|запиши|функци\w*|скрипт\w*|програм\w*|колона\s+\w+,\s+ко\w+|"
                     r"write|make|create|add|function|script)\b", re.IGNORECASE)
_FILE = re.compile(r"(?<![\w./\\-])[\w./\\-]*\w\.(?:csv|tsv)\b", re.IGNORECASE)


def _number(cell: str, comma: bool) -> Decimal | None:
    try:
        value = Decimal(cell.strip().replace(",", ".") if comma else cell.strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _shown(value: Decimal) -> str:
    return f"{value:f}".rstrip("0").rstrip(".") if "." in f"{value:f}" else f"{value:f}"


def column_hint(request: str, workspace: Path) -> list[str]:
    """Само при точно една спомената числова колона и без условие кои редове."""
    from genesis_agent import sandbox
    names = list(dict.fromkeys(_FILE.findall(request)))
    asked = _FILE.sub(" ", request)
    if len(names) != 1 or not _STAT.search(asked) or _PART.search(asked) or _CHANGE.search(asked):
        return []
    path = workspace / names[0]
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() \
                or path.stat().st_size > 5_000_000 or sandbox.file_secret_reason(path):
            return []
        text = path.read_text(encoding="utf-8-sig")
        head = text.split("\n", 1)[0]
        mark = max((",", ";", "\t"), key=head.count)                # Excel на български пише с „;“ и 12,50
        rows = [r for r in csv.reader(io.StringIO(text), delimiter=mark) if any(c.strip() for c in r)]
    except (OSError, ValueError, csv.Error):
        return []
    if len(rows) < 2 or any(len(r) != len(rows[0]) for r in rows):
        return []
    said = [i for i, name in enumerate(rows[0]) if name.strip()
            and re.search(rf"(?<!\w){re.escape(name.strip())}(?!\w)", asked, re.IGNORECASE)]
    if len(said) != 1:
        return []
    cells = [r[said[0]] for r in rows[1:]]
    values = [v for c in cells if (v := _number(c, mark == ";")) is not None]
    empty = sum(not c.strip() for c in cells)
    if not values or len(values) + empty != len(cells):
        return []
    total = sum(values, Decimal(0))
    mean = round(total / len(values), 4)
    return [f"Сметнато от Genesis за {rows[0][said[0]].strip()} в {names[0]} ({len(values)} числа"
            + (f", {empty} празни" if empty else "") + f"): сума {_shown(total)}, средно {_shown(mean)}, "
            f"най-малко {_shown(min(values))}, най-голямо {_shown(max(values))}."]
