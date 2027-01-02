"""Едно нещо в дълъг файл: запис в JSON списък, нов раздел в страница (жив qwen3:4b, 2027-01-02).

„Смени цената на Стока 30 на 99 в items.json“ — моделът преписваше 300 реда и не стигаше до края за
200 s (5 от 5). Смяната и изтриването Genesis ги смята и записва; за ново нещо моделът праща само него."""
from __future__ import annotations

import json
import re
import textwrap
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from genesis_agent.table_check import _SET_CELL, _named, _unseen
from genesis_agent.text_check import _LONG, _TextCheck

_ADD = re.compile(r"\s*(?:моля\s+|please\s+)?(?:добави|впиши|допиши|сложи|add|append|insert)\b", re.IGNORECASE)
_JSON_FILE = re.compile(r"[\w./-]*\w\.json\b", re.IGNORECASE)
_PAGE_FILE = re.compile(r"[\w./-]*\w\.(?:html?|md)\b", re.IGNORECASE)
_NOT_ONE = re.compile(r"\b(?:всички|всичките|всеки|всяка|всяко|освен|без|или|функци\w*|скрипт\w*|поле(?:то)?|ключ\w*|all|every|each|except|or|function|script|field|key)\b", re.IGNORECASE)


def _items(data: Any) -> list[dict[str, Any]]:
    """Списъкът със записи: самият файл или единственият списък в него. Празно — не е ясно."""
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        data = lists[0] if len(lists) == 1 else []
    if not isinstance(data, list) or len(data) < 2 or not all(isinstance(d, dict) and d for d in data):
        return []
    return data


def _json_style(text: str) -> tuple[Any, Callable[[Any], str]] | None:
    """(данните, как се пишат обратно) — само ако непромененият файл излиза буква по буква същият:
    иначе смяна на една цена би пренаредила целия файл."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    tail = text[len(text.rstrip()):]

    def rows(indent: str, plain: bool) -> Callable[[Any], str]:
        return lambda d: "[\n" + ",\n".join(indent + json.dumps(x, ensure_ascii=plain) for x in d) + "\n]" + tail

    def whole(indent: int | str | None, plain: bool) -> Callable[[Any], str]:
        return lambda d: json.dumps(d, ensure_ascii=plain, indent=indent) + tail
    ways = [whole(i, p) for p in (False, True) for i in (2, 4, "\t", None)]
    if isinstance(data, list):
        ways += [rows(i, p) for p in (False, True) for i in ("  ", "    ", "\t", "")]
    return next(((data, way) for way in ways if way(data) == text), None)


_DELETE_ONE = re.compile(r"\s*(?:моля\s+|please\s+)?(?:изтрий|махни|премахни|delete|remove)\s+(?P<who>\S.*?)\s*(?:\s(?:от|from|in|в))?\s*[.!]?\s*", re.IGNORECASE)


class JsonItemCheck(_TextCheck):
    """Един запис в JSON списък се сменя или маха."""

    what = "Записът е точно един."

    def __init__(self, request: str, root: Path) -> None:
        super().__init__(request, root)
        names = list(dict.fromkeys(_JSON_FILE.findall(request or "")))
        said = (request or "").replace(names[0], " ") if names else ""
        if len(names) != 1 or _NOT_ONE.search(said) or not (style := _json_style(self._source(names[0]))):
            return
        self._data, write = style
        items = _items(self._data)
        if items and (self._delete(said, items) or self._set(said, items)):
            self._sources = names
            self._knows(names[0], write(self._data).splitlines())

    def _fact(self, said: str) -> None:
        from genesis_agent.notifier import redact
        self.what = redact(said).replace("{", "{{").replace("}", "}}")      # минава през format()

    @staticmethod
    def _who(items: list[dict[str, Any]], who: str) -> int:
        """Кой запис се има предвид; -1 — никой или не само един."""
        who = who.strip().strip("`'\"„“”")
        by_key = re.fullmatch(r"(?:\w+\s+){0,2}(?:с|със|with)\s+(?P<k>\w+)\s*=?\s*(?P<v>\S.*)", who)
        found = [n for n, d in enumerate(items) for k, v in d.items() if not isinstance(v, (bool, dict, list)) and v is not None
                 and (str(v).lower() == who.lower() and isinstance(v, str) or bool(by_key) and re.fullmatch(_named(k), by_key["k"], re.IGNORECASE)      # type: ignore[index]
                      and str(v).lower() == by_key["v"].strip("`'\"„“” ").lower())]                                                                    # type: ignore[index]
        return found[0] if len(found) == 1 else -1

    def _delete(self, said: str, items: list[dict[str, Any]]) -> bool:
        m = _DELETE_ONE.fullmatch(said)
        at = self._who(items, m["who"]) if m else -1
        if at < 0:
            return False
        # „Записът „Стока 5“ не е намерен … и се е изтрита“, „сменена от 30 на 99“ при цена 10.5
        # (жив qwen3:4b, 2027-01-02): моделът не е видял файла, затова фактът отива в заявката.
        self._fact(f"Намерен е точно един такъв запис: {json.dumps(items[at], ensure_ascii=False)[:300]}. Маха се той, остават {len(items) - 1}.")
        del items[at]
        self._now = f"са {len(items)} записа, а излишният още е там"
        return True

    def _set(self, said: str, items: list[dict[str, Any]]) -> bool:
        m = _SET_CELL.fullmatch(said)
        for key in items[0] if m else ():
            asked = re.fullmatch(rf"(?:the\s+)?[`'\"„“]?{_named(key)}[`'\"“”]?\s+(?:на|of|for)\s+(?P<who>.+?)\s+(?:(?:от|from)\s+(?P<was>\S+)\s+)?(?:на|да\s+(?:е|бъде|стане)|to|be)\s+"
                                 r"(?P<q>[`'\"„“]?)(?P<v>[^`'\"“”]+)[`'\"“”]?", m["rest"], re.IGNORECASE) if m else None
            if not asked:
                continue
            at, value = self._who(items, asked["who"]), asked["v"].strip()
            if at < 0 or key not in items[at] or not asked["q"] and " и " in f" {value} ":
                return False
            old = items[at][key]
            if asked["was"] and asked["was"].strip("`'\"„“”").lower() != str(old).lower():
                return False
            new = self._like(old, value)
            if new is None or new == old and type(new) is type(old):
                return False
            self._fact(f"{key} на {asked['who'].strip()} се сменя от {old} на {value}.")
            items[at][key] = new
            self._now = f"{key} още не е {value}"
            return True
        return False

    @staticmethod
    def _like(old: Any, value: str) -> Any:
        """Новата стойност от същия вид като старата; None — не е ясно („на по-малко“ за число)."""
        if isinstance(old, str):
            return value
        if isinstance(old, bool):
            return {"true": True, "да": True, "false": False, "не": False}.get(value.lower())
        if isinstance(old, (int, float)) and re.fullmatch(r"-?(?:0|[1-9]\d*)(?:[.,]\d+)?", value):
            return float(value.replace(",", ".")) if re.search(r"[.,]", value) else int(value)
        return None

    def _done(self, text: str) -> bool:
        try:
            return bool(json.loads(text) == self._data)
        except (ValueError, RecursionError):
            return False

    def _still(self, text: str) -> str:
        return self._now


def new_item(body: str, source: str, asked: str) -> tuple[str, str] | None:
    """EDIT_FILE само с новия запис за JSON списък: отива последен, останалото е буква по буква."""
    from genesis_agent.tool_schemas import _WHOLE_FENCE_RE
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    style = _json_style(source) if _ADD.match(asked) else None
    try:
        new = json.loads((fenced[1] if fenced else body).strip().strip(",").strip())
    except (ValueError, RecursionError):
        return None
    new = new if isinstance(new, list) else [new]
    items = _items(style[0]) if style else []
    if not style or not items or not 1 <= len(new) <= 20 or any(not isinstance(d, dict) or set(d) != set(items[0]) or d in items for d in new):
        return None
    if "id" in items[0] and {str(d["id"]) for d in new} & {str(d.get("id")) for d in items}:
        return None                         # същият номер: нов вид на стар запис или грешка
    items += [{k: d[k] for k in items[0]} for d in new]
    return source, style[1](style[0])


_VOID = frozenset(("br", "hr", "img", "input", "meta", "link", "source", "area", "base", "col", "embed", "track", "wbr"))


class _Tags(HTMLParser):
    """Най-горните тагове на откъс и дали всичко отворено е затворено."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.open, self.roots, self.ids, self.fine = list[str](), list[str](), set[str](), True
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.ids |= {v for k, v in attrs if k == "id" and v}
        if not self.open:
            self.roots.append(tag)
        if tag not in _VOID:
            self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        self.fine = self.fine and bool(self.open) and self.open.pop() == tag

    def handle_data(self, data: str) -> None:
        if data.strip() and not self.open:
            self.fine = False


_AT_END = re.compile(r"\b(?:най-?\s?отдолу|най-?\s?долу|в\s+края|накрая|на\s+края|at\s+the\s+(?:end|bottom)|(?:нов\w*\s+)?(?:раздел|секция)|(?:new\s+)?section)\b", re.IGNORECASE)
_ELSEWHERE = re.compile(r"\b(?:след|преди|над|под|между|вътре|първ\w*|най-?\s?(?:отгоре|горе)|началото|after|before|above|below|between|inside|first|top|beginning|start|всек\w+|each|every)\b", re.IGNORECASE)


def _adds_at_end(request: str, files: re.Pattern[str]) -> str:
    """Файлът, на чийто край се добавя; "" — друга заявка."""
    names = list(dict.fromkeys(files.findall(request or "")))
    said = re.sub(r"[„\"“][^„“”\"\n]*[“”\"]", " ", files.sub(" ", request or ""))
    return names[0] if len(names) == 1 and _ADD.match(said) and _AT_END.search(said) and not _ELSEWHERE.search(said) else ""


def new_block(body: str, source: str, asked: str, markdown: bool) -> tuple[str, str] | None:
    """EDIT_FILE само с новия раздел: след последния такъв, преди края на страницата."""
    from genesis_agent.tool_schemas import _WHOLE_FENCE_RE
    fenced = _WHOLE_FENCE_RE.fullmatch(body)
    new = textwrap.dedent((fenced[1] if fenced else body).replace("\r\n", "\n")).strip("\n").rstrip()
    if not new or not _adds_at_end(asked, _PAGE_FILE) or "…" in new or re.search(r"^\s*\.\.\.\s*$", new, re.MULTILINE):
        return None
    if markdown:
        head = new.split("\n", 1)[0]
        if not re.match(r"#{1,6}\s+\S", head) or "\n" not in new or head.strip() in (ln.strip() for ln in source.split("\n")):
            return None
        return source, f"{source.rstrip()}\n\n{new}\n"
    tags = _Tags(new)
    ends = list(re.finditer(r"</body\s*>", source, re.IGNORECASE))
    if not tags.fine or tags.open or not tags.roots or len(ends) != 1 or {"html", "head", "body", "footer", "script", "style"} & set(tags.roots) \
            or re.search(r"<(?:pre|textarea)\b", new, re.IGNORECASE) or any(re.search(rf"""\bid\s*=\s*["']{re.escape(i)}["']""", source) for i in tags.ids):
        return None
    page = source[:ends[0].start()].rstrip()
    while (last := re.search(r"<(script|footer)\b(?:(?!<\1\b).)*?</\1\s*>$|<!--(?:(?!-->).)*-->$", page, re.IGNORECASE | re.DOTALL)):
        page = page[:last.start()].rstrip()
    # Братята му са в <main>/<div>: там е и мястото му, не след тях.
    inner = re.sub(r"(?:\s*</(?:main|div|article)\s*>)+$", "", page, flags=re.IGNORECASE)
    if inner.lower().endswith(f"</{tags.roots[0]}>"):
        page = inner
    row = page.rsplit("\n", 1)[-1]
    pad = row[:len(row) - len(row.lstrip())] if row.strip().startswith("</") or not row.strip().startswith("<body") else ""
    return source, page + "\n" + textwrap.indent(new, pad) + ("" if source[len(page):].startswith("\n") else "\n") + source[len(page):]


def _long(name: str, workspace: Path) -> str:
    from genesis_agent import sandbox
    path = workspace / name
    try:
        if not path.resolve().is_relative_to(workspace.resolve()) or not path.is_file() or path.stat().st_size > 5_000_000 or sandbox.file_secret_reason(path):
            return ""
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, ValueError):
        return ""
    return text if len(text.splitlines()) > _LONG else ""


def only_new_hint(request: str, workspace: Path) -> list[str]:
    """„Добави в items.json стока …“, „Добави раздел … най-отдолу в index.html“: само новото."""
    from genesis_agent.notifier import redact
    asked = request or ""
    names = list(dict.fromkeys(_JSON_FILE.findall(asked)))
    if len(names) == 1 and _ADD.match(asked) and not _NOT_ONE.search(_JSON_FILE.sub(" ", asked)) and not _PAGE_FILE.search(asked):
        text = _long(names[0], workspace)
        style = _json_style(text) if text else None
        items = _items(style[0]) if style else []
        if not items or redact(last := json.dumps(items[-1], ensure_ascii=False)) != last or len(last) > 600:
            return []
        return [(f"{names[0]} е списък с {len(items)} записа, последният е {last} — не го чети и не го преписвай. Прати само новия запис със същите ключове, "
                 f"Genesis го слага накрая:\n[EDIT_FILE: {names[0]}]\n{{…}}\n[END_EDIT]")]
    if name := _adds_at_end(asked, _PAGE_FILE):
        text = _long(name, workspace)
        if name.lower().endswith(".md"):
            heads = [ln for ln in text.splitlines() if re.match(r"#{1,6}\s", ln)]
            like = heads[-1] if heads else ""
        else:
            blocks = re.findall(r"^[ \t]*(<section\b(?:(?!<section\b).)*?</section>)", text, re.IGNORECASE | re.DOTALL | re.MULTILINE)
            like = textwrap.dedent(blocks[-1]) if blocks and len(blocks[-1]) < 1500 and re.search(r"</body\s*>", text, re.IGNORECASE) else ""
        if not like or redact(like) != like:
            return []
        return [(f"{name} е {len(text.splitlines())} реда — не го чети и не го преписвай. Последният раздел в него е:\n{like}\n"
                 f"Прати само новия раздел по същия начин, Genesis го слага най-отдолу:\n[EDIT_FILE: {name}]\nновият раздел\n[END_EDIT]")]
    return []


def brief_page(request: str, result: str, workspace: Path) -> str:
    """Прочетен въпреки „не го чети“: началото, краят и напомнянето — без 250 реда за преписване."""
    head, _, body = result.partition("\n")
    rows = body.splitlines()
    name = next((n for n in (*_JSON_FILE.findall(request or ""), *_PAGE_FILE.findall(request or "")) if n in head), "")
    if not head.startswith("[READ_FILE") or "|" in head or not name or len(rows) <= _LONG or not (hint := only_new_hint(request, workspace)):
        return result
    _unseen(workspace, [name])
    return "\n".join([head, *rows[:6], f"… (още {len(rows) - 12} реда)", *rows[-6:], hint[0]])
