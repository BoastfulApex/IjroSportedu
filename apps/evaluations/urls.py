from django.urls import include, path

from apps.core.routers import NumericIdRouter as DefaultRouter

from .views import EvaluationCampaignViewSet, EvaluationCandidateViewSet, NominationViewSet, NominationVoterViewSet

router = DefaultRouter()
router.register("campaigns", EvaluationCampaignViewSet, basename="evaluation-campaigns")
router.register("nominations", NominationViewSet, basename="evaluation-nominations")
router.register("voters", NominationVoterViewSet, basename="evaluation-voters")
router.register("candidates", EvaluationCandidateViewSet, basename="evaluation-candidates")

urlpatterns = [
    path("", include(router.urls)),
]
