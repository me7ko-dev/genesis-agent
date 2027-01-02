"""Цели файлове, които се знаят от заявката: копие, края на дневник, по файл за всеки град.

Жив qwen3:4b, 2027-01-02: нула от пет за под 110 s — все преписване на 60–90 реда."""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from genesis_agent.file_facts import WHOLE_ANSWER, _table
from genesis_agent.list_check import TABLE_WARNING
from genesis_agent.table_check import KnownFileCheck, _named, _Table
from genesis_agent.text_check import _TextCheck

_F = r"[`'\"„“]?(?P<{}>[\w./-]*\w\.(?:csv|tsv|json|txt|log|md|ya?ml|toml|ini|cfg|conf|py|jsx?|tsx?|html?|css))[`'\"“”]?"
_PLEASE = r"\s*(?:моля\s+|please\s+)?"
_ROWS_OFF = re.compile(rf"{_PLEASE}(?:изтрий|махни|премахни|delete|remove|drop)\s+(?:the\s+)?(?:(?P<last>последните|last)|първите|first)\s+(?P<n>\d{{1,4}})\s+(?:реда|lines|rows)\s+(?:от|в|на|from|in|of)\s+{_F.format('f')}\s*[.!]?\s*", re.IGNORECASE)
_COPY = re.compile(rf"{_PLEASE}(?:копирай|направи\s+копие\s+(?:на|от)|copy|make\s+a\s+copy\s+of)\s+{_F.format('a')}\s+(?:като|в|във|под\s+името|с\s+име|to|as|into)\s+{_F.format('b')}"
                   r"(?:\s*(?:,\s*(?:и\s+|and\s+)?|\s(?:и|and)\s+)(?P<rest>.+?))?\s*[.!]?\s*", re.IGNORECASE)
_IN_THE_COPY = re.compile(rf"\s*(?:,?\s*(?:само|единствено|only)\s+)?(?:в|във|in)\s+(?:новия(?:\s+файл)?|новото|него|копието|{_F.format('b')}|the\s+(?:new\s+(?:one|file)|copy)|it)(?!\w)", re.IGNORECASE)
_WHO = r"(?:[„“\"'`](?P<{0}q>[^„“”\"'`]+)[“”\"'`]|(?P<{0}w>[A-ZА-Я][\w.-]*(?:\s+[\w.-]+)*?))"
_RENAME = re.compile(rf"{_PLEASE}(?:преименувай|rename)\s+{_WHO.format('a')}\s+(?:на|to)\s+{_WHO.format('b')}\s+(?:в|във|in)\s+{_F.format('f')}\s*[.!]?\s*", re.IGNORECASE)
_SPLIT = re.compile(rf"{_PLEASE}(?:раздели|split)\s+{_F.format('f')}\s+(?:(?:на|в|into)\s+)?(?:(?:отдел[её]?н\w*|separate|one|по\s+един)\s+)?(?:файл\w*\s+|files?\s+)?(?:за\s+вс(?:еки|яка|яко)|по|by|per|for\s+each)\s+(?P<by>[\w ]+?)\s*[.!]?\s*", re.IGNORECASE)
_MOST_FILES = 20


class RowsOffCheck(_TextCheck):
    """„Изтрий последните 5 реда от log.txt“: 85 реда наново, над 110 s."""

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        m = _ROWS_OFF.fullmatch(request or "")
        kind = Path(m["f"]).suffix.lower() if m else ""
        if not m or kind not in (".txt", ".log", ".md", ".csv", ".tsv"):
            return
        lines, count = self._source(m["f"]).rstrip("\n").splitlines(), int(m["n"])
        top = lines[:1] if kind in (".csv", ".tsv") else []
        rest = lines[len(top):]
        if not 0 < count < len(rest):
            return
        gone = rest[-count:] if m["last"] else rest[:count]
        self.what = f"От {len(lines)} реда на {m['f']} се махат {count}: от „{gone[0][:60]}“ до „{gone[-1][:60]}“.".replace("{", "(").replace("}", ")")
        self._sources = [m["f"]]
        self._knows(m["f"], top + (rest[:-count] if m["last"] else rest[count:]))

    def _done(self, text: str) -> bool:
        return False

    def _still(self, text: str) -> str:
        return f"трябва да остане с {len(self._want)} реда, а е с {len(text.splitlines())}"


class CopyCheck(_TextCheck):
    """„Копирай config.json като prod.json и смени port на 9000 само в новия“: 72 реда през модела, над 110 s."""

    said = "има в"

    def __init__(self, request: str, root: Path) -> None:
        from genesis_agent.parts_check import known_part
        super().__init__(request, root)
        m = _COPY.fullmatch(request or "")
        if not m or m["a"] == m["b"] or Path(m["a"]).suffix.lower() != Path(m["b"]).suffix.lower() or (root / m["b"]).exists() or self._source(m["b"]):
            return
        text = self._source(m["a"])
        if not text.strip():
            return
        want, self.what = text.splitlines(), f"{m['b']} е копие на {m['a']}."
        if m["rest"]:
            asked = _IN_THE_COPY.sub(" ", m["rest"]).strip()
            if m["a"] in asked or not re.search(r"\w", asked):
                return
            name = Path(m["b"]).name
            with tempfile.TemporaryDirectory() as made:
                copy = Path(made).resolve()
                (copy / name).write_text(text, encoding="utf-8", newline="\n")
                done = known_part(f"{asked} в {name}", copy, name)
            if not done:
                return
            want = done._want
            self.what += " " + done.what.format(rows=len(want) - 1, source=m["b"], target=m["b"])
        self.what = self.what.replace("{", "{{").replace("}", "}}")
        self._sources = [m["a"]]
        self._knows(m["b"], want)

    def _done(self, text: str) -> bool:
        return False

    def _still(self, text: str) -> str:
        return "не е исканото копие" if text else "още го няма"


class RenameValueCheck(_TextCheck):
    """„Преименувай Стока 5 на Хляб в items.json“ — цяла стойност, не част от „Стока 50“."""

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        m = _RENAME.fullmatch(request or "")
        if not m or not (text := self._source(m["f"])):
            return
        old, new = (m["aq"] or m["aw"]).strip(), (m["bq"] or m["bw"]).strip()
        kind = Path(m["f"]).suffix.lower()
        self._old, self._now = old, new
        if kind == ".json":
            want = re.sub(rf"(?<![\\\w]){re.escape(json.dumps(old, ensure_ascii=False))}(?!\s*:)", lambda _: json.dumps(new, ensure_ascii=False), text)
        elif kind in (".csv", ".tsv") and (table := _Table(text)).rows and '"' not in text and table.mark not in new:
            want = "\n".join([table.lines[0], *(table.mark.join(new if c == old else c for c in r) for r in table.rows[1:])])
        else:
            return
        if want == text or want.splitlines() == text.splitlines() or new in text:
            return                          # няма го, или новото име вече е нечие
        places = want.count(new)
        self.what = f"{old} се среща {places} {'път' if places == 1 else 'пъти'} в {m['f']} и става {new}.".replace("{", "(").replace("}", ")")
        self._sources = [m["f"]]
        self._knows(m["f"], want.splitlines())

    def _done(self, text: str) -> bool:
        return False

    def _still(self, text: str) -> str:
        return f"„{self._old}“ трябва да стане „{self._now}“, а другото да остане"


class SplitCheck(KnownFileCheck):
    """„Раздели c.csv на отделен файл за всеки град“: всички редове още веднъж, над 110 s."""

    warn = TABLE_WARNING

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        self._files: dict[str, list[str]] = {}
        m = _SPLIT.fullmatch(request or "")
        if not m or Path(m["f"]).suffix.lower() not in (".csv", ".tsv"):
            return
        self._path = root / m["f"]
        try:
            if not self._path.resolve().is_relative_to(root.resolve()):
                return
        except OSError:
            return
        table = _Table(self._text())
        by = [i for i, h in enumerate(table.head) if re.fullmatch(_named(h), m["by"].strip(), re.IGNORECASE)]
        if len(by) != 1:
            return
        for line, row in zip(table.lines[1:], table.rows[1:], strict=True):
            self._files.setdefault(row[by[0]], [table.lines[0]]).append(line)
        made = {(Path(m["f"]).parent / f"{v}{Path(m['f']).suffix}").as_posix(): rows for v, rows in self._files.items()}
        if not 1 < len(made) <= _MOST_FILES or len({n.lower() for n in made}) != len(made) or any(not re.fullmatch(r"\w[\w -]*", v) for v in self._files) or any((root / n).exists() for n in made):
            self._files = {}
            return
        self._files, self._sources = made, [m["f"]]
        self._want, self.name, self._from = table.lines, ", ".join(made), m["f"]
        self.what = "; ".join(f"{n} — {len(r) - 1} реда" for n, r in made.items()) + ", всеки със заглавния ред."
        self.said = "има в"

    def _here(self, name: str) -> list[str]:
        try:
            return [ln.strip() for ln in (self._root / name).read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
        except (OSError, ValueError):
            return []

    def wrong(self) -> str:
        left = [n for n, rows in self._files.items() if self._here(n) != rows]
        self._expected = self._files[left[0]] if left else []
        return f"{', '.join(left)} — не са с редовете от {self._from}" if left else ""

    def shown(self, reply: str) -> str:
        if self._taken or (reply or "").rstrip().endswith("?") or not self.wrong() or not self._ready():
            return ""
        self._taken = True
        # Каквото моделът вече е записал сам, не се презаписва на сляпо.
        return "\n".join(f"[WRITE_FILE: {n}]\n" + "\n".join(rows) + "\n[END_WRITE]" for n, rows in self._files.items() if not (self._root / n).exists())

    def short(self, reply: str) -> str:
        return f"Genesis записва {self.name} с готовите редове." if self._taken and reply.startswith("[WRITE_FILE: ") else reply


FILE_CHECKS: tuple[type[KnownFileCheck], ...] = (RowsOffCheck, CopyCheck, RenameValueCheck, SplitCheck)

_DATA = re.compile(r"(?<![\w./\\-])[\w./-]*\w\.(?:csv|tsv|json)\b", re.IGNORECASE)
_BOTH = re.compile(r"\b(?:общи(?:те)?|и\s+в\s+двата|ги\s+има\s+и\s+в|има\s+и\s+в|common|both)\b|\bи\s+в\s+\S+,?\s+и\s+в\s", re.IGNORECASE)
_ONLY = re.compile(r"(?:\bв|\bin)\s+(?P<a>\S+?),?\s+(?:но\s+|а\s+|but\s+|and\s+)?(?:(?:ги\s+|го\s+|я\s+)?(?:няма|липсва\w*)|не\s+са|not|missing)\s+(?:в|във|in|from)\s+(?P<b>\S+)", re.IGNORECASE)
_WHICH = re.compile(r"\b(?:кои|кой|коя|колко|какви|които|има\s+ли|which|what|who|how\s+many|are\s+there|list|изброй|покажи)\b", re.IGNORECASE)
_WRITES = re.compile(r"\b(?:запиши|създай|направи|добави|махни|изтрий|обедини|напиши|скрипт\w*|функци\w*|write|save|create|add|remove|delete|merge|script|function)\b", re.IGNORECASE)


def common_hint(request: str, workspace: Path) -> list[str]:
    """„Кои клиенти ги има и в a.csv, и в b.csv?“ — 120 реда, сравнявани наум, над 110 s."""
    names = list(dict.fromkeys(_DATA.findall(request or "")))
    if len(names) != 2 or not _WHICH.search(request) or _WRITES.search(request):
        return []
    only = _ONLY.search(request)
    if not only and not _BOTH.search(request) or only and {only["a"].strip("`'\"„“”,"), only["b"].strip("`'\"„“”,.?!")} != set(names):
        return []
    if only and names[0] != only["a"].strip("`'\"„“”,"):
        names.reverse()
    rows = [_table(n, workspace)[1] for n in names]
    if any(len(r) < 2 or any(len(x) != len(r[0]) for x in r) for r in rows):
        return []
    heads = [[h.strip() for h in r[0]] for r in rows]
    shared = [h for h in heads[0] if h in heads[1]]
    said = [h for h in shared if re.search(_named(h), request, re.IGNORECASE)]
    if not shared or len(said) > 1:
        return []
    key = (said or shared)[0]
    first, second = ([r[h.index(key)].strip() for r in t[1:]] for t, h in zip(rows, heads, strict=True))
    found = [v for v in dict.fromkeys(first) if v and (v not in second if only else v in second)]
    where = f"са в {names[0]}, но ги няма в {names[1]}" if only else f"са и в {names[0]}, и в {names[1]}"
    from genesis_agent.notifier import redact
    fact = f"Сметнато от Genesis по колоната {key}: {len(found)} {where}{': ' + ', '.join(found[:60]) if found else ''}{' …' if len(found) > 60 else ''}. {WHOLE_ANSWER}"
    return [fact] if redact(fact) == fact else []
