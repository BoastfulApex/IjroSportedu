"""
Nominatsiya nomzodlari: Excel (.xlsx) fayldan, qo'lda yoki platformadan (bo'lim, kafedra,
filial, xodim) tanlab qo'shiladi.

Excel: birinchi varaq. Sarlavha qatori (birinchi 10 qatordan) ustun nomlari bo'yicha
aniqlanadi: "F.I.Sh." (majburiy), "Bo'lim"/"Kafedra", "Lavozim". Sarlavha topilmasa —
A: F.I.Sh., B: bo'lim/kafedra, C: lavozim ("№" ustuni bo'lsa o'tkazib yuboriladi).
Takroriy nomzod (F.I.Sh. + bo'lim bir xil) qayta qo'shilmaydi.
"""
from django.db import transaction
from django.db.models import Q

from apps.accounts.models import User, UserRoleAssignment
from apps.organizations.models import Chair, Department, Organization

from .models import EvaluationCandidate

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


CRITERIA_UNIT_KEYS = ("bo'lim", "kafedra", "bo'linma", "baholovchi", "tashkilot", "nomi")
CRITERIA_TEXT_KEYS = ("mezon", "kriteriy", "talab")


def parse_criteria_rows(rows):
    """Qatorlar → [{"unit": bo'lim/kafedra nomi, "criteria": mezon matni}].
    Sarlavha: "Bo'lim / Kafedra" va "Mezon" ustunlari; sarlavhasiz — A: nomi, B: mezon (birinchi ustun № bo'lsa o'tkaziladi)."""
    unit_col = text_col = None
    start = 0
    for index, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        cells = [_norm(c) for c in (row or ())]
        u = next((i for i, c in enumerate(cells) if c and any(k in c for k in CRITERIA_UNIT_KEYS)), None)
        t = next((i for i, c in enumerate(cells) if c and any(k in c for k in CRITERIA_TEXT_KEYS)), None)
        if u is not None and t is not None and u != t:
            unit_col, text_col, start = u, t, index + 1
            break
    parsed = []
    for row in rows[start:]:
        row = list(row or ())
        if not any(c not in (None, "") for c in row):
            continue
        if unit_col is None:
            if row and isinstance(row[0], (int, float)):
                row = row[1:]
            row += [None] * 2
            unit, text = row[0], row[1]
        else:
            unit = row[unit_col] if unit_col < len(row) else None
            text = row[text_col] if text_col < len(row) else None
        unit = _clean(unit)
        # Mezon ko'p qatorli bo'lishi mumkin — qator ajratgichlar saqlanadi
        text = "\n".join(" ".join(line.split()) for line in str(text or "").splitlines()).strip()[:5000]
        if len(unit) < 2 or not text:
            continue
        parsed.append({"unit": unit, "criteria": text})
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


LINK_FIELDS = ("user", "department", "chair", "organization")


@transaction.atomic
def add_candidates(nomination, items):
    """Takrorlarni (nom + bo'lim bir xil) o'tkazib, nomzodlarni qo'shadi. Natija: {"created", "skipped"}."""
    existing = {
        _dedupe_key(c.full_name, c.unit_name): c
        for c in EvaluationCandidate.objects.filter(nomination=nomination)
    }
    created = skipped = 0
    for item in items:
        key = _dedupe_key(item["full_name"], item.get("unit_name", ""))
        found = existing.get(key)
        if found:
            # Excel'dan yuklangan nomzodni platformadagi yozuv bilan bog'lash
            changed = [f for f in LINK_FIELDS if item.get(f) and not getattr(found, f"{f}_id")]
            for field in changed:
                setattr(found, field, item[field])
            if changed:
                found.save(update_fields=[*changed, "updated_at"])
            skipped += 1
            continue
        existing[key] = EvaluationCandidate.objects.create(nomination=nomination, **item)
        created += 1
    return {"created": created, "skipped": skipped}


# ── Platformadan tanlash ─────────────────────────────────────────────────────

def _main_filter(qs):
    main = Organization.get_main()
    return qs.filter(organization=main) if main else qs


def platform_options():
    """Nomzod / ovoz beruvchi tanlash uchun: asosiy institut bo'limlari, kafedralari va filiallar."""
    departments = _main_filter(Department.objects.filter(is_active=True)).order_by("name")
    chairs = _main_filter(Chair.objects.filter(is_active=True)).order_by("name")
    branches = Organization.objects.filter(
        org_type=Organization.OrgType.BRANCH, is_active=True,
    ).order_by("name")
    return {
        "departments": [{"id": d.id, "name": d.name} for d in departments],
        "chairs": [{"id": c.id, "name": c.name} for c in chairs],
        "branches": [{"id": o.id, "name": o.name} for o in branches],
    }


def _user_item(user, role=None):
    unit = (role.chair or role.department) if role else None
    position = (role.custom_role_name or role.get_role_display()) if role else ""
    return {
        "source": EvaluationCandidate.Source.USER,
        "full_name": _clean(user.full_name),
        "unit_name": _clean(unit.name if unit else ""),
        "position": _clean(position),
        "user": user,
    }


def platform_candidates(kind, ids):
    """kind: departments | chairs | branches | users | unit_staff (bo'lim/kafedra xodimlari).
    ids: tanlangan yozuvlar id'lari (unit_staff uchun {"departments": [...], "chairs": [...]})."""
    if kind == "departments":
        qs = Department.objects.filter(id__in=ids, is_active=True).order_by("name")
        return [{"source": EvaluationCandidate.Source.DEPARTMENT, "full_name": _clean(d.name), "department": d}
                for d in qs]
    if kind == "chairs":
        qs = Chair.objects.filter(id__in=ids, is_active=True).order_by("name")
        return [{"source": EvaluationCandidate.Source.CHAIR, "full_name": _clean(c.name), "chair": c} for c in qs]
    if kind == "branches":
        qs = Organization.objects.filter(id__in=ids, is_active=True).order_by("name")
        return [{"source": EvaluationCandidate.Source.ORGANIZATION, "full_name": _clean(o.name), "organization": o}
                for o in qs]
    if kind == "users":
        users = User.objects.filter(id__in=ids, is_active=True, is_archived=False).order_by("last_name", "first_name")
        roles = {}
        for role in (UserRoleAssignment.objects.filter(user__in=users, is_active=True)
                     .select_related("department", "chair").order_by("-is_head", "id")):
            roles.setdefault(role.user_id, role)
        return [_user_item(u, roles.get(u.id)) for u in users]
    if kind == "unit_staff":
        items, seen = [], set()
        for role in unit_roles(ids.get("departments", []), ids.get("chairs", [])).order_by(
            "user__last_name", "user__first_name", "-is_head", "id",
        ):
            if role.user_id not in seen:
                seen.add(role.user_id)
                items.append(_user_item(role.user, role))
        return items
    raise ValueError("Noma'lum tur")


def unit_roles(department_ids, chair_ids, heads_only=False):
    """Bo'lim / kafedralarga biriktirilgan faol foydalanuvchilar rollari."""
    qs = UserRoleAssignment.objects.filter(
        Q(department_id__in=department_ids) | Q(chair_id__in=chair_ids),
        is_active=True, user__is_active=True, user__is_archived=False,
    ).select_related("user", "department", "chair")
    if heads_only:
        qs = qs.filter(
            Q(role__in=[UserRoleAssignment.Role.DEPT_HEAD, UserRoleAssignment.Role.CHAIR_HEAD]) | Q(is_head=True)
        )
    return qs
