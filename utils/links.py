import re


_LINK = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|mailto:|www\.)[^\s<>]+"
    r"|(?<![\w.-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:[a-z]{2,63}|xn--[a-z0-9-]+)(?![\w-])(?:[/:?#][^\s<>]*)?"
    r"|<#[0-9]+>",
    re.IGNORECASE | re.ASCII,
)


def contains_link(text: str) -> bool:
    return _LINK.search(text) is not None


def hide_links(text: str) -> str:
    return _LINK.sub("[link removed]", text)
