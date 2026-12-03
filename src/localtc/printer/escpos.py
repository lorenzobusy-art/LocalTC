"""A receipt for an ESC/POS thermal printer: its bytes (``raw``) and the same lines as text (``plain_text``, the page's
preview), built together.

Font B (``ESC !`` bit 0) is never used: many cheap printers have none and print nothing at all. "small" is the normal
font with tight line spacing (``ESC 3``), which every printer has; "large" is double width and height, half as many
characters to a line. Text goes out in code page 437, anything else as "?".
"""

import textwrap

ESC_INIT = b"\x1b\x40"
BOLD_ON = b"\x1b\x45\x01"
BOLD_OFF = b"\x1b\x45\x00"
ALIGN_LEFT = b"\x1b\x61\x00"
ALIGN_CENTER = b"\x1b\x61\x01"
MODE_NORMAL = b"\x1b\x21\x00"
MODE_LARGE = b"\x1b\x21\x30"  # double height and width
LINE_TIGHT = b"\x1b\x33" + bytes([16])  # ESC 3 16: ~16/180" a line
LINE_DEFAULT = b"\x1b\x32"
LF = b"\x0a"
CUT = b"\x1d\x56\x42\x00"  # a partial cut, after feeding

FONT_SIZES = ("small", "normal", "large")
FEED_RECESSED = 7  # paper fed before the cut when the printer is set into the panel: the receipt clears its slot
FEED_NORMAL = 3


class ReceiptBuilder:
    def __init__(self, width: int = 30, font_size: str = "normal") -> None:
        base = max(16, int(width))
        self.font_size = font_size if font_size in FONT_SIZES else "normal"
        self.width = max(8, base // 2) if self.font_size == "large" else base
        self.raw = bytearray(ESC_INIT + ALIGN_LEFT)
        self.raw += MODE_LARGE if self.font_size == "large" else MODE_NORMAL
        self.raw += LINE_TIGHT if self.font_size == "small" else LINE_DEFAULT
        self.plain_lines: list[str] = []

    @staticmethod
    def _enc(text: str) -> bytes:
        return text.encode("cp437", errors="replace")

    def _wrap(self, text) -> list[str]:
        text = "" if text is None else str(text)
        if not text:
            return [""]
        out: list[str] = []
        for line in text.split("\n"):
            out.extend([""] if line == "" else (textwrap.wrap(line, self.width) or [""]))
        return out

    def line(self, text="") -> None:
        """A line, wrapped at the paper's width (and at each of its own line breaks)."""
        for wrapped in self._wrap(text):
            self.plain_lines.append(wrapped)
            self.raw += self._enc(wrapped) + LF

    def bold_line(self, text: str) -> None:
        for wrapped in self._wrap(text):
            self.plain_lines.append(wrapped)
            self.raw += BOLD_ON + self._enc(wrapped) + BOLD_OFF + LF

    def center_line(self, text: str) -> None:
        for wrapped in self._wrap(text):
            self.plain_lines.append(wrapped.center(self.width))
            self.raw += ALIGN_CENTER + self._enc(wrapped) + LF + ALIGN_LEFT

    def bold_center(self, text: str) -> None:
        for wrapped in self._wrap(text):
            self.plain_lines.append(wrapped.center(self.width))
            self.raw += ALIGN_CENTER + BOLD_ON + self._enc(wrapped) + LF + BOLD_OFF + ALIGN_LEFT

    def separator(self) -> None:
        self.line("-" * self.width)

    def blank(self) -> None:
        self.plain_lines.append("")
        self.raw += LF

    def finish(self, feed_lines: int = FEED_RECESSED) -> bytes:
        """The paper fed and cut: the receipt's bytes."""
        self.raw += MODE_NORMAL + LINE_DEFAULT + LF * max(0, int(feed_lines)) + CUT
        return bytes(self.raw)

    def plain_text(self) -> str:
        return "\n".join(self.plain_lines)
