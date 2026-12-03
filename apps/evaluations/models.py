"""
Yil yakunida xodimlar va professor-o'qituvchilarni baholash.

Baholash davri (EvaluationCampaign) ichida har bir baholovchi bo'lim (Evaluator) o'z
mezoni bo'yicha bitta yo'nalishda (bo'limlar, xodimlar yoki professor-o'qituvchilar — davr
uchun tanlanganlari) 1, 2, 3-o'rinlarga nomzod tanlaydi. O'rinlar ballga aylanadi: 1 → 10, 2 → 8, 3 → 5. Natija — ballar yig'indisi.

Ovozni shaxs emas, bo'lim beradi: bo'lim boshlig'i (DEPT_HEAD yoki is_head) yoki
super admin belgilagan mas'ul shaxs (responsible_user, masalan "Matbuot kotibi" lavozimi).

Rahbariyat (rektor, prorektorlar — bo'limga biriktirilmagan foydalanuvchilar) davr oynasida
belgilanadi: har biri har yo'nalish uchun bo'limsiz baholovchi (department=None,
responsible_user=rahbar) bo'ladi, umumiy mezon va yuqoriroq ballar bilan (standart 15/12/8).
"""
from django.conf import settings
from django.db import models
from django.db.models import Q

# O'rin → ball
PLACE_POINTS = {1: 10, 2: 8, 3: 5}


class Direction(models.TextChoices):
    """Kimlar baholanadi. Har yili davr uchun kerakli yo'nalishlar tanlanadi
    (masalan 2026: bo'limlar va professor-o'qituvchilar)."""
    DEPARTMENT = "DEPARTMENT", "Bo'limlar"
    STAFF = "STAFF", "Xodimlar"
    TEACHER = "TEACHER", "Professor-o'qituvchilar"


def default_directions():
    return [Direction.DEPARTMENT.value, Direction.TEACHER.value]


def default_leader_points():
    """Rahbariyat ovozi: 1, 2, 3-o'rin ballari."""
    return [15, 12, 8]


class EvaluationCampaign(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Tayyorlanmoqda"
        OPEN = "OPEN", "Ovoz berish ochiq"
        CLOSED = "CLOSED", "Yakunlangan"

    name = models.CharField("Nomi", max_length=255)
    year = models.PositiveIntegerField("Yil", db_index=True)
    status = models.CharField(
        "Holat", max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    deadline = models.DateField("Ovoz berish muddati", null=True, blank=True)
    # Shu davrda baholanadigan yo'nalishlar (Direction qiymatlari ro'yxati)
    directions = models.JSONField("Yo'nalishlar", default=default_directions)
    # Rahbariyat: o'rin ballari [1, 2, 3] va yo'nalish bo'yicha umumiy mezon {direction: matn}
    leader_points = models.JSONField("Rahbariyat ballari", default=default_leader_points)
    leader_criteria = models.JSONField("Rahbariyat mezoni", default=dict, blank=True)
    # Natijalarni super admin va rektordan tashqari barcha xodimlarga ko'rsatish
    results_public = models.BooleanField("Natijalar hammaga ochiq", default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name="created_evaluation_campaigns", verbose_name="Yaratgan",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Baholash davri"
        verbose_name_plural = "Baholash davrlari"
        ordering = ["-year", "-created_at"]

    def __str__(self):
        return self.name


class Evaluator(models.Model):
    """Baholovchi: bitta davr, bitta yo'nalish, o'z mezoni.
    Bo'lim (department) yoki rahbariyat a'zosi (department=None, responsible_user=rahbar)."""

    Direction = Direction

    campaign = models.ForeignKey(
        EvaluationCampaign, on_delete=models.CASCADE, related_name="evaluators",
        verbose_name="Baholash davri",
    )
    # Bo'sh — rahbariyat a'zosi (responsible_user)
    department = models.ForeignKey(
        "organizations.Department", on_delete=models.CASCADE, null=True, blank=True,
        related_name="evaluator_entries", verbose_name="Baholovchi bo'lim",
    )
    direction = models.CharField("Yo'nalish", max_length=10, choices=Direction.choices, db_index=True)
    criteria = models.TextField("Mezon")
    # Bo'sh bo'lsa — bo'lim boshlig'i ovoz beradi; rahbariyatda — rahbarning o'zi
    responsible_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="evaluator_responsibilities", verbose_name="Mas'ul shaxs",
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="submitted_evaluations", verbose_name="Ovoz bergan",
    )
    submitted_at = models.DateTimeField("Ovoz berilgan vaqt", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Baholovchi bo'lim"
        verbose_name_plural = "Baholovchi bo'limlar"
        ordering = ["campaign", "direction", "department__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "department", "direction"],
                name="unique_evaluator_per_campaign_direction",
            ),
            models.UniqueConstraint(
                fields=["campaign", "responsible_user", "direction"],
                condition=Q(department__isnull=True),
                name="unique_leader_evaluator_per_campaign_direction",
            ),
        ]

    def __str__(self):
        return f"{self.label} — {self.get_direction_display()}"

    @property
    def is_leader(self):
        return self.department_id is None

    @property
    def label(self):
        """Ro'yxat va natijalarda ko'rinadigan nom."""
        if self.is_leader:
            name = self.responsible_user.full_name if self.responsible_user_id else "—"
            return f"Rahbariyat: {name}"
        return self.department.name

    @property
    def is_submitted(self):
        return self.submitted_at is not None

    def place_points(self):
        """O'rin → ball: bo'limlar uchun PLACE_POINTS, rahbariyat uchun davr sozlamasi."""
        if self.is_leader:
            return dict(zip(sorted(PLACE_POINTS), self.campaign.leader_points))
        return PLACE_POINTS

    @staticmethod
    def head_department_ids(user):
        """Foydalanuvchi boshliq bo'lgan bo'limlar."""
        from apps.accounts.models import UserRoleAssignment

        return list(
            user.role_assignments.filter(is_active=True)
            .exclude(department=None)
            .filter(Q(role=UserRoleAssignment.Role.DEPT_HEAD) | Q(is_head=True))
            .values_list("department_id", flat=True)
        )

    @classmethod
    def voter_filter(cls, user):
        """Foydalanuvchi ovoz bera oladigan baholovchilar sharti."""
        return Q(responsible_user=user) | Q(
            responsible_user__isnull=True, department_id__in=cls.head_department_ids(user)
        )

    def can_vote(self, user):
        if self.responsible_user_id:
            return self.responsible_user_id == user.id
        return self.department_id in self.head_department_ids(user)


class EvaluationCandidate(models.Model):
    """Ovoz berish uchun nomzod — super admin Excel'dan yoki tizimdagi foydalanuvchilardan yuklaydi.
    Nomzod platformada hisobga ega bo'lmasligi mumkin (user bo'sh)."""

    campaign = models.ForeignKey(
        EvaluationCampaign, on_delete=models.CASCADE, related_name="candidates",
        verbose_name="Baholash davri",
    )
    direction = models.CharField("Yo'nalish", max_length=10, choices=Evaluator.Direction.choices, db_index=True)
    full_name = models.CharField("F.I.Sh.", max_length=255)
    unit_name = models.CharField("Bo'lim / kafedra", max_length=255, blank=True)
    position = models.CharField("Lavozim", max_length=255, blank=True)
    # Tizimdagi hisob / bo'lim bilan bog'lanish (bo'lsa) — o'ziga ovoz berishni taqiqlash uchun
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="evaluation_candidacies", verbose_name="Foydalanuvchi",
    )
    department = models.ForeignKey(
        "organizations.Department", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="evaluation_candidacies", verbose_name="Bo'lim",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Nomzod"
        verbose_name_plural = "Nomzodlar"
        ordering = ["full_name"]

    def __str__(self):
        return self.full_name


class EvaluationVote(models.Model):
    evaluator = models.ForeignKey(
        Evaluator, on_delete=models.CASCADE, related_name="votes", verbose_name="Baholovchi"
    )
    place = models.PositiveSmallIntegerField("O'rin", choices=[(p, f"{p}-o'rin") for p in PLACE_POINTS])
    points = models.PositiveSmallIntegerField("Ball")
    # PROTECT — ovoz berilgan nomzodni tasodifan o'chirib, natijani buzib bo'lmaydi
    candidate = models.ForeignKey(
        EvaluationCandidate, on_delete=models.PROTECT, related_name="votes", verbose_name="Nomzod",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Ovoz"
        verbose_name_plural = "Ovozlar"
        ordering = ["evaluator", "place"]
        constraints = [
            models.UniqueConstraint(fields=["evaluator", "place"], name="unique_vote_place"),
            models.UniqueConstraint(fields=["evaluator", "candidate"], name="unique_vote_candidate"),
        ]

    def __str__(self):
        return f"{self.evaluator} → {self.candidate} ({self.place}-o'rin)"

    def save(self, *args, **kwargs):
        self.points = self.evaluator.place_points()[self.place]
        super().save(*args, **kwargs)
