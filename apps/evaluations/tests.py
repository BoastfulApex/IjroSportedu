import io

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User, UserRoleAssignment
from apps.organizations.models import Chair, Department, Organization

from apps.evaluations.models import EvaluationCampaign, EvaluationCandidate, Nomination, NominationVoter

Role = UserRoleAssignment.Role


def xlsx(rows):
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return SimpleUploadedFile(
        "royxat.xlsx", buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


class NominationTests(TestCase):
    """Nominatsiyalar: nomzodlar (Excel, platforma), ovoz beruvchilar, rahbariyat ballari, natija."""

    def setUp(self):
        self.org = Organization.objects.create(name="Institut", org_type="MAIN")
        self.branch = Organization.objects.create(name="Filial", org_type="BRANCH", parent=self.org)
        self.kadr = Department.objects.create(name="Kadrlar bo'limi", organization=self.org)
        self.devon = Department.objects.create(name="Devonxona", organization=self.org)
        self.chair = Chair.objects.create(name="Sport kafedrasi", organization=self.org)

        def user(email, role=Role.EMPLOYEE, **place):
            u = User.objects.create_user(email=email, password="Parol-12345", first_name=email[:3],
                                         last_name="T", is_active=True)
            UserRoleAssignment.objects.create(user=u, role=role, organization=self.org, **place)
            return u

        self.kadr_head = user("kadr@test.uz", Role.DEPT_HEAD, department=self.kadr)
        self.devon_head = user("devon@test.uz", department=self.devon, is_head=True)
        self.staff = [user(f"x{i}@test.uz", department=self.devon) for i in range(3)]
        self.teacher = user("oqit@test.uz", Role.CHAIR_HEAD, chair=self.chair)
        self.rector = user("rektor@test.uz", Role.INSTITUTE_LEADER)
        self.admin = user("sa@test.uz", Role.SUPER_ADMIN)

        self.campaign = EvaluationCampaign.objects.create(name="2026 yil", year=2026, status="OPEN")
        self.nom = Nomination.objects.create(campaign=self.campaign, name="Eng faol bo'lim")
        self.api = APIClient()

    def as_user(self, user):
        self.api.force_authenticate(user)
        return self.api

    def test_admin_creates_nomination_with_custom_places(self):
        r = self.as_user(self.admin).post("/api/evaluations/nominations/", {
            "campaign": self.campaign.id, "name": "Yil xodimi", "places": 2,
            "points": [5, 3], "leader_points": [9, 6],
        }, format="json")
        self.assertEqual(r.status_code, 201, r.data)
        r = self.api.post("/api/evaluations/nominations/", {
            "campaign": self.campaign.id, "name": "Xato", "places": 2, "points": [5], "leader_points": [9, 6],
        }, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.as_user(self.rector).post("/api/evaluations/nominations/", {
            "campaign": self.campaign.id, "name": "Rektor", "points": [10, 8, 5], "leader_points": [15, 12, 8],
        }, format="json").status_code, 403)

    def test_candidates_from_platform_excel_and_manual(self):
        api = self.as_user(self.admin)
        r = api.post("/api/evaluations/candidates/import-platform/", {
            "nomination": self.nom.id, "kind": "departments", "ids": [self.kadr.id, self.devon.id],
        }, format="json")
        self.assertEqual(r.data, {"created": 2, "skipped": 0})
        api.post("/api/evaluations/candidates/import-platform/", {
            "nomination": self.nom.id, "kind": "branches", "ids": [self.branch.id]}, format="json")
        api.post("/api/evaluations/candidates/import-platform/", {
            "nomination": self.nom.id, "kind": "unit_staff", "chairs": [self.chair.id]}, format="json")
        r = api.post("/api/evaluations/candidates/import-excel/", {
            "nomination": self.nom.id, "file": xlsx([["F.I.Sh.", "Bo'lim"], ["Aliyev Vali", "Tashqi"]]),
        }, format="multipart")
        self.assertEqual(r.data, {"created": 1, "skipped": 0})
        r = api.post("/api/evaluations/candidates/", {"nomination": self.nom.id, "full_name": "Qo'lda Nomzod"})
        self.assertEqual(r.status_code, 201, r.data)
        sources = sorted(EvaluationCandidate.objects.values_list("source", flat=True))
        self.assertEqual(sources, ["DEPARTMENT", "DEPARTMENT", "MANUAL", "MANUAL", "ORGANIZATION", "USER"])
        self.assertEqual(EvaluationCandidate.objects.filter(nomination=self.nom).count(), 6)
        self.assertTrue(EvaluationCandidate.objects.filter(user=self.teacher, source="USER").exists())

    def test_add_unit_voters_users_and_leaders(self):
        api = self.as_user(self.admin)
        r = api.post("/api/evaluations/voters/", {
            "nomination": self.nom.id, "departments": [self.kadr.id, self.devon.id], "chairs": [self.chair.id],
        }, format="json")
        self.assertEqual(r.data["created"], 3)  # bo'lim / kafedra nomidan
        r = api.post("/api/evaluations/voters/", {
            "nomination": self.nom.id, "departments": [self.devon.id]}, format="json")
        self.assertEqual((r.data["created"], r.data["skipped"]), (0, 1))
        r = api.post("/api/evaluations/voters/", {
            "nomination": self.nom.id, "users": [self.rector.id], "is_leader": True}, format="json")
        self.assertEqual(r.data["created"], 1)
        self.assertTrue(NominationVoter.objects.get(user=self.rector).is_leader)
        r = api.post("/api/evaluations/voters/", {
            "nomination": self.nom.id, "departments": [self.kadr.id], "is_leader": True}, format="json")
        self.assertEqual(r.status_code, 400)  # rahbariyat faqat foydalanuvchi

        listed = {v["label"]: v for v in api.get(f"/api/evaluations/voters/?nomination={self.nom.id}").data}
        self.assertEqual(set(listed), {"Kadrlar bo'limi", "Devonxona", "Sport kafedrasi", self.rector.full_name})
        self.assertEqual(listed["Devonxona"]["kind"], "DEPARTMENT")
        # Mezon va mas'ul shaxs
        devon = listed["Devonxona"]["id"]
        r = api.patch(f"/api/evaluations/voters/{devon}/",
                      {"criteria": "Hujjat aylanishi tezligi", "user": self.staff[0].id}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data["criteria"], r.data["user_name"]), ("Hujjat aylanishi tezligi", self.staff[0].full_name))
        # Rahbariyatdan oddiyga o'tkazish
        r = api.patch(f"/api/evaluations/voters/{listed[self.rector.full_name]['id']}/", {"is_leader": False},
                      format="json")
        self.assertFalse(r.data["is_leader"])
        options = api.get("/api/evaluations/campaigns/options/").data
        self.assertEqual(len(options["departments"]), 2)
        self.assertEqual([b["name"] for b in options["branches"]], ["Filial"])

    def test_unit_voter_who_votes(self):
        voter = NominationVoter.objects.create(nomination=self.nom, department=self.devon, criteria="Mezon matni")
        EvaluationCandidate.objects.create(nomination=self.nom, full_name="A")
        # Mas'ul shaxs yo'q — bo'lim boshlig'i (is_head) ovoz beradi
        my = self.as_user(self.devon_head).get("/api/evaluations/voters/my/").data
        self.assertEqual([(m["voter_label"], m["criteria"]) for m in my], [("Devonxona", "Mezon matni")])
        self.assertEqual(self.as_user(self.staff[0]).get("/api/evaluations/voters/my/").data, [])
        # Mas'ul shaxs belgilansa — faqat u
        voter.user = self.staff[0]
        voter.save()
        self.assertEqual(self.as_user(self.devon_head).get("/api/evaluations/voters/my/").data, [])
        self.assertEqual(len(self.as_user(self.staff[0]).get("/api/evaluations/voters/my/").data), 1)

    def test_import_criteria_excel(self):
        NominationVoter.objects.create(nomination=self.nom, department=self.kadr)
        file = xlsx([
            ["№", "Bo'lim / Kafedra", "Mezon"],
            [1, "Kadrlar bo‘limi", "Kadrlar bilan ishlash"],
            [2, "Sport kafedrasi", "Ilmiy maqolalar\nva sport natijalari"],
            [3, "Mavjud emas", "x"],
        ])
        r = self.as_user(self.admin).post("/api/evaluations/voters/import-criteria/",
                                          {"nomination": self.nom.id, "file": file}, format="multipart")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual((r.data["updated"], r.data["created"], r.data["not_found"]), (1, 1, ["Mavjud emas"]))
        self.assertEqual(NominationVoter.objects.get(department=self.kadr).criteria, "Kadrlar bilan ishlash")
        self.assertEqual(NominationVoter.objects.get(chair=self.chair).criteria,
                         "Ilmiy maqolalar\nva sport natijalari")

    def _setup_vote(self):
        cands = [EvaluationCandidate.objects.create(nomination=self.nom, full_name=n) for n in ("A", "B", "C", "D")]
        own = EvaluationCandidate.objects.create(nomination=self.nom, full_name="Kadrlar", department=self.kadr)
        voter = NominationVoter.objects.create(nomination=self.nom, department=self.kadr)
        leader = NominationVoter.objects.create(nomination=self.nom, user=self.rector, is_leader=True)
        return cands, own, voter, leader

    def test_voting_rules_and_leader_points(self):
        (a, b, c, d), own, voter, leader = self._setup_vote()
        api = self.as_user(self.kadr_head)
        my = api.get("/api/evaluations/voters/my/").data
        self.assertEqual(len(my), 1)
        self.assertEqual(my[0]["place_points"], [10, 8, 5])

        url = f"/api/evaluations/voters/{voter.id}/submit/"
        bad = api.post(url, {"votes": [{"place": 1, "candidate": a.id}]}, format="json")
        self.assertEqual(bad.status_code, 400)  # 3 o'rin to'ldirilmagan
        bad = api.post(url, {"votes": [{"place": 1, "candidate": own.id}, {"place": 2, "candidate": a.id},
                                       {"place": 3, "candidate": b.id}]}, format="json")
        self.assertEqual(bad.status_code, 400)  # o'z bo'limi
        ok = api.post(url, {"votes": [{"place": 1, "candidate": a.id}, {"place": 2, "candidate": b.id},
                                      {"place": 3, "candidate": c.id}]}, format="json")
        self.assertEqual(ok.status_code, 200, ok.data)

        api = self.as_user(self.rector)
        ok = api.post(f"/api/evaluations/voters/{leader.id}/submit/", {"votes": [
            {"place": 1, "candidate": b.id}, {"place": 2, "candidate": d.id}, {"place": 3, "candidate": a.id},
        ]}, format="json")
        self.assertEqual(ok.status_code, 200, ok.data)

        rows = {r["full_name"]: r for r in self.as_user(self.rector).get(
            f"/api/evaluations/nominations/{self.nom.id}/results/").data}
        self.assertEqual(rows["B"]["points"], 8 + 15)
        self.assertEqual(rows["A"]["points"], 10 + 8)
        self.assertEqual(rows["B"]["rank"], 1)
        self.assertEqual(rows["B"]["leader_points"], 15)

        # Ballar o'zgarsa — berilgan ovozlar qayta hisoblanadi
        r = self.as_user(self.admin).patch(f"/api/evaluations/nominations/{self.nom.id}/",
                                           {"leader_points": [20, 12, 8]}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        rows = {r["full_name"]: r for r in self.api.get(f"/api/evaluations/nominations/{self.nom.id}/results/").data}
        self.assertEqual(rows["B"]["points"], 8 + 20)
        # Ovoz berilgan — o'rinlar sonini o'zgartirib bo'lmaydi
        r = self.api.patch(f"/api/evaluations/nominations/{self.nom.id}/",
                           {"places": 2, "points": [10, 8], "leader_points": [15, 12]}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_own_unit_hidden_from_ballot(self):
        """Bo'lim o'zini tanlay olmaydi: platformadan bog'langan va Excel'dan nomi bo'yicha."""
        (a, b, c, d), own, voter, leader = self._setup_vote()
        excel_own = EvaluationCandidate.objects.create(nomination=self.nom, full_name="Kadrlar  bo’limi")
        api = self.as_user(self.kadr_head)
        my = api.get("/api/evaluations/voters/my/").data
        self.assertEqual(set(my[0]["blocked_candidate_ids"]), {own.id, excel_own.id})
        bad = api.post(f"/api/evaluations/voters/{voter.id}/submit/", {"votes": [
            {"place": 1, "candidate": excel_own.id}, {"place": 2, "candidate": a.id},
            {"place": 3, "candidate": b.id}]}, format="json")
        self.assertEqual(bad.status_code, 400)
        # Rektor uchun hech narsa yopilmagan
        my = self.as_user(self.rector).get("/api/evaluations/voters/my/").data
        self.assertEqual(my[0]["blocked_candidate_ids"], [])

    def test_results_voters_only_for_admin(self):
        """Rektor faqat ballarni ko'radi, kim kimga ovoz bergani — faqat super admin."""
        (a, b, c, d), own, voter, leader = self._setup_vote()
        self.as_user(self.kadr_head).post(f"/api/evaluations/voters/{voter.id}/submit/", {"votes": [
            {"place": 1, "candidate": a.id}, {"place": 2, "candidate": b.id}, {"place": 3, "candidate": c.id}]},
            format="json")
        url = f"/api/evaluations/nominations/{self.nom.id}/results/"
        rows = self.as_user(self.rector).get(url).data
        self.assertEqual(rows[0]["points"], 10)
        self.assertTrue(all("votes" not in r for r in rows))
        rows = self.as_user(self.admin).get(url).data
        self.assertEqual(rows[0]["votes"][0]["voter_name"], "Kadrlar bo'limi")

    def test_fewer_candidates_than_places(self):
        a = EvaluationCandidate.objects.create(nomination=self.nom, full_name="Yolg'iz")
        voter = NominationVoter.objects.create(nomination=self.nom, user=self.devon_head)
        r = self.as_user(self.devon_head).post(f"/api/evaluations/voters/{voter.id}/submit/", {
            "votes": [{"place": 1, "candidate": a.id}]}, format="json")
        self.assertEqual(r.status_code, 200, r.data)

    def test_visibility(self):
        cands, own, voter, leader = self._setup_vote()
        outsider = self.staff[0]
        self.assertEqual(self.as_user(outsider).get("/api/evaluations/voters/my/").data, [])
        self.assertEqual(self.api.get(f"/api/evaluations/candidates/?nomination={self.nom.id}").data, [])
        self.assertEqual(self.api.get(f"/api/evaluations/nominations/{self.nom.id}/results/").status_code, 404)
        self.assertEqual(len(self.as_user(self.kadr_head).get(
            f"/api/evaluations/candidates/?nomination={self.nom.id}").data), 5)
        self.campaign.status = "CLOSED"
        self.campaign.save()
        self.assertEqual(self.api.get("/api/evaluations/voters/my/").data, [])
        self.campaign.results_public = True
        self.campaign.save()
        self.assertEqual(self.as_user(outsider).get(
            f"/api/evaluations/nominations/{self.nom.id}/results/").status_code, 200)

    def test_voted_voter_and_candidate_protected(self):
        (a, b, c, d), own, voter, leader = self._setup_vote()
        self.as_user(self.kadr_head).post(f"/api/evaluations/voters/{voter.id}/submit/", {"votes": [
            {"place": 1, "candidate": a.id}, {"place": 2, "candidate": b.id}, {"place": 3, "candidate": c.id},
        ]}, format="json")
        api = self.as_user(self.admin)
        self.assertEqual(api.delete(f"/api/evaluations/voters/{voter.id}/").status_code, 400)
        self.assertEqual(api.delete(f"/api/evaluations/candidates/{a.id}/").status_code, 400)
        self.assertEqual(api.delete(f"/api/evaluations/nominations/{self.nom.id}/").status_code, 400)
        self.assertEqual(api.delete(f"/api/evaluations/voters/{leader.id}/").status_code, 204)
