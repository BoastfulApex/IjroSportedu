from django.contrib import admin

from .models import EvaluationCampaign, EvaluationCandidate, EvaluationVote, Nomination, NominationVoter


class NominationInline(admin.TabularInline):
    model = Nomination
    extra = 0
    fields = ["name", "order", "places", "points", "leader_points"]


@admin.register(EvaluationCampaign)
class EvaluationCampaignAdmin(admin.ModelAdmin):
    list_display = ["name", "year", "status", "deadline", "results_public"]
    list_filter = ["status", "year"]
    inlines = [NominationInline]


@admin.register(NominationVoter)
class NominationVoterAdmin(admin.ModelAdmin):
    list_display = ["__str__", "department", "chair", "user", "is_leader", "submitted_at"]
    list_filter = ["nomination__campaign", "nomination", "is_leader"]
    raw_id_fields = ["user", "submitted_by", "department", "chair"]


@admin.register(EvaluationVote)
class EvaluationVoteAdmin(admin.ModelAdmin):
    list_display = ["voter", "place", "points", "candidate"]
    list_filter = ["voter__nomination__campaign", "voter__nomination"]


@admin.register(EvaluationCandidate)
class EvaluationCandidateAdmin(admin.ModelAdmin):
    list_display = ["full_name", "unit_name", "position", "source", "nomination"]
    list_filter = ["nomination__campaign", "nomination", "source"]
    search_fields = ["full_name", "unit_name"]
