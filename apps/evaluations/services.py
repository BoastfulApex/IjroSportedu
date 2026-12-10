"""Baholash: natijalar, ovoz berish, ovoz beruvchilarni qo'shish, ballarni qayta hisoblash."""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import User, UserRoleAssignment
from apps.organizations.models import Organization

from .candidates import unit_roles
from .models import EvaluationVote, NominationVoter


def results(nomination):
    """Ballar yig'indisi bo'yicha reyting. Teng ballda — ko'proq 1-o'rin, so'ng 2-, 3-o'rin va h.k."""
    votes = (
        EvaluationVote.objects.filter(voter__nomination=nomination)
        .select_related("candidate", "voter__user")
        .order_by("place", "voter__user__last_name")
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
                "votes": [],
            }
        row["points"] += vote.points
        if vote.voter.is_leader:
            row["leader_points"] += vote.points
        if 1 <= vote.place <= nomination.places:
            row["places"][vote.place - 1] += 1
        row["votes"].append({
            "voter_name": vote.voter.user.full_name,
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
def submit_votes(voter, votes):
    """votes: [{"place": int, "candidate": EvaluationCandidate}] — oldingi ovozlarni almashtiradi."""
    voter.votes.all().delete()
    for vote in votes:
        EvaluationVote.objects.create(voter=voter, place=vote["place"], candidate=vote["candidate"])
    voter.submitted_at = timezone.now()
    voter.save(update_fields=["submitted_at", "updated_at"])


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
    """Foydalanuvchilarni ovoz beruvchi qilib qo'shadi. Bor bo'lsa — rahbariyat belgisi yangilanadi
    (ovoz bergan bo'lsa ballari qayta hisoblanadi). Natija: {"created", "updated", "skipped"}."""
    existing = {v.user_id: v for v in NominationVoter.objects.filter(nomination=nomination)}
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


def active_users(ids):
    return User.objects.filter(id__in=ids, is_active=True, is_archived=False)


def unit_users(department_ids, chair_ids, heads_only):
    """Bo'lim / kafedralar xodimlari (heads_only — faqat boshliq / mudirlar)."""
    user_ids = unit_roles(department_ids, chair_ids, heads_only).values_list("user_id", flat=True)
    return active_users(user_ids)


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


def user_unit_ids(user):
    """Foydalanuvchi biriktirilgan bo'lim va kafedralar (o'z bo'limiga ovoz bermaslik uchun)."""
    roles = user.role_assignments.filter(is_active=True)
    return (
        set(roles.exclude(department=None).values_list("department_id", flat=True)),
        set(roles.exclude(chair=None).values_list("chair_id", flat=True)),
    )
