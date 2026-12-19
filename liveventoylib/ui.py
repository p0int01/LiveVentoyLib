"""Small terminal helpers. No third-party packages."""

from __future__ import annotations

import os
import sys
from typing import Optional


class Cancelled(Exception):
    """The user stopped the wizard before any write started."""

    def __init__(self, message: str = "Cancelled.", code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def use_color() -> bool:
    return (
        sys.stdout.isatty()
        and not os.environ.get("NO_COLOR")
        and os.environ.get("TERM", "") != "dumb"
    )


def style(text: str, code: str) -> str:
    if not use_color():
        return text
    return f"\033[{code}m{text}\033[0m"


def bold(text: str) -> str:
    return style(text, "1")


def red(text: str) -> str:
    return style(text, "1;31")


def yellow(text: str) -> str:
    return style(text, "1;33")


def green(text: str) -> str:
    return style(text, "1;32")


def cyan(text: str) -> str:
    return style(text, "1;36")


def dim(text: str) -> str:
    return style(text, "2")


def ask(prompt: str) -> str:
    """Read one line. EOF and Ctrl+C become Cancelled."""
    try:
        return input(prompt)
    except EOFError as exc:
        raise Cancelled("Input ended. Nothing was written.", code=1) from exc


def ask_optional(prompt: str) -> Optional[str]:
    """Read one line, or return None when input is closed."""
    try:
        return input(prompt)
    except EOFError:
        return None


def is_exact_confirmation(answer: str) -> bool:
    """The two safety gates accept only this exact string."""
    return answer == "YEs"


def print_rule(char: str = "-", width: int = 72) -> None:
    print(char * width)
