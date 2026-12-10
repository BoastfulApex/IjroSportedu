"""Yo'nalish (Direction) + baholovchi bo'lim tuzilmasi olib tashlanadi — o'rniga nominatsiyalar (0006).
Eski baholash ma'lumotlari (davrlar, baholovchilar, nomzodlar, ovozlar) o'chiriladi (2026-12-10 qarori)."""
from django.db import migrations


def wipe_campaigns(apps, schema_editor):
    apps.get_model("evaluations", "EvaluationCampaign").objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("evaluations", "0004_nominations_branches_chairs"),
    ]

    operations = [
        migrations.DeleteModel(name="EvaluationVote"),
        migrations.DeleteModel(name="EvaluationCandidate"),
        migrations.DeleteModel(name="Evaluator"),
        migrations.RunPython(wipe_campaigns, migrations.RunPython.noop),
        migrations.RemoveField(model_name="evaluationcampaign", name="directions"),
        migrations.RemoveField(model_name="evaluationcampaign", name="leader_points"),
        migrations.RemoveField(model_name="evaluationcampaign", name="leader_criteria"),
    ]
