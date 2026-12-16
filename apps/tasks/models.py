from django.db import models, transaction
from django.conf import settings
from django.utils import timezone


class Task(models.Model):
    class Status(models.TextChoices):
        CREATED = "CREATED", "Yaratildi"
        ASSIGNED = "ASSIGNED", "Biriktirildi"
        ACCEPTED = "ACCEPTED", "Qabul qilindi"
        IN_PROGRESS = "IN_PROGRESS", "Jarayonda"
        SUBMITTED = "SUBMITTED", "Topshirildi"
        REVIEWING = "REVIEWING", "Tekshirilmoqda"
        APPROVED = "APPROVED", "Tasdiqlandi"
        RETURNED = "RETURNED", "Qaytarildi"
        CLOSED = "CLOSED", "Yopildi"

    class Priority(models.TextChoices):
        CRITICAL = "CRITICAL", "Kritik"
        HIGH = "HIGH", "Yuqori"
        MEDIUM = "MEDIUM", "O'rta"
        LOW = "LOW", "Past"

    class TaskType(models.TextChoices):
        REKTORAT      = "REKTORAT",      "Rektorat topshirig'i"
        FUNKSIONAL    = "FUNKSIONAL",    "Funksional topshiriq"
        QOSHIMCHA     = "QOSHIMCHA",     "Qo'shimcha topshiriq"
        ILMIY_KENGASH = "ILMIY_KENGASH", "Ilmiy kengash topshirig'i"

    VALID_TRANSITIONS = {
        # To'liq zanjir:
        # CREATED → ACCEPTED → IN_PROGRESS → SUBMITTED → APPROVED → CLOSED
        #                                 ↘ RETURNED ↙  (istalgan bosqichda)
        # SUBMITTED → APPROVED  : target bo'lim boshlig'i tasdiqlaydi
        # APPROVED  → CLOSED    : monitoring bo'lim qabul qilib yopadi
        # APPROVED  → RETURNED  : monitoring bo'lim rad etadi → ijrochiga qaytadi
        # SUBMITTED → RETURNED  : target bo'lim boshlig'i rad etadi → ijrochiga qaytadi
        # CREATED   → RETURNED  : ijrochi topshiriqni qabul qilmaydi
        Status.CREATED:     [Status.ACCEPTED, Status.RETURNED],
        Status.ACCEPTED:    [Status.IN_PROGRESS, Status.RETURNED],
        Status.IN_PROGRESS: [Status.SUBMITTED, Status.RETURNED],
        Status.SUBMITTED:   [Status.APPROVED, Status.RETURNED],
        Status.APPROVED:    [Status.CLOSED, Status.RETURNED],
        Status.RETURNED:    [Status.IN_PROGRESS],
        Status.CLOSED:      [],
        # Eski ma'lumotlar bilan orqaga moslik uchun:
        Status.ASSIGNED:    [Status.ACCEPTED, Status.RETURNED],
        Status.REVIEWING:   [Status.APPROVED, Status.RETURNED],
    }

    task_type = models.CharField(
        max_length=15,
        choices=TaskType.choices,
        default=TaskType.FUNKSIONAL,
        db_index=True,
    )

    title = models.CharField(max_length=500, db_index=True)
    description = models.TextField(blank=True)
    priority = models.CharField(
        max_length=10, choices=Priority.choices, default=Priority.MEDIUM, db_index=True
    )
    status = models.CharField(
        max_length=15, choices=Status.choices, default=Status.CREATED, db_index=True
    )
    creator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_tasks",
    )
    creating_department = models.ForeignKey(
        "organizations.Department",
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_tasks",
    )
    target_organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="received_tasks",
        db_index=True,
    )
    target_department = models.ForeignKey(
        "organizations.Department",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="received_tasks",
    )
    deadline = models.DateTimeField(null=True, blank=True, db_index=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    is_overdue = models.BooleanField(default=False, db_index=True)
    is_malumot = models.BooleanField(default=False, verbose_name="Ma'lumot uchun")
    for_all_order_item = models.ForeignKey(
        "orders.OrderItem",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="for_all_tasks",
        verbose_name="Hamma uchun bandi",
    )
    meeting = models.ForeignKey(
        "Meeting",
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name="tasks",
        verbose_name="Majlis",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Topshiriq"
        verbose_name_plural = "Topshiriqlar"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "priority"]),
            models.Index(fields=["deadline", "is_overdue"]),
            models.Index(fields=["target_organization", "status"]),
            models.Index(fields=["creating_department", "status"]),
        ]

    def __str__(self):
        return self.title

    def check_overdue(self):
        if not self.deadline:
            return False
        deadline = self.deadline
        if timezone.is_naive(deadline):
            deadline = timezone.make_aware(deadline)
        active_statuses = {
            self.Status.CREATED, self.Status.ASSIGNED,
            self.Status.ACCEPTED, self.Status.IN_PROGRESS,
        }
        submitted_statuses = {
            self.Status.SUBMITTED, self.Status.REVIEWING,
            self.Status.APPROVED, self.Status.RETURNED, self.Status.CLOSED,
        }
        if self.status in active_statuses:
            return timezone.now() > deadline
        if self.status in submitted_statuses and self.submitted_at:
            submitted_at = self.submitted_at
            if timezone.is_naive(submitted_at):
                submitted_at = timezone.make_aware(submitted_at)
            return submitted_at > deadline
        return False

    def can_transition_to(self, new_status):
        return new_status in self.VALID_TRANSITIONS.get(self.status, [])

    def open_primaries(self):
        """Topshiriq hali yopilmagan asosiy ijrochilar."""
        return TaskAssignee.objects.filter(task=self, is_primary=True, closed_at__isnull=True)

    @transaction.atomic
    def close_for(self, actor, user_ids=None):
        """Topshiriqni tanlangan asosiy ijrochilar uchun yopadi (user_ids=None — hammasi uchun).

        Yopilmagan asosiy ijrochi qolsa — topshiriq ular uchun IN_PROGRESS ga qaytadi va yangi
        hisobot kutiladi; hech kim qolmasa — topshiriq to'liq CLOSED bo'ladi.
        """
        closing = self.open_primaries()
        if user_ids is not None:
            closing = closing.filter(user_id__in=user_ids)
            names = [a.user.full_name for a in closing.select_related("user")]
            if names:
                TaskHistory.objects.create(
                    task=self, actor=actor, action="Ijrochi uchun yopildi", new_value=", ".join(names)[:500],
                )
        closing.update(closed_at=timezone.now(), closed_by=actor)
        # get_queryset() prefetch qilgan eski ro'yxat javobga tushmasin
        getattr(self, "_prefetched_objects_cache", {}).pop("assignees", None)

        if self.open_primaries().exists():
            self.status = self.Status.IN_PROGRESS
            self.submitted_at = None  # qolganlarning hisoboti hali topshirilmagan
        else:
            self.status = self.Status.CLOSED
        self._actor = actor
        self.save()


class TaskOrganizationTarget(models.Model):
    """
    Bir topshiriq bir nechta tashkilot/bo'lim/kafedraga biriktirilishi mumkin.
    Birinchi yozuv task.target_organization ga ham mos keladi (backward compat).
    """
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="org_targets")
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="task_org_targets",
    )
    department = models.ForeignKey(
        "organizations.Department",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="task_org_targets",
    )
    chair = models.ForeignKey(
        "organizations.Chair",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="task_org_targets",
    )

    class Meta:
        verbose_name = "Topshiriq manzili"
        verbose_name_plural = "Topshiriq manzillari"

    def __str__(self):
        parts = [self.organization.name]
        if self.department:
            parts.append(self.department.name)
        if self.chair:
            parts.append(self.chair.name)
        return f"{self.task.title} → {' / '.join(parts)}"


class TaskAssignee(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="assignees")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assigned_tasks",
    )
    # Qaysi tashkilot / bo'lim / kafedra nomidan biriktirildi (ko'rsatish uchun)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="task_assignees",
    )
    department = models.ForeignKey(
        "organizations.Department",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="task_assignees",
    )
    chair = models.ForeignKey(
        "organizations.Chair",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="task_assignees",
    )
    is_primary = models.BooleanField(default=False, verbose_name="Asosiy ijrochi")
    is_leader  = models.BooleanField(default=False, verbose_name="Rahbar mas'ul")
    assigned_at = models.DateTimeField(auto_now_add=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="task_assignments_given",
    )
    # Bir nechta asosiy ijrochi bo'lsa — topshiriq har biri uchun alohida yopiladi
    closed_at = models.DateTimeField(null=True, blank=True, verbose_name="Ijrochi uchun yopilgan vaqt")
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="+",
        verbose_name="Kim yopdi",
    )

    class Meta:
        verbose_name = "Ijrochi"
        verbose_name_plural = "Ijrochilar"
        unique_together = ["task", "user"]

    def __str__(self):
        return f"{self.task.title} → {self.user.full_name}"


class Meeting(models.Model):
    """Majlis (Rektorat yig'ilishi, Ilmiy kengash va h.k.) — topshiriqlar manbai."""

    class MeetingType(models.TextChoices):
        REKTORAT = "REKTORAT", "Rektorat"

    name         = models.CharField(max_length=300, verbose_name="Majlis nomi")
    meeting_type = models.CharField(max_length=20, choices=MeetingType.choices, verbose_name="Majlis turi")
    date         = models.DateField(verbose_name="Sana")
    created_by   = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL, null=True,
        related_name="created_meetings",
    )
    file         = models.FileField(
        upload_to="meetings/files/",
        blank=True, null=True,
        verbose_name="Umumiy fayl",
    )
    created_at   = models.DateTimeField(auto_now_add=True)
    is_confirmed = models.BooleanField(default=False, verbose_name="Topshiriqlar yaratilganmi")

    class Meta:
        verbose_name = "Majlis"
        verbose_name_plural = "Majlislar"
        ordering = ["-date", "-created_at"]

    def __str__(self):
        return f"{self.get_meeting_type_display()} — {self.name} ({self.date})"


class RecurringMeetingItem(models.Model):
    """Har bir majlisda takrorlanadigan doimiy band."""

    content      = models.TextField(verbose_name="Topshiriq mazmuni")
    meeting_type = models.CharField(
        max_length=20,
        choices=Meeting.MeetingType.choices,
        verbose_name="Majlis turi",
        db_index=True,
    )
    valid_year   = models.IntegerField(verbose_name="Amal qilish yili", db_index=True)
    created_by   = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL, null=True,
        related_name="created_recurring_items",
    )
    created_at   = models.DateTimeField(auto_now_add=True)
    is_active    = models.BooleanField(default=True, verbose_name="Faol", db_index=True)

    class Meta:
        verbose_name = "Doimiy band"
        verbose_name_plural = "Doimiy bandlar"
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.get_meeting_type_display()} ({self.valid_year}) — {self.content[:60]}"


class MeetingAgendaItem(models.Model):
    """Majlis kundaligidagi har bir band — Excel'dan yuklanadi."""

    meeting        = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="items")
    band_number    = models.PositiveIntegerField(verbose_name="Band raqami")
    content        = models.TextField(verbose_name="Topshiriq mazmuni")
    task           = models.OneToOneField(
        Task, on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="meeting_item",
        verbose_name="Yaratilgan topshiriq",
    )
    recurring_item = models.ForeignKey(
        RecurringMeetingItem,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="agenda_items",
        verbose_name="Doimiy band manbasi",
    )

    class Meta:
        verbose_name = "Majlis bandi"
        verbose_name_plural = "Majlis bandlari"
        ordering = ["band_number"]
        unique_together = [["meeting", "band_number"]]

    def __str__(self):
        return f"{self.meeting} — Band {self.band_number}"


def task_attachment_path(instance, filename):
    return f"task_attachments/{instance.task.id}/{filename}"


class TaskAttachment(models.Model):
    class AttachmentType(models.TextChoices):
        TASK_FILE   = "TASK_FILE",   "Topshiriq fayli"
        REPORT_FILE = "REPORT_FILE", "Hisobot fayli"

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=task_attachment_path)
    filename = models.CharField(max_length=255)
    file_size = models.PositiveIntegerField(default=0)
    attachment_type = models.CharField(
        max_length=15,
        choices=AttachmentType.choices,
        default=AttachmentType.TASK_FILE,
        db_index=True,
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name="uploaded_attachments",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Ilova"
        verbose_name_plural = "Ilovalar"

    def __str__(self):
        return self.filename


class TaskComment(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="task_comments",
    )
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_edited = models.BooleanField(default=False)

    class Meta:
        verbose_name = "Izoh"
        verbose_name_plural = "Izohlar"
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.author.full_name}: {self.content[:50]}"


class TaskHistory(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="history")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="task_actions",
    )
    action = models.CharField(max_length=100)
    field_name = models.CharField(max_length=100, blank=True)
    old_value = models.TextField(blank=True)
    new_value = models.TextField(blank=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Tarix"
        verbose_name_plural = "Tarixlar"
        ordering = ["-timestamp"]

    def __str__(self):
        return f"{self.task.title} — {self.action} ({self.timestamp})"
