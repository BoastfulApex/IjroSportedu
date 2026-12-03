from django.contrib import admin

from .models import EvaluationCampaign, EvaluationCandidate, Evaluator, EvaluationVote


class EvaluatorInline(admin.TabularInline):
    model = Evaluator
    extra = 0
    fields = ["department", "direction", "responsible_user", "submitted_at"]
    readonly_fields = ["submitted_at"]


@admin.register(EvaluationCampaign)
class EvaluationCampaignAdmin(admin.ModelAdmin):
    list_display = ["name", "year", "status", "deadline", "results_public"]
    list_filter = ["status", "year"]
    inlines = [EvaluatorInline]


@admin.register(EvaluationVote)
class EvaluationVoteAdmin(admin.ModelAdmin):
    list_display = ["evaluator", "place", "points", "candidate"]
    list_filter = ["evaluator__campaign", "evaluator__direction"]


@admin.register(EvaluationCandidate)
class EvaluationCandidateAdmin(admin.ModelAdmin):
    list_display = ["full_name", "unit_name", "position", "direction", "campaign"]
    list_filter = ["campaign", "direction"]
    search_fields = ["full_name", "unit_name"]
