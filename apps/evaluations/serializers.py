from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from apps.organizations.models import Chair, Department

from . import candidates as candidate_import
from . import services
from .models import (
    NOMINATIONS, PLACE_POINTS, SYSTEM_ONLY, Direction, EvaluationCampaign, EvaluationCandidate, EvaluationVote,
    Evaluator,
)


# ── Baholash davri ───────────────────────────────────────────────────────────

class EvaluationCampaignSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    created_by_name = serializers.CharField(source="created_by.full_name", read_only=True, default=None)
    evaluators_count = serializers.IntegerField(read_only=True, default=0)
    submitted_count = serializers.IntegerField(read_only=True, default=0)
    # Rahbariyat: yozishda — foydalanuvchi id lari, o'qishda — leaders_info
    leaders = serializers.ListField(child=serializers.IntegerField(), write_only=True, required=False)
    leaders_info = serializers.SerializerMethodField()
    # Nominatsiyalar: ovoz bera oladigan xodimlar va ovoz berganlar soni
    employees_total = serializers.SerializerMethodField()
    employees_voted = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = EvaluationCampaign
        fields = [
            "id", "name", "year", "status", "status_display", "deadline", "directions", "results_public",
            "leaders", "leaders_info", "leader_points", "leader_criteria",
            "created_by_name", "created_at", "updated_at", "evaluators_count", "submitted_count",
            "employees_total", "employees_voted",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def get_leaders_info(self, obj):
        evaluators = getattr(obj, "leader_evaluators", None)
        if evaluators is None:
            evaluators = obj.evaluators.filter(kind=Evaluator.Kind.LEADER).select_related("responsible_user")
        users = {e.responsible_user_id: e.responsible_user for e in evaluators if e.responsible_user_id}
        return sorted(({"id": u.id, "full_name": u.full_name} for u in users.values()),
                      key=lambda x: x["full_name"])

    def get_employees_total(self, obj):
        if not services.nomination_directions(obj):
            return 0
        cache = self.context.setdefault("_employees_total", [])
        if not cache:
            cache.append(services.employees_count())
        return cache[0]

    def validate_leaders(self, value):
        value = list(dict.fromkeys(value))
        allowed = {o["id"] for o in services.leader_options()}
        if set(value) - allowed:
            raise serializers.ValidationError("Rahbariyatga faqat bo'limga biriktirilmagan foydalanuvchini tanlash mumkin")
        return value

    def validate_leader_points(self, value):
        if (not isinstance(value, list) or len(value) != 3
                or any(not isinstance(p, int) or isinstance(p, bool) or not 1 <= p <= 100 for p in value)):
            raise serializers.ValidationError("1, 2, 3-o'rin uchun 1–100 oralig'ida uchta ball kiriting")
        if not value[0] >= value[1] >= value[2]:
            raise serializers.ValidationError("Ballar 1-o'rindan 3-o'ringa kamayib borishi kerak")
        return value

    def validate_leader_criteria(self, value):
        if not isinstance(value, dict) or any(k not in Direction.values for k in value):
            raise serializers.ValidationError("Mezon noto'g'ri")
        return {k: str(v or "").strip() for k, v in value.items()}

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

        if self.instance:
            current = set(
                self.instance.evaluators.filter(kind=Evaluator.Kind.LEADER).values_list("responsible_user_id", flat=True)
            )
        else:
            current = set()
        leaders = set(attrs["leaders"]) if "leaders" in attrs else current
        if self.instance and current - leaders:
            voted = EvaluationVote.objects.filter(
                evaluator__campaign=self.instance, evaluator__kind=Evaluator.Kind.LEADER,
                evaluator__responsible_user__in=current - leaders,
            ).exists()
            if voted:
                raise serializers.ValidationError({"detail": "Ovoz bergan rahbarni olib tashlab bo'lmaydi"})
        if leaders:
            directions = attrs.get("directions", getattr(self.instance, "directions", None)) or []
            criteria = attrs.get("leader_criteria", getattr(self.instance, "leader_criteria", None)) or {}
            missing = [
                Direction(d).label for d in directions
                if d not in NOMINATIONS and not (criteria.get(d) or "").strip()
            ]
            if missing:
                raise serializers.ValidationError(
                    {"detail": f"Rahbariyat mezonini kiriting: {', '.join(missing)}"}
                )
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        leaders = validated_data.pop("leaders", [])
        campaign = super().create(validated_data)
        for direction in SYSTEM_ONLY:
            if direction in campaign.directions:
                candidate_import.sync_system(campaign, direction)
        services.sync_leaders(campaign, leaders)
        return campaign

    @transaction.atomic
    def update(self, instance, validated_data):
        leaders = validated_data.pop("leaders", None)
        old_directions = set(instance.directions)
        old_points = list(instance.leader_points)
        campaign = super().update(instance, validated_data)
        for direction in SYSTEM_ONLY:
            if direction not in old_directions and direction in campaign.directions:
                candidate_import.sync_system(campaign, direction)
        services.sync_leaders(campaign, leaders)
        if campaign.leader_points != old_points:
            services.recalc_leader_points(campaign)
        campaign.__dict__.pop("leader_evaluators", None)  # prefetch eskirdi — javobda qayta o'qiladi
        return campaign


class CampaignShortSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = EvaluationCampaign
        fields = ["id", "name", "year", "status", "status_display", "deadline", "directions"]


# ── Baholovchi bo'lim (super admin) ──────────────────────────────────────────

class EvaluatorSerializer(serializers.ModelSerializer):
    """Bo'lim yoki kafedra baholovchi. Rahbariyat davr oynasida boshqariladi, xodim byulletenlari
    (nominatsiya) avtomatik yaratiladi."""
    department = serializers.PrimaryKeyRelatedField(
        queryset=Department.objects.all(), required=False, allow_null=True
    )
    chair = serializers.PrimaryKeyRelatedField(queryset=Chair.objects.all(), required=False, allow_null=True)
    department_name = serializers.CharField(source="unit_label", read_only=True)
    is_leader = serializers.BooleanField(read_only=True)
    place_points = serializers.SerializerMethodField()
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
            "id", "campaign", "department", "chair", "kind", "department_name", "is_leader", "direction",
            "direction_display",
            "criteria", "responsible_user", "responsible_user_name", "voters", "place_points",
            "is_submitted", "submitted_by_name", "submitted_at", "votes",
        ]
        read_only_fields = ["submitted_at", "kind"]

    def get_place_points(self, obj):
        return [obj.place_points()[p] for p in sorted(PLACE_POINTS)]

    def get_voters(self, obj):
        """Ovoz bera oladiganlar ismi — hech kim bo'lmasa admin ogohlantiriladi."""
        if obj.responsible_user_id:
            return [obj.responsible_user.full_name]
        heads = getattr(obj.chair or obj.department, "head_roles", None)
        if heads is None:
            return []
        return sorted({role.user.full_name for role in heads if role.user.is_active})

    def get_votes(self, obj):
        return VoteReadSerializer(obj.votes.all(), many=True).data

    def validate_criteria(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Mezonni kiriting")
        return value

    def validate(self, attrs):
        if self.instance and (self.instance.is_leader or self.instance.is_employee):
            raise serializers.ValidationError({"detail": "Rahbariyat davr oynasida (\"Tahrirlash\") boshqariladi"})
        campaign = attrs.get("campaign", getattr(self.instance, "campaign", None))
        department = attrs.get("department", getattr(self.instance, "department", None))
        chair = attrs.get("chair", getattr(self.instance, "chair", None))
        direction = attrs.get("direction", getattr(self.instance, "direction", None))
        if campaign and direction not in campaign.directions:
            raise serializers.ValidationError({"detail": "Bu davrda bunday yo'nalish baholanmaydi"})
        if direction in NOMINATIONS:
            raise serializers.ValidationError(
                {"detail": "Nominatsiyada har bir xodim o'zi ovoz beradi — baholovchi qo'shilmaydi"}
            )
        if bool(department) == bool(chair):
            raise serializers.ValidationError({"detail": "Bo'lim yoki kafedradan bittasini tanlang"})
        unit = {"chair": chair} if chair else {"department": department}
        duplicates = Evaluator.objects.filter(campaign=campaign, direction=direction, **unit)
        if self.instance:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            unit_word = "kafedra" if chair else "bo'lim"
            raise serializers.ValidationError(
                {"detail": f"Bu {unit_word} shu yo'nalishda allaqachon baholovchi sifatida qo'shilgan"}
            )
        attrs["kind"] = Evaluator.Kind.CHAIR if chair else Evaluator.Kind.DEPARTMENT
        if "department" in attrs or "chair" in attrs or not self.instance:
            attrs["department"], attrs["chair"] = (None, chair) if chair else (department, None)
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
        if direction in SYSTEM_ONLY:
            raise serializers.ValidationError(
                {"detail": f"{Direction(direction).label} tizimdan olinadi — \"Tizimdan yangilash\""}
            )
        return attrs

    def validate_full_name(self, value):
        value = " ".join(value.split())
        if len(value) < 3:
            raise serializers.ValidationError("F.I.Sh. juda qisqa")
        return value


# ── Mening baholashlarim (ovoz beruvchi) ─────────────────────────────────────

class MyEvaluatorSerializer(serializers.ModelSerializer):
    campaign = CampaignShortSerializer(read_only=True)
    department_name = serializers.CharField(source="unit_label", read_only=True)
    is_leader = serializers.BooleanField(read_only=True)
    place_points = serializers.SerializerMethodField()
    direction_display = serializers.CharField(source="get_direction_display", read_only=True)
    is_submitted = serializers.BooleanField(read_only=True)
    votes = VoteReadSerializer(many=True, read_only=True)

    class Meta:
        model = Evaluator
        fields = [
            "id", "campaign", "kind", "department_name", "is_leader", "direction", "direction_display", "criteria",
            "place_points", "is_submitted", "submitted_at", "votes",
        ]

    def get_place_points(self, obj):
        return [obj.place_points()[p] for p in sorted(PLACE_POINTS)]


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
