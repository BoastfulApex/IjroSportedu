from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from . import services
from .models import MAX_PLACES, EvaluationCampaign, EvaluationCandidate, Nomination, NominationVoter


# ── Baholash davri ───────────────────────────────────────────────────────────

class EvaluationCampaignSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    created_by_name = serializers.CharField(source="created_by.full_name", read_only=True, default=None)
    nominations_count = serializers.IntegerField(read_only=True, default=0)
    voters_count = serializers.IntegerField(read_only=True, default=0)
    submitted_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = EvaluationCampaign
        fields = [
            "id", "name", "year", "status", "status_display", "deadline", "results_public",
            "created_by_name", "created_at", "updated_at",
            "nominations_count", "voters_count", "submitted_count",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def validate_name(self, value):
        value = " ".join(value.split())
        if len(value) < 3:
            raise serializers.ValidationError("Nomi juda qisqa")
        return value


class CampaignShortSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = EvaluationCampaign
        fields = ["id", "name", "year", "status", "status_display", "deadline"]


# ── Nominatsiyalar ───────────────────────────────────────────────────────────

class NominationSerializer(serializers.ModelSerializer):
    candidates_count = serializers.IntegerField(read_only=True, default=0)
    voters_count = serializers.IntegerField(read_only=True, default=0)
    leaders_count = serializers.IntegerField(read_only=True, default=0)
    submitted_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Nomination
        fields = [
            "id", "campaign", "name", "description", "order", "places", "points", "leader_points",
            "candidates_count", "voters_count", "leaders_count", "submitted_count", "created_at",
        ]
        read_only_fields = ["created_at"]

    def validate_name(self, value):
        value = " ".join(value.split())
        if len(value) < 2:
            raise serializers.ValidationError("Nominatsiya nomini kiriting")
        return value

    def validate(self, attrs):
        if self.instance and "campaign" in attrs and attrs["campaign"].id != self.instance.campaign_id:
            raise serializers.ValidationError({"detail": "Nominatsiyani boshqa davrga ko'chirib bo'lmaydi"})
        places = attrs.get("places", getattr(self.instance, "places", 3))
        if not 1 <= places <= MAX_PLACES:
            raise serializers.ValidationError({"places": f"O'rinlar soni 1–{MAX_PLACES} oralig'ida bo'lsin"})
        for field in ("points", "leader_points"):
            value = attrs.get(field, getattr(self.instance, field, None))
            if not (isinstance(value, list) and len(value) == places
                    and all(isinstance(p, int) and not isinstance(p, bool) and 0 <= p <= 1000 for p in value)):
                raise serializers.ValidationError({field: f"{places} ta o'rin uchun ball (0–1000) kiriting"})
        if self.instance and places != self.instance.places and self.instance.voters.filter(votes__isnull=False).exists():
            raise serializers.ValidationError({"places": "Ovoz berilgan — o'rinlar sonini o'zgartirib bo'lmaydi"})
        return attrs

    @transaction.atomic
    def update(self, instance, validated_data):
        points_changed = any(
            f in validated_data and validated_data[f] != getattr(instance, f) for f in ("points", "leader_points")
        )
        instance = super().update(instance, validated_data)
        if points_changed:
            services.recalc_points(instance)
        return instance


# ── Ovoz beruvchilar ─────────────────────────────────────────────────────────

class NominationVoterSerializer(serializers.ModelSerializer):
    """Ovoz beruvchi: bo'lim / kafedra (mas'ul shaxs yoki boshlig'i ovoz beradi) yoki shaxsan foydalanuvchi."""
    kind = serializers.SerializerMethodField()
    label = serializers.CharField(read_only=True)
    user_name = serializers.SerializerMethodField()
    position = serializers.SerializerMethodField()
    submitted_by_name = serializers.CharField(source="submitted_by.full_name", read_only=True, default="")
    is_submitted = serializers.BooleanField(read_only=True)

    class Meta:
        model = NominationVoter
        fields = ["id", "nomination", "kind", "department", "chair", "label", "user", "user_name", "position",
                  "criteria", "is_leader", "is_submitted", "submitted_at", "submitted_by_name"]
        read_only_fields = ["nomination", "department", "chair", "submitted_at"]

    def get_kind(self, obj):
        return "DEPARTMENT" if obj.department_id else "CHAIR" if obj.chair_id else "USER"

    def get_user_name(self, obj):
        return obj.user.full_name if obj.user_id else ""

    def get_position(self, obj):
        if not obj.user_id:
            return ""
        roles = getattr(obj.user, "active_roles", None)
        role = roles[0] if roles else None
        if role is None:
            return ""
        unit = role.chair or role.department
        title = role.custom_role_name or role.get_role_display()
        return f"{title}, {unit.name}" if unit else title

    def validate_criteria(self, value):
        return (value or "").strip()[:5000]

    def validate(self, attrs):
        instance = self.instance
        if instance and "user" in attrs:
            if not instance.is_unit:
                raise serializers.ValidationError({"detail": "Shaxsiy ovoz beruvchining foydalanuvchisini o'zgartirib bo'lmaydi"})
            if attrs["user"] is not None and not attrs["user"].is_active:
                raise serializers.ValidationError({"detail": "Foydalanuvchi faol emas"})
        return attrs

    def update(self, instance, validated_data):
        is_leader = validated_data.pop("is_leader", None)
        instance = super().update(instance, validated_data)
        if is_leader is not None:
            services.set_leader(instance, is_leader)
        return instance


class AddVotersSerializer(serializers.Serializer):
    """Ovoz beruvchilarni qo'shish: bo'lim / kafedralar (o'z nomidan) va/yoki shaxsan foydalanuvchilar."""
    nomination = serializers.PrimaryKeyRelatedField(queryset=Nomination.objects.all())
    users = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    departments = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    chairs = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    is_leader = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        if not (attrs["users"] or attrs["departments"] or attrs["chairs"]):
            raise serializers.ValidationError({"detail": "Foydalanuvchi yoki bo'lim/kafedrani tanlang"})
        if attrs["is_leader"] and (attrs["departments"] or attrs["chairs"]):
            raise serializers.ValidationError({"detail": "Rahbariyat faqat foydalanuvchi sifatida qo'shiladi"})
        return attrs

    def save(self, **kwargs):
        data = self.validated_data
        result = {"created": 0, "updated": 0, "skipped": 0}
        if data["departments"] or data["chairs"]:
            unit = services.add_unit_voters(data["nomination"], data["departments"], data["chairs"])
            for key in result:
                result[key] += unit[key]
        if data["users"]:
            users = list(services.active_users(data["users"]))
            if not users and not (data["departments"] or data["chairs"]):
                raise serializers.ValidationError({"detail": "Tanlanganlarda faol foydalanuvchi topilmadi"})
            personal = services.add_voters(data["nomination"], users, data["is_leader"])
            for key in result:
                result[key] += personal[key]
        return result


# ── Nomzodlar ────────────────────────────────────────────────────────────────

class EvaluationCandidateSerializer(serializers.ModelSerializer):
    source_display = serializers.CharField(source="get_source_display", read_only=True)
    votes_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = EvaluationCandidate
        fields = [
            "id", "nomination", "source", "source_display", "full_name", "unit_name", "position", "votes_count",
        ]
        read_only_fields = ["source"]

    def validate_full_name(self, value):
        value = " ".join(value.split())
        if len(value) < 2:
            raise serializers.ValidationError("Nomi juda qisqa")
        return value

    def validate(self, attrs):
        if self.instance and "nomination" in attrs and attrs["nomination"].id != self.instance.nomination_id:
            raise serializers.ValidationError({"detail": "Nomzodni boshqa nominatsiyaga ko'chirib bo'lmaydi"})
        return attrs


class PlatformCandidatesSerializer(serializers.Serializer):
    nomination = serializers.PrimaryKeyRelatedField(queryset=Nomination.objects.all())
    kind = serializers.ChoiceField(choices=["departments", "chairs", "branches", "users", "unit_staff"])
    ids = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    departments = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    chairs = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)

    def validate(self, attrs):
        if attrs["kind"] == "unit_staff":
            if not (attrs["departments"] or attrs["chairs"]):
                raise serializers.ValidationError({"detail": "Bo'lim yoki kafedrani tanlang"})
        elif not attrs["ids"]:
            raise serializers.ValidationError({"detail": "Hech narsa tanlanmagan"})
        return attrs


# ── Mening ovozlarim (ovoz beruvchi) ─────────────────────────────────────────

class VoteReadSerializer(serializers.Serializer):
    place = serializers.IntegerField()
    points = serializers.IntegerField()
    candidate = serializers.IntegerField(source="candidate_id")
    candidate_name = serializers.CharField(source="candidate.full_name")


class MyNominationSerializer(serializers.ModelSerializer):
    """Ovoz beruvchining byulleteni: nominatsiya, o'z ballari va nomzodlar."""
    campaign = CampaignShortSerializer(source="nomination.campaign", read_only=True)
    nomination_id = serializers.IntegerField(source="nomination.id", read_only=True)
    nomination_name = serializers.CharField(source="nomination.name", read_only=True)
    description = serializers.CharField(source="nomination.description", read_only=True)
    voter_label = serializers.SerializerMethodField()
    places = serializers.IntegerField(source="nomination.places", read_only=True)
    place_points = serializers.SerializerMethodField()
    is_submitted = serializers.BooleanField(read_only=True)
    votes = VoteReadSerializer(many=True, read_only=True)
    # O'zi va o'z bo'limi / kafedrasi — byulletenda ko'rsatilmaydi
    blocked_candidate_ids = serializers.SerializerMethodField()

    class Meta:
        model = NominationVoter
        fields = [
            "id", "campaign", "nomination_id", "nomination_name", "description", "voter_label", "criteria",
            "places", "place_points", "is_leader", "is_submitted", "submitted_at", "votes", "blocked_candidate_ids",
        ]

    def get_blocked_candidate_ids(self, obj):
        request = self.context.get("request")
        if request is None:
            return []
        return sorted(services.blocked_candidate_ids(obj, request.user))

    def get_voter_label(self, obj):
        """Bo'lim / kafedra nomidan bo'lsa — uning nomi, shaxsan bo'lsa — bo'sh."""
        return obj.label if obj.is_unit else ""

    def get_place_points(self, obj):
        n = obj.nomination
        return n.leader_points if obj.is_leader else n.points


class VoteInputSerializer(serializers.Serializer):
    place = serializers.IntegerField(min_value=1, max_value=MAX_PLACES)
    candidate = serializers.PrimaryKeyRelatedField(queryset=EvaluationCandidate.objects.all())


class SubmitVotesSerializer(serializers.Serializer):
    """Har o'ringa bittadan nomzod (nomzodlar kam bo'lsa — nechta bo'lsa shuncha), bitta nomzod bir marta."""
    votes = VoteInputSerializer(many=True)

    def validate(self, attrs):
        voter = self.context["voter"]
        user = self.context["request"].user
        nomination = voter.nomination
        campaign = nomination.campaign

        if not campaign.is_open:
            raise serializers.ValidationError({"detail": "Ovoz berish yopiq"})
        if campaign.deadline and timezone.localdate() > campaign.deadline:
            raise serializers.ValidationError({"detail": "Ovoz berish muddati tugagan"})

        votes = attrs["votes"]
        chosen = [v["candidate"] for v in votes]
        if any(c.nomination_id != nomination.id for c in chosen):
            raise serializers.ValidationError({"detail": f"Nomzod \"{nomination.name}\" ro'yxatida yo'q"})
        if len({c.id for c in chosen}) != len(chosen):
            raise serializers.ValidationError({"detail": "Bitta nomzodni bir nechta o'ringa qo'yib bo'lmaydi"})
        if any(c.user_id == user.id for c in chosen):
            raise serializers.ValidationError({"detail": "O'zingizga ovoz bera olmaysiz"})
        blocked = services.blocked_candidate_ids(voter, user)
        if any(c.id in blocked for c in chosen):
            raise serializers.ValidationError({"detail": "O'z bo'limingiz / kafedrangizga ovoz bera olmaysiz"})

        # Ovoz berish mumkin bo'lgan nomzodlar soni o'rinlardan kam bo'lsa — hammasi tanlanadi
        eligible = nomination.candidates.exclude(id__in=blocked).count()
        need = min(nomination.places, eligible)
        if need == 0:
            raise serializers.ValidationError({"detail": "Bu nominatsiyada siz ovoz bera oladigan nomzod yo'q"})
        places = sorted(v["place"] for v in votes)
        if places != list(range(1, need + 1)):
            raise serializers.ValidationError({"detail": f"1–{need}-o'rinlarning har biriga bittadan nomzod tanlang"})
        return attrs

    def save(self, **kwargs):
        voter = self.context["voter"]
        services.submit_votes(voter, self.context["request"].user, self.validated_data["votes"])
        return voter
