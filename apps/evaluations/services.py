"""Baholash: natijalar, ovoz berish, ovoz beruvchilarni qo'shish, ballarni qayta hisoblash."""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import User, UserRoleAssignment
from apps.organizations.models import Chair, Department, Organization

from .models import EvaluationVote, NominationVoter

PERSONAL = Q(department__isnull=True, chair__isnull=True)


def results(nomination, with_votes=False):
    """Ballar yig'indisi bo'yicha reyting. Teng ballda — ko'proq 1-o'rin, so'ng 2-, 3-o'rin va h.k.
    with_votes — har nomzodga kim qaysi o'rinni bergani (faqat super admin uchun)."""
    votes = (
        EvaluationVote.objects.filter(voter__nomination=nomination)
        .select_related("candidate", "voter__user", "voter__department", "voter__chair")
        .order_by("place", "voter__department__name", "voter__chair__name", "voter__user__last_name")
    )
    table = {}
    for vote in votes:
        candidate = vote.candidate
        row = table.get(candidate.id)
        if row is None:
            row = table[candidate.id] = {
                "candidate_id": candidate.id,
                "full_name": candidate.full_name,
                "unit_name": candidate.unit_name,
                "position": candidate.position,
                "points": 0,
                "leader_points": 0,
                "places": [0] * nomination.places,
            }
            if with_votes:
                row["votes"] = []
        row["points"] += vote.points
        if vote.voter.is_leader:
            row["leader_points"] += vote.points
        if 1 <= vote.place <= nomination.places:
            row["places"][vote.place - 1] += 1
        if with_votes:
            row["votes"].append({
                "voter_name": vote.voter.label,
                "is_leader": vote.voter.is_leader,
                "place": vote.place,
                "points": vote.points,
            })

    ranked = sorted(table.values(), key=lambda r: (-r["points"], *[-c for c in r["places"]], r["full_name"]))
    rank = 0
    prev_key = None
    for index, row in enumerate(ranked, start=1):
        key = (row["points"], *row["places"])
        if key != prev_key:
            rank = index
            prev_key = key
        row["rank"] = rank
    return ranked


@transaction.atomic
def submit_votes(voter, user, votes):
    """votes: [{"place": int, "candidate": EvaluationCandidate}] — oldingi ovozlarni almashtiradi."""
    voter.votes.all().delete()
    for vote in votes:
        EvaluationVote.objects.create(voter=voter, place=vote["place"], candidate=vote["candidate"])
    voter.submitted_by = user
    voter.submitted_at = timezone.now()
    voter.save(update_fields=["submitted_by", "submitted_at", "updated_at"])


@transaction.atomic
def recalc_points(nomination):
    """O'rin ballari o'zgarsa — berilgan ovozlar ballini yangilash."""
    for vote in EvaluationVote.objects.filter(voter__nomination=nomination).select_related("voter"):
        value = nomination.point_for(vote.place, vote.voter.is_leader)
        if vote.points != value:
            vote.points = value
            vote.save(update_fields=["points", "updated_at"])


@transaction.atomic
def add_voters(nomination, users, is_leader=False):
    """Foydalanuvchilarni shaxsiy ovoz beruvchi qilib qo'shadi. Bor bo'lsa — rahbariyat belgisi yangilanadi
    (ovoz bergan bo'lsa ballari qayta hisoblanadi). Natija: {"created", "updated", "skipped"}."""
    existing = {v.user_id: v for v in NominationVoter.objects.filter(PERSONAL, nomination=nomination)}
    created = updated = skipped = 0
    for user in users:
        voter = existing.get(user.id)
        if voter is None:
            existing[user.id] = NominationVoter.objects.create(nomination=nomination, user=user, is_leader=is_leader)
            created += 1
        elif voter.is_leader != is_leader:
            voter.is_leader = is_leader
            voter.save(update_fields=["is_leader", "updated_at"])
            for vote in voter.votes.all():
                vote.save()
            updated += 1
        else:
            skipped += 1
    return {"created": created, "updated": updated, "skipped": skipped}


def set_leader(voter, is_leader):
    if voter.is_leader == is_leader:
        return
    voter.is_leader = is_leader
    voter.save(update_fields=["is_leader", "updated_at"])
    for vote in voter.votes.all():
        vote.save()


@transaction.atomic
def add_unit_voters(nomination, department_ids, chair_ids):
    """Bo'lim / kafedralarni ovoz beruvchi qilib qo'shadi (borlari o'tkaziladi)."""
    have_dept = set(NominationVoter.objects.filter(nomination=nomination, department__isnull=False)
                    .values_list("department_id", flat=True))
    have_chair = set(NominationVoter.objects.filter(nomination=nomination, chair__isnull=False)
                     .values_list("chair_id", flat=True))
    created = skipped = 0
    for dept in Department.objects.filter(id__in=department_ids, is_active=True):
        if dept.id in have_dept:
            skipped += 1
            continue
        NominationVoter.objects.create(nomination=nomination, department=dept)
        created += 1
    for chair in Chair.objects.filter(id__in=chair_ids, is_active=True):
        if chair.id in have_chair:
            skipped += 1
            continue
        NominationVoter.objects.create(nomination=nomination, chair=chair)
        created += 1
    return {"created": created, "updated": 0, "skipped": skipped}


def _norm_name(value):
    return " ".join(str(value or "").replace("ʻ", "'").replace("ʼ", "'").replace("‘", "'").replace("’", "'")
                    .lower().split())


@transaction.atomic
def import_criteria(nomination, rows):
    """rows: [{"unit": nom, "criteria": matn}] — bo'lim/kafedra nomi bo'yicha mezonni yozadi.
    Nominatsiyada yo'q bo'lsa, lekin platformada shunday bo'lim/kafedra bo'lsa — ovoz beruvchi qilib qo'shiladi."""
    from .candidates import platform_options

    voters = {}
    for voter in NominationVoter.objects.filter(nomination=nomination).select_related("department", "chair"):
        if voter.is_unit:
            voters[_norm_name(voter.label)] = voter
    options = platform_options()
    departments = {_norm_name(d["name"]): d["id"] for d in options["departments"]}
    chairs = {_norm_name(c["name"]): c["id"] for c in options["chairs"]}

    updated = created = 0
    not_found = []
    for row in rows:
        key = _norm_name(row["unit"])
        voter = voters.get(key)
        if voter is None:
            if key in departments:
                voter = NominationVoter.objects.create(nomination=nomination, department_id=departments[key])
            elif key in chairs:
                voter = NominationVoter.objects.create(nomination=nomination, chair_id=chairs[key])
            else:
                not_found.append(row["unit"])
                continue
            voters[key] = voter
            created += 1
        else:
            updated += 1
        voter.criteria = row["criteria"]
        voter.save(update_fields=["criteria", "updated_at"])
    return {"updated": updated, "created": created, "not_found": not_found}


def active_users(ids):
    return User.objects.filter(id__in=ids, is_active=True, is_archived=False)


def leader_options():
    """Rahbariyatga tanlash mumkin bo'lganlar: asosiy institutda bo'lim va kafedrasiz
    biriktirilgan faol foydalanuvchilar (rektor, prorektorlar va h.k.)."""
    roles = (
        UserRoleAssignment.objects.filter(
            is_active=True, department=None, chair=None, user__is_active=True, user__is_archived=False,
        )
        .exclude(role=UserRoleAssignment.Role.SUPER_ADMIN)
        .select_related("user")
    )
    main = Organization.get_main()
    if main:
        roles = roles.filter(Q(organization=main) | Q(organization=None))
    options = {}
    for role in roles.order_by("user__last_name", "user__first_name", "id"):
        if role.user_id not in options:
            options[role.user_id] = {
                "id": role.user_id,
                "full_name": role.user.full_name,
                "position": role.custom_role_name or role.get_role_display(),
            }
    return list(options.values())


def own_unit_ids(voter, user):
    """O'ziga ovoz berib bo'lmaydigan bo'lim va kafedralar: bo'lim/kafedra nomidan — o'sha birlik,
    shaxsan — foydalanuvchi biriktirilgan bo'lim/kafedralar."""
    if voter.is_unit:
        return ({voter.department_id} - {None}, {voter.chair_id} - {None})
    roles = user.role_assignments.filter(is_active=True)
    return (
        set(roles.exclude(department=None).values_list("department_id", flat=True)),
        set(roles.exclude(chair=None).values_list("chair_id", flat=True)),
    )


def _norm_name(value):
    return " ".join(str(value or "").translate(str.maketrans({c: "'" for c in "ʻʼ‘’`´"})).lower().split())


def blocked_candidate_ids(voter, user):
    """Ovoz beruvchi tanlay olmaydigan nomzodlar: o'zi, o'z bo'limi / kafedrasi (platformadan bog'langan
    yoki Excel/qo'lda qo'shilgan — nomi bo'yicha)."""
    dept_ids, chair_ids = own_unit_ids(voter, user)
    own_names = {_norm_name(n) for n in Department.objects.filter(id__in=dept_ids).values_list("name", flat=True)}
    own_names |= {_norm_name(n) for n in Chair.objects.filter(id__in=chair_ids).values_list("name", flat=True)}
    blocked = set()
    rows = voter.nomination.candidates.values_list("id", "user_id", "department_id", "chair_id", "source", "full_name")
    for cid, user_id, dept_id, chair_id, source, full_name in rows:
        if (user_id == user.id or dept_id in dept_ids or chair_id in chair_ids
                or (source == "MANUAL" and _norm_name(full_name) in own_names)):
            blocked.add(cid)
    return blocked
