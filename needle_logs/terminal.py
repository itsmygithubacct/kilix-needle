"""Raw terminal helpers for plain lines and the pinned screen replayer."""
import re


_BYTE_CONTROL = re.compile(rb"[\x00-\x08\x0b-\x1f\x7f]")
_TEXT_CONTROL = re.compile(r"[\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def bulk_screen(screen):
    """Write simple runs in one slice on transcript-clean 0.1.0's screen.

    The tokenizer supplies printable runs. Every ASCII character in one
    occupies exactly one cell. Only batch a run that fits the current row,
    leaving its last cell to the replayer for margin and frame handling.
    """
    class BulkScreen(screen):
        def text(self, s):
            if (len(s) >= 8 and s.isascii() and self.warm and not self.wrap_pending
                    and 0 <= self.x <= self.cols - len(s)):
                row = self.grid[self.y]
                if len(row) < self.x:
                    row.extend(" " * (self.x - len(row)))
                end = self.x + len(s) - 1
                row[self.x:end] = s[:-1]
                self.x = end
                self._since_frame += len(s) - 1
                s = s[-1:]
            super().text(s)

    return BulkScreen


def plain_lines(data: bytes):
    """Return (lines, gaps). Any terminal control makes replay unsupported.

    This deliberately does not claim to reconstruct cursor redraws or authority.
    """
    if _BYTE_CONTROL.search(data):
        return [], [{"code": "terminal_controls", "byte_start": 0, "byte_end": len(data),
                     "message": "terminal controls require replay; raw text omitted"}]
    lines = []
    offset = 0
    for raw in data.splitlines(keepends=True):
        end = offset + len(raw)
        if not raw.endswith(b"\n"):
            return lines, [{"code": "partial_eof", "byte_start": offset,
                            "byte_end": len(data), "message": "unfinished raw line; suffix omitted"}]
        try:
            text = raw[:-1].decode("utf-8")
        except UnicodeDecodeError:
            return lines, [{"code": "invalid_utf8", "byte_start": offset,
                            "byte_end": len(data), "message": "invalid UTF-8 raw line; suffix omitted"}]
        if not text.isascii() and _TEXT_CONTROL.search(text):
            return lines, [{"code": "terminal_controls", "byte_start": offset,
                            "byte_end": len(data), "message": "Unicode terminal controls require replay; suffix omitted"}]
        lines.append((offset, end, text))
        offset = end
    return lines, []
