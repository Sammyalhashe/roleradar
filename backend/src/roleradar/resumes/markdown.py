import re

_CODE_SPAN = re.compile(r"```[^\n]*\n(.*?)```|`([^`\n]+)`", re.S)
_HTML_TAG = re.compile(r"</?(?:br|p|div|span|b|i|u|em|strong|sup|sub|a|small|center)\b[^>]*>", re.I)
_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$", re.M), ""),
    (re.compile(r"^\s{0,3}#{1,6}\s+", re.M), ""),
    (re.compile(r"^\s{0,3}>\s?", re.M), ""),
    (re.compile(r"^(\s*)[*+]\s+", re.M), r"\1- "),
    (re.compile(r"!\[([^\]]*)\]\([^)]*\)"), r"\1"),
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"(?<!\w)__(.+?)__(?!\w)"), r"\1"),
    (re.compile(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])"), r"\1"),
    (re.compile(r"(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)"), r"\1"),
    (re.compile(r"~~(.+?)~~"), r"\1"),
    (re.compile(r"^\s*\|?(\s*:?-{3,}:?\s*\|)+\s*:?-*:?\s*$", re.M), ""),
]


def markdown_to_text(source: str) -> str:
    """Strip markdown markup but keep all text; code spans are shielded so tokens survive verbatim."""
    shielded: list[str] = []

    def shield(match: re.Match[str]) -> str:
        shielded.append(match.group(1) if match.group(1) is not None else match.group(2))
        return f"\x00{len(shielded) - 1}\x00"

    text = _CODE_SPAN.sub(shield, source)
    text = _HTML_TAG.sub(" ", text)
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    text = re.sub(r"\\([\\`*_{}\[\]()#+\-.!|<>])", r"\1", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: shielded[int(m.group(1))], text)
