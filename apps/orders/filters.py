"""
Buyruqlar ro'yxati filtrlari (query params):
  - date_from / date_to : YYYY-MM-DD, buyruq sanasi (Order.date) oralig'i
  - prefix              : buyruq raqamining harf qismi (U, T, ...); "_none" — harfsiz raqamlar
  - order_type          : REKTORAT / ILMIY_KENGASH / ICHKI
  - search              : raqam yoki sarlavha bo'yicha qidiruv
"""
import re
from collections import Counter
from datetime import date

from django.db.models import Q

# Postgres va SQLite ikkalasida ham ishlaydigan harf sinfi (POSIX [[:alpha:]] SQLite'da yo'q)
_LETTERS = "A-Za-zА-Яа-яЁёЎўҚқҒғҲҳ"
_PREFIX_RE = re.compile(rf"^\s*([{_LETTERS}]+)")
NO_PREFIX = "_none"


def number_prefix(number: str) -> str:
    """'U-113' → 'U', 't 45' → 'T', '113' → '' ."""
    m = _PREFIX_RE.match(number or "")
    return m.group(1).upper() if m else ""


def _parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def filter_orders(qs, params, *, skip_prefix=False):
    date_from = _parse_date(params.get("date_from"))
    date_to = _parse_date(params.get("date_to"))
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)

    order_type = params.get("order_type")
    if order_type:
        qs = qs.filter(order_type=order_type)

    search = (params.get("search") or "").strip()
    if search:
        qs = qs.filter(Q(number__icontains=search) | Q(title__icontains=search))

    prefix = (params.get("prefix") or "").strip()
    if prefix and not skip_prefix:
        if prefix == NO_PREFIX:
            qs = qs.exclude(number__iregex=rf"^\s*[{_LETTERS}]")
        elif re.fullmatch(rf"[{_LETTERS}]+", prefix):
            # 'U' → 'U-113', 'U113', 'U 5' mos; 'UT-1' mos emas
            qs = qs.filter(number__iregex=rf"^\s*{prefix}([^{_LETTERS}]|$)")
        else:
            qs = qs.none()
    return qs


def prefix_counts(qs):
    """Raqam prefikslari bo'yicha soni: [{"prefix": "U", "count": 40}, ...]."""
    counts = Counter(number_prefix(n) for n in qs.values_list("number", flat=True))
    return [
        {"prefix": p or NO_PREFIX, "count": c}
        for p, c in sorted(counts.items(), key=lambda x: (x[0] == "", -x[1], x[0]))
    ]
