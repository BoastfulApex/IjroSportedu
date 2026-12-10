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
from .models import NOMINATIONS, SYSTEM_ONLY, EvaluationCampaign, EvaluationCandidate, Evaluator, EvaluationVote
from .serializers import (
    EvaluationCampaignSerializer,
    EvaluationCandidateSerializer,
    EvaluatorSerializer,
    MyEvaluatorSerializer,
    SubmitVotesSerializer,
)


def can_manage(user):
    return user.is_super_admin()


def can_view_all(user):
    """Barcha davrlar, jarayon va natijalar: super admin va rektor."""
    return user.is_super_admin() or user.is_institute_leader()


def _direction_param(request):
    direction = request.query_params.get("direction", Evaluator.Direction.STAFF)
    if direction not in Evaluator.Direction.values:
        raise ValidationError({"detail": "Yo'nalish noto'g'ri"})
    return direction


class EvaluationCampaignViewSet(viewsets.ModelViewSet):
    """Baholash davrlari. Boshqarish — super admin; ko'rish — super admin, rektor,
    natijalar ochiq bo'lsa — hamma."""
    permission_classes = [IsAuthenticated]
    serializer_class = EvaluationCampaignSerializer
    pagination_class = None

    def get_queryset(self):
        user = self.request.user
        leader_evaluators = Evaluator.objects.filter(kind=Evaluator.Kind.LEADER).select_related("responsible_user")
        not_employee = ~Q(evaluators__kind=Evaluator.Kind.EMPLOYEE)
        qs = EvaluationCampaign.objects.select_related("created_by").prefetch_related(
            Prefetch("evaluators", queryset=leader_evaluators, to_attr="leader_evaluators")
        ).annotate(
            # Xodimlarning nominatsiya byulletenlari alohida sanaladi (employees_voted)
            evaluators_count=Count("evaluators", filter=not_employee, distinct=True),
            submitted_count=Count(
                "evaluators", filter=not_employee & Q(evaluators__submitted_at__isnull=False), distinct=True
            ),
            employees_voted=Count(
                "evaluators__responsible_user",
                filter=Q(evaluators__kind=Evaluator.Kind.EMPLOYEE, evaluators__submitted_at__isnull=False),
                distinct=True,
            ),
        )
        if can_view_all(user):
            return qs
        # Ovoz beruvchiga nomzodlar ro'yxati kerak — o'zi qatnashayotgan ochiq davr
        return qs.filter(
            Q(results_public=True)
            | Q(status=EvaluationCampaign.Status.OPEN, evaluators__in=Evaluator.objects.filter(
                Evaluator.voter_filter(user)))
        ).distinct()

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.method not in SAFE_METHODS and not can_manage(request.user):
            raise PermissionDenied("Ruxsat yo'q")

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=False, methods=["get"], url_path="leader-options")
    def leader_options(self, request):
        """Rahbariyatga tanlash uchun: bo'limga biriktirilmagan foydalanuvchilar."""
        if not can_manage(request.user):
            raise PermissionDenied("Ruxsat yo'q")
        return Response(services.leader_options())

    @action(detail=True, methods=["get"])
    def results(self, request, pk=None):
        campaign = self.get_object()
        if not (can_view_all(request.user) or campaign.results_public):
            raise PermissionDenied("Ruxsat yo'q")
        return Response(services.results(campaign, _direction_param(request)))


class EvaluatorViewSet(viewsets.ModelViewSet):
    """Baholovchi bo'limlar va kafedralar. Boshqarish — super admin, jarayonni ko'rish — rektor ham.
    `my` va `submit` — ovoz beruvchi (bo'lim boshlig'i, kafedra mudiri, mas'ul shaxs, rahbariyat
    yoki nominatsiyada xodimning o'zi)."""
    permission_classes = [IsAuthenticated]
    serializer_class = EvaluatorSerializer
    pagination_class = None
    filterset_fields = ["campaign", "direction"]

    def get_queryset(self):
        user = self.request.user
        head_roles = UserRoleAssignment.objects.filter(is_active=True).filter(
            Q(role__in=[UserRoleAssignment.Role.DEPT_HEAD, UserRoleAssignment.Role.CHAIR_HEAD]) | Q(is_head=True)
        ).select_related("user")
        qs = Evaluator.objects.select_related(
            "campaign", "department", "chair", "responsible_user", "submitted_by"
        ).prefetch_related(
            Prefetch("department__role_assignments", queryset=head_roles, to_attr="head_roles"),
            Prefetch("chair__role_assignments", queryset=head_roles, to_attr="head_roles"),
            Prefetch("votes", queryset=EvaluationVote.objects.select_related("candidate")),
        )
        if self.action in ("my", "submit"):
            return qs.filter(Evaluator.voter_filter(user))
        if can_view_all(user):
            # Xodimlarning shaxsiy byulletenlari ro'yxatda ko'rsatilmaydi (yuzlab bo'ladi, ovoz siri)
            return qs.exclude(kind=Evaluator.Kind.EMPLOYEE)
        return qs.none()

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.method not in SAFE_METHODS and self.action != "submit" and not can_manage(request.user):
            raise PermissionDenied("Ruxsat yo'q")

    def perform_destroy(self, instance):
        if instance.is_leader or instance.is_employee:
            raise ValidationError({"detail": "Rahbariyat davr oynasida (\"Tahrirlash\") boshqariladi"})
        instance.delete()

    @action(detail=False, methods=["get"])
    def my(self, request):
        """Ochiq davrdagi baholashlarim (eslatma oynasi va baholash sahifasi uchun)."""
        services.ensure_employee_ballots(request.user)
        qs = self.get_queryset().filter(campaign__status=EvaluationCampaign.Status.OPEN)
        # Davrdan olib tashlangan yo'nalish byulletenlari ko'rsatilmaydi
        items = [e for e in qs if e.direction in e.campaign.directions]
        return Response(MyEvaluatorSerializer(items, many=True).data)

    @action(detail=False, methods=["post"], url_path="add-chairs")
    def add_chairs(self, request):
        """Barcha kafedralarni bitta mezon bilan baholovchi qilib qo'shish."""
        campaign = get_object_or_404(EvaluationCampaign, pk=request.data.get("campaign") or 0)
        direction = request.data.get("direction")
        criteria = str(request.data.get("criteria") or "").strip()
        if direction not in campaign.directions or direction in NOMINATIONS:
            raise ValidationError({"detail": "Yo'nalish noto'g'ri"})
        if not criteria:
            raise ValidationError({"detail": "Mezonni kiriting"})
        return Response(services.add_chair_evaluators(campaign, direction, criteria))

    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        evaluator = get_object_or_404(self.get_queryset(), pk=pk)
        serializer = SubmitVotesSerializer(
            data=request.data, context={"request": request, "evaluator": evaluator}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        evaluator = get_object_or_404(self.get_queryset(), pk=pk)
        return Response(MyEvaluatorSerializer(evaluator).data, status=status.HTTP_200_OK)


class EvaluationCandidateViewSet(viewsets.ModelViewSet):
    """Ovoz berish uchun nomzodlar ro'yxati (davr + yo'nalish).
    Boshqarish (qo'shish, Excel/tizimdan yuklash, o'chirish) — super admin;
    ko'rish — rektor va shu davr/yo'nalishda ovoz beruvchilar (ochiq davrda)."""
    permission_classes = [IsAuthenticated]
    serializer_class = EvaluationCandidateSerializer
    pagination_class = None
    filterset_fields = ["campaign", "direction"]
    search_fields = ["full_name", "unit_name"]

    def get_queryset(self):
        user = self.request.user
        qs = EvaluationCandidate.objects.annotate(votes_count=Count("votes"))
        if can_view_all(user):
            return qs
        voter_in = Evaluator.objects.filter(
            Evaluator.voter_filter(user), campaign=OuterRef("campaign"), direction=OuterRef("direction"),
        )
        return qs.filter(Exists(voter_in), campaign__status=EvaluationCampaign.Status.OPEN)

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.method not in SAFE_METHODS and not can_manage(request.user):
            raise PermissionDenied("Ruxsat yo'q")

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError:
            raise ValidationError({"detail": "Bu nomzodga ovoz berilgan — o'chirib bo'lmaydi"})

    def _target(self, request, require_active=True):
        """So'rovdagi davr va yo'nalish (yuklash uchun — davrda tanlangan yo'nalish bo'lishi shart)."""
        campaign = get_object_or_404(EvaluationCampaign, pk=request.data.get("campaign") or 0)
        direction = request.data.get("direction")
        if direction not in Evaluator.Direction.values:
            raise ValidationError({"detail": "Yo'nalish noto'g'ri"})
        if require_active and direction not in campaign.directions:
            raise ValidationError({"detail": "Bu davrda bunday yo'nalish baholanmaydi"})
        return campaign, direction

    @action(detail=False, methods=["post"], url_path="import-excel", parser_classes=[MultiPartParser, FormParser])
    def import_excel(self, request):
        campaign, direction = self._target(request)
        if direction in SYSTEM_ONLY:
            label = Evaluator.Direction(direction).label
            return Response({"detail": f"{label} tizimdan olinadi — \"Tizimdan yangilash\""},
                            status=status.HTTP_400_BAD_REQUEST)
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
        return Response(candidate_import.add_candidates(campaign, direction, items))

    @action(detail=False, methods=["post"], url_path="import-system")
    def import_system(self, request):
        campaign, direction = self._target(request)
        items = candidate_import.system_candidates(direction)
        result = candidate_import.add_candidates(campaign, direction, items)
        if direction in NOMINATIONS:
            # Jinsi aniqlanmaganlar — admin ularni qo'lda qo'shadi
            unknown = candidate_import.undetected_gender()
            result.update(unknown=len(unknown), unknown_names=unknown[:30])
        return Response(result)

    @action(detail=False, methods=["post"])
    def clear(self, request):
        """Ovoz berilmagan nomzodlarni o'chiradi (ovoz berilganlari qoladi)."""
        campaign, direction = self._target(request, require_active=False)
        qs = EvaluationCandidate.objects.filter(campaign=campaign, direction=direction, votes__isnull=True)
        deleted, _ = qs.delete()
        return Response({"deleted": deleted})
