"""Рендер markdown-документации (docs/API.md) в HTML.

Кэш по mtime файла: правка API.md подхватывается без рестарта приложения.
"""
from pathlib import Path

import markdown as md

DOCS_PATH = Path(__file__).resolve().parents[2] / "docs" / "API.md"

_EXTENSIONS = ["tables", "fenced_code", "sane_lists", "toc"]

_cache = {"mtime": None, "html": None}


def render_docs() -> str:
    """Возвращает docs/API.md, отрендеренный в HTML (markdown -> html5)."""
    st = DOCS_PATH.stat()
    if _cache["html"] is None or _cache["mtime"] != st.st_mtime:
        text = DOCS_PATH.read_text(encoding="utf-8")
        _cache["html"] = md.markdown(
            text,
            extensions=_EXTENSIONS,
            output_format="html5",
        )
        _cache["mtime"] = st.st_mtime
    return _cache["html"]


def read_docs_raw() -> str:
    """Сырой markdown (для /docs/api.md и кнопки «Скопировать»)."""
    return DOCS_PATH.read_text(encoding="utf-8")


def docs_meta() -> dict:
    """Короткие метаданные документа для шапки страницы."""
    text = DOCS_PATH.read_text(encoding="utf-8")
    lines = [ln.strip() for ln in text.splitlines()]
    title = next((ln[2:] for ln in lines if ln.startswith("# ")), "Документация API")
    version = next(
        (ln.split(":", 1)[1].strip() for ln in lines if ln.lower().startswith("версия")),
        "",
    )
    return {
        "title": title,
        "version": version,
        "lines": len(text.splitlines()),
        "words": len(text.split()),
    }
