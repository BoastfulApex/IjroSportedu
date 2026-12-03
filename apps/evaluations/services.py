"""Baholash: natijalar, ovoz berish va rahbariyat."""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.accounts.models import UserRoleAssignment
from apps.organizations.models import Organization

from .models import EvaluationVote, Evaluator


def results(campaign, direction):
    """Ballar yig'indisi bo'yicha reyting. Teng ballda — ko'proq 1-o'rin, so'ng 2-, 3-o'rin."""
    votes = (
        EvaluationVote.objects.filter(evaluator__campaign=campaign, evaluator__direction=direction)
        .select_related("candidate", "evaluator__campaign", "evaluator__department", "evaluator__responsible_user")
        .order_by("place", "evaluator__department__name")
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
                "first": 0,
                "second": 0,
                "third": 0,
                "votes": [],
            }
        row["points"] += vote.points
        if vote.evaluator.is_leader:
            row["leader_points"] += vote.points
        row[{1: "first", 2: "second", 3: "third"}[vote.place]] += 1
        row["votes"].append({
            "department_name": vote.evaluator.label,
            "is_leader": vote.evaluator.is_leader,
            "place": vote.place,
            "points": vote.points,
        })

    ranked = sorted(
        table.values(),
        key=lambda r: (-r["points"], -r["first"], -r["second"], -r["third"], r["full_name"]),
    )
    rank = 0
    prev_key = None
    for index, row in enumerate(ranked, start=1):
        key = (row["points"], row["first"], row["second"], row["third"])
        if key != prev_key:
            rank = index
            prev_key = key
        row["rank"] = rank
    return ranked


@transaction.atomic
def submit_votes(evaluator, user, votes):
    """votes: [{"place": 1|2|3, "candidate": EvaluationCandidate}] — oldingi ovozlarni almashtiradi."""
    evaluator.votes.all().delete()
    for vote in votes:
        EvaluationVote.objects.create(evaluator=evaluator, place=vote["place"], candidate=vote["candidate"])
    evaluator.submitted_by = user
    evaluator.submitted_at = timezone.now()
    evaluator.save(update_fields=["submitted_by", "submitted_at", "updated_at"])


# ── Rahbariyat ──────────────────────────────────────────────────────────────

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


@transaction.atomic
def sync_leaders(campaign, leader_ids=None):
    """Rahbariyat baholovchilarini davr bilan moslash: har rahbar × har yo'nalish.
    leader_ids=None — mavjud rahbarlar qoladi (yo'nalish yoki mezon o'zgarganda)."""
    current = list(Evaluator.objects.filter(campaign=campaign, department=None))
    if leader_ids is None:
        leader_ids = {e.responsible_user_id for e in current}
    wanted = {(uid, d) for uid in leader_ids for d in campaign.directions}
    criteria = campaign.leader_criteria or {}

    existing = {}
    for evaluator in current:
        key = (evaluator.responsible_user_id, evaluator.direction)
        if key in wanted:
            existing[key] = evaluator
        else:
            evaluator.delete()  # ovoz berganini olib tashlash serializer'da taqiqlangan
    for uid, direction in wanted:
        text = (criteria.get(direction) or "").strip()
        evaluator = existing.get((uid, direction))
        if evaluator is None:
            Evaluator.objects.create(
                campaign=campaign, department=None, responsible_user_id=uid, direction=direction, criteria=text,
            )
        elif evaluator.criteria != text:
            evaluator.criteria = text
            evaluator.save(update_fields=["criteria", "updated_at"])


def recalc_leader_points(campaign):
    """Rahbariyat ballari o'zgarsa — berilgan ovozlar ballini yangilash."""
    points = dict(zip((1, 2, 3), campaign.leader_points))
    for place, value in points.items():
        EvaluationVote.objects.filter(
            evaluator__campaign=campaign, evaluator__department=None, place=place,
        ).exclude(points=value).update(points=value)
