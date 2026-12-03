"""Baholash: natijalar va ovoz berish."""
from django.db import transaction
from django.utils import timezone

from .models import EvaluationVote


def results(campaign, direction):
    """Ballar yig'indisi bo'yicha reyting. Teng ballda — ko'proq 1-o'rin, so'ng 2-, 3-o'rin."""
    votes = (
        EvaluationVote.objects.filter(evaluator__campaign=campaign, evaluator__direction=direction)
        .select_related("candidate", "evaluator__department")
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
                "first": 0,
                "second": 0,
                "third": 0,
                "votes": [],
            }
        row["points"] += vote.points
        row[{1: "first", 2: "second", 3: "third"}[vote.place]] += 1
        row["votes"].append({
            "department_name": vote.evaluator.department.name,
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
