"""Eski baholash ma'lumotlarini o'chirish (2026-12-10 qarori: yo'nalishlar o'rniga nominatsiyalar).
Jadvallar 0006 da o'chiriladi — alohida migratsiya, chunki PostgreSQL bitta tranzaksiyada qator o'chirib,
keyin DROP TABLE qilishga yo'l bermaydi ("pending trigger events")."""
from django.db import migrations


def wipe_evaluations(apps, schema_editor):
    for name in ("EvaluationVote", "EvaluationCandidate", "Evaluator", "EvaluationCampaign"):
        apps.get_model("evaluations", name).objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("evaluations", "0004_nominations_branches_chairs"),
    ]

    operations = [
        migrations.RunPython(wipe_evaluations, migrations.RunPython.noop),
    ]
