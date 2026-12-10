"""
Yil yakunida baholash — nominatsiyalar bo'yicha ovoz berish.

Baholash davri (EvaluationCampaign) ichida super admin istalgancha nominatsiya (Nomination) yaratadi.
Har nominatsiyada:
  - nomzodlar (EvaluationCandidate) — Excel'dan, qo'lda yoki platformadan (bo'lim, kafedra,
    filial, xodim) tanlanadi;
  - ovoz beruvchilar (NominationVoter) — faqat platforma foydalanuvchilari; rahbariyat a'zolari
    (is_leader) alohida ballar bilan ovoz beradi;
  - o'rinlar soni (places) va har o'rin balli: oddiy ovoz beruvchilar uchun `points`,
    rahbariyat uchun `leader_points` (masalan 3 o'rin: 10/8/5 va 15/12/8).
Natija — ballar yig'indisi.
"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

MAX_PLACES = 10


def default_points():
    return [10, 8, 5]


def default_leader_points():
    return [15, 12, 8]


def default_directions():
    """Eski migratsiyalar (0001–0004) uchun — yo'nalishlar tuzilmasi 0005 da olib tashlangan."""
    return ["DEPARTMENT", "TEACHER"]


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

    @property
    def is_open(self):
        return self.status == self.Status.OPEN


class Nomination(models.Model):
    campaign = models.ForeignKey(
        EvaluationCampaign, on_delete=models.CASCADE, related_name="nominations",
        verbose_name="Baholash davri",
    )
    name = models.CharField("Nomi", max_length=255)
    description = models.TextField("Izoh", blank=True)
    order = models.PositiveIntegerField("Tartib", default=0)
    places = models.PositiveSmallIntegerField("O'rinlar soni", default=3)
    points = models.JSONField("O'rin ballari", default=default_points)
    leader_points = models.JSONField("Rahbariyat ballari", default=default_leader_points)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Nominatsiya"
        verbose_name_plural = "Nominatsiyalar"
        ordering = ["campaign", "order", "id"]

    def __str__(self):
        return self.name

    def clean(self):
        if not 1 <= self.places <= MAX_PLACES:
            raise ValidationError({"places": f"O'rinlar soni 1–{MAX_PLACES} oralig'ida bo'lsin"})
        for field in ("points", "leader_points"):
            value = getattr(self, field)
            if not (isinstance(value, list) and len(value) == self.places
                    and all(isinstance(p, int) and 0 <= p <= 1000 for p in value)):
                raise ValidationError({field: "Har bir o'rin uchun ball (0–1000) kiriting"})

    def point_for(self, place, is_leader=False):
        values = self.leader_points if is_leader else self.points
        return values[place - 1]


class NominationVoter(models.Model):
    """Nominatsiyada ovoz beruvchi.
    - Bo'lim / kafedra nomidan (department yoki chair): ovozni `user` (mas'ul shaxs) beradi, u bo'sh bo'lsa —
      bo'lim boshlig'i / kafedra mudiri. Har biri o'z mezoni (`criteria`) bo'yicha ovoz beradi.
    - Shaxsan (department=chair=None): ovozni `user` beradi (masalan rahbariyat a'zosi).
    Rahbariyat (is_leader) nominatsiyaning alohida ballari bilan."""

    nomination = models.ForeignKey(
        Nomination, on_delete=models.CASCADE, related_name="voters", verbose_name="Nominatsiya",
    )
    department = models.ForeignKey(
        "organizations.Department", on_delete=models.CASCADE, null=True, blank=True,
        related_name="nomination_voters", verbose_name="Bo'lim",
    )
    chair = models.ForeignKey(
        "organizations.Chair", on_delete=models.CASCADE, null=True, blank=True,
        related_name="nomination_voters", verbose_name="Kafedra",
    )
    # Shaxsiy ovoz beruvchi yoki bo'lim/kafedraning mas'ul shaxsi (bo'sh — boshliq / mudir)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True,
        related_name="nomination_votes", verbose_name="Foydalanuvchi / mas'ul shaxs",
    )
    criteria = models.TextField("Mezon", blank=True)
    is_leader = models.BooleanField("Rahbariyat", default=False, db_index=True)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="submitted_nomination_votes", verbose_name="Ovoz bergan",
    )
    submitted_at = models.DateTimeField("Ovoz berilgan vaqt", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Ovoz beruvchi"
        verbose_name_plural = "Ovoz beruvchilar"
        ordering = ["nomination", "-is_leader", "department__name", "chair__name", "user__last_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["nomination", "department"], condition=Q(department__isnull=False),
                name="unique_nomination_department_voter",
            ),
            models.UniqueConstraint(
                fields=["nomination", "chair"], condition=Q(chair__isnull=False),
                name="unique_nomination_chair_voter",
            ),
            models.UniqueConstraint(
                fields=["nomination", "user"], condition=Q(department__isnull=True, chair__isnull=True),
                name="unique_nomination_personal_voter",
            ),
        ]

    def __str__(self):
        return f"{self.nomination} — {self.label}"

    @property
    def is_submitted(self):
        return self.submitted_at is not None

    @property
    def is_unit(self):
        return self.department_id is not None or self.chair_id is not None

    @property
    def label(self):
        if self.department_id:
            return self.department.name
        if self.chair_id:
            return self.chair.name
        return self.user.full_name if self.user_id else "—"

    @staticmethod
    def _head_unit_ids(user, field):
        from apps.accounts.models import UserRoleAssignment

        head_roles = {"department": UserRoleAssignment.Role.DEPT_HEAD, "chair": UserRoleAssignment.Role.CHAIR_HEAD}
        return list(
            user.role_assignments.filter(is_active=True).exclude(**{field: None})
            .filter(Q(role=head_roles[field]) | Q(is_head=True))
            .values_list(f"{field}_id", flat=True)
        )

    @classmethod
    def voter_filter(cls, user):
        """Foydalanuvchi ovoz bera oladigan qatorlar: o'zi (shaxsan yoki mas'ul shaxs) yoki boshlig'i bo'lgan
        bo'lim/kafedra (mas'ul shaxs belgilanmagan bo'lsa)."""
        return Q(user=user) | Q(user__isnull=True) & (
            Q(department_id__in=cls._head_unit_ids(user, "department"))
            | Q(chair_id__in=cls._head_unit_ids(user, "chair"))
        )


class EvaluationCandidate(models.Model):
    """Nominatsiya nomzodi. Platformadagi bo'lim / kafedra / filial / xodim bilan bog'lanishi mumkin
    (o'ziga yoki o'z bo'limiga ovoz berishni taqiqlash uchun), Excel/qo'lda qo'shilgani — bog'lanmagan."""

    class Source(models.TextChoices):
        MANUAL = "MANUAL", "Qo'lda / Excel"
        USER = "USER", "Xodim"
        DEPARTMENT = "DEPARTMENT", "Bo'lim"
        CHAIR = "CHAIR", "Kafedra"
        ORGANIZATION = "ORGANIZATION", "Filial / tashkilot"

    nomination = models.ForeignKey(
        Nomination, on_delete=models.CASCADE, related_name="candidates", verbose_name="Nominatsiya",
    )
    source = models.CharField("Manba", max_length=12, choices=Source.choices, default=Source.MANUAL)
    full_name = models.CharField("Nomi / F.I.Sh.", max_length=255)
    unit_name = models.CharField("Bo'lim / kafedra", max_length=255, blank=True)
    position = models.CharField("Lavozim", max_length=255, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="evaluation_candidacies", verbose_name="Foydalanuvchi",
    )
    department = models.ForeignKey(
        "organizations.Department", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="evaluation_candidacies", verbose_name="Bo'lim",
    )
    chair = models.ForeignKey(
        "organizations.Chair", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="evaluation_candidacies", verbose_name="Kafedra",
    )
    organization = models.ForeignKey(
        "organizations.Organization", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="evaluation_candidacies", verbose_name="Tashkilot",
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
    voter = models.ForeignKey(
        NominationVoter, on_delete=models.CASCADE, related_name="votes", verbose_name="Ovoz beruvchi"
    )
    place = models.PositiveSmallIntegerField("O'rin")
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
        ordering = ["voter", "place"]
        constraints = [
            models.UniqueConstraint(fields=["voter", "place"], name="unique_vote_place"),
            models.UniqueConstraint(fields=["voter", "candidate"], name="unique_vote_candidate"),
        ]

    def __str__(self):
        return f"{self.voter} → {self.candidate} ({self.place}-o'rin)"

    def save(self, *args, **kwargs):
        self.points = self.voter.nomination.point_for(self.place, self.voter.is_leader)
        super().save(*args, **kwargs)
