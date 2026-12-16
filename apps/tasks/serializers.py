from rest_framework import serializers
from django.utils import timezone
from .models import Task, TaskOrganizationTarget, TaskAssignee, TaskAttachment, TaskComment, TaskHistory, Meeting, MeetingAgendaItem, RecurringMeetingItem
from apps.accounts.serializers import UserListSerializer
from apps.core.files import signed_file_url
from apps.core.html import clean_html


def build_order_info(obj, request):
    """Task ning order_item yoki for_all_order_item bandidan buyruq ma'lumotini yig'adi."""
    item = getattr(obj, "order_item", None) or obj.for_all_order_item
    if item is None:
        return None
    order = item.order
    attachments = []
    for att in order.attachments.all():
        original_name = att.original_name or att.file.name.split("/")[-1]
        file_url = signed_file_url(request, att.file, original_name)
        attachments.append({
            "id":            att.id,
            "original_name": original_name,
            "file_url":      file_url,
            "uploaded_at":   str(att.uploaded_at),
        })
    return {
        "order_id":           order.id,
        "order_number":       order.number,
        "order_title":        order.title,
        "order_date":         str(order.date),
        "order_type":         order.order_type,
        "order_type_display": order.get_order_type_display(),
        "band_number":        item.band_number,
        "band_content":       item.content,
        "item_type":          item.item_type,
        "item_type_display":  item.get_item_type_display(),
        "attachments":        attachments,
    }


class TaskAssigneeSerializer(serializers.ModelSerializer):
    user_email         = serializers.EmailField(source="user.email",      read_only=True)
    user_full_name     = serializers.CharField(source="user.full_name",   read_only=True)
    organization_name  = serializers.CharField(source="organization.name",read_only=True)
    department_name    = serializers.CharField(source="department.name",  read_only=True)
    chair_name         = serializers.CharField(source="chair.name",       read_only=True)
    position           = serializers.SerializerMethodField()

    class Meta:
        model = TaskAssignee
        fields = [
            "id", "user", "user_email", "user_full_name",
            "organization", "organization_name",
            "department", "department_name",
            "chair", "chair_name",
            "position",
            "is_primary", "is_leader", "assigned_at", "closed_at",
        ]
        read_only_fields = ["assigned_at", "closed_at"]

    def get_position(self, obj):
        """Bo'lim/kafedra bo'lmasa foydalanuvchining lavozimini qaytaradi."""
        if obj.department_id or obj.chair_id:
            return None
        role = (
            obj.user.role_assignments
            .filter(is_active=True)
            .order_by("-is_institute_leader", "-is_branch_leader", "-is_head")
            .first()
        )
        if not role:
            return None
        return role.custom_role_name or role.get_role_display()


class TaskAttachmentSerializer(serializers.ModelSerializer):
    uploaded_by_name  = serializers.CharField(source="uploaded_by.full_name", read_only=True)
    uploaded_by_email = serializers.EmailField(source="uploaded_by.email",    read_only=True)
    attachment_type_display = serializers.CharField(
        source="get_attachment_type_display", read_only=True
    )
    file_url = serializers.SerializerMethodField()

    class Meta:
        model = TaskAttachment
        fields = [
            "id", "file", "file_url", "filename", "file_size",
            "attachment_type", "attachment_type_display",
            "uploaded_by", "uploaded_by_name", "uploaded_by_email", "uploaded_at",
        ]
        read_only_fields = ["filename", "file_size", "uploaded_by", "uploaded_at"]

    def get_file_url(self, obj):
        return signed_file_url(self.context.get("request"), obj.file, obj.filename)


class TaskCommentSerializer(serializers.ModelSerializer):
    author_name = serializers.CharField(source="author.full_name", read_only=True)
    author_email = serializers.EmailField(source="author.email", read_only=True)

    class Meta:
        model = TaskComment
        fields = [
            "id", "author", "author_name", "author_email",
            "content", "created_at", "updated_at", "is_edited",
        ]
        read_only_fields = ["author", "created_at", "updated_at", "is_edited"]

    def validate_content(self, value):
        # Stored XSS himoyasi — faqat TipTap teglari qoladi (apps/core/html.py)
        return clean_html(value)


class TaskHistorySerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source="actor.full_name", read_only=True)

    class Meta:
        model = TaskHistory
        fields = [
            "id", "actor", "actor_name", "action",
            "field_name", "old_value", "new_value", "timestamp",
        ]


class TaskOrganizationTargetSerializer(serializers.ModelSerializer):
    organization_name  = serializers.CharField(source="organization.name",  read_only=True)
    organization_short = serializers.CharField(source="organization.short_name", read_only=True)
    department_name    = serializers.CharField(source="department.name",    read_only=True)
    chair_name         = serializers.CharField(source="chair.name",         read_only=True)

    class Meta:
        model = TaskOrganizationTarget
        fields = ["id", "organization", "organization_name", "organization_short",
                  "department", "department_name",
                  "chair", "chair_name"]


# ── Topshiriq yaratishda manzil inputi ──────────────────────────
class OrgTargetInputSerializer(serializers.Serializer):
    organization = serializers.IntegerField()
    department   = serializers.IntegerField(required=False, allow_null=True, default=None)
    chair        = serializers.IntegerField(required=False, allow_null=True, default=None)


class TaskListSerializer(serializers.ModelSerializer):
    creator_name = serializers.CharField(source="creator.full_name", read_only=True)
    target_organization_name = serializers.CharField(
        source="target_organization.name", read_only=True
    )
    target_department_name = serializers.CharField(
        source="target_department.name", read_only=True
    )
    creating_department_name = serializers.CharField(
        source="creating_department.name", read_only=True
    )
    assignees_count = serializers.SerializerMethodField()
    assignees = TaskAssigneeSerializer(many=True, read_only=True)
    priority_display  = serializers.CharField(source="get_priority_display",  read_only=True)
    status_display    = serializers.CharField(source="get_status_display",    read_only=True)
    task_type_display = serializers.CharField(source="get_task_type_display", read_only=True)
    # is_overdue — bazadagi qiymat emas, har safar real vaqtda hisoblanadi
    is_overdue   = serializers.SerializerMethodField()
    task_source  = serializers.SerializerMethodField()
    order_info   = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = [
            "id", "title", "priority", "priority_display", "status", "status_display",
            "task_type", "task_type_display",
            "creator", "creator_name", "creating_department", "creating_department_name",
            "target_organization", "target_organization_name",
            "target_department", "target_department_name",
            "deadline", "is_overdue", "created_at", "updated_at",
            "assignees_count", "assignees",
            "task_source", "order_info",
        ]

    def get_assignees_count(self, obj):
        return obj.assignees.count()

    def get_is_overdue(self, obj):
        return obj.check_overdue()

    def get_task_source(self, obj):
        if obj.meeting_id:
            return "MAJLIS"
        order_type = getattr(obj, "task_order_type", None)
        if order_type:
            return order_type
        if obj.for_all_order_item_id and obj.for_all_order_item_id:
            return obj.for_all_order_item.order.order_type
        return None

    def get_order_info(self, obj):
        return build_order_info(obj, self.context.get("request"))


class TaskDetailSerializer(serializers.ModelSerializer):
    assignees = TaskAssigneeSerializer(many=True, read_only=True)
    attachments = TaskAttachmentSerializer(many=True, read_only=True)
    org_targets = TaskOrganizationTargetSerializer(many=True, read_only=True)
    comments_count = serializers.SerializerMethodField()
    creator_name = serializers.CharField(source="creator.full_name", read_only=True)
    target_organization_name = serializers.CharField(
        source="target_organization.name", read_only=True
    )
    target_department_name = serializers.CharField(
        source="target_department.name", read_only=True
    )
    creating_department_name = serializers.CharField(
        source="creating_department.name", read_only=True
    )
    valid_transitions = serializers.SerializerMethodField()
    priority_display  = serializers.CharField(source="get_priority_display",  read_only=True)
    status_display    = serializers.CharField(source="get_status_display",    read_only=True)
    task_type_display = serializers.CharField(source="get_task_type_display", read_only=True)
    is_overdue        = serializers.SerializerMethodField()
    meeting_info      = serializers.SerializerMethodField()
    order_info        = serializers.SerializerMethodField()
    task_source       = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = [
            "id", "title", "description", "priority", "priority_display",
            "status", "status_display", "valid_transitions",
            "task_type", "task_type_display",
            "creator", "creator_name", "creating_department", "creating_department_name",
            "target_organization", "target_organization_name",
            "target_department", "target_department_name",
            "deadline", "is_overdue", "is_malumot", "created_at", "updated_at",
            "assignees", "attachments", "org_targets", "comments_count",
            "meeting_info", "order_info", "task_source",
        ]

    def get_task_source(self, obj):
        if obj.meeting_id:
            return "MAJLIS"
        item = getattr(obj, "order_item", None) or obj.for_all_order_item
        if item:
            return item.order.order_type
        return None

    def get_order_info(self, obj):
        return build_order_info(obj, self.context.get("request"))

    def get_meeting_info(self, obj):
        if not obj.meeting_id:
            return None
        m = obj.meeting
        request = self.context.get("request")
        file_url = signed_file_url(request, m.file)
        return {
            "id":         m.id,
            "name":       m.name,
            "date":       str(m.date),
            "type_label": m.get_meeting_type_display(),
            "file_url":   file_url,
        }

    def get_comments_count(self, obj):
        return obj.comments.count()

    def get_is_overdue(self, obj):
        return obj.check_overdue()

    def get_valid_transitions(self, obj):
        """Holat zanjiri bo'yicha mumkin bo'lgan va shu foydalanuvchiga ruxsat etilgan o'tishlar."""
        from .permissions import status_change_error

        transitions = Task.VALID_TRANSITIONS.get(obj.status, [])
        request = self.context.get("request")
        if request is None or not request.user.is_authenticated:
            return transitions
        return [s for s in transitions if status_change_error(request.user, obj, s) is None]



class TaskCreateSerializer(serializers.ModelSerializer):
    targets = OrgTargetInputSerializer(many=True, write_only=True)
    # Yaratish paytida bir nechta ijrochi — hammasi asosiy bo'lishi mumkin
    assignees = serializers.ListField(
        child=serializers.DictField(), required=False, write_only=True, default=list
    )
    deadline = serializers.DateTimeField(
        required=False,
        allow_null=True,
        input_formats=[
            "%Y-%m-%dT%H:%M",
            "%Y-%m-%dT%H:%M:%S",
            "iso-8601",
        ],
    )

    class Meta:
        model = Task
        fields = [
            "id",
            "title", "description", "priority", "task_type",
            "targets",   # ← bir nechta tashkilot manzillari
            "assignees", # ← yaratishda ijrochilar (hammasi asosiy bo'lishi mumkin)
            "deadline", "status",
        ]
        read_only_fields = ["id", "status"]

    def validate_targets(self, value):
        if not value:
            raise serializers.ValidationError("Kamida bitta tashkilot tanlang")
        return value

    def validate_deadline(self, value):
        if value is None:
            return value
        if timezone.is_naive(value):
            value = timezone.make_aware(value)
        if value < timezone.now():
            raise serializers.ValidationError("Muddat o'tgan vaqtga belgilanishi mumkin emas")
        return value


class TaskStatusUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Task.Status.choices)
    comment = serializers.CharField(required=False, allow_blank=True)
    # Faqat CLOSED uchun: topshiriq yopiladigan asosiy ijrochilar (user id). Berilmasa — hammasi
    assignees = serializers.ListField(child=serializers.IntegerField(), required=False, allow_empty=False)

    def validate(self, attrs):
        if "assignees" in attrs:
            if attrs["status"] != Task.Status.CLOSED:
                raise serializers.ValidationError({"detail": "Ijrochilar faqat yopishda tanlanadi"})
            open_ids = set(self.context["task"].open_primaries().values_list("user_id", flat=True))
            if not set(attrs["assignees"]) <= open_ids:
                raise serializers.ValidationError(
                    {"detail": "Tanlangan ijrochi asosiy emas yoki u uchun topshiriq allaqachon yopilgan"})
        return attrs

    def validate_status(self, value):
        task = self.context.get("task")
        if task and not task.can_transition_to(value):
            raise serializers.ValidationError(
                f"'{task.get_status_display()}' dan '{Task.Status(value).label}' ga o'tish mumkin emas"
            )
        return value


# ── Majlis serializers ──────────────────────────────────────────────────────

class RecurringMeetingItemSerializer(serializers.ModelSerializer):
    meeting_type_label = serializers.CharField(source="get_meeting_type_display", read_only=True)
    created_by_name    = serializers.CharField(source="created_by.full_name", read_only=True)

    class Meta:
        model  = RecurringMeetingItem
        fields = [
            "id", "content", "meeting_type", "meeting_type_label",
            "valid_year", "is_active", "created_by_name", "created_at",
        ]
        read_only_fields = ["created_by_name", "created_at"]


class MeetingAgendaItemSerializer(serializers.ModelSerializer):
    task_id           = serializers.IntegerField(source="task.id",       read_only=True)
    task_status       = serializers.CharField(source="task.status",      read_only=True)
    task_title        = serializers.CharField(source="task.title",       read_only=True)
    task_deadline     = serializers.DateTimeField(source="task.deadline", read_only=True)
    task_priority     = serializers.CharField(source="task.priority",    read_only=True)
    task_assignees    = serializers.SerializerMethodField()
    is_created        = serializers.SerializerMethodField()
    is_recurring      = serializers.SerializerMethodField()
    recurring_item_id = serializers.IntegerField(source="recurring_item.id", read_only=True)
    last_assignees    = serializers.SerializerMethodField()

    class Meta:
        model  = MeetingAgendaItem
        fields = [
            "id", "band_number", "content",
            "task_id", "task_title", "task_status", "task_deadline", "task_priority",
            "task_assignees", "is_created",
            "is_recurring", "recurring_item_id",
            "last_assignees",
        ]

    def get_is_created(self, obj):
        return obj.task_id is not None

    def get_is_recurring(self, obj):
        return obj.recurring_item_id is not None

    def get_task_assignees(self, obj):
        if not obj.task_id:
            return []
        return [
            {
                "user_id":    a.user_id,
                "full_name":  a.user.full_name,
                "is_primary": a.is_primary,
            }
            for a in obj.task.assignees.select_related("user").all()
        ]

    def get_last_assignees(self, obj):
        """Doimiy band uchun oldingi majlisda biriktirilgan ijrochilar."""
        if not obj.recurring_item_id:
            return []
        last_item = (
            MeetingAgendaItem.objects
            .filter(recurring_item_id=obj.recurring_item_id, task__isnull=False)
            .exclude(meeting_id=obj.meeting_id)
            .order_by("-id")
            .select_related("task")
            .first()
        )
        if not last_item:
            return []
        return [
            {
                "user_id":      a.user_id,
                "full_name":    a.user.full_name,
                "is_primary":   a.is_primary,
                "is_leader":    a.is_leader,
                "organization": a.organization_id,
                "department":   a.department_id,
            }
            for a in last_item.task.assignees.select_related("user").all()
        ]


class MeetingSerializer(serializers.ModelSerializer):
    items              = MeetingAgendaItemSerializer(many=True, read_only=True)
    created_by_name    = serializers.CharField(source="created_by.full_name", read_only=True)
    meeting_type_label = serializers.CharField(source="get_meeting_type_display", read_only=True)
    items_count        = serializers.IntegerField(source="items.count", read_only=True)
    created_count      = serializers.SerializerMethodField()
    file_url           = serializers.SerializerMethodField()

    class Meta:
        model  = Meeting
        fields = [
            "id", "name", "meeting_type", "meeting_type_label",
            "date", "is_confirmed",
            "created_by", "created_by_name",
            "created_at", "items_count", "created_count", "items",
            "file_url",
        ]
        read_only_fields = ["created_by", "is_confirmed", "created_at"]

    def get_file_url(self, obj):
        return signed_file_url(self.context.get("request"), obj.file)

    def get_created_count(self, obj):
        return obj.items.filter(task__isnull=False).count()


class MeetingListSerializer(serializers.ModelSerializer):
    """Ro'yxat uchun — items yuklamas"""
    created_by_name    = serializers.CharField(source="created_by.full_name", read_only=True)
    meeting_type_label = serializers.CharField(source="get_meeting_type_display", read_only=True)
    items_count        = serializers.IntegerField(source="items.count", read_only=True)
    created_count      = serializers.SerializerMethodField()
    file_url           = serializers.SerializerMethodField()

    class Meta:
        model  = Meeting
        fields = [
            "id", "name", "meeting_type", "meeting_type_label",
            "date", "is_confirmed",
            "created_by_name", "created_at", "items_count", "created_count",
            "file_url",
        ]

    def get_created_count(self, obj):
        return obj.items.filter(task__isnull=False).count()

    def get_file_url(self, obj):
        return signed_file_url(self.context.get("request"), obj.file)
