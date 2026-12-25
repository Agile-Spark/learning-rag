"""中文与阿拉伯数字 token 解析：供事实校验抽取金额、比例、日期与期限。"""

from __future__ import annotations

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}


def _parse_decimal_digits(text: str) -> str | None:
    digits: list[str] = []
    for ch in text:
        if ch in _CN_DIGITS:
            digits.append(str(_CN_DIGITS[ch]))
        elif ch.isdigit():
            digits.append(ch)
        else:
            return None
    return "".join(digits) or None


def _parse_chinese_integer(text: str) -> float | None:
    if not text:
        return None
    total = 0
    section = 0
    number = 0
    last_unit = 0
    after_zero = False
    saw_base = False
    for ch in text:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
            saw_base = True
            if number == 0:
                after_zero = True
        elif ch in _CN_UNITS:
            section += (number or 1) * _CN_UNITS[ch]
            number = 0
            last_unit = _CN_UNITS[ch]
            after_zero = False
            saw_base = True
        elif ch == "万":
            total += (section + number) * 10000
            section = 0
            number = 0
            last_unit = 10000
            after_zero = False
        else:
            return None
    if not saw_base:
        return None
    if number and last_unit >= 100 and not after_zero:
        number *= last_unit // 10
    return float(total + section + number)


def parse_number_token(text: str) -> float | None:
    if not text:
        return None
    if "点" in text:
        integer_part, _, decimal_part = text.partition("点")
        if not integer_part or not decimal_part or "点" in decimal_part:
            return None
        digits = _parse_decimal_digits(decimal_part)
        if digits is None:
            return None
        if integer_part.isdigit():
            return float(f"{integer_part}.{digits}")
        integer_value = _parse_chinese_integer(integer_part)
        if integer_value is None:
            return None
        return float(f"{int(integer_value)}.{digits}")
    if text.isdigit():
        return float(text)
    if all(ch in _CN_DIGITS for ch in text):
        return float("".join(str(_CN_DIGITS[ch]) for ch in text))
    return _parse_chinese_integer(text)


def parse_year_token(text: str) -> int | None:
    if text.isdigit():
        return int(text)
    if all(ch in _CN_DIGITS for ch in text):
        return int("".join(str(_CN_DIGITS[ch]) for ch in text))
    return None
