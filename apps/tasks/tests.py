from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User, UserRoleAssignment
from apps.organizations.models import Department, Organization
from apps.tasks.models import Meeting, MeetingAgendaItem, Task, TaskAssignee


class MultiplePrimaryAssigneesTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Institut", org_type="MAIN")
        admin = User.objects.create_user(email="sa@test.uz", password="Parol-12345", is_active=True)
        UserRoleAssignment.objects.create(user=admin, role=UserRoleAssignment.Role.SUPER_ADMIN)
        self.users = [
            User.objects.create_user(email=f"u{i}@test.uz", password="Parol-12345", is_active=True)
            for i in range(3)
        ]
        self.client = APIClient()
        self.client.force_authenticate(admin)

    def test_all_marked_assignees_stay_primary(self):
        resp = self.client.post("/api/tasks/", {
            "title": "Topshiriq", "description": "x", "priority": "MEDIUM", "task_type": "FUNKSIONAL",
            "targets": [{"organization": self.org.pk}],
            "assignees": [{"user": u.pk, "organization": self.org.pk, "is_primary": True} for u in self.users[:2]],
        }, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        primaries = TaskAssignee.objects.filter(task_id=resp.data["id"], is_primary=True)
        self.assertEqual(primaries.count(), 2)

        # Keyin qo'shilgan asosiy ijrochi avvalgilarini bekor qilmaydi
        resp = self.client.post(f"/api/tasks/{resp.data['id']}/assignees/", {
            "user": self.users[2].pk, "organization": self.org.pk, "is_primary": True,
        }, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(primaries.count(), 3)

    def test_meeting_confirm_keeps_all_primaries(self):
        meeting = Meeting.objects.create(name="Rektorat", meeting_type="REKTORAT", date="2026-12-14")
        item = MeetingAgendaItem.objects.create(meeting=meeting, band_number=1, content="Band")
        resp = self.client.post(f"/api/tasks/meetings/{meeting.pk}/confirm/", {"items": [{
            "id": item.pk, "target_organization": self.org.pk,
            "assignees": [
                {"user": self.users[0].pk, "is_primary": True},
                {"user": self.users[1].pk, "is_primary": True},
                {"user": self.users[1].pk, "is_primary": False},  # takror — e'tiborsiz
                {"user": self.users[2].pk, "is_primary": False},
            ],
        }]}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        item.refresh_from_db()
        rows = dict(TaskAssignee.objects.filter(task=item.task).values_list("user_id", "is_primary"))
        self.assertEqual(rows, {self.users[0].pk: True, self.users[1].pk: True, self.users[2].pk: False})

    def test_meeting_confirm_first_is_primary_when_none_marked(self):
        meeting = Meeting.objects.create(name="Rektorat", meeting_type="REKTORAT", date="2026-12-14")
        item = MeetingAgendaItem.objects.create(meeting=meeting, band_number=1, content="Band")
        self.client.post(f"/api/tasks/meetings/{meeting.pk}/confirm/", {"items": [{
            "id": item.pk, "target_organization": self.org.pk,
            "assignees": [{"user": u.pk} for u in self.users[:2]],
        }]}, format="json")
        item.refresh_from_db()
        primaries = list(TaskAssignee.objects.filter(task=item.task, is_primary=True).values_list("user_id", flat=True))
        self.assertEqual(primaries, [self.users[0].pk])


class StatusPermissionTests(TestCase):
    """Hisobotni topshirgan bo'lim uni o'zi tasdiqlab / yopib qo'ya olmaydi."""

    def setUp(self):
        Role = UserRoleAssignment.Role
        self.org = Organization.objects.create(name="Institut", org_type="MAIN")
        self.target = Department.objects.create(name="Ijrochi bo'lim", organization=self.org)
        self.monitor = Department.objects.create(name="Monitoring", organization=self.org, dept_type="TASK_CONTROL")

        def user(email, **role):
            u = User.objects.create_user(email=email, password="Parol-12345", is_active=True)
            UserRoleAssignment.objects.create(user=u, organization=self.org, **role)
            return u

        self.worker = user("w@test.uz", role=Role.EMPLOYEE, department=self.target)
        self.colleague = user("c@test.uz", role=Role.EMPLOYEE, department=self.target)
        self.head = user("h@test.uz", role=Role.DEPT_HEAD, department=self.target)
        self.monitor_user = user("m@test.uz", role=Role.EMPLOYEE, department=self.monitor)
        self.client = APIClient()

    def _task(self, primary):
        task = Task.objects.create(
            title="T", description="x", creator=self.monitor_user, creating_department=self.monitor,
            target_organization=self.org, target_department=self.target, status=Task.Status.SUBMITTED,
        )
        TaskAssignee.objects.create(task=task, user=primary, organization=self.org, is_primary=True)
        return task

    def _set(self, user, task, new_status):
        self.client.force_authenticate(user)
        return self.client.patch(f"/api/tasks/{task.pk}/status/", {"status": new_status}, format="json")

    def test_submitter_and_colleague_cannot_approve(self):
        task = self._task(self.worker)
        self.assertEqual(self._set(self.worker, task, "APPROVED").status_code, 403)
        self.assertEqual(self._set(self.colleague, task, "APPROVED").status_code, 403)
        self.client.force_authenticate(self.worker)
        self.assertEqual(self.client.get(f"/api/tasks/{task.pk}/").data["valid_transitions"], [])

    def test_head_approves_monitoring_closes(self):
        task = self._task(self.worker)
        self.assertEqual(self._set(self.head, task, "APPROVED").status_code, 200)
        self.assertEqual(self._set(self.worker, task, "CLOSED").status_code, 403)
        self.assertEqual(self._set(self.head, task, "CLOSED").status_code, 403)
        self.assertEqual(self._set(self.monitor_user, task, "CLOSED").status_code, 200)

    def test_head_as_submitter_needs_monitoring(self):
        task = self._task(self.head)
        self.assertEqual(self._set(self.head, task, "APPROVED").status_code, 403)
        self.assertEqual(self._set(self.monitor_user, task, "APPROVED").status_code, 200)

    def test_submitter_cannot_return_after_submit(self):
        task = self._task(self.worker)
        self.assertEqual(self._set(self.worker, task, "RETURNED").status_code, 403)
        self.assertEqual(self._set(self.head, task, "RETURNED").status_code, 200)


class CreatedByMeFilterTests(TestCase):
    """Tashkilot rahbari "Mening topshiriqlarim"da faqat o'zi yaratganlarini ko'radi."""

    def test_leader_sees_only_created_tasks(self):
        org = Organization.objects.create(name="Institut", org_type="MAIN")
        leader, other = (
            User.objects.create_user(email=e, password="Parol-12345", is_active=True)
            for e in ("r@test.uz", "o@test.uz")
        )
        UserRoleAssignment.objects.create(
            user=leader, organization=org, role=UserRoleAssignment.Role.INSTITUTE_LEADER)
        own = Task.objects.create(
            title="Meniki", description="x", creator=leader, target_organization=org,
            status=Task.Status.IN_PROGRESS)
        Task.objects.create(title="Boshqa", description="x", creator=other, target_organization=org)

        client = APIClient()
        client.force_authenticate(leader)
        self.assertEqual(client.get("/api/tasks/").data["count"], 2)
        resp = client.get("/api/tasks/", {"created_by_me": "true"})
        self.assertEqual([t["id"] for t in resp.data["results"]], [own.pk])
        self.assertEqual(resp.data["results"][0]["status"], "IN_PROGRESS")
        self.assertEqual(client.get("/api/tasks/", {"created_by_me": "true", "status": "CLOSED"}).data["count"], 0)
