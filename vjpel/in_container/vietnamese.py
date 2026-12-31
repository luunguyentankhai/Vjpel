"""Runs INSIDE the task container: Vietnamese letters, and text in the encodings used before Unicode."""

import re
import unicodedata

TONES = ["", "\u0300", "\u0301", "\u0303", "\u0309", "\u0323"]  # CODES depends on this order
LETTERS = ["đ", *(unicodedata.normalize("NFC", v + t) for v in "aăâeêioôơuưy" for t in TONES if not (v + t).isascii())]
# Hexadecimal codes of LETTERS, then of the capitals.
CODES = {
    "TCVN3": (
        "ae b5 b8 b7 b6 b9 a8 bb be bd bc c6 a9 c7 ca c9 c8 cb cc d0 cf ce d1 aa d2 d5 d4 d3 d6 d7 dd dc d8 "
        "de df e3 e2 e1 e4 ab e5 e8 e7 e6 e9 ac ea ed ec eb ee ef f3 f2 f1 f4 ad f5 f8 f7 f6 f9 fa fd fc fb "
        "fe a7 80 83 82 81 84 a1 af c0 bf ba 85 a2 c1 c4 c3 c2 86 87 8a 89 88 8b a3 c5 da d9 cd 8c 8d 90 8f "
        "8e 91 92 95 94 93 96 a4 db ff f0 e0 97 a5 98 9b 9a 99 9c 9d 01 9f 9e 02 a6 04 11 06 05 12 13 16 15 "
        "14 17"
    ),
    "VNI": (
        "f1 61f8 61f9 61f5 61fb 61ef 61ea 61e8 61e9 61fc 61fa 61eb 61e2 61e0 61e1 61e3 61e5 61e4 65f8 65f9 "
        "65f5 65fb 65ef 65e2 65e0 65e1 65e3 65e5 65e4 ec ed f3 e6 f2 6ff8 6ff9 6ff5 6ffb 6fef 6fe2 6fe0 6fe1 "
        "6fe3 6fe5 6fe4 f4 f4f8 f4f9 f4f5 f4fb f4ef 75f8 75f9 75f5 75fb 75ef f6 f6f8 f6f9 f6f5 f6fb f6ef 79f8 "
        "79f9 79f5 79fb ee d1 41d8 41d9 41d5 41db 41cf 41ca 41c8 41c9 41dc 41da 41cb 41c2 41c0 41c1 41c3 41c5 "
        "41c4 45d8 45d9 45d5 45db 45cf 45c2 45c0 45c1 45c3 45c5 45c4 cc cd d3 c6 d2 4fd8 4fd9 4fd5 4fdb 4fcf "
        "4fc2 4fc0 4fc1 4fc3 4fc5 4fc4 d4 d4d8 d4d9 d4d5 d4db d4cf 55d8 55d9 55d5 55db 55cf d6 d6d8 d6d9 d6d5 "
        "d6db d6cf 59d8 59d9 59d5 59db ce"
    ),
    "VISCII": (
        "f0 e0 e1 e3 e4 d5 e5 a2 a1 c7 c6 a3 e2 a5 a4 e7 a6 a7 e8 e9 a8 eb a9 ea ab aa ad ac ae ec ed ee ef "
        "b8 f2 f3 f5 f6 f7 f4 b0 af b2 b1 b5 bd b6 be de b7 fe f9 fa fb fc f8 df d7 d1 e6 d8 f1 cf fd db d6 "
        "dc d0 c0 c1 c3 c4 80 c5 82 81 05 02 83 c2 85 84 06 86 87 c8 c9 88 cb 89 ca 8b 8a 8d 8c 8e cc cd ce "
        "9b 98 d2 d3 a0 99 9a d4 90 8f 92 91 93 b4 96 95 b3 97 94 d9 da 9d 9c 9e bf bb ba ff bc b9 9f dd 19 "
        "14 1e"
    ),
}
TABLES = {
    name: dict(zip((bytes.fromhex(code).decode("latin-1") for code in codes.split()), "".join(LETTERS + [*map(str.upper, LETTERS)])))
    for name, codes in CODES.items()
}
SYLLABLE = re.compile(
    "(b|ch?|d|đ|gh?|gi|h|kh?|l|m|nh?|ngh?|ph?|qu|r|s|th?|tr|v|x)?"
    "(a[iouy]?|ă|â[uy]?|eo?|êu?|i[au]?|iêu?|oa[iy]?|oă|oeo?|o[io]?|ôi?|ơi?|u[aâêiơy]?|uây|uôi?|uy[aêu]|ư[aiu]?|ươ[iu]?|yê?u?)"
    "(ch?|m|n[gh]?|p|t)?"
)


def is_syllable(word: str) -> bool:
    """Whether a word could be Vietnamese. A wrong table gives letters too, but in impossible order or case."""
    plain = "".join(c for c in unicodedata.normalize("NFD", word.lower()) if c not in TONES)
    tones = sum(c in TONES for c in unicodedata.normalize("NFD", word))
    case = word.islower() or word.isupper() or word.istitle()
    return tones <= 1 and case and bool(SYLLABLE.fullmatch(unicodedata.normalize("NFC", plain)))


def old_text(data: bytes, encoding: str) -> str:
    if encoding == "CP1258":  # keeps the tone marks as separate characters
        return unicodedata.normalize("NFC", data.decode("cp1258", errors="replace"))
    table = TABLES[encoding]
    codes = sorted(table, key=len, reverse=True)
    return re.sub(
        "|".join(map(re.escape, codes)) + "|[\x80-\xff]", lambda m: table.get(m[0], "\ufffd"), data.decode("latin-1")
    )


def detect(data: bytes, content_type: str = "") -> tuple[str, str]:
    """The text and its encoding: UTF-8 when it fits, else the old encoding that gives the most Vietnamese words, else
    the one that the page names. Broken bytes become "\ufffd"."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace"), "UTF-16"
    try:
        return data.decode("utf-8-sig"), "UTF-8"
    except UnicodeDecodeError:
        text = data.decode("utf-8-sig", errors="replace")
    bad = text.count("\ufffd")
    if bad <= sum(not char.isascii() for char in text) - bad:
        return text, "UTF-8"  # with a few broken bytes

    scores = {}
    for encoding in (*TABLES, "CP1258"):
        words = [w for w in re.findall(r"(?:[^\W\d_]|\ufffd)+", old_text(data[:20_000], encoding)) if not w.isascii()]
        scores[encoding] = sum(map(is_syllable, words)) / max(1, len(words))
    best = max(scores, key=scores.get)
    if scores[best] > 0.6:
        return old_text(data, best), best
    named = re.search(r"charset=[\"']?([\w-]+)", content_type + data[:2048].decode("latin-1"))
    try:
        return (data.decode(named[1], errors="replace"), named[1]) if named else (text, "")
    except LookupError:
        return text, ""


def decode(data: bytes, content_type: str = "") -> str:
    return detect(data, content_type)[0]
