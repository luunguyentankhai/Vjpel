"""Runs INSIDE the task container: give every Vietnamese letter a key of its own on the X display in $DISPLAY.

Without this, xdotool changes the keyboard map for each such letter. The window manager falls behind, so a click after
the text arrives late and the next text goes to the old field; and À-Ý come out in lower case."""

import ctypes

from vietnamese import LETTERS

PAIRS = [*(letter + letter.upper() for letter in LETTERS), "–—", "“”", "‘’", "…•", "₫°"]
MEDIA_KEYS = range(0x10080000, 0x10090000)  # volume, play... their keys are taken over
SPARE = 4  # empty keys left to xdotool for any other character


def keysym(char: str) -> int:
    return ord(char) if ord(char) < 0x100 else 0x1000000 + ord(char)


def main() -> None:
    x11 = ctypes.CDLL("libX11.so.6")
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XGetKeyboardMapping.restype = ctypes.POINTER(ctypes.c_ulong)
    display = ctypes.c_void_p(x11.XOpenDisplay(None))
    if not display:
        raise SystemExit("không mở được màn hình")
    low, high, width = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
    x11.XDisplayKeycodes(display, ctypes.byref(low), ctypes.byref(high))
    count = high.value - low.value + 1
    table = x11.XGetKeyboardMapping(display, ctypes.c_ubyte(low.value), count, ctypes.byref(width))
    rows = [table[i * width.value : (i + 1) * width.value] for i in range(count)]
    known = {symbol for row in rows for symbol in row}
    missing = [pair for pair in PAIRS if keysym(pair[1]) not in known]
    media = [i for i, row in enumerate(rows) if any(row) and all(symbol in MEDIA_KEYS for symbol in row if symbol)]
    empty = [i for i, row in enumerate(rows) if not any(row)]
    for i, pair in zip(media + empty[SPARE:], missing):  # pairs beyond the free keys are left to xdotool
        rows[i] = [*map(keysym, pair), *[0] * (width.value - 2)]
    if missing:  # the whole table at once, because the apps reload their keys after every change
        symbols = (ctypes.c_ulong * (count * width.value))(*(symbol for row in rows for symbol in row))
        x11.XChangeKeyboardMapping(display, low.value, width.value, symbols, count)
        x11.XSync(display, 0)


if __name__ == "__main__":
    main()
