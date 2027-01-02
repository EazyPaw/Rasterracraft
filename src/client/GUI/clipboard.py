"""System clipboard and single-line text handling for client text fields."""

from unicodedata import category

import pygame


def sanitize_single_line(text: str) -> str:
    return "".join(char for char in text if category(char) not in ("Cc", "Cs", "Zl", "Zp"))


def get_clipboard_text() -> str:
    try:
        return pygame.scrap.get_text()
    except pygame.error:
        return ""


def set_clipboard_text(text: str) -> bool:
    try:
        pygame.scrap.put_text(text)
    except pygame.error:
        return False
    return True
