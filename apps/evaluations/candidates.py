"""
Nomzodlar ro'yxatini yuklash: Excel (.xlsx) fayldan yoki tizimdan (foydalanuvchilar / bo'limlar).

"Bo'limlar" va "Filiallar" yo'nalishida nomzodlar faqat tizimdan olinadi (asosiy institutning faol
bo'limlari / faol filiallar): yo'nalish davrga qo'shilganda avtomatik, keyin "Tizimdan yangilash" bilan.

Nominatsiyalar (erkak / ayol): tizimdan — bo'lim va kafedra xodimlari, jinsi familiya (-ova/-eva…)
yoki ism bo'yicha taxmin qilinadi; aniqlanmaganlari qo'lda qo'shiladi.

Excel: birinchi varaq. Sarlavha qatori (birinchi 10 qatordan) ustun nomlari bo'yicha
aniqlanadi: "F.I.Sh." (majburiy), "Bo'lim"/"Kafedra", "Lavozim". Sarlavha topilmasa —
A: F.I.Sh., B: bo'lim/kafedra, C: lavozim ("№" ustuni bo'lsa o'tkazib yuboriladi).
Takroriy nomzod (F.I.Sh. + bo'lim bir xil) qayta qo'shilmaydi.
"""
from django.db import transaction
from django.db.models import Q

from apps.accounts.models import UserRoleAssignment
from apps.organizations.models import Department, Organization

from .models import NOMINATIONS, EvaluationCandidate, Evaluator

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


def parse_rows(rows):
    """Qatorlar ro'yxati → [{"full_name", "unit_name", "position"}]."""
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


def sync_system(campaign, direction):
    """Faqat tizimdan olinadigan yo'nalish nomzodlari (bo'limlar / filiallar) — yo'qlari qo'shiladi."""
    return add_candidates(campaign, direction, system_candidates(direction))


# ── Jins taxmini (nominatsiyalar uchun) ──────────────────────────────────────
_FEMALE_SURNAME = ("ova", "eva", "yeva", "ina", "aya", "ова", "ева", "ина", "ая")
_MALE_SURNAME = ("ov", "ev", "yev", "in", "iy", "ов", "ев", "ин", "ий")
_MALE_NAMES_A = {"musa", "isa", "mustafa", "yahya", "zakariya", "murtaza", "mirza", "муса", "иса", "мустафа"}


def guess_gender(user):
    """"M", "F" yoki None (aniqlanmadi) — familiya qo'shimchasi, bo'lmasa ism oxiri bo'yicha."""
    last = _norm(user.last_name)
    if last.endswith(_FEMALE_SURNAME):
        return "F"
    if last.endswith(_MALE_SURNAME):
        return "M"
    first = _norm(user.first_name).split(" ")[0] if user.first_name else ""
    if first.endswith(("a", "а", "я")) and first not in _MALE_NAMES_A:
        return "F"
    return None


def _person_items(main, direction):
    """Asosiy institut xodimlari: STAFF — bo'limdagilar, TEACHER — kafedradagilar,
    nominatsiyalar — ikkalasi (bitta odam bir marta)."""
    qs = UserRoleAssignment.objects.filter(
        is_active=True, user__is_active=True, user__is_archived=False,
    ).select_related("user", "department", "chair")
    in_chair = Q(chair__isnull=False, chair__is_active=True)
    in_dept = Q(department__isnull=False, department__is_active=True)
    if main:
        in_chair &= Q(chair__organization=main)
        in_dept &= Q(department__organization=main)
    if direction == Evaluator.Direction.TEACHER:
        qs = qs.filter(in_chair)
    elif direction == Evaluator.Direction.STAFF:
        qs = qs.filter(in_dept)
    else:
        qs = qs.filter(in_dept | in_chair)

    items, seen = [], set()
    for role in qs.order_by("user__last_name", "user__first_name", "-is_head", "id"):
        if role.user_id in seen:
            continue
        seen.add(role.user_id)
        if direction == Evaluator.Direction.TEACHER:
            unit = role.chair
        elif direction == Evaluator.Direction.STAFF:
            unit = role.department
        else:
            unit = role.chair or role.department
        items.append({
            "full_name": _clean(role.user.full_name),
            "unit_name": _clean(unit.name if unit else ""),
            "position": _clean(role.custom_role_name or role.get_role_display()),
            "user": role.user,
        })
    return items


def undetected_gender():
    """Jinsi aniqlanmagan xodimlar F.I.Sh. — admin ularni qo'lda qo'shadi."""
    items = _person_items(Organization.get_main(), Evaluator.Direction.MALE)
    return [i["full_name"] for i in items if guess_gender(i["user"]) is None]


def system_candidates(direction):
    """Tizimdan nomzodlar (asosiy institut; filiallar faqat "Filiallar" yo'nalishida nomzod):
    DEPARTMENT — faol bo'limlar, BRANCH — faol filiallar, STAFF — bo'limga biriktirilganlar,
    TEACHER — kafedraga biriktirilganlar, MALE / FEMALE — barcha xodimlar jinsi bo'yicha."""
    main = Organization.get_main()
    if direction == Evaluator.Direction.DEPARTMENT:
        departments = Department.objects.filter(is_active=True)
        if main:
            departments = departments.filter(organization=main)
        return [
            {"full_name": _clean(d.name), "unit_name": "", "position": "", "department": d}
            for d in departments.order_by("name")
        ]
    if direction == Evaluator.Direction.BRANCH:
        branches = Organization.objects.filter(org_type=Organization.OrgType.BRANCH, is_active=True)
        return [{"full_name": _clean(o.name), "unit_name": "", "position": ""} for o in branches.order_by("name")]
    items = _person_items(main, direction)
    if direction in NOMINATIONS:
        wanted = "F" if direction == Evaluator.Direction.FEMALE else "M"
        items = [i for i in items if guess_gender(i["user"]) == wanted]
    return items
