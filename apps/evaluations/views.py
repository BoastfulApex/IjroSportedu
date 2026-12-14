from django.db.models import Count, Exists, OuterRef, Prefetch, ProtectedError, Q
from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import SAFE_METHODS, IsAuthenticated
from rest_framework.response import Response

from apps.accounts.models import UserRoleAssignment
from apps.core.uploads import validate_upload

from . import candidates as candidate_import
from . import services
from .models import EvaluationCampaign, EvaluationCandidate, EvaluationVote, Nomination, NominationVoter
from .serializers import (
    AddVotersSerializer,
    EvaluationCampaignSerializer,
    EvaluationCandidateSerializer,
    MyNominationSerializer,
    NominationSerializer,
    NominationVoterSerializer,
    PlatformCandidatesSerializer,
    SubmitVotesSerializer,
)


def can_manage(user):
    return user.is_super_admin()


def can_view_results(user):
    """Barcha davrlar va natijalar: super admin va rektor. Nomzod/ovoz beruvchi ro'yxatlari — faqat super admin."""
    return user.is_super_admin() or user.is_institute_leader()


class ManageOnlyWriteMixin:
    """O'qish — get_queryset bo'yicha, yozish — faqat super admin."""
    write_actions_open = ()

    def check_permissions(self, request):
        super().check_permissions(request)
        if (request.method not in SAFE_METHODS and self.action not in self.write_actions_open
                and not can_manage(request.user)):
            raise PermissionDenied("Ruxsat yo'q")


class EvaluationCampaignViewSet(ManageOnlyWriteMixin, viewsets.ModelViewSet):
    """Baholash davrlari. Boshqarish — super admin; ko'rish — super admin, rektor,
    natijalar ochiq bo'lsa yoki ochiq davrda ovoz beruvchi bo'lsa — o'sha foydalanuvchi."""
    permission_classes = [IsAuthenticated]
    serializer_class = EvaluationCampaignSerializer
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        qs = EvaluationCampaign.objects.select_related("created_by").annotate(
            nominations_count=Count("nominations", distinct=True),
            voters_count=Count("nominations__voters", distinct=True),
            submitted_count=Count(
                "nominations__voters", filter=Q(nominations__voters__submitted_at__isnull=False), distinct=True,
            ),
        )
        if can_view_results(user):
            return qs
        my_campaigns = NominationVoter.objects.filter(NominationVoter.voter_filter(user)).values(
            "nomination__campaign_id",
        )
        return qs.filter(
            Q(results_public=True) | Q(status=EvaluationCampaign.Status.OPEN, id__in=my_campaigns)
        )

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=False, methods=["get"])
    def options(self, request):
        """Tanlash uchun: bo'limlar, kafedralar, filiallar va rahbariyat nomzodlari."""
        if not can_manage(request.user):
            raise PermissionDenied("Ruxsat yo'q")
        return Response({**candidate_import.platform_options(), "leaders": services.leader_options()})


class NominationViewSet(ManageOnlyWriteMixin, viewsets.ModelViewSet):
    """Davr nominatsiyalari. Boshqarish — super admin; ko'rish — davrni ko'ra oladiganlar."""
    permission_classes = [IsAuthenticated]
    serializer_class = NominationSerializer
    pagination_class = None
    filterset_fields = ["campaign"]

    def get_queryset(self):
        user = self.request.user
        qs = Nomination.objects.select_related("campaign").annotate(
            candidates_count=Count("candidates", distinct=True),
            voters_count=Count("voters", distinct=True),
            leaders_count=Count("voters", filter=Q(voters__is_leader=True), distinct=True),
            submitted_count=Count("voters", filter=Q(voters__submitted_at__isnull=False), distinct=True),
        )
        if can_view_results(user):
            return qs
        return qs.filter(campaign__results_public=True)

    def perform_destroy(self, instance):
        if EvaluationVote.objects.filter(voter__nomination=instance).exists():
            raise ValidationError({"detail": "Bu nominatsiyada ovoz berilgan — o'chirib bo'lmaydi"})
        instance.delete()

    @action(detail=True, methods=["get"])
    def results(self, request, pk=None):
        nomination = self.get_object()
        if not (can_view_results(request.user) or nomination.campaign.results_public):
            raise PermissionDenied("Ruxsat yo'q")
        # Kim kimga ovoz bergani — faqat super admin; rektor va boshqalar faqat ballarni ko'radi
        return Response(services.results(nomination, with_votes=can_manage(request.user)))


class NominationVoterViewSet(ManageOnlyWriteMixin, viewsets.ModelViewSet):
    """Ovoz beruvchilar. Boshqarish va ko'rish — faqat super admin.
    `my` va `submit` — ovoz beruvchining o'zi."""
    permission_classes = [IsAuthenticated]
    serializer_class = NominationVoterSerializer
    pagination_class = None
    filterset_fields = ["nomination"]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    write_actions_open = ("submit",)

    def get_queryset(self):
        user = self.request.user
        active_roles = UserRoleAssignment.objects.filter(is_active=True).select_related(
            "department", "chair",
        ).order_by("-is_head", "id")
        qs = NominationVoter.objects.select_related(
            "nomination__campaign", "user", "department", "chair", "submitted_by",
        ).prefetch_related(
            Prefetch("user__role_assignments", queryset=active_roles, to_attr="active_roles"),
            Prefetch("votes", queryset=EvaluationVote.objects.select_related("candidate")),
        )
        if self.action in ("my", "submit"):
            return qs.filter(
                NominationVoter.voter_filter(user), nomination__campaign__status=EvaluationCampaign.Status.OPEN,
            )
        if can_manage(user):
            return qs
        return qs.none()

    def create(self, request, *args, **kwargs):
        serializer = AddVotersSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(serializer.save(), status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        """Mezon, mas'ul shaxs (bo'lim/kafedra uchun) va rahbariyat belgisi; ballar kerak bo'lsa qayta hisoblanadi."""
        kwargs["partial"] = True
        super().update(request, *args, **kwargs)
        return Response(self.get_serializer(self.get_object()).data)

    def perform_destroy(self, instance):
        if instance.votes.exists():
            raise ValidationError({"detail": "Bu ovoz beruvchi ovoz bergan — olib tashlab bo'lmaydi"})
        instance.delete()

    @action(detail=False, methods=["post"], url_path="import-criteria", parser_classes=[MultiPartParser, FormParser])
    def import_criteria(self, request):
        """Excel: "Bo'lim / Kafedra" | "Mezon". Nominatsiyada yo'q bo'lim/kafedra — ovoz beruvchi qilib qo'shiladi."""
        nomination = get_object_or_404(Nomination, pk=request.data.get("nomination") or 0)
        file = request.FILES.get("file")
        if not file:
            return Response({"detail": "Fayl talab qilinadi"}, status=status.HTTP_400_BAD_REQUEST)
        if not file.name.lower().endswith(".xlsx"):
            return Response({"detail": "Faqat .xlsx fayl qabul qilinadi (Excel'da \"Saqlash\" → .xlsx)"},
                            status=status.HTTP_400_BAD_REQUEST)
        error = validate_upload(file, kind="excel")
        if error:
            return Response({"detail": error}, status=status.HTTP_400_BAD_REQUEST)
        try:
            rows = candidate_import.parse_criteria_rows(candidate_import.read_excel(file))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:  # noqa: BLE001 — buzilgan fayl openpyxl'da turli xato beradi
            return Response({"detail": "Faylni o'qib bo'lmadi — Excel (.xlsx) ekanini tekshiring"},
                            status=status.HTTP_400_BAD_REQUEST)
        if not rows:
            return Response({"detail": "Faylda mezon topilmadi. Ustunlar: \"Bo'lim / Kafedra\" va \"Mezon\""},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(services.import_criteria(nomination, rows))

    @action(detail=False, methods=["get"])
    def my(self, request):
        """Ochiq davrdagi byulletenlarim (eslatma oynasi va baholash sahifasi uchun)."""
        return Response(MyNominationSerializer(self.get_queryset(), many=True, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        voter = get_object_or_404(self.get_queryset(), pk=pk)
        serializer = SubmitVotesSerializer(data=request.data, context={"request": request, "voter": voter})
        serializer.is_valid(raise_exception=True)
        serializer.save()
        voter = get_object_or_404(self.get_queryset(), pk=pk)
        return Response(MyNominationSerializer(voter, context={"request": request}).data)


class EvaluationCandidateViewSet(ManageOnlyWriteMixin, viewsets.ModelViewSet):
    """Nominatsiya nomzodlari. Boshqarish (qo'lda, Excel, platformadan) — super admin;
    ko'rish — super admin va shu nominatsiyada ovoz beruvchilar (ochiq davrda)."""
    permission_classes = [IsAuthenticated]
    serializer_class = EvaluationCandidateSerializer
    pagination_class = None
    filterset_fields = ["nomination"]
    search_fields = ["full_name", "unit_name"]

    def get_queryset(self):
        user = self.request.user
        qs = EvaluationCandidate.objects.annotate(votes_count=Count("votes"))
        if can_manage(user):
            return qs
        voter_in = NominationVoter.objects.filter(NominationVoter.voter_filter(user), nomination=OuterRef("nomination"))
        return qs.filter(Exists(voter_in), nomination__campaign__status=EvaluationCampaign.Status.OPEN)

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError:
            raise ValidationError({"detail": "Bu nomzodga ovoz berilgan — o'chirib bo'lmaydi"})

    @action(detail=False, methods=["post"], url_path="import-excel", parser_classes=[MultiPartParser, FormParser])
    def import_excel(self, request):
        nomination = get_object_or_404(Nomination, pk=request.data.get("nomination") or 0)
        file = request.FILES.get("file")
        if not file:
            return Response({"detail": "Fayl talab qilinadi"}, status=status.HTTP_400_BAD_REQUEST)
        if not file.name.lower().endswith(".xlsx"):
            return Response({"detail": "Faqat .xlsx fayl qabul qilinadi (Excel'da \"Saqlash\" → .xlsx)"},
                            status=status.HTTP_400_BAD_REQUEST)
        error = validate_upload(file, kind="excel")
        if error:
            return Response({"detail": error}, status=status.HTTP_400_BAD_REQUEST)
        try:
            items = candidate_import.parse_rows(candidate_import.read_excel(file))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception:  # noqa: BLE001 — buzilgan fayl openpyxl'da turli xato beradi
            return Response({"detail": "Faylni o'qib bo'lmadi — Excel (.xlsx) ekanini tekshiring"},
                            status=status.HTTP_400_BAD_REQUEST)
        if not items:
            return Response({"detail": "Faylda nomzod topilmadi. Birinchi qatorda \"F.I.Sh.\" ustuni bo'lsin"},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(candidate_import.add_candidates(nomination, items))

    @action(detail=False, methods=["post"], url_path="import-platform")
    def import_platform(self, request):
        """Platformadan tanlash: bo'limlar, kafedralar, filiallar, xodimlar yoki bo'lim/kafedra xodimlari."""
        serializer = PlatformCandidatesSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        ids = {"departments": data["departments"], "chairs": data["chairs"]} if data["kind"] == "unit_staff" \
            else data["ids"]
        items = candidate_import.platform_candidates(data["kind"], ids)
        return Response(candidate_import.add_candidates(data["nomination"], items))

    @action(detail=False, methods=["post"])
    def clear(self, request):
        """Ovoz berilmagan nomzodlarni o'chiradi (ovoz berilganlari qoladi)."""
        nomination = get_object_or_404(Nomination, pk=request.data.get("nomination") or 0)
        deleted, _ = EvaluationCandidate.objects.filter(nomination=nomination, votes__isnull=True).delete()
        return Response({"deleted": deleted})
