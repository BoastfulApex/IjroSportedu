from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User, UserRoleAssignment
from apps.organizations.models import Organization
from apps.tasks.models import TaskAssignee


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
