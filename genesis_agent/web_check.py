"""
genesis_agent.web_check — бърза проверка на записан .html/.css/.js, върната
в резултата на WRITE_FILE/EDIT_FILE (както ruff за .py).

Защо (NEXT_STEPS, план Г.11; измерено 2026-09-28): задача „красив уеб сайт“ —
моделът записа три файла, прочете index.html, потърси `</article` и обяви, че
всичко „се отваря без грешки в браузър“. В страницата имаше og:image към
example.com, aria-label върху div без роля, цени в лева девет месеца след
еврото. Нито едно от тези не се вижда от unit тест, а всяко се вижда от
парсване на самия файл — за милисекунди, без браузър и без модел.

Само stdlib (+ `node --check`, ако node е на PATH). Нищо не блокира записа:
находките отиват при модела като бележка, той решава. Празен низ = чисто.
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

log = logging.getLogger("genesis.web_check")

WEB_SUFFIXES = {".html", ".htm", ".css", ".js", ".mjs"}
_MAX_FINDINGS = 12
# Първото пускане на node на Windows (Defender сканира) мина 10 s в CI и
# грешката в JS изчезна от бележката (2026-10-07). Чисто парсване е < 1 s.
_NODE_TIMEOUT = 30

# Елементи без затварящ таг и такива, чийто край HTML позволява да се пропусне
# — за тях липсващ `</x>` не е грешка.
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
         "source", "track", "wbr", "path", "circle", "rect", "line", "polyline",
         "polygon", "ellipse", "stop", "use"}
_OPTIONAL_END = {"p", "li", "dt", "dd", "option", "optgroup", "tr", "td", "th",
                 "thead", "tbody", "tfoot", "colgroup", "rt", "rp", "html", "head", "body"}
_LOCAL_REF_ATTRS = {("link", "href"), ("script", "src"), ("img", "src"), ("source", "src"),
                    ("video", "src"), ("audio", "src"), ("a", "href"), ("iframe", "src"),
                    ("use", "href")}
_PLACEHOLDER_HOST = re.compile(r"(^|\.)example\.(com|org|net)$|^(your|my)?domain\.", re.IGNORECASE)
# Цена в лева: „120 лв“, „120 лв.“, „BGN 120“. От 1 януари 2026 валутата е еврото
# (виж проверено знание bg_euro_bgn_conversion).
_LEV_PRICE = re.compile(r"\d[\d\s.,]*\s?(лв\.?|лева|BGN)(?![а-яa-z])|\bBGN\s?\d", re.IGNORECASE)
# Фиксираният курс „1 € = 1.95583 лв.“ в подножието не е цена (одит 2026-10-27:
# броеше се като „цена в лева“ и моделът го „поправяше“).
_FIXED_RATE = re.compile(r"1[.,]95583")


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, int]] = []
        self.mismatched: list[str] = []
        self.ids: dict[str, int] = {}
        self.refs: list[tuple[str, str]] = []
        self.external: list[str] = []
        self.img_no_alt = 0
        self.labels_for: set[str] = set()
        self.inputs: list[tuple[str, bool]] = []  # (id, has aria-label/title)
        self.html_lang: str | None = None
        self.has_viewport = self.has_title = self.has_description = self.has_charset = False
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs_list) -> None:
        attrs = {k: (v or "") for k, v in attrs_list}
        line = self.getpos()[0]
        if "id" in attrs:
            self.ids[attrs["id"]] = self.ids.get(attrs["id"], 0) + 1
        if tag == "html":
            self.html_lang = attrs.get("lang", "")
        elif tag == "meta":
            name = attrs.get("name", "").lower()
            self.has_viewport |= name == "viewport"
            self.has_description |= name == "description"
            self.has_charset |= "charset" in attrs or attrs.get("http-equiv", "").lower() == "content-type"
            prop = attrs.get("property", "").lower()
            if prop in ("og:image", "og:url") or name == "twitter:image":
                self.external.append(attrs.get("content", ""))
        elif tag == "title":
            self.has_title = True
        elif tag == "img" and "alt" not in attrs:
            self.img_no_alt += 1
        elif tag == "label" and attrs.get("for"):
            self.labels_for.add(attrs["for"])
        elif tag in ("input", "textarea", "select") and attrs.get("type") not in ("hidden", "submit", "button"):
            self.inputs.append((attrs.get("id", ""), bool(attrs.get("aria-label") or attrs.get("title"))))
        for (t, a) in _LOCAL_REF_ATTRS:
            if tag == t and attrs.get(a):
                self.refs.append((a, attrs[a]))
        if tag not in _VOID:
            self.stack.append((tag, line))

    def handle_startendtag(self, tag: str, attrs_list) -> None:
        # `<img ... />`: обработва се като начален таг, но не влиза в стека.
        self.handle_starttag(tag, attrs_list)
        if self.stack and self.stack[-1][0] == tag and tag not in _VOID:
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        names = [t for t, _ in self.stack]
        if tag not in names:
            self.mismatched.append(f"ред {self.getpos()[0]}: </{tag}> без отварящ таг")
            return
        while self.stack:
            open_tag, line = self.stack.pop()
            if open_tag == tag:
                break
            if open_tag not in _OPTIONAL_END:
                self.mismatched.append(f"ред {line}: <{open_tag}> не е затворен преди </{tag}>")

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.text.append(data)


def _is_local(ref: str) -> bool:
    parts = urlsplit(ref)
    return not (parts.scheme or ref.startswith(("//", "#", "{", "$")))


# Примерни данни, не сайт: скрейпърът си пише `sample.html` за тестовете. Измерено
# 2026-09-28 (bench fuel-prices): бележките за viewport/description и браузърната
# проверка го накараха да „разкраси“ примера от 769 на 6 996 знака, тестовете
# паднаха — 532 s и 215 хил. токена вместо ~100 s и ~46 хил.
# Само цяла дума в името (по `-`/`_`, с цифри след нея): `test` в testimonials,
# contest и latest, `data` в database и datasets, `mock` в mockups, `example` в
# examples правеха страниците на сайта „данни“ — без находки и без браузър
# (одит 2026-10-27). `page_2` остава данни (страници на скрейпър), `page2` — не.
_DATA_NAME = re.compile(r"(?:^|[-_])(?:sample|fixture|mock|dummy|example|test|data)\d*(?:[-_]|$)"
                        r"|^page_\d+$", re.IGNORECASE)
_DATA_DIRS = {"test", "tests", "fixtures", "fixture", "samples", "data", "testdata", "__snapshots__"}
_STYLED = re.compile(r"<link[^>]+stylesheet|<style[\s>]|<script[\s>]", re.IGNORECASE)


def is_site_page(path: Path, content: str) -> bool:
    """Страница, която хората ще отворят (стилизирана, не в tests/ и не „sample“),
    а не HTML като данни за друга програма."""
    if _DATA_NAME.search(path.stem) or _DATA_DIRS & {p.lower() for p in path.parts[:-1]}:
        return False
    return bool(_STYLED.search(content))


def check_html(path: Path, content: str) -> list[str]:
    c = _Collector()
    try:
        c.feed(content)
        c.close()
    except Exception as e:  # HTMLParser почти не хвърля; ако все пак — казваме го
        log.debug("HTMLParser хвърли", exc_info=True)
        return [f"HTML не се парсва: {e}"]
    found: list[str] = []
    found += c.mismatched[:4]
    found += [f"<{t}> на ред {ln} не е затворен" for t, ln in c.stack
              if t not in _OPTIONAL_END][:3]
    if not is_site_page(path, content):
        return found  # данни: само структурата, без SEO/достъпност/цени
    for ref_attr, ref in c.refs:
        if ref.startswith("#"):
            if len(ref) > 1 and unquote(ref[1:]) not in c.ids:
                found.append(f'връзка {ref_attr}="{ref}" води към id, което го няма')
            continue
        if not _is_local(ref) or ref.startswith(("mailto:", "tel:", "data:", "javascript:")):
            continue
        local = unquote(urlsplit(ref).path)
        if local.startswith("/"):
            # `/css/style.css` е спрямо корена на САЙТА, не на диска (одит
            # 2026-10-07: всяка такава връзка излизаше „няма такъв файл“).
            # Коренът не се знае — валидно е, ако файлът го има над страницата.
            exists = any((base / local.lstrip("/")).exists()
                         for base in [path.parent, *list(path.parent.parents)[:4]])
        else:
            exists = (path.parent / local).resolve().exists()
        if local and not exists:
            found.append(f'{ref_attr}="{ref}" — няма такъв файл до {path.name} (още ли предстои?)')
    for url in c.external:
        host = urlsplit(url).hostname or ""
        if not url or not urlsplit(url).scheme or _PLACEHOLDER_HOST.search(host):
            found.append(f'og/twitter мета сочи към заместител „{url or "(празно)"}" — счупена връзка')
    dup = [i for i, n in c.ids.items() if n > 1]
    if dup:
        found.append(f"повтарящи се id: {', '.join(dup[:5])}")
    if c.img_no_alt:
        found.append(f"{c.img_no_alt} <img> без alt")
    unlabeled = [i or "(без id)" for i, aria in c.inputs if not aria and i not in c.labels_for]
    if unlabeled:
        found.append(f"полета без <label for>: {', '.join(unlabeled[:5])}")
    if c.html_lang is not None and not c.html_lang:
        found.append("<html> без lang")
    if "<html" in content.lower():  # пълен документ, не фрагмент
        if not c.has_viewport:
            found.append('няма <meta name="viewport"> — на телефон ще е ситно')
        if not c.has_charset:
            found.append('няма <meta charset="utf-8"> — без него кирилицата може да излезе като „Ð”Ð¾…“')
        if not c.has_title:
            found.append("няма <title>")
        if not c.has_description:
            found.append('няма <meta name="description"> (търсачките показват него)')
    # Всички наведнъж: с една цена в бележката моделът оправяше по една на рунд
    # (2026-09-28: 4 рунда за 4 стаи).
    lev = [m.group(0).strip() for m in _LEV_PRICE.finditer(" ".join(c.text))
           if not _FIXED_RATE.search(m.group(0))]
    if lev:
        found.append(f"{len(lev)} {'цена' if len(lev) == 1 else 'цени'} в лева "
                     f"({', '.join(lev[:6])}) — от 1 януари 2026 "
                     "валутата в България е еврото; текущите цени са в € (EUR)")
    return found


_BUTTON = re.compile(r"<button\b(?P<a>[^>]*)>(?P<t>.*?)</button>", re.IGNORECASE | re.DOTALL)
_ACTS = re.compile(r"\b(?:on\w+|data-[\w-]+|popovertarget|commandfor|formaction|disabled|form)\b\s*=?|@click|v-on:|\btype\s*=\s*[\"']?(?:submit|reset)", re.IGNORECASE)
# Общ слушател (по таг, клас или делегиране) може да хваща и бутон, който не назовава.
_ANY_BUTTON = re.compile(r"querySelectorAll|getElementsBy|\.closest\(|\.target\b|\.matches\(|querySelector\([\"'`](?!#)|createElement|\bimport\b")


# Общ слушател или бутонът се взема по мястото си: не се знае, че е мъртъв.
_BY_PLACE = re.compile(r"\.closest\(|\.target\b|\.currentTarget\b|\.matches\(|tagName|[\"'`][^\"'`\n]*\bbutton\b[^\"'`<>\n]*[\"'`]\s*\)\s*(?:\.|\[|;|,|\))|(?:first|last)(?:Element)?Child|\.children\b|childNodes|(?:next|previous)(?:Element)?Sibling")


def _made_buttons(script: str) -> list[tuple[str, str]]:
    """Бутони, които самият скрипт създава и никой не слуша.

    Жив qwen3:4b, 2027-01-02: `li.innerHTML += '<button class="delete">Изтрий</button>'` и „бутон,
    който я маха“ — без нито един ред, който маха."""
    script = re.sub(r"/\*.*?\*/|^\s*//[^\n]*", "", script, flags=re.DOTALL | re.MULTILINE)
    made = list(re.finditer(r"(?:const|let|var)\s+([\w$]+)\s*=\s*document\.createElement\(\s*[\"'`]button[\"'`]\s*\)", script))
    found = []
    rest = re.sub(r"createElement\([^)]*\)", "", script)
    if _BY_PLACE.search(rest):
        return []
    for m in _BUTTON.finditer(script):
        names = [n for a in re.findall(r"\b(?:id|class|name|data-[\w-]+)\s*=\s*\\?[\"']([^\"'\\]*)", m["a"]) for n in a.split()]
        other = script[:m.start()] + script[m.end():]
        if names and _wired_too_early(script, m.start(), names):
            found.append((re.sub(r"<[^>]+>|\s+", " ", m["t"]).strip(), ""))
            continue
        if "${" in m["a"] or _ACTS.search(m["a"]) or any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", other) for n in names) \
                or re.search(r"querySelector|getElementsBy", other):
            continue
        found.append((re.sub(r"<[^>]+>|\s+", " ", m["t"]).strip(), ""))
    for m in made:
        name, other = re.escape(m[1]), script[:m.start()] + script[m.end():]
        # btn.onclick = …, attach(btn), { btn }: само append/textContent/className не са действие.
        uses = re.sub(rf"(?:append(?:Child)?|prepend|insertBefore|replaceChildren|before|after)\([^()]*\)|(?<![\w$]){name}\.(?:textContent|innerText|innerHTML|className|title|type|style(?:\.\w+)?)\s*=(?!=)|(?<![\w$]){name}\.classList\.add\([^()]*\)", "", other)
        if not re.search(rf"(?<![\w$.]){name}(?![\w$])", uses):
            said = re.search(rf"(?<![\w$]){name}\.(?:textContent|innerText|innerHTML)\s*=\s*[\"'`]([^\"'`\n]*)", other)
            found.append((said[1].strip() if said else "", ""))
    return found


def _wired_too_early(script: str, at: int, names: list[str]) -> bool:
    """Бутонът се ражда при клик, а `querySelectorAll('.delete').forEach(…)` най-горе се изпълнява веднъж,
    още преди да има такива (жив qwen3:4b, 2027-01-02, 1 от 3: „при клик изтрива задачата“)."""
    bare = re.sub(r"\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`", lambda s: "_" * len(s[0]), script)
    depth, start, tops = 0, 0, []
    for i, c in enumerate(bare):
        depth += (c in "{([") - (c in "})]")
        if depth == 0 and c in ";\n" and bare[start:i].strip():
            tops.append((start, i))
            start = i + 1
    tops.append((start, len(script)))
    mine = next((script[a:b] for a, b in tops if a <= at < b), "")
    if depth or not re.match(r"[^{]*(?:\.on\w+\s*=|\.addEventListener\()", mine):
        return False
    uses = [script[a:b] for a, b in tops if any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", script[a:b]) for n in names) and not a <= at < b]
    inside = re.sub(r"<[^>]*>", "", mine)
    return bool(uses) and not any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", inside) for n in names) \
        and all(re.match(r"\s*document\.querySelectorAll\([^)]*\)\.forEach\(", u) for u in uses)


def dead_buttons(path: Path, content: str) -> tuple[list[tuple[str, str]], str]:
    """([(надпис, id)], файлът със скрипта) — бутони, които никой код не споменава.

    Жив qwen3:4b, 2027-01-02: сложи `<button id="reset">Нулирай</button>`, app.js не пипна и
    обяви, че нулира. При всяко съмнение (общ слушател, външен скрипт, форма) — нищо."""
    page = re.sub(r"<!--.*?-->|<form\b.*?</form>", "", content, flags=re.DOTALL | re.IGNORECASE)
    code, file = [m[1] for m in re.finditer(r"<script\b(?![^>]*\bsrc\b)[^>]*>(.*?)</script>", page, re.DOTALL | re.IGNORECASE)], ""
    for src in re.findall(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)", page, re.IGNORECASE):
        try:
            local = path.parent / unquote(urlsplit(src).path).lstrip("/")
            if not _is_local(src) or local.stat().st_size > 300_000:
                return [], ""
            code.append(local.read_text(encoding="utf-8", errors="replace"))
            file = src
        except (OSError, ValueError):
            return [], ""
    text = "\n".join(code)
    found = _made_buttons(text)
    if found or _ANY_BUTTON.search(text):
        return found, file
    for m in _BUTTON.finditer(re.sub(r"<script\b.*?</script>", "", page, flags=re.DOTALL | re.IGNORECASE)):
        own = re.search(r"\bid\s*=\s*[\"']?([\w-]+)", m["a"])
        if not _ACTS.search(m["a"]) and not (own and re.search(rf"(?<![\w-]){re.escape(own[1])}(?![\w-])", text)):
            found.append((re.sub(r"<[^>]+>|\s+", " ", m["t"]).strip(), own[1] if own else ""))
    return found, file


def check_css(content: str) -> list[str]:
    body = re.sub(r"/\*.*?\*/", "", content, flags=re.DOTALL)
    body = re.sub(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", "", body)
    opened, closed = body.count("{"), body.count("}")
    return [f"CSS: {opened} „{{“ срещу {closed} „}}“ — незатворен блок"] if opened != closed else []


def check_js(path: Path) -> list[str]:
    node = shutil.which("node")
    if not node:
        return []
    try:
        r = subprocess.run([node, "--check", str(path)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=_NODE_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if r.returncode == 0:
        return []
    lines = [ln for ln in (r.stderr or r.stdout).splitlines() if ln.strip()]
    err = next((ln for ln in lines if "Error" in ln), lines[0] if lines else "синтактична грешка")
    where = next((ln for ln in lines if str(path.name) in ln), "")
    return [f"JS не се парсва ({where.strip()}): {err.strip()}" if where else f"JS не се парсва: {err.strip()}"]


# Файловете, за които последната бележка имаше находки. Когато станат чисти,
# това се казва изрично: 2026-09-28 бележката просто изчезваше, моделът не
# разбираше, че е оправил всичко, и пусна XML парсер (lxml.etree.parse) върху
# HTML5 — фалшиви грешки, „поправки“ на здрав код, 9 рунда до тавана.
_HAD_FINDINGS: set[Path] = set()


def web_note(path: Path) -> str:
    """Бележка за резултата на WRITE_FILE/EDIT_FILE; "" ако няма какво да се каже."""
    suffix = path.suffix.lower()
    if suffix not in WEB_SUFFIXES:
        return ""
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if suffix in (".html", ".htm"):
        found = check_html(path, content)
    elif suffix == ".css":
        found = check_css(content)
    else:
        found = check_js(path)
    key = path.resolve()
    if not found:
        if key in _HAD_FINDINGS:
            _HAD_FINDINGS.discard(key)
            return (f"\n[уеб проверка] {path.name}: вече е чисто ✓ — бележките са оправени, "
                    "не е нужна още проверка на файла (XML парсер като lxml.etree.parse дава "
                    "фалшиви грешки за валиден HTML5).")
        return ""
    _HAD_FINDINGS.add(key)
    shown = found[:_MAX_FINDINGS]
    more = f"\n  … още {len(found) - len(shown)}" if len(found) > len(shown) else ""
    return ("\n[уеб проверка] " + path.name + ":\n" + "\n".join(f"  • {f}" for f in shown) + more
            + "\n(Браузър не е пускан — това е само проверка на файла.)")
