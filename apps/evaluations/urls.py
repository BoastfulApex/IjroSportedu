from django.urls import include, path

from apps.core.routers import NumericIdRouter as DefaultRouter

from .views import EvaluationCampaignViewSet, EvaluationCandidateViewSet, EvaluatorViewSet

router = DefaultRouter()
router.register("campaigns", EvaluationCampaignViewSet, basename="evaluation-campaigns")
router.register("evaluators", EvaluatorViewSet, basename="evaluators")
router.register("candidates", EvaluationCandidateViewSet, basename="evaluation-candidates")

urlpatterns = [
    path("", include(router.urls)),
]
