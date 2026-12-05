from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from rest_framework.parsers import JSONParser, MultiPartParser, FormParser

from django.shortcuts import get_object_or_404
from django.utils import timezone
from apps.tasks.models import Task, TaskAssignee
from apps.accounts.permissions import CanCreateTask, CanCreateOrder, can_manage_order
from apps.core.audit import audit
from apps.accounts.models import UserRoleAssignment
from .models import Order, OrderItem, OrderItemApprover, OrderAttachment, OrderItemAcknowledgment
from .filters import filter_orders, prefix_counts
from .serializers import (
    OrderSerializer, OrderListSerializer,
    OrderItemSerializer, OrderItemCreateSerializer,
)


def can_view_all_orders(user):
    """Buyruqlar nazorati sahifasini ko'ra oladigan foydalanuvchi."""
    from django.db.models import Q
    return (
        user.is_super_admin() or
        user.is_task_controller() or
        user.is_scientific_council_secretary() or
        UserRoleAssignment.objects.filter(
            user=user, is_active=True,
        ).filter(
            Q(department__dept_type="ORDER_CONTROL") |
            Q(department__dept_type="TASK_CONTROL") |
            Q(can_create_tasks=True) |
            Q(department__can_create_tasks=True)
        ).exists()
    )


class OrderViewSet(viewsets.ModelViewSet):
    """
    Buyruqlar CRUD + band qo'shish/o'chirish + tasdiqlash.
    Tasdiqlash → IJRO bandlar uchun Task, KELISHISH bandlar uchun kelishuvchilar yaratiladi.
    """
    parser_classes = [JSONParser]

    def get_permissions(self):
        if self.action == "download_attachment":
            return [AllowAny()]
        if self.action in ["retrieve", "approve_item", "list", "number_prefixes"]:
            return [IsAuthenticated()]
        return [IsAuthenticated(), CanCreateOrder()]

    def destroy(self, request, *args, **kwargs):
        if not can_manage_order(request.user):
            return Response(
                {"detail": "Buyruqni faqat super admin yoki Buyruqlar bo'limi o'chira oladi"},
                status=403,
            )
        order = self.get_object()
        audit(
            "order_deleted", request,
            order_id=order.id, number=order.number, title=order.title,
            created_tasks=order.items.filter(task__isnull=False).count(),
        )
        order.delete_with_files()
        return Response(status=status.HTTP_204_NO_CONTENT)

    def perform_update(self, serializer):
        order = serializer.save()
        audit("order_updated", self.request, order_id=order.id, number=order.number)

    def get_queryset(self):
        qs = self._visible_orders()
        if self.action == "list":
            qs = filter_orders(qs, self.request.query_params)
        return qs

    @action(detail=False, methods=["get"], url_path="number-prefixes")
    def number_prefixes(self, request):
        """Raqam prefikslari (U, T, ...) va soni — prefiksdan boshqa filtrlar hisobga olinadi."""
        qs = filter_orders(
            self._visible_orders().prefetch_related(None),
            request.query_params,
            skip_prefix=True,
        )
        return Response(prefix_counts(qs))

    def _visible_orders(self):
        from django.db.models import Q
        qs = Order.objects.prefetch_related(
            "items__task__assignees__user",
            "items__task__assignees__department",
            "items__task__assignees__chair",
            "items__task__creating_department",
            "items__task__target_department",
            "items__approvers__user",
            "items__acknowledgments__user",
            "attachments__uploaded_by",
        ).select_related("created_by")
        user = self.request.user
        if not user.is_authenticated:
            return qs.none()
        if user.is_super_admin() or user.is_task_controller():
            return qs
        if user.is_institute_leader() or user.is_branch_leader():
            return qs
        if user.is_scientific_council_secretary():
            return qs.filter(
                Q(order_type=Order.OrderType.ILMIY_KENGASH) |
                Q(items__approvers__user=user)
            ).distinct()
        has_order_perm = UserRoleAssignment.objects.filter(
            user=user, is_active=True,
        ).filter(
            Q(department__dept_type="ORDER_CONTROL") |
            Q(department__dept_type="TASK_CONTROL") |
            Q(can_create_tasks=True) |
            Q(department__can_create_tasks=True)
        ).exists()
        if has_order_perm:
            return qs
        # Xodim: o'ziga biriktirilgan (mas'ul yoki task ijrochi) yoki kelishuvchi
        return qs.filter(
            Q(items__responsible=user) |
            Q(items__task__assignees__user=user) |
            Q(items__approvers__user=user)
        ).distinct()

    def get_serializer_class(self):
        if self.action == "list":
            return OrderListSerializer
        return OrderSerializer

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def retrieve(self, request, *args, **kwargs):
        """Buyruqni ochganda ijrochiga 'viewed_at' avtomatik belgilanadi."""
        instance = self.get_object()
        user = request.user
        now = timezone.now()
        # IJRO va MALUMOT bandlari uchun, task assignee bo'lsa
        for item in instance.items.filter(
            item_type__in=[OrderItem.ItemType.IJRO, OrderItem.ItemType.MALUMOT],
            task__isnull=False
        ):
            if item.task.assignees.filter(user=user).exists():
                OrderItemAcknowledgment.objects.update_or_create(
                    item=item, user=user,
                    defaults={"viewed_at": now},
                )
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    # ── Bandlar ────────────────────────────────────────────────────
    @action(detail=True, methods=["get", "post"], url_path="items")
    def items(self, request, pk=None):
        order = self.get_object()

        if request.method == "GET":
            return Response(OrderItemSerializer(order.items.all(), many=True).data)

        if not CanCreateOrder().has_permission(request, self):
            return Response({"detail": "Ruxsat yo'q"}, status=403)

        if order.is_confirmed:
            return Response({"detail": "Buyruq tasdiqlangan, band qo'shib bo'lmaydi"}, status=400)

        serializer = OrderItemCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = serializer.save(order=order)
        return Response(OrderItemSerializer(item).data, status=201)

    @action(detail=True, methods=["patch", "delete"], url_path=r"items/(?P<item_id>\d+)")
    def item_detail(self, request, pk=None, item_id=None):
        order = self.get_object()
        try:
            item = order.items.get(id=item_id)
        except OrderItem.DoesNotExist:
            return Response({"detail": "Band topilmadi"}, status=404)

        if order.is_confirmed:
            return Response({"detail": "Buyruq tasdiqlangan, o'zgartirish mumkin emas"}, status=400)

        if request.method == "DELETE":
            item.delete()
            return Response(status=204)

        serializer = OrderItemCreateSerializer(item, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        item = serializer.save()
        return Response(OrderItemSerializer(item).data)

    # ── Buyruq ilovalarini yuklash ─────────────────────────────────
    @action(detail=True, methods=["post"], url_path="upload-file",
            parser_classes=[MultiPartParser, FormParser])
    def upload_file(self, request, pk=None):
        order = self.get_object()
        file = request.FILES.get("file")
        if not file:
            return Response({"detail": "Fayl tanlanmagan"}, status=400)
        from apps.core.uploads import validate_upload
        error = validate_upload(file, kind="document")
        if error:
            return Response({"detail": error}, status=400)
        att = OrderAttachment.objects.create(
            order=order,
            file=file,
            original_name=file.name,
            uploaded_by=request.user,
        )
        from .serializers import OrderAttachmentSerializer
        return Response(
            OrderAttachmentSerializer(att, context={"request": request}).data,
            status=201,
        )

    @action(detail=True, methods=["delete"], url_path=r"attachments/(?P<att_id>\d+)")
    def delete_attachment(self, request, pk=None, att_id=None):
        order = self.get_object()
        try:
            att = order.attachments.get(id=att_id)
        except OrderAttachment.DoesNotExist:
            return Response({"detail": "Ilova topilmadi"}, status=404)
        att.file.delete(save=False)
        att.delete()
        return Response(status=204)

    @action(detail=True, methods=["get"], url_path=r"attachments/(?P<att_id>\d+)/download",
            authentication_classes=[], permission_classes=[AllowAny])
    def download_attachment(self, request, pk=None, att_id=None):
        import os
        from django.db.models import Q
        from rest_framework_simplejwt.authentication import JWTAuthentication
        from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
        from apps.core.files import file_response
        token = request.query_params.get("token")
        user = None
        if token:
            try:
                auth = JWTAuthentication()
                user = auth.get_user(auth.get_validated_token(token))
            except (InvalidToken, TokenError):
                pass
        if not user or not user.is_authenticated or not user.is_active:
            return Response({"detail": "Autentifikatsiya talab etiladi"}, status=401)

        # IDOR himoyasi: buyruqni ko'ra oladi YOKI shu buyruqqa bog'langan topshiriqni ko'ra oladi
        request.user = user
        visible = self.get_queryset().filter(pk=pk).exists()
        if not visible:
            from apps.tasks.views import TaskViewSet
            task_view = TaskViewSet(request=request, kwargs={}, format_kwarg=None, action="list")
            visible = task_view.get_queryset().filter(
                Q(order_item__order_id=pk) | Q(for_all_order_item__order_id=pk)
            ).exists()
        if not visible:
            return Response({"detail": "Topilmadi"}, status=404)

        att = OrderAttachment.objects.filter(order_id=pk, id=att_id).first()
        if not att or not att.file or not att.file.name or not att.file.storage.exists(att.file.name):
            return Response({"detail": "Fayl mavjud emas"}, status=404)
        return file_response(att.file.name, att.original_name or os.path.basename(att.file.name))

    # ── Excel dan bandlarni yuklash ────────────────────────────────
    @action(detail=True, methods=["post"], url_path="upload-excel",
            parser_classes=[MultiPartParser, FormParser])
    def upload_excel(self, request, pk=None):
        """
        Excel fayl formati (2 ustun):
        | Band raqami | Topshiriq mazmuni |
        |-------------|-------------------|
        | 1           | ...               |
        """
        order = self.get_object()
        if order.is_confirmed:
            return Response({"detail": "Buyruq tasdiqlangan, o'zgartirish mumkin emas"}, status=400)

        file = request.FILES.get("file")
        if not file:
            return Response({"detail": "Fayl yuborilmadi"}, status=400)

        from apps.core.uploads import validate_upload
        error = validate_upload(file, kind="excel")
        if error:
            return Response({"detail": error}, status=400)

        try:
            import openpyxl
            wb = openpyxl.load_workbook(file, read_only=True, data_only=True)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
        except Exception as e:
            return Response({"detail": f"Excel faylni o'qib bo'lmadi: {e}"}, status=400)

        data_rows = rows[1:] if len(rows) > 1 else rows

        items_data = []
        for row in data_rows:
            if not row or len(row) < 2:
                continue
            band_num = row[0]
            content  = row[1]
            if band_num is None or content is None:
                continue
            try:
                band_num = int(band_num)
            except (ValueError, TypeError):
                continue
            content = str(content).strip()
            if content:
                items_data.append({"band_number": band_num, "content": content})

        if not items_data:
            return Response({"detail": "Excel faylda ma'lumot topilmadi"}, status=400)

        # Topshiriqsiz bandlarni o'chir, yangilarini yoz
        order.items.filter(task__isnull=True).delete()

        created = []
        for item in items_data:
            obj, _ = OrderItem.objects.get_or_create(
                order=order,
                band_number=item["band_number"],
                defaults={"content": item["content"]},
            )
            created.append(obj)

        return Response(OrderItemSerializer(created, many=True).data)

    # ── Tasdiqlash — har bir band uchun Task yaratish ──────────────
    @action(detail=True, methods=["post"], url_path="confirm")
    def confirm(self, request, pk=None):
        """
        Body:
        {
          "items": [
            {
              "id": 1,
              "deadline": "2026-06-01T17:00",
              "priority": "HIGH",
              "target_organization": 3,
              "target_department": null,
              "assignees": [
                {"user": 5, "is_primary": true, "organization": 3, "department": 2}
              ]
            }
          ]
        }
        """
        order = self.get_object()
        if order.is_confirmed:
            return Response({"detail": "Buyruq allaqachon tasdiqlangan"}, status=400)

        items_payload = request.data.get("items", [])
        if not items_payload:
            return Response({"detail": "Bandlar ro'yxati bo'sh"}, status=400)

        from apps.organizations.models import Organization, Department
        from apps.accounts.models import UserRoleAssignment

        user = request.user
        if user.is_super_admin() or user.is_task_controller():
            creating_dept = None
        else:
            from django.db.models import Q
            assignment = UserRoleAssignment.objects.filter(
                user=user, is_active=True
            ).filter(
                Q(department__can_create_tasks=True) | Q(department__dept_type="TASK_CONTROL")
            ).select_related("department").first()
            creating_dept = assignment.department if assignment else None

        errors = []
        created_tasks = []

        from django.contrib.auth import get_user_model
        UserModel = get_user_model()

        for payload in items_payload:
            item_id = payload.get("id")
            try:
                item = order.items.get(id=item_id)
            except OrderItem.DoesNotExist:
                errors.append(f"Band #{item_id} topilmadi")
                continue

            # ── KELISHISH bandi (eski, orqaga moslik) ───────────────
            if item.item_type == OrderItem.ItemType.KELISHISH:
                if item.approvers.exists():
                    continue
                approvers_data = payload.get("approvers", [])
                for a in approvers_data:
                    uid = a.get("user")
                    if not uid:
                        continue
                    try:
                        approver_user = UserModel.objects.get(id=uid)
                    except UserModel.DoesNotExist:
                        continue
                    OrderItemApprover.objects.get_or_create(
                        item=item,
                        user=approver_user,
                        defaults={"added_by": user},
                    )
                created_tasks.append(f"kelishish-{item.id}")
                continue

            # ── IJRO va MALUMOT bandlari — task yaratiladi ───────────
            is_for_all = payload.get("is_for_all", False)

            # Allaqachon yaratilgan bo'lsa o'tkazib yuborish
            if is_for_all:
                if item.for_all_tasks.exists():
                    continue
            else:
                if item.task:
                    continue

            deadline_raw = payload.get("deadline")
            if deadline_raw:
                from django.utils.dateparse import parse_datetime
                from django.utils import timezone as tz
                deadline = parse_datetime(deadline_raw)
                if deadline and tz.is_naive(deadline):
                    deadline = tz.make_aware(deadline)
            else:
                deadline = None
            priority       = payload.get("priority", Task.Priority.MEDIUM)
            assignees_data = payload.get("assignees", [])

            task_type_map = {
                Order.OrderType.ILMIY_KENGASH: Task.TaskType.ILMIY_KENGASH,
            }
            task_type = task_type_map.get(order.order_type, Task.TaskType.REKTORAT)

            # ── HAMMA UCHUN: har bir ijrochi uchun alohida task ─────
            if is_for_all:
                item.is_for_all = True
                item.save(update_fields=["is_for_all"])
                for a in assignees_data:
                    uid = a.get("user")
                    if not uid:
                        continue
                    try:
                        assignee_user = UserModel.objects.get(id=uid)
                    except UserModel.DoesNotExist:
                        continue
                    org_id  = a.get("organization")
                    dept_id = a.get("department")
                    if not org_id:
                        continue
                    try:
                        a_org = Organization.objects.get(id=org_id)
                    except Organization.DoesNotExist:
                        continue
                    a_dept = None
                    if dept_id:
                        try:
                            a_dept = Department.objects.get(id=dept_id)
                        except Department.DoesNotExist:
                            pass
                    task = Task.objects.create(
                        title=f"Buyruq №{order.number} — {item.band_number}-band: {item.content[:100]}",
                        description=item.content,
                        priority=priority,
                        task_type=task_type,
                        creator=user,
                        creating_department=creating_dept,
                        target_organization=a_org,
                        target_department=a_dept,
                        deadline=deadline or item.deadline,
                        is_malumot=False,
                        for_all_order_item=item,
                    )
                    TaskAssignee.objects.create(
                        task=task,
                        user=assignee_user,
                        organization_id=org_id,
                        department_id=dept_id,
                        chair_id=a.get("chair"),
                        is_primary=True,
                        is_leader=a.get("is_leader", False),
                        assigned_by=user,
                    )
                    task.status = Task.Status.ASSIGNED
                    task.save(update_fields=["status"])
                    created_tasks.append(task.id)
                continue

            # ── ODDIY (IJRO / MALUMOT): bitta task ──────────────────
            target_org_id  = payload.get("target_organization")
            target_dept_id = payload.get("target_department")

            if not target_org_id:
                errors.append(f"Band #{item.band_number}: target_organization majburiy")
                continue

            try:
                target_org = Organization.objects.get(id=target_org_id)
            except Organization.DoesNotExist:
                errors.append(f"Band #{item.band_number}: tashkilot topilmadi")
                continue

            target_dept = None
            if target_dept_id:
                try:
                    target_dept = Department.objects.get(id=target_dept_id)
                except Department.DoesNotExist:
                    pass

            task = Task.objects.create(
                title=f"Buyruq №{order.number} — {item.band_number}-band: {item.content[:100]}",
                description=item.content,
                priority=priority,
                task_type=task_type,
                creator=user,
                creating_department=creating_dept,
                target_organization=target_org,
                target_department=target_dept,
                deadline=deadline or item.deadline,
                is_malumot=(item.item_type == OrderItem.ItemType.MALUMOT),
            )

            for a in assignees_data:
                uid = a.get("user")
                if not uid:
                    continue
                try:
                    assignee_user = UserModel.objects.get(id=uid)
                except UserModel.DoesNotExist:
                    continue
                is_primary = a.get("is_primary", False) if item.item_type != OrderItem.ItemType.MALUMOT else False
                TaskAssignee.objects.create(
                    task=task,
                    user=assignee_user,
                    organization_id=a.get("organization"),
                    department_id=a.get("department"),
                    chair_id=a.get("chair"),
                    is_primary=is_primary,
                    is_leader=a.get("is_leader", False),
                    assigned_by=user,
                )

            if task.assignees.exists():
                task.status = Task.Status.ASSIGNED
                task.save(update_fields=["status"])

            item.task = task
            item.save(update_fields=["task"])
            created_tasks.append(task.id)

        if not errors:
            order.is_confirmed = True
            order.save(update_fields=["is_confirmed"])

        return Response(
            {
                "detail": f"{len(created_tasks)} ta band bajarildi",
                "errors": errors,
                "order": OrderSerializer(order, context={"request": request}).data,
            }
        )

    # ── Barcha buyruq topshiriqlari — nazorat uchun ───────────────
    @action(detail=False, methods=["get"], url_path="all-tasks")
    def all_tasks(self, request):
        """Barcha buyruq bandlari nazorati — faqat ruxsat etilgan foydalanuvchilar uchun."""
        if not can_view_all_orders(request.user):
            return Response({"detail": "Ruxsat yo'q"}, status=403)

        items = OrderItem.objects.filter(
            task__isnull=False,
        ).select_related(
            "order", "task",
            "task__creating_department", "task__target_department",
        ).prefetch_related(
            "task__assignees__user",
            "task__assignees__department",
            "acknowledgments__user",
        ).order_by("-order__date", "band_number")

        from .serializers import OrderItemSerializer
        return Response(OrderItemSerializer(items, many=True, context={"request": request}).data)

    # ── Buyruq topshiriqlari umumiy statistikasi (majlislar kabi aniq) ────
    @action(detail=False, methods=["get"], url_path="aggregate-stats")
    def aggregate_stats(self, request):
        """Buyruq bandlaridan yaratilgan topshiriqlar bo'yicha aniq statistika.

        Mantiq (is_overdue fieldiga tayanmaydi — to'g'ridan DB fieldlari, majlislar bilan bir xil):
          - late_done : submitted_at > deadline  (kech topshirilgan, lekin bajarilgan)
          - overdue   : deadline < now AND status hali yakunlanmagan
          - in_progress = total - completed - overdue
        """
        if not can_view_all_orders(request.user):
            return Response({"detail": "Ruxsat yo'q"}, status=403)

        from django.db.models import Q, F
        from django.utils import timezone as tz

        now = tz.now()
        order_type = request.query_params.get("order_type")

        tasks = Task.objects.filter(
            Q(order_item__isnull=False) | Q(for_all_order_item__isnull=False)
        )
        if order_type:
            tasks = tasks.filter(
                Q(order_item__order__order_type=order_type) |
                Q(for_all_order_item__order__order_type=order_type)
            )
        tasks = tasks.distinct()

        done_statuses = ["APPROVED", "CLOSED"]
        total     = tasks.count()
        completed = tasks.filter(status__in=done_statuses).count()
        overdue   = tasks.filter(
            deadline__isnull=False,
            deadline__lt=now,
        ).exclude(status__in=done_statuses).count()
        in_progress = total - completed - overdue
        late_done = tasks.filter(
            submitted_at__isnull=False,
            deadline__isnull=False,
            submitted_at__gt=F("deadline"),
        ).count()

        return Response({
            "total":       total,
            "in_progress": in_progress,
            "completed":   completed,
            "overdue":     overdue,
            "late_done":   late_done,
        })

    # ── Mening buyruq topshiriqlarim ──────────────────────────────
    @action(detail=False, methods=["get"], url_path="my-tasks")
    def my_tasks(self, request):
        """Joriy foydalanuvchi ijrochi bo'lgan barcha buyruq bandlari."""
        from apps.tasks.models import Task
        user = request.user
        items = OrderItem.objects.filter(
            task__isnull=False,
            task__assignees__user=user,
        ).exclude(
            task__status=Task.Status.CLOSED,
        ).select_related(
            "order", "task",
        ).prefetch_related(
            "task__assignees__user",
            "task__assignees__department",
            "acknowledgments",
        ).distinct().order_by("-order__date", "band_number")
        from .serializers import OrderItemSerializer
        return Response(OrderItemSerializer(items, many=True, context={"request": request}).data)

    # ── Ijrochi "Qabul qilish" tugmasi ────────────────────────────
    @action(detail=True, methods=["post"], url_path=r"items/(?P<item_id>\d+)/accept")
    def accept_item(self, request, pk=None, item_id=None):
        order = self.get_object()
        try:
            item = order.items.get(id=item_id)
        except OrderItem.DoesNotExist:
            return Response({"detail": "Band topilmadi"}, status=404)

        if item.item_type != OrderItem.ItemType.IJRO:
            return Response({"detail": "Bu band ijro uchun emas"}, status=400)

        if not item.task or not item.task.assignees.filter(user=request.user).exists():
            return Response({"detail": "Siz bu bandning ijrochisi emassiz"}, status=403)

        now = timezone.now()
        ack, _ = OrderItemAcknowledgment.objects.get_or_create(
            item=item, user=request.user,
            defaults={"viewed_at": now},
        )
        if ack.accepted_at:
            return Response({"detail": "Allaqachon qabul qilgansiz"}, status=400)
        ack.accepted_at = now
        if not ack.viewed_at:
            ack.viewed_at = now
        ack.save(update_fields=["accepted_at", "viewed_at"])
        return Response(OrderItemSerializer(item, context={"request": request}).data)

    # ── Ma'lumot uchun qabul qilish (task CLOSED ga o'tadi) ─────────
    @action(detail=True, methods=["post"], url_path=r"items/(?P<item_id>\d+)/accept-malumot")
    def accept_malumot(self, request, pk=None, item_id=None):
        order = self.get_object()
        try:
            item = order.items.get(id=item_id)
        except OrderItem.DoesNotExist:
            return Response({"detail": "Band topilmadi"}, status=404)

        if item.item_type != OrderItem.ItemType.MALUMOT:
            return Response({"detail": "Bu band ma'lumot uchun emas"}, status=400)

        if not item.task or not item.task.assignees.filter(user=request.user).exists():
            return Response({"detail": "Siz bu bandning ijrochisi emassiz"}, status=403)

        if item.task.status == Task.Status.CLOSED:
            return Response({"detail": "Allaqachon yopilgan"}, status=400)

        now = timezone.now()
        OrderItemAcknowledgment.objects.update_or_create(
            item=item, user=request.user,
            defaults={"viewed_at": now, "accepted_at": now},
        )

        # Hamma ijrochi qabul qilgandagina task yopiladi
        assignee_ids = set(item.task.assignees.values_list("user_id", flat=True))
        accepted_ids = set(
            item.acknowledgments.filter(accepted_at__isnull=False).values_list("user_id", flat=True)
        )
        if assignee_ids and assignee_ids.issubset(accepted_ids):
            item.task.status = Task.Status.CLOSED
            item.task._actor = request.user
            item.task.save()

        return Response(OrderItemSerializer(item, context={"request": request}).data)

    # ── Kelishuvchi "Roziman" tugmasi ──────────────────────────────
    @action(detail=True, methods=["post"], url_path=r"items/(?P<item_id>\d+)/approve")
    def approve_item(self, request, pk=None, item_id=None):
        order = self.get_object()
        try:
            item = order.items.get(id=item_id)
        except OrderItem.DoesNotExist:
            return Response({"detail": "Band topilmadi"}, status=404)

        if item.item_type != OrderItem.ItemType.KELISHISH:
            return Response({"detail": "Bu band kelishish uchun emas"}, status=400)

        try:
            approver = item.approvers.get(user=request.user)
        except OrderItemApprover.DoesNotExist:
            return Response({"detail": "Siz kelishuvchilar ro'yxatida emassiz"}, status=403)

        if approver.has_approved:
            return Response({"detail": "Siz allaqachon rozilik bildingiz"}, status=400)

        approver.has_approved = True
        approver.approved_at  = timezone.now()
        approver.save(update_fields=["has_approved", "approved_at"])

        return Response(OrderItemSerializer(item, context={"request": request}).data)
