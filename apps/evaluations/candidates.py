"""
Nomzodlar ro'yxatini yuklash: Excel (.xlsx) fayldan yoki tizimdan (foydalanuvchilar / bo'limlar).

"Bo'limlar" yo'nalishida nomzod — bo'lim nomi: Excel'da "Bo'lim" (yoki "Nomi") ustuni,
sarlavhasiz bo'lsa A ustuni.

Excel: birinchi varaq. Sarlavha qatori (birinchi 10 qatordan) ustun nomlari bo'yicha
aniqlanadi: "F.I.Sh." (majburiy), "Bo'lim"/"Kafedra", "Lavozim". Sarlavha topilmasa —
A: F.I.Sh., B: bo'lim/kafedra, C: lavozim ("№" ustuni bo'lsa o'tkazib yuboriladi).
Takroriy nomzod (F.I.Sh. + bo'lim bir xil) qayta qo'shilmaydi.
"""
from django.db import transaction

from apps.accounts.models import UserRoleAssignment
from apps.organizations.models import Department, Organization

from .models import EvaluationCandidate, Evaluator

MAX_ROWS = 3000
HEADER_SCAN_ROWS = 10

_APOSTROPHES = str.maketrans({c: "'" for c in "ʻʼ‘’`´"})

HEADER_KEYS = {
    "full_name": ("f.i.sh", "fish", "f.i.o", "fio", "familiya", "ism", "ф.и.ш", "фиш", "ф.и.о", "фио", "исм", "фамилия"),
    "unit_name": ("bo'lim", "bolim", "kafedra", "tarkibiy", "бўлим", "булим", "кафедра", "таркибий"),
    "position": ("lavozim", "лавозим", "должност"),
}


def _norm(value):
    return str(value or "").translate(_APOSTROPHES).strip().lower()


def _clean(value, limit=255):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return " ".join(str(value).split())[:limit]


def _dedupe_key(full_name, unit_name):
    return (_norm(full_name), _norm(unit_name))


def _find_header(rows):
    """(sarlavha qatori indeksi, {maydon: ustun}) yoki (None, None)."""
    for index, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        mapping = {}
        for col, cell in enumerate(row or ()):
            text = _norm(cell)
            if not text:
                continue
            for field, keys in HEADER_KEYS.items():
                if field not in mapping and any(k in text for k in keys):
                    mapping[field] = col
                    break
        if "full_name" in mapping:
            return index, mapping
    return None, None


def parse_rows(rows, direction=None):
    """Qatorlar ro'yxati → [{"full_name", "unit_name", "position"}]."""
    if direction == Evaluator.Direction.DEPARTMENT:
        return _parse_department_rows(rows)
    header_index, mapping = _find_header(rows)
    if header_index is None:
        data_rows = rows
        mapping = None
    else:
        data_rows = rows[header_index + 1:]

    parsed = []
    for row in data_rows:
        row = list(row or ())
        if not any(c not in (None, "") for c in row):
            continue
        if mapping:
            def cell(field):
                col = mapping.get(field)
                return row[col] if col is not None and col < len(row) else None
            full_name, unit, position = cell("full_name"), cell("unit_name"), cell("position")
        else:
            # Sarlavhasiz: birinchi ustun raqam bo'lsa — bu "№", o'tkazib yuboriladi
            if row and isinstance(row[0], (int, float)):
                row = row[1:]
            row += [None] * 3
            full_name, unit, position = row[0], row[1], row[2]
        if isinstance(full_name, (int, float)):
            continue
        full_name = _clean(full_name)
        if len(full_name) < 3:
            continue
        parsed.append({"full_name": full_name, "unit_name": _clean(unit), "position": _clean(position)})
    return parsed


def _parse_department_rows(rows):
    """Bo'limlar: bitta ustun — bo'lim nomi."""
    name_col = None
    start = 0
    for index, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        for col, cell in enumerate(row or ()):
            text = _norm(cell)
            if text and (any(k in text for k in HEADER_KEYS["unit_name"]) or text in ("nomi", "номи")):
                name_col, start = col, index + 1
                break
        if name_col is not None:
            break
    parsed = []
    for row in rows[start:]:
        row = list(row or ())
        if name_col is None:
            if row and isinstance(row[0], (int, float)):
                row = row[1:]
            value = row[0] if row else None
        else:
            value = row[name_col] if name_col < len(row) else None
        if value is None or isinstance(value, (int, float)):
            continue
        name = _clean(value)
        if len(name) >= 3:
            parsed.append({"full_name": name, "unit_name": "", "position": ""})
    return parsed


def read_excel(file):
    import openpyxl

    workbook = openpyxl.load_workbook(file, read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        rows = []
        for row in sheet.iter_rows(values_only=True):
            rows.append(row)
            if len(rows) > MAX_ROWS + HEADER_SCAN_ROWS:
                raise ValueError(f"Fayl juda katta: {MAX_ROWS} qatordan ko'p bo'lmasin")
        return rows
    finally:
        workbook.close()


@transaction.atomic
def add_candidates(campaign, direction, items):
    """Takrorlarni o'tkazib, nomzodlarni qo'shadi. Natija: {"created", "skipped"}."""
    existing = {
        _dedupe_key(c.full_name, c.unit_name): c
        for c in EvaluationCandidate.objects.filter(campaign=campaign, direction=direction)
    }
    created = skipped = 0
    for item in items:
        key = _dedupe_key(item["full_name"], item["unit_name"])
        if key in existing:
            found = existing[key]
            # Exceldan yuklangan nomzodni tizimdagi hisob / bo'lim bilan bog'lash
            for field in ("user", "department"):
                if item.get(field) and not getattr(found, f"{field}_id"):
                    setattr(found, field, item[field])
                    found.save(update_fields=[field, "updated_at"])
            skipped += 1
            continue
        existing[key] = EvaluationCandidate.objects.create(campaign=campaign, direction=direction, **item)
        created += 1
    return {"created": created, "skipped": skipped}


def system_candidates(direction):
    """Tizimdan nomzodlar (asosiy institut, filiallar qatnashmaydi):
    DEPARTMENT — faol bo'limlar, STAFF — bo'limga biriktirilganlar, TEACHER — kafedraga biriktirilganlar."""
    main = Organization.get_main()
    if direction == Evaluator.Direction.DEPARTMENT:
        departments = Department.objects.filter(is_active=True)
        if main:
            departments = departments.filter(organization=main)
        return [
            {"full_name": _clean(d.name), "unit_name": "", "position": "", "department": d}
            for d in departments.order_by("name")
        ]
    qs = UserRoleAssignment.objects.filter(
        is_active=True, user__is_active=True, user__is_archived=False,
    ).select_related("user", "department", "chair")
    if direction == Evaluator.Direction.TEACHER:
        qs = qs.exclude(chair=None).filter(chair__is_active=True)
        if main:
            qs = qs.filter(chair__organization=main)
    else:
        qs = qs.exclude(department=None).filter(department__is_active=True)
        if main:
            qs = qs.filter(department__organization=main)

    items, seen = [], set()
    for role in qs.order_by("user__last_name", "user__first_name", "-is_head", "id"):
        if role.user_id in seen:
            continue
        seen.add(role.user_id)
        unit = role.chair if direction == Evaluator.Direction.TEACHER else role.department
        items.append({
            "full_name": _clean(role.user.full_name),
            "unit_name": _clean(unit.name if unit else ""),
            "position": _clean(role.custom_role_name or role.get_role_display()),
            "user": role.user,
        })
    return items
