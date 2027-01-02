"""Сметките в отговора: „(30 / (30 + 10 + 10)) * 100 = 75%“.

Жив qwen3:4b, 2027-01-01, „колко процента са гласували с да“: изразът беше верен, числото след
него — не (60). Смята се само чист израз с числа; при съмнение (мерни единици, дати, код,
закръгляне) — мълчи: фалшива тревога тук учи човека да не гледа предупрежденията."""
from __future__ import annotations

import ast
import re

WARNING = "⚠ Сметката в отговора не излиза"
_NUM = r"(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d{1,15})(?:[.,]\d{1,12})*%?"
_OP = r"[ \t]*(?:[+*/×·÷−:-])[ \t]*"
_TERM = rf"\(*[ \t]*{_NUM}[ \t]*\)*"
_SUM = re.compile(rf"(?P<expr>{_TERM}(?:{_OP}{_TERM})+)[ \t]*(?P<eq>=|≈)[ \t]*(?P<got>[-−]?{_NUM})(?![\w:/*×]|[.,]\d|[ \t]*[-+*/=×(])")
_DENIED = re.compile(r"\b(?:не|грешн\w*|невярн\w*|вместо|печата|връща|not|wrong|incorrect|instead|prints?|returns?)\b", re.IGNORECASE)


def _values(number: str) -> list[float]:
    """Запетаята е десетична или за хилядите: и двете, ако пасват."""
    raw = re.sub(r"[ \u00a0%]", "", number)
    found = []
    if raw.count(",") + raw.count(".") <= 1:
        found.append(float(raw.replace(",", ".")))
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw):
        found.append(float(raw.replace(",", "")))
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", raw):
        found.append(float(raw.replace(".", "").replace(",", ".")))
    return found


def _compute(expr: str, thousands: bool) -> float | None:
    def number(m: re.Match[str]) -> str:
        values = _values(m[0])
        if not values:
            raise ValueError(m[0])
        return repr(values[-1] if thousands else values[0]) + ("/100" if m[0].endswith("%") else "")

    try:
        text = re.sub(_NUM, number, expr)
    except ValueError:                      # „1.2.3“ е версия, не число
        return None
    for sign, plain in (("×", "*"), ("·", "*"), ("÷", "/"), (":", "/"), ("−", "-")):
        text = text.replace(sign, plain)

    def value(n: ast.expr) -> float:
        if isinstance(n, ast.Constant) and isinstance(n.value, float | int):
            return float(n.value)
        if isinstance(n, ast.BinOp):
            left, right = value(n.left), value(n.right)
            if isinstance(n.op, ast.Add):
                return left + right
            if isinstance(n.op, ast.Sub):
                return left - right
            if isinstance(n.op, ast.Mult):
                return left * right
            if isinstance(n.op, ast.Div):
                return left / right
        raise ValueError(text)
    try:
        return value(ast.parse(text.strip(), mode="eval").body)
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError, RecursionError):
        return None


def wrong_sums(reply: str) -> list[str]:
    """„(30 / 50) * 100 = 60, не 75%“ за всяка сметка, която не излиза; [] — няма или не е ясно."""
    text = re.sub(r"^```.*?(?:^```|\Z)", "", reply or "", flags=re.DOTALL | re.MULTILINE)
    text = re.sub(r"`[^`\n]*`", "`", text)
    text = re.sub(r"(?<!\d)[ \t]*\*\*|\*\*(?![ \t]*\d)", " ", text)       # **удебелено**, не степен
    found = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•+]|\d+[.)])\s+", "", line)
        if _DENIED.search(line):
            continue
        for m in _SUM.finditer(line):
            before, expr = line[:m.start()].rstrip(), m["expr"]
            # „1568×882 = 1795 токена“ е размер на картинка, не умножение (NEXT_STEPS.md).
            if re.search(r"\d{3}×\d{3}", expr):
                continue
            # Отрязан израз: „x + 2 + 3“, „лв. * 3 + 2“, „v1.2 - 3“, „10:30 - 9“.
            if before.endswith(tuple("+-*/×·÷−=.,%)]")) or (before and len(before) == m.start() and before[-1] not in "(:„\"“"):
                continue
            if expr.count("(") != expr.count(")") or "%" in expr and re.search(r"[+−-]", expr) or re.search(r"\d:\d|\d{4}-\d\d?-\d", expr):
                continue
            wants = [v for t in (False, True) if (v := _compute(expr, t)) is not None]
            shown = re.sub(r"[-− \u00a0%]", "", m["got"])
            sign = -1 if m["got"][0] in "-−" else 1
            step = 10.0 ** -len(re.split(r"[.,]", shown)[-1]) if re.search(r"[.,]", shown) else 1.0
            # „3 - 5 = 2 по-малко“ и 0.6 = 60% са същото число; последната цифра може да е отрязана.
            if not wants or any(abs(abs(w * k) - abs(sign * g)) < step for w in wants for g in _values(m["got"])
                                for k in ((1, 100) if "%" in m["got"] else (1,))):
                continue
            found.append(f"{expr.strip()} = {round(wants[0], 4):g}, не {m['got'].strip()}")
    return list(dict.fromkeys(found))[:5]


def note(sums: list[str]) -> str:
    return ("[Система]: Сметката в отговора не излиза:\n" + "\n".join(f"  • {s}" for s in sums)
            + "\nДай отговора пак с вярното число. Ако е влязло и във файл, поправи го там.")
