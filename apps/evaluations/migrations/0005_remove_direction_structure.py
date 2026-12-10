"""Yo'nalish (Direction) + baholovchi bo'lim tuzilmasi olib tashlanadi — o'rniga nominatsiyalar (0006).
Eski baholash ma'lumotlari (davrlar, baholovchilar, nomzodlar, ovozlar) o'chiriladi (2026-12-10 qarori)."""
from django.db import migrations


def wipe_evaluations(apps, schema_editor):
    # Jadvallar o'chirilishidan OLDIN (keyin — eski bog'lanishlar bilan xato beradi)
    for name in ("EvaluationVote", "EvaluationCandidate", "Evaluator", "EvaluationCampaign"):
        apps.get_model("evaluations", name).objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("evaluations", "0004_nominations_branches_chairs"),
    ]

    operations = [
        migrations.RunPython(wipe_evaluations, migrations.RunPython.noop),
        migrations.DeleteModel(name="EvaluationVote"),
        migrations.DeleteModel(name="EvaluationCandidate"),
        migrations.DeleteModel(name="Evaluator"),
        migrations.RemoveField(model_name="evaluationcampaign", name="directions"),
        migrations.RemoveField(model_name="evaluationcampaign", name="leader_points"),
        migrations.RemoveField(model_name="evaluationcampaign", name="leader_criteria"),
    ]
