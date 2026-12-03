from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from . import candidates as candidate_import
from . import services
from .models import Direction, EvaluationCampaign, EvaluationCandidate, EvaluationVote, Evaluator, PLACE_POINTS


# ── Baholash davri ───────────────────────────────────────────────────────────

class EvaluationCampaignSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    created_by_name = serializers.CharField(source="created_by.full_name", read_only=True, default=None)
    evaluators_count = serializers.IntegerField(read_only=True, default=0)
    submitted_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = EvaluationCampaign
        fields = [
            "id", "name", "year", "status", "status_display", "deadline", "directions", "results_public",
            "created_by_name", "created_at", "updated_at", "evaluators_count", "submitted_count",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def validate_directions(self, value):
        if not isinstance(value, list) or not value:
            raise serializers.ValidationError("Kamida bitta yo'nalishni tanlang")
        if any(d not in Direction.values for d in value):
            raise serializers.ValidationError("Yo'nalish noto'g'ri")
        # Tartib doim bir xil: Direction e'lon qilingan tartibda
        value = [d for d in Direction.values if d in value]
        if self.instance:
            removed = set(self.instance.directions) - set(value)
            voted = EvaluationVote.objects.filter(
                evaluator__campaign=self.instance, evaluator__direction__in=removed
            ).exists()
            if voted:
                raise serializers.ValidationError("Ovoz berilgan yo'nalishni olib tashlab bo'lmaydi")
        return value

    def validate(self, attrs):
        status = attrs.get("status", getattr(self.instance, "status", None))
        if status == EvaluationCampaign.Status.OPEN:
            others = EvaluationCampaign.objects.filter(status=EvaluationCampaign.Status.OPEN)
            if self.instance:
                others = others.exclude(pk=self.instance.pk)
            if others.exists():
                raise serializers.ValidationError(
                    {"detail": "Bir vaqtda faqat bitta baholash davri ochiq bo'lishi mumkin"}
                )
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        campaign = super().create(validated_data)
        if Direction.DEPARTMENT in campaign.directions:
            candidate_import.sync_departments(campaign)
        return campaign

    @transaction.atomic
    def update(self, instance, validated_data):
        had_departments = Direction.DEPARTMENT in instance.directions
        campaign = super().update(instance, validated_data)
        if not had_departments and Direction.DEPARTMENT in campaign.directions:
            candidate_import.sync_departments(campaign)
        return campaign


class CampaignShortSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = EvaluationCampaign
        fields = ["id", "name", "year", "status", "status_display", "deadline", "directions"]


# ── Baholovchi bo'lim (super admin) ──────────────────────────────────────────

class EvaluatorSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source="department.name", read_only=True)
    direction_display = serializers.CharField(source="get_direction_display", read_only=True)
    responsible_user_name = serializers.CharField(
        source="responsible_user.full_name", read_only=True, default=None
    )
    submitted_by_name = serializers.CharField(source="submitted_by.full_name", read_only=True, default=None)
    is_submitted = serializers.BooleanField(read_only=True)
    voters = serializers.SerializerMethodField()
    votes = serializers.SerializerMethodField()

    class Meta:
        model = Evaluator
        fields = [
            "id", "campaign", "department", "department_name", "direction", "direction_display",
            "criteria", "responsible_user", "responsible_user_name", "voters",
            "is_submitted", "submitted_by_name", "submitted_at", "votes",
        ]
        read_only_fields = ["submitted_at"]

    def get_voters(self, obj):
        """Ovoz bera oladiganlar ismi — hech kim bo'lmasa admin ogohlantiriladi."""
        if obj.responsible_user_id:
            return [obj.responsible_user.full_name]
        heads = getattr(obj.department, "head_roles", None)
        if heads is None:
            return []
        return sorted({role.user.full_name for role in heads if role.user.is_active})

    def get_votes(self, obj):
        return VoteReadSerializer(obj.votes.all(), many=True).data

    def validate(self, attrs):
        campaign = attrs.get("campaign", getattr(self.instance, "campaign", None))
        department = attrs.get("department", getattr(self.instance, "department", None))
        direction = attrs.get("direction", getattr(self.instance, "direction", None))
        if campaign and direction not in campaign.directions:
            raise serializers.ValidationError({"detail": "Bu davrda bunday yo'nalish baholanmaydi"})
        duplicates = Evaluator.objects.filter(campaign=campaign, department=department, direction=direction)
        if self.instance:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise serializers.ValidationError(
                {"detail": "Bu bo'lim shu yo'nalishda allaqachon baholovchi sifatida qo'shilgan"}
            )
        return attrs


class VoteReadSerializer(serializers.Serializer):
    place = serializers.IntegerField()
    points = serializers.IntegerField()
    candidate = serializers.IntegerField(source="candidate_id")
    candidate_name = serializers.CharField(source="candidate.full_name")


# ── Nomzodlar ────────────────────────────────────────────────────────────────

class EvaluationCandidateSerializer(serializers.ModelSerializer):
    direction_display = serializers.CharField(source="get_direction_display", read_only=True)
    votes_count = serializers.IntegerField(read_only=True, default=0)
    has_account = serializers.SerializerMethodField()

    class Meta:
        model = EvaluationCandidate
        fields = [
            "id", "campaign", "direction", "direction_display", "full_name", "unit_name", "position",
            "has_account", "votes_count",
        ]

    def get_has_account(self, obj):
        """Tizimdagi hisob yoki bo'lim bilan bog'langan."""
        return obj.user_id is not None or obj.department_id is not None

    def validate(self, attrs):
        campaign = attrs.get("campaign", getattr(self.instance, "campaign", None))
        direction = attrs.get("direction", getattr(self.instance, "direction", None))
        if campaign and direction not in campaign.directions:
            raise serializers.ValidationError({"detail": "Bu davrda bunday yo'nalish baholanmaydi"})
        if direction == Direction.DEPARTMENT:
            raise serializers.ValidationError({"detail": "Bo'limlar tizimdan olinadi — \"Tizimdan yangilash\""})
        return attrs

    def validate_full_name(self, value):
        value = " ".join(value.split())
        if len(value) < 3:
            raise serializers.ValidationError("F.I.Sh. juda qisqa")
        return value


# ── Mening baholashlarim (ovoz beruvchi) ─────────────────────────────────────

class MyEvaluatorSerializer(serializers.ModelSerializer):
    campaign = CampaignShortSerializer(read_only=True)
    department_name = serializers.CharField(source="department.name", read_only=True)
    direction_display = serializers.CharField(source="get_direction_display", read_only=True)
    is_submitted = serializers.BooleanField(read_only=True)
    votes = VoteReadSerializer(many=True, read_only=True)

    class Meta:
        model = Evaluator
        fields = [
            "id", "campaign", "department_name", "direction", "direction_display", "criteria",
            "is_submitted", "submitted_at", "votes",
        ]


class VoteInputSerializer(serializers.Serializer):
    place = serializers.ChoiceField(choices=list(PLACE_POINTS))
    candidate = serializers.PrimaryKeyRelatedField(queryset=EvaluationCandidate.objects.all())


class SubmitVotesSerializer(serializers.Serializer):
    """Uchala o'rin ham to'ldirilishi shart, bitta nomzod bir marta."""
    votes = VoteInputSerializer(many=True)

    def validate(self, attrs):
        evaluator = self.context["evaluator"]
        user = self.context["request"].user
        campaign = evaluator.campaign

        if campaign.status != campaign.Status.OPEN:
            raise serializers.ValidationError({"detail": "Ovoz berish yopiq"})
        if campaign.deadline and timezone.localdate() > campaign.deadline:
            raise serializers.ValidationError({"detail": "Ovoz berish muddati tugagan"})

        votes = attrs["votes"]
        places = sorted(v["place"] for v in votes)
        if places != sorted(PLACE_POINTS):
            raise serializers.ValidationError({"detail": "1, 2 va 3-o'rinlarning har biriga bittadan nomzod tanlang"})
        chosen = [v["candidate"] for v in votes]
        if len({c.id for c in chosen}) != len(chosen):
            raise serializers.ValidationError({"detail": "Bitta nomzodni bir nechta o'ringa qo'yib bo'lmaydi"})
        if any(c.campaign_id != campaign.id or c.direction != evaluator.direction for c in chosen):
            raise serializers.ValidationError(
                {"detail": f"Nomzod \"{evaluator.get_direction_display()}\" ro'yxatida yo'q"}
            )
        if any(c.user_id == user.id for c in chosen):
            raise serializers.ValidationError({"detail": "O'zingizga ovoz bera olmaysiz"})
        if any(c.department_id and c.department_id == evaluator.department_id for c in chosen):
            raise serializers.ValidationError({"detail": "O'z bo'limingizga ovoz bera olmaysiz"})
        return attrs

    def save(self, **kwargs):
        evaluator = self.context["evaluator"]
        services.submit_votes(evaluator, self.context["request"].user, self.validated_data["votes"])
        return evaluator
