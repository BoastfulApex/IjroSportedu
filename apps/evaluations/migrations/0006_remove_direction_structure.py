"""Yo'nalish (Direction) + baholovchi bo'lim tuzilmasi olib tashlanadi — o'rniga nominatsiyalar (0007).
Ma'lumotlar 0005 da (alohida tranzaksiyada) o'chirilgan."""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("evaluations", "0005_wipe_old_evaluations"),
    ]

    operations = [
        migrations.DeleteModel(name="EvaluationVote"),
        migrations.DeleteModel(name="EvaluationCandidate"),
        migrations.DeleteModel(name="Evaluator"),
        migrations.RemoveField(model_name="evaluationcampaign", name="directions"),
        migrations.RemoveField(model_name="evaluationcampaign", name="leader_points"),
        migrations.RemoveField(model_name="evaluationcampaign", name="leader_criteria"),
    ]
