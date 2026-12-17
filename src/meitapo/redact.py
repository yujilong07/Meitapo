"""The obvious secrets in a text, hidden before it goes to the model (decision 120).

A secret is replaced by a stand-in that names its kind: `[hidden: token]`. What it hides is never kept, and a
text is hidden the same way every time it is, so a chat's history is the same text at each step and the model's
prompt cache stays valid.

Only what is obvious is taken: a private key, a token of a make that has a recognisable shape, a password in an
address, a value set to a name that says it is a secret (`DB_PASSWORD=...`, `"token": "..."`), and the values the
app itself knows are secrets (settings, the environment). A secret under a name that says nothing is not found;
that risk is said where this is used.

What looks like a secret and is not stays: a placeholder (`change-me`, `${TOKEN}`, `<your key>`), a name given a
call or a lookup (`password = get_password()`), a type (`token: string`), a path to a file that holds one.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable

STAND_IN = re.compile(r"\[hidden: (private key|token|password|secret)\]")
MIN_KNOWN = 8  # a known value shorter than this would hide ordinary words

_NAMES = r"(?:passw(?:or)?d|passphrase|secret|token|api[_\-]?key|access[_\-]?key|private[_\-]?key|auth[_\-]?key|credential)"
_NAMES_UPPER = r"(?:PASSW(?:OR)?D|PASSPHRASE|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|AUTH_?KEY|CREDENTIAL)"

_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)", re.S
)
_TOKENS = re.compile(
    r"\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}\b|\bglpat-[A-Za-z0-9_\-]{20,}\b"
    r"|\bxox[abprs]-[A-Za-z0-9\-]{10,}\b|\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b|\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}\b"
    r"|\bAIza[0-9A-Za-z_\-]{35}\b|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bnpm_[A-Za-z0-9]{36}\b"
    r"|\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"
)
_AUTHORIZATION = re.compile(r"(?i)(\bauthorization\s*[:=]\s*[\"']?(?:bearer|basic|token)\s+)(?!\[hidden)[^\s\"']{8,}")
_ADDRESS = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s/:@'\"]*):([^\s/@'\"]+)@")
# `"password": "..."`, `password = '...'`: any name that says it is a secret, a value in quotes.
_QUOTED = re.compile(
    rf"(?i)(?P<key>[A-Za-z0-9_.\-]*{_NAMES}[A-Za-z0-9_.\-]*)(?P<sep>[\"']?\s*[:=]\s*)(?P<q>[\"'])(?P<value>[^\"'\s]{{6,}})(?P=q)"
)
# `DB_PASSWORD=...` as an environment sets it: a name in capitals, no space around the sign.
_ENVIRONMENT = re.compile(
    rf"(?<![A-Za-z0-9_.\-])(?P<key>[A-Z0-9_]*{_NAMES_UPPER}[A-Z0-9_]*)=(?P<value>[^\s\"'#]{{6,}})"
)
_FLAG = re.compile(r"(?i)(?P<key>--(?:password|passwd|token|secret|api-?key|access-?key)(?:=|\s+))(?P<value>[^\s\"']{6,})")

_NOT_A_VALUE = frozenset(
    ("string", "number", "boolean", "null", "none", "undefined", "true", "false", "required", "optional", "secret", "password", "token")
)


def hide(text: str, known: Iterable[str] = ()) -> tuple[str, dict[str, int]]:
    """`text` with its obvious secrets hidden, and how many of each kind were: {"token": 1}. `known`: values
    the app knows are secrets, hidden wherever they are written."""
    found: Counter[str] = Counter()

    def count(kind: str) -> str:
        found[kind] += 1
        return f"[hidden: {kind}]"

    text = _PRIVATE_KEY.sub(lambda _m: count("private key"), text)
    text = _ADDRESS.sub(lambda m: f"{m[1]}:{count('password')}@", text)
    text = _TOKENS.sub(lambda _m: count("token"), text)
    text = _AUTHORIZATION.sub(lambda m: f"{m[1]}{count('token')}", text)
    text = _QUOTED.sub(lambda m: _kept(m, m["value"], count, f"{m['key']}{m['sep']}{m['q']}", m["q"]), text)
    text = _ENVIRONMENT.sub(lambda m: _kept(m, m["value"], count, f"{m['key']}=", ""), text)
    text = _FLAG.sub(lambda m: _kept(m, m["value"], count, m["key"], ""), text)
    for value in sorted({v for v in known if len(v) >= MIN_KNOWN}, key=len, reverse=True):
        if value in text:
            for _ in range(text.count(value)):
                count("secret")
            text = text.replace(value, "[hidden: secret]")
    return text, dict(found)


def put_back(current: str, shown: str, old: str, new: str) -> tuple[str, str] | None:
    """An edit the model wrote from `shown` (the file's text with its secrets hidden) as it is in the file itself:
    every stand-in is the secret that was hidden at that place. None when the two do not hold the same stand-ins in
    the same order, `old` is not in `shown` exactly once, or two secrets could change places (`_kept_apart`): which
    secret is meant, or where it stays, is not known."""
    kinds = STAND_IN.findall(old)
    if not kinds or kinds != STAND_IN.findall(new) or shown.count(old) != 1:
        return None
    around = STAND_IN.split(shown)[::2]  # the text between the stand-ins (the odd places are their kinds)
    match = re.fullmatch("(.+?)".join(map(re.escape, around)), current, re.S)
    if match is None:
        return None
    first = len(STAND_IN.findall(shown[: shown.index(old)]))
    secrets = match.groups()[first : first + len(kinds)]
    if not _kept_apart(old, new, secrets):
        return None

    def filled(text: str) -> str:
        left = iter(secrets)
        return STAND_IN.sub(lambda _m: next(left), text)

    return filled(old), filled(new)


def _kept_apart(old: str, new: str, secrets: tuple[str, ...]) -> bool:
    """Whether each secret stays in its own line, as far as the text can tell. Two stand-ins read the same, so their order
    alone does not say it: lines that changed places would change their secrets. Sure when only the lines of one secret
    are changed, and no two lines with different secrets read the same."""

    def lines(text: str) -> list[tuple[int, str]]:
        starts = [text.rfind("\n", 0, m.start()) + 1 for m in STAND_IN.finditer(text)]
        return [(start, text[start:].partition("\n")[0]) for start in starts]

    was, now = lines(old), lines(new)
    changed = {secret for (_, a), (_, b), secret in zip(was, now, secrets, strict=True) if a != b}
    alike: dict[str, dict[int, set[str]]] = {}  # the same text -> the lines that read so -> their secrets
    for (start, line), secret in zip(was, secrets, strict=True):
        alike.setdefault(line, {}).setdefault(start, set()).add(secret)
    return len(changed) < 2 and all(len({frozenset(s) for s in places.values()}) == 1 for places in alike.values())


def count_hidden(text: str) -> dict[str, int]:
    """The stand-ins `hide` left in `text`, by kind with `_` for a space ({"private_key": 1}): what a part of an
    already hidden text holds, once it is cut."""
    found: Counter[str] = Counter(kind.replace(" ", "_") for kind in STAND_IN.findall(text))
    return dict(found)


def _kept(match: re.Match[str], value: str, count: Callable[[str], str], head: str, tail: str) -> str:
    """The match as it was when its value is a placeholder or a pointer; else with the value hidden."""
    if _placeholder(value):
        return match[0]
    key = match["key"].lower()
    kind = "password" if "passw" in key else "token" if "token" in key else "secret"
    return f"{head}{count(kind)}{tail}"


def _placeholder(value: str) -> bool:
    """A value that stands for one, or points to where it is kept."""
    low = value.lower()
    plain = low.replace("-", "").replace("_", "")
    return (
        low.startswith(("[hidden", "your", "<", "${", "{{", "$", "/", "./", "~", "%", "@"))
        or "example" in low or "placeholder" in low or "sample" in low or "changeme" in plain
        or set(low) <= set("x*.-_#") or low in _NOT_A_VALUE
    )


def secret_named(key: str) -> bool:
    """The name says its value is a secret (`DB_PASSWORD`, `api-key`)."""
    return re.search(_NAMES, key, re.I) is not None


def is_placeholder(value: str) -> bool:
    """The value stands for one, or points to where it is kept (`change-me`, `${TOKEN}`, a path)."""
    return _placeholder(value)
