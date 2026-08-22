from fastapi.templating import Jinja2Templates

templates = Jinja2Templates(directory="app/templates")


def _nfmt(value) -> str:
    """Форматирует число с разделителями тысяч: 8574 -> 8 574."""
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return str(value)
    return f"{n:,}".replace(",", " ")


def _pct(value) -> str:
    """Форматирует процент для суперскриптов: 700.0 -> 700, 322.2 -> 322.2."""
    if value is None:
        return ""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if f == int(f):
        return str(int(f))
    return f"{f:.1f}"


templates.env.filters["nfmt"] = _nfmt
templates.env.filters["pct"] = _pct
