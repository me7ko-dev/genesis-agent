"""
genesis_agent.browser — истинска интерактивна browser автоматизация (design note, 2026-07-25).

Playwright, headless Chromium (или системният Edge/Chrome, когато вграденият
липсва — 2026-11-23), ИЗОЛИРАН ефемерен профил (НЕ реалния Chrome
профил на потребителя — няма достъп до неговите бисквитки/запазени пароли/сесии).
Всяко действие минава през genesis_agent.sandbox risk-класификация:

    навигация / четене на страница  → SAFE, изпълнява се директно.
    клик / попълване на поле        → CONFIRM (зависи от policy mode, като
                                        chmod/sudo — пита в interactive, автоматично
                                        в allow, отказва в deny).
    парола / данни за карта / бутон
    за плащане-поръчка              → BLOCKED ВИНАГИ, независимо от mode.
                                        Genesis НИКОГА не въвежда пароли/данни
                                        за плащане и не кликва "потвърди поръчка"
                                        автономно — категорично ограничение,
                                        не конфигурируемо, дори при изрично искане.

Интерактивните елементи на страницата се "маркират" с data-genesis-idx атрибут
при всяко сканиране и се адресират по номер (или fuzzy текст match) — Genesis
вижда номерирана листа, не пише CSS селектори наслуки.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from genesis_agent import sandbox, web_fetch
from genesis_agent.paths import get_setting

log = logging.getLogger("genesis.browser")

_ALLOWED_SCHEMES = ("http://", "https://")
_MAX_TEXT_CHARS = 4000
_MAX_ELEMENTS = 150

_SCAN_JS = """
() => {
    const sel = 'a, button, input, textarea, select, [role="button"], [onclick]';
    const els = Array.from(document.querySelectorAll(sel));
    let i = 0;
    const out = [];
    for (const el of els) {
        const visible = !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
        if (!visible) continue;
        el.setAttribute('data-genesis-idx', String(i));
        const tag = el.tagName.toLowerCase();
        const type = el.getAttribute('type') || '';
        const text = (el.innerText || el.value || el.getAttribute('aria-label') ||
                      el.getAttribute('placeholder') || '').trim().slice(0, 80);
        const name = el.getAttribute('name') || el.id || '';
        // ВСИЧКИ етикети за проверката на безопасността — не първия непразен.
        const lbl = (el.labels ? Array.from(el.labels).map(l => l.innerText).join(' ') : '');
        const labels = [el.innerText, el.value, el.getAttribute('aria-label'), el.getAttribute('title'),
                        el.getAttribute('placeholder'), el.getAttribute('name'), el.id, lbl]
                       .filter(Boolean).join(' | ').slice(0, 300);
        const auto = el.getAttribute('autocomplete') || '';
        const form = el.closest('form');
        const secure = !!(form && form.querySelector(
            'input[type=password], [autocomplete^="cc-"], [autocomplete*=" cc-"]'));
        const r = el.getBoundingClientRect();
        out.push({i, tag, type, text, name, labels, auto, secure,
                   x: Math.round(r.x), y: Math.round(r.y),
                   w: Math.round(r.width), h: Math.round(r.height)});
        i += 1;
        if (i >= %d) break;
    }
    return out;
}
""" % _MAX_ELEMENTS  # noqa: UP031 — JS literal is full of {}; %-format avoids escaping every brace

# ── Персистентна (в рамките на процеса) headless сесия ──────────────────────
_pw = None
_browser = None
_page = None
_last_elements: list[dict] = []
# localhost само ако последният BROWSE сам е поискал loopback адрес — като
# при WEB_FETCH: страница навън не може да прати браузъра към Docker API и т.н.
_allow_loopback = False


def _address_refusal(url: str) -> str:
    """Защо браузърът не бива да отвори url („“ — може): правилото на WEB_FETCH.

    Одит 2026-10-22: BROWSE е SAFE и не пита, а проверяваше само схемата —
    http://169.254.169.254/… (metadata на облака), който WEB_FETCH отказва на
    сокета, се зареждаше в Chromium и текстът му отиваше при модела. Достатъчно
    е инжектиран README да каже „BROWSE http://192.168.0.1/“. Тук името се
    разрешава и всеки адрес минава през web_fetch._allowed_ip; Chromium
    разрешава името сам, затова проверката е и на заявките към вътрешни по вид
    адреси (_route_guard), и на крайния адрес на страницата (_page_state_summary)."""
    if not url.lower().startswith(_ALLOWED_SCHEMES):
        return ""   # about:blank, data:, chrome-error:// — не са мрежови адреси
    try:
        host = web_fetch._check_url(url)
        web_fetch._precheck_through_proxy(host, url, _allow_loopback)
    except web_fetch.FetchError as e:
        return str(e)
    except (ValueError, OSError) as e:
        # Ревю 2026-10-22: етикет над 63 знака — getaddrinfo хвърля
        # UnicodeError; BROWSE падаше с изключение, а заявката в _route_guard
        # оставаше нито пусната, нито спряна. Неясното се отказва.
        return f"невалиден адрес: {e}"
    return ""


# Ревю 2026-10-22: route("**/*") спира ВСЯКА заявка, докато Python не отговори,
# а sync API на Playwright отговаря само докато тече негово извикване (виж
# playwright/_impl/_greenlets.wait_for_future) — между два хода на модела
# fetch/XHR/картинките на страницата стояха, и BROWSER_READ виждаше още
# спинъра. Regex-ът се проверява в драйвера: публичните имена минават без
# Python; спират се за проверка само адресите, вътрешни по вид — IP литерали,
# имена без точка (localhost, router, имена на docker услуги) и запазените
# домейни. Име с публичен домейн, което сочи навътре, не се вижда тук — до
# модела него го спира проверката на page.url (кръстосан произход не дава на
# JS отговора без CORS).
_INTERNAL_LOOKING_URL = re.compile(
    r"^https?://(?:[^/?#@]*@)?"
    r"(?:\[[^\]/?#]*\]|[0-9.]+|[^/?#:.\[\]@]+"
    r"|[^/?#:\[\]@]*\.(?:localhost|local|localdomain|internal|intranet|lan|home|corp|private|test|arpa))"
    r"\.?(?::[0-9]*)?(?:[/?#]|$)", re.IGNORECASE)


def _route_guard(route: Any) -> None:
    """Заявка на страницата (ресурс, fetch, JS навигация, meta refresh) към
    вътрешен по вид адрес (_INTERNAL_LOOKING_URL) се проверява, преди Chromium
    да я изпрати."""
    url = route.request.url
    refusal = _address_refusal(url)
    try:
        if refusal:
            log.info("BROWSE: спряна заявка към %s — %s", url[:200], refusal)
            route.abort("blockedbyclient")
        else:
            route.continue_()
    except Exception:
        log.debug("route handler-ът не довърши заявката", exc_info=True)


def _ensure_page():
    global _pw, _browser, _page
    if _page is not None:
        return _page
    from playwright.sync_api import sync_playwright
    _pw = sync_playwright().start()
    # Ефемерен, изолиран профил — без cookies/пароли от реалния Chrome на потребителя.
    # Headless по подразбиране (безопасно, работи и без дисплей на сървър) —
    # GENESIS_BROWSER_VISIBLE=1 показва реален прозорец, за да гледаш агента
    # докато навигира (design note, 2026-07-29, изрична заявка на оператора).
    visible = get_setting("GENESIS_BROWSER_VISIBLE") == "1"
    # 2026-11-23: тук се пускаше само вграденият Chromium на Playwright. На
    # лаптопа той липсва (`playwright install` не е пускан) и BROWSE падаше с
    # „Executable doesn't exist“, макар Edge да е на всеки Windows. Редът на
    # опитите е същият като при търсенето в браузъра (search_browser._channels:
    # изричният GENESIS_BROWSER_CHANNEL, вграденият, msedge, chrome) — едно
    # място, за да не се разминат. Профилът пак е празен: channel сменя само
    # изпълнимия файл, не взима профила на потребителя.
    from genesis_agent.search_browser import _channels
    last = None
    for channel in _channels():
        try:
            if channel:
                _browser = _pw.chromium.launch(headless=not visible, channel=channel)
            else:
                _browser = _pw.chromium.launch(headless=not visible)
            log.info("BROWSE: браузърът тръгна (%s)", channel or "chromium")
            break
        except Exception as e:  # noqa: BLE001 — пробва следващия канал; последната грешка излиза по-долу
            last = e
    if _browser is None:
        # Без спрян драйвер следващият BROWSE би вдигнал втори sync_playwright
        # в същата нишка („Sync API inside the asyncio loop“) вместо тази грешка.
        try:
            _pw.stop()
        except Exception:
            log.debug("Playwright не спря чисто", exc_info=True)
        _pw = None
        raise RuntimeError(
            "няма браузър за BROWSE (нито вграденият Chromium, нито Edge/Chrome): "
            f"{last}. Пусни `playwright install chromium` или задай GENESIS_BROWSER_CHANNEL.")
    _page = _browser.new_page()
    _page.set_default_timeout(15000)
    # На контекста, не на страницата — и прозорците, които страницата отваря.
    # Пренасочванията не минават през route (Playwright вика handler-а само за
    # първия адрес) — за тях е проверката на page.url в _page_state_summary.
    _page.context.route(_INTERNAL_LOOKING_URL, _route_guard)
    return _page


def close() -> None:
    """Затваря браузъра (извиква се при изход от терминалния чат)."""
    global _pw, _browser, _page
    try:
        if _browser:
            _browser.close()
        if _pw:
            _pw.stop()
    except Exception:
        log.debug("браузърът не се затвори чисто", exc_info=True)
    _pw = _browser = _page = None


def _scan() -> list[dict]:
    global _last_elements
    page = _ensure_page()
    try:
        _last_elements = page.evaluate(_SCAN_JS)
    except Exception:
        log.debug("сканирането на елементите се провали", exc_info=True)
        _last_elements = []
    return _last_elements


def _format_elements(elements: list[dict]) -> str:
    if not elements:
        return "(няма кликаеми/попълваеми елементи)"
    lines = []
    for e in elements:
        label = e["text"] or e["name"] or "(без текст)"
        extra = f" name={e['name']}" if e["name"] and e["name"] != e["text"] else ""
        typ = f" type={e['type']}" if e["type"] else ""
        lines.append(f"  [{e['i']}] <{e['tag']}{typ}>{extra} \"{label}\"")
    return "\n".join(lines)


def _page_state_summary() -> str:
    page = _ensure_page()
    refusal = _address_refusal(page.url)
    if refusal:
        # Публичен адрес, пренасочил към вътрешен: нищо от страницата не
        # стига до модела, и тя не остава отворена за BROWSER_READ.
        try:
            page.goto("about:blank")
        except Exception:
            log.debug("about:blank не се зареди", exc_info=True)
        return f"❌ страницата стигна до {refusal}"
    try:
        title = page.title()
    except Exception:
        log.debug("заглавието на страницата не се прочете", exc_info=True)
        title = "(?)"
    url = page.url
    try:
        text = page.inner_text("body")[:_MAX_TEXT_CHARS]
    except Exception:
        log.debug("текстът на страницата не се прочете", exc_info=True)
        text = "(няма достъпен текст)"
    elements = _scan()
    return (
        f"Заглавие: {title}\nURL: {url}\n\n"
        f"Текст (откъс):\n{text}\n\n"
        f"Кликаеми/попълваеми елементи:\n{_format_elements(elements)}"
    )


def _resolve_element(target: str, *, kind: str = "any") -> dict | None:
    """target = индекс от последното сканиране ИЛИ текст за fuzzy match."""
    target = target.strip()
    if target.isdigit():
        idx = int(target)
        for e in _last_elements:
            if e["i"] == idx:
                return e
        return None
    tl = target.lower()
    candidates = _last_elements
    if kind == "field":
        candidates = [e for e in candidates if e["tag"] in ("input", "textarea", "select")]

    # Съпоставя се в двете посоки: заявката е част от етикета ("Search" ~
    # "Search products"), или етикетът е част от заявката ("кликни бутона
    # Вход" ~ "Вход"). Втората посока изискваше пазачи, които липсваха
    # (bug fix, 2026-09-20).
    #
    # Елемент БЕЗ текст и без name даваше hay=" " — един интервал — и
    # `" " in tl` е истина за ВСЯКА заявка, съдържаща интервал. Тоест всеки
    # многодумен target улучваше първия безименен елемент на страницата.
    # Не е само грешен клик: click() взема label от `el["text"] or el["name"]
    # or target`, тоест при безименен елемент етикетът става текстът на
    # ЗАЯВКАТА, и sandbox.assess_browser_click преценява по него, а не по
    # реалния бутон. Безименен бутон "Плати" под заявка "continue to next
    # page" минаваше като обикновен клик.
    #
    # Затова: празните не са кандидати за нищо, а за посоката "етикетът е част
    # от заявката" се иска поне 3 символа, за да не лепне "ок" или "x" върху
    # всяко изречение. Точното съвпадение печели пред двете частични, а
    # "заявката е част от етикета" — пред обратното, защото е по-силният знак.
    # Текстът и `name` се сравняват ПООТДЕЛНО, не слепени с интервал. Слепени,
    # посоката "етикетът е част от заявката" на практика не работеше винаги,
    # когато елементът има name: "кликни Купи сега" срещу hay "купи сега buy"
    # не съвпада заради опашката, макар видимият текст да е точно този.
    contained = None
    containing = None
    for e in candidates:
        parts = [p for p in (str(e.get("text") or "").strip().lower(),
                             str(e.get("name") or "").strip().lower()) if p]
        if not parts:
            continue
        if any(p == tl for p in parts):
            return e
        if contained is None and any(tl in p for p in parts):
            contained = e
        if containing is None and any(len(p) >= 3 and p in tl for p in parts):
            containing = e
    return contained or containing


def navigate(url: str) -> str:
    """SAFE — зарежда URL и връща състоянието на страницата."""
    global _allow_loopback
    url = url.strip()
    if not url.lower().startswith(_ALLOWED_SCHEMES):
        return f"[BROWSE] Отказано — само http(s) адреси са позволени: {url}"
    try:
        _allow_loopback = web_fetch._is_loopback_name(web_fetch._check_url(url))
    except web_fetch.FetchError:
        _allow_loopback = False
    refusal = _address_refusal(url)
    if refusal:
        return f"[BROWSE: {url}] ❌ {refusal}"
    page = _ensure_page()
    try:
        page.goto(url, wait_until="domcontentloaded")
    except Exception as e:
        log.debug("страницата не се зареди", exc_info=True)
        return f"[BROWSE] Грешка при зареждане на {url}: {e}"
    return f"[BROWSE: {url}]\n{_page_state_summary()}"


def read() -> str:
    """SAFE — препрочита текущата страница (полезно след клик/скрол/попълване)."""
    if _page is None:
        return "[BROWSER_READ] Няма отворена страница — първо използвай [BROWSE: url]."
    return f"[BROWSER_READ]\n{_page_state_summary()}"


def click(target: str) -> str:
    """CONFIRM (или BLOCKED за плащане/поръчка бутони) — клик по индекс/текст."""
    if _page is None:
        return "[BROWSER_CLICK] Няма отворена страница — първо използвай [BROWSE: url]."
    el = _resolve_element(target)
    if el is None:
        return f"[BROWSER_CLICK] Не намерих елемент, съвпадащ с: {target!r}. Виж номерата от [BROWSER_READ]."

    label = el["text"] or el["name"] or target
    is_submit_near_password = bool(el.get("secure"))
    try:
        is_submit_near_password = is_submit_near_password or bool(_page.evaluate(
            "(idx) => { const el = document.querySelector(`[data-genesis-idx=\"${idx}\"]`); "
            "const form = el && el.closest('form'); "
            "return !!(form && form.querySelector("
            "'input[type=password], [autocomplete^=\"cc-\"], [autocomplete*=\" cc-\"]')); }",
            el["i"],
        ))
    except Exception:
        log.debug("проверката за форма с парола се провали", exc_info=True)

    verdict = sandbox.assess_browser_click(" | ".join(filter(None, [label, el.get("labels", "")])),
                                           is_submit_near_password)
    allowed, reason = sandbox._decide(f"BROWSER_CLICK {label}", verdict, sandbox.get_policy())
    if not allowed:
        return f"[BROWSER_CLICK: {label}] {reason}"

    try:
        _page.locator(f'[data-genesis-idx="{el["i"]}"]').click(timeout=5000)
        _page.wait_for_timeout(500)  # кратка пауза за евентуална навигация/render
    except Exception as e:
        log.debug("кликът се провали", exc_info=True)
        return f"[BROWSER_CLICK: {label}] Грешка при клик: {e}"
    return f"[BROWSER_CLICK: {label}] ✓ кликнато\n\n{_page_state_summary()}"


def type_text(arg: str) -> str:
    """CONFIRM (или BLOCKED за пароли/чувствителни полета) — arg = 'target | текст'."""
    if _page is None:
        return "[BROWSER_TYPE] Няма отворена страница — първо използвай [BROWSE: url]."
    if "|" not in arg:
        return "[BROWSER_TYPE] Формат: [BROWSER_TYPE: индекс_или_текст_на_поле | текст за въвеждане]"
    target, text = arg.split("|", 1)
    target, text = target.strip(), text.strip()

    el = _resolve_element(target, kind="field")
    if el is None:
        return f"[BROWSER_TYPE] Не намерих поле, съвпадащо с: {target!r}. Виж номерата от [BROWSER_READ]."

    field_label = el["name"] or el["text"] or target
    verdict = sandbox.assess_browser_field(
        el["type"], " | ".join(filter(None, [field_label, el.get("text", ""), el.get("labels", "")])),
        el.get("auto", ""))
    allowed, reason = sandbox._decide(f"BROWSER_TYPE {field_label}", verdict, sandbox.get_policy())
    if not allowed:
        return f"[BROWSER_TYPE: {field_label}] {reason}"

    try:
        _page.locator(f'[data-genesis-idx="{el["i"]}"]').fill(text, timeout=5000)
    except Exception as e:
        log.debug("въвеждането се провали", exc_info=True)
        return f"[BROWSER_TYPE: {field_label}] Грешка при въвеждане: {e}"
    return f"[BROWSER_TYPE: {field_label}] ✓ въведено"
