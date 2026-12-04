"""Strip thinking traces before any text reaches the client."""

from __future__ import annotations

FORBIDDEN = ("</think>", "<think>", "reasoning_content")
THINKING_KEYS = ("reasoning_content", "reasoning", "reasoning_details")
OPEN_TAG = "<think>"
CLOSE_TAG = "</think>"


def response_has_thinking(node: object) -> bool:
    """True when an upstream payload still carries thinking text."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in THINKING_KEYS and _nonempty(value):
                return True
            if key == "content" and isinstance(value, str) and _has_think_tag(value):
                return True
            if response_has_thinking(value):
                return True
        return False
    if isinstance(node, list):
        return any(response_has_thinking(item) for item in node)
    return False


def visible_text(text: str) -> str:
    cleaner = ThinkFilter()
    return cleaner.feed(text) + cleaner.finish()


class ThinkFilter:
    """Drop `<think>` blocks, including tags split across SSE chunks."""

    def __init__(self) -> None:
        self._in_think = False
        self._pending = ""
        self._literal = ""

    def feed(self, text: str) -> str:
        if not text:
            return ""
        data = self._pending + text
        self._pending = ""
        kept: list[str] = []
        index = 0
        while index < len(data):
            if not self._in_think:
                if data.startswith(OPEN_TAG, index):
                    index += len(OPEN_TAG)
                    self._in_think = True
                    continue
                rest = data[index:]
                if OPEN_TAG.startswith(rest):
                    self._pending = rest
                    break
                kept.append(data[index])
                index += 1
                continue
            if data.startswith(CLOSE_TAG, index):
                index += len(CLOSE_TAG)
                self._in_think = False
                continue
            rest = data[index:]
            if CLOSE_TAG.startswith(rest):
                self._pending = rest
                break
            index += 1
        return self._strip_literals("".join(kept))

    def finish(self) -> str:
        if self._in_think:
            self._pending = ""
            self._in_think = False
            tail = ""
        else:
            tail = self._pending
            self._pending = ""
        produced = self._strip_literals(tail)
        produced += self._literal
        self._literal = ""
        return produced

    def _strip_literals(self, text: str) -> str:
        data = self._literal + text
        self._literal = ""
        kept: list[str] = []
        while data:
            found_at: int | None = None
            found: str | None = None
            for token in FORBIDDEN:
                position = data.find(token)
                if position != -1 and (found_at is None or position < found_at):
                    found_at = position
                    found = token
            if found is not None and found_at is not None:
                kept.append(data[:found_at])
                data = data[found_at + len(found) :]
                continue
            hold = _prefix_hold(data, FORBIDDEN)
            if hold:
                kept.append(data[:-hold])
                self._literal = data[-hold:]
            else:
                kept.append(data)
            break
        return "".join(kept)


def _prefix_hold(data: str, tokens: tuple[str, ...]) -> int:
    hold = 0
    for token in tokens:
        limit = min(len(data), len(token) - 1)
        for size in range(limit, 0, -1):
            if token.startswith(data[-size:]) and size > hold:
                hold = size
                break
    return hold


def _has_think_tag(text: str) -> bool:
    return OPEN_TAG in text or CLOSE_TAG in text


def _nonempty(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return value != ""
    if isinstance(value, (list, dict)):
        return len(value) > 0
    return True
