"""Две искания в една заявка: „добави Клиент81 и махни Клиент3“ (жив qwen3:4b, 2027-01-02).

Моделът направи първото и отговори, че е направил и двете. Всяка част, която Genesis може да сметне
сам, минава през същите проверки; останалото е за модела."""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from genesis_agent.file_check import RenameValueCheck, RowsOffCheck
from genesis_agent.item_check import JsonItemCheck
from genesis_agent.line_check import LINE_CHECKS
from genesis_agent.list_check import TEXT_WARNING
from genesis_agent.table_check import (
    TABLE_CHECKS,
    KnownFileCheck,
    MergeCsvCheck,
)
from genesis_agent.text_check import ReplaceCheck, SetValueCheck

_VERB = (r"(?:добави|впиши|допиши|сложи|махни|изтрий|премахни|смени|промени|замени|направи|напиши|задай|подреди|сортирай|отметни|преименувай|увеличи|намали|поправи|запиши|създай|"
         r"add|append|insert|remove|delete|drop|change|set|replace|rename|sort|tick|mark|increase|decrease|make|fix|write|create|lower|raise|reduce)")
_BETWEEN = re.compile(rf"(?:\s*[,;.]\s+(?:и\s+|а\s+|and\s+)?|\s+(?:и|а|and)\s+)(?:(?:след\s+това|после|накрая|също|then|also)\s+)*(?={_VERB}\b)", re.IGNORECASE)
_EACH = re.compile(r"(?:(?:на|of)\s+)?(?P<who>\S.*?)\s+(?:на|to)\s+(?P<v>\S.*)", re.IGNORECASE)
_FILES = re.compile(r"(?<![\w./\\-])[\w./-]*\w\.(?:csv|tsv|json|md|txt|html?|ini|cfg|conf|ya?ml|toml|properties)\b", re.IGNORECASE)
# Само такива, които гледат един файл и при втори път не сменят нищо повече.
_SINGLE: tuple[type[KnownFileCheck], ...] = (*(c for c in TABLE_CHECKS if c is not MergeCsvCheck), ReplaceCheck, SetValueCheck, JsonItemCheck, *LINE_CHECKS, RowsOffCheck, RenameValueCheck)


def split_request(request: str) -> tuple[str, list[str]]:
    """(файлът, частите — всяка с името му); без файл — заявката е една или не е ясно."""
    names = list(dict.fromkeys(_FILES.findall(request or "")))
    if len(names) == 2:
        # „Махни Клиент3 от c.csv и напиши в notes.txt защо“: всяка част си има файл.
        pieces = [p.strip() for p in _BETWEEN.split(request.strip().rstrip(".!"))]
        own = [list(dict.fromkeys(_FILES.findall(p))) for p in pieces]
        # „… и запиши резултата в sorted.csv“ не е втора промяна, а къде отива първата.
        if len(pieces) != 2 or [len(o) for o in own] != [1, 1] or own[0] == own[1] or not all(re.match(rf"{_VERB}\b", p, re.IGNORECASE) for p in pieces) \
                or re.match(r"(?:запиши|създай|направи|save|create|make)\b", pieces[1], re.IGNORECASE) \
                or re.search(r"\b(?:резултат\w*|новия|новата|получен\w*|така|result|copy|копие)\b", pieces[1], re.IGNORECASE):
            return "", []
        return own[0][0], pieces
    if len(names) != 1:
        return "", []
    name = names[0]
    said = re.sub(rf"\s*(?:\b(?:в|във|от|in|from|inside)\s+)?[`'\"„“]?{re.escape(name)}[`'\"“”]?,?", " ", request).strip().rstrip(".!").strip()
    cuts = [m for m in _BETWEEN.finditer(said) if not (said[:m.start()].count('"') % 2 or said[:m.start()].count("„") > len(re.findall("[“”]", said[:m.start()])))]
    parts, at = [], 0
    for m in cuts:
        parts.append(said[at:m.start()])
        at = m.end()
    parts.append(said[at:])
    out: list[str] = []
    for part in parts:
        out += _twice(part.strip())
    if len(out) < 2 or not all(re.match(rf"{_VERB}\b", p, re.IGNORECASE) for p in out) or len(out) > 6:
        return "", []
    return name, [f"{p} {'от' if re.match(r'(?:махни|изтрий|премахни|remove|delete|drop)', p, re.IGNORECASE) else 'в'} {name}" for p in out]


def _twice(part: str) -> list[str]:
    """„Смени цената на Стока 5 на 10 и на Стока 6 на 12“ — глаголът е казан веднъж."""
    if re.search(r"\s(?:и|and)\s+(?!на\s|of\s)", part):
        # „Смени port на 5433 и host на db.local“.
        verb = re.match(rf"(?P<what>{_VERB})\s+", part, re.IGNORECASE)
        pairs = re.split(r"\s*(?:,\s*|\s(?:и|and)\s+)", part[verb.end():]) if verb else []
        if verb and len(pairs) > 1 and all(re.fullmatch(r"[`'\"„“]?[A-Za-z_][\w.-]*[`'\"“”]?\s+(?:на|to|=)\s+\S+", p) for p in pairs):
            return [f"{verb['what']} {p}" for p in pairs]
    head = re.match(rf"(?P<what>{_VERB}\s+(?:the\s+)?[\w`'\"„“”]+)\s+(?=(?:на|of)\s)", part, re.IGNORECASE)
    if not head:
        return [part]
    rest = re.split(r"\s*(?:,|\s(?:и|and))\s+(?=(?:на|of)\s)", part[head.end():])
    if len(rest) < 2 or not all((m := re.match(r"(?:на|of)\s+(.+)$", r, re.IGNORECASE)) and _EACH.fullmatch(m[1]) for r in rest):
        return [part]
    return [f"{head['what']} {r}" for r in rest]


def known_part(part: str, root: Path, name: str) -> KnownFileCheck | None:
    """Проверката, която знае какъв трябва да стане `name` след тази част."""
    for kind in _SINGLE:
        check = kind(part, root)
        if check.name == name and check.wrong():
            return check
    return None


class PartsCheck(KnownFileCheck):
    """Частите, които се смятат; ако са всичките, готовият файл е един."""

    warn, said = TEXT_WARNING, "е сменено в"

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        name, parts = split_request(request)
        self._later, self._rest, self._took = list[str](), "", False
        if not name:
            return
        self._path = root / name
        try:
            if not self._path.resolve().is_relative_to(root.resolve()):
                return
        except OSError:
            return
        text = self._text()
        if not text.strip():
            return
        known, facts = list[str](), list[str]()
        with tempfile.TemporaryDirectory() as made:
            copy = Path(made).resolve()
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            (copy / name).write_text(text, encoding="utf-8", newline="\n")
            for part in parts:
                if found := known_part(part, copy, name):
                    known.append(part)
                    # Без тях: „променена от 9.0 на 10.0“, а цената беше 35.5 (жив qwen3:4b, 2027-01-02).
                    facts.append(found.what.format(rows=len(found._want) - 1, source=name, target=name))
                    (copy / name).write_text("\n".join(found._want) + "\n", encoding="utf-8", newline="\n")
            final = (copy / name).read_text(encoding="utf-8").splitlines()
        if len(known) == len(parts):
            self._sources = [name]
            self.what = " ".join(dict.fromkeys(facts)).replace("{", "{{").replace("}", "}}")
            self._knows(name, final)
        elif known:
            self._later, self.name, self._from = known, name, name
            self._rest = "; ".join(self._bare(p) for p in parts if p not in known)

    def _next(self) -> KnownFileCheck | None:
        """Следващата неизпълнена част, сметната от файла, какъвто е сега."""
        for part in self._later:
            if found := known_part(part, self._root, self.name):
                return found
        return None

    def partly(self) -> bool:
        return bool(self._later)

    def hint(self) -> str:
        if not self._later:
            return super().hint()
        # „Ти направи само останалото“ не стигна: тръгна да маха Клиент3 с целия файл, над 200 s (1 от 2).
        mine = "; ".join(self._bare(p) for p in self._later)
        return f"\n\n(Твоята работа сега е само: {self._rest}. Другото — {mine} — Genesis го прави сам след това; не го прави ти.)"

    def _bare(self, part: str) -> str:
        return " ".join(re.sub(rf"\s+(?:в|от)\s+{re.escape(self.name)}$", "", part).split())

    def wrong(self) -> str:
        if not self._later:
            return super().wrong()
        self._expected = []
        found = self._next()
        if not found:
            return ""
        said = found.wrong()
        self._expected = found._expected
        return said

    def after(self, results: list[str]) -> str:
        if not self._later:
            return super().after(results)
        if self._took and not self.wrong():
            # Иначе: „Махането на Клиент3 е изключено от задачата и не е изпълнено“ при махнат ред (2 от 3).
            self._took = False
            return (f"\n\n(Записано е от Genesis: {'; '.join(self._bare(p) for p in self._later)} — направено е. Така заявката е изпълнена цялата: {self._rest}; "
                    f"{'; '.join(self._bare(p) for p in self._later)}. Кажи го на потребителя с едно изречение, без инструменти.)")
        if self._reminded or not any(self.name in r.split("]", 1)[0] for r in results) or not self.wrong():
            return ""
        self._reminded += 1
        return self.hint()

    def brief(self, result: str) -> str:
        return result if self._later else super().brief(result)

    def short(self, reply: str) -> str:
        return reply if self._later else super().short(reply)

    def shown(self, reply: str) -> str:
        if not self._later:
            return super().shown(reply)
        found = self._next()
        written = found.shown(reply) if found else ""
        self._took = self._took or bool(written)
        return written

    def _fine(self, now: list[str], want: list[str]) -> bool:
        return now == want
