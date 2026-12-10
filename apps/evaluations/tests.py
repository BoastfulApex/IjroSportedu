import datetime
import io

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User, UserRoleAssignment
from apps.organizations.models import Chair, Department, Organization

from apps.evaluations.candidates import add_candidates, system_candidates
from apps.evaluations.models import EvaluationCampaign, EvaluationCandidate, Evaluator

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


class EvaluationTests(TestCase):
    """Yillik baholash: kim ovoz beradi, nomzodlar, qoidalar, natija va ko'rinish."""

    def setUp(self):
        self.org = Organization.objects.create(name="Institut", org_type="MAIN")
        branch = Organization.objects.create(name="Filial", org_type="BRANCH", parent=self.org)
        self.kadr = Department.objects.create(name="Kadrlar bo'limi", organization=self.org)
        self.devon = Department.objects.create(name="Devonxona", organization=self.org)
        self.matbuot = Department.objects.create(name="Matbuot kotibi", organization=self.org)
        branch_dept = Department.objects.create(name="Filial bo'limi", organization=branch)
        chair = Chair.objects.create(name="Sport kafedrasi", organization=self.org)

        def user(email, role=Role.EMPLOYEE, **place):
            u = User.objects.create_user(email=email, password="Parol-12345", first_name=email[:3],
                                         last_name="T", is_active=True)
            UserRoleAssignment.objects.create(user=u, role=role, organization=self.org, **place)
            return u

        self.kadr_head = user("kadr@test.uz", Role.DEPT_HEAD, department=self.kadr)
        self.devon_head = user("devon@test.uz", department=self.devon, is_head=True)
        self.press = user("press@test.uz", department=self.matbuot)
        self.staff_users = [user(f"x{i}@test.uz", department=self.devon) for i in range(4)]
        self.branch_staff = user("filial@test.uz", department=branch_dept)
        self.teacher = user("oqit@test.uz", chair=chair)
        self.rector = user("rektor@test.uz", Role.INSTITUTE_LEADER)
        self.admin = user("sa@test.uz", Role.SUPER_ADMIN)

        self.campaign = EvaluationCampaign.objects.create(
            name="2026", year=2026, status="OPEN", directions=["DEPARTMENT", "STAFF", "TEACHER"])
        self.ev_kadr = Evaluator.objects.create(
            campaign=self.campaign, department=self.kadr, direction="STAFF", criteria="Intizom")
        self.ev_devon = Evaluator.objects.create(
            campaign=self.campaign, department=self.devon, direction="STAFF", criteria="Ijro")
        self.ev_press = Evaluator.objects.create(
            campaign=self.campaign, department=self.matbuot, direction="STAFF", criteria="Matbuot",
            responsible_user=self.press)

        add_candidates(self.campaign, "STAFF", system_candidates("STAFF"))
        add_candidates(self.campaign, "TEACHER", system_candidates("TEACHER"))
        cands = EvaluationCandidate.objects.filter(campaign=self.campaign)
        self.cand = {(c.user_id, c.direction): c for c in cands}
        self.staff = [self.cand[(u.id, "STAFF")] for u in self.staff_users]
        self.client = APIClient()

    def _submit(self, user, evaluator, targets):
        self.client.force_authenticate(user)
        votes = [{"place": i + 1, "candidate": t.id} for i, t in enumerate(targets)]
        return self.client.post(f"/api/evaluations/evaluators/{evaluator.id}/submit/", {"votes": votes},
                                format="json")

    # ── Nomzodlar ro'yxati ──────────────────────────────────────

    def test_system_import_main_org_only(self):
        staff_ids = {c.user_id for c in EvaluationCandidate.objects.filter(campaign=self.campaign, direction="STAFF")}
        self.assertNotIn(self.branch_staff.id, staff_ids)   # filial qatnashmaydi
        self.assertNotIn(self.teacher.id, staff_ids)        # kafedra — boshqa yo'nalish
        self.assertIn((self.teacher.id, "TEACHER"), self.cand)
        # Qayta yuklash takrorlamaydi
        again = add_candidates(self.campaign, "STAFF", system_candidates("STAFF"))
        self.assertEqual(again["created"], 0)

    def test_excel_import_with_header_and_dedupe(self):
        self.client.force_authenticate(self.admin)
        file = xlsx([
            ["Xodimlar ro'yxati"],
            ["№", "F.I.Sh.", "Kafedra", "Lavozimi"],
            [1, "Aliyev Vali", "Sport kafedrasi", "Dotsent"],
            [2, "Karimova Nodira", "Sport kafedrasi", "Katta o'qituvchi"],
            [3, "aliyev  vali", "sport kafedrasi", ""],
            [None, None, None, None],
        ])
        resp = self.client.post("/api/evaluations/candidates/import-excel/",
                                {"campaign": self.campaign.id, "direction": "TEACHER", "file": file})
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data, {"created": 2, "skipped": 1})
        vali = EvaluationCandidate.objects.get(full_name="Aliyev Vali")
        self.assertEqual((vali.unit_name, vali.position, vali.direction), ("Sport kafedrasi", "Dotsent", "TEACHER"))

    def test_excel_import_without_header(self):
        self.client.force_authenticate(self.admin)
        file = xlsx([["Toshmatov Eshmat", "Devonxona", "Inspektor"]])
        resp = self.client.post("/api/evaluations/candidates/import-excel/",
                                {"campaign": self.campaign.id, "direction": "STAFF", "file": file})
        self.assertEqual(resp.data["created"], 1)

    def test_only_admin_manages_candidates(self):
        self.client.force_authenticate(self.kadr_head)
        resp = self.client.post("/api/evaluations/candidates/",
                                {"campaign": self.campaign.id, "direction": "STAFF", "full_name": "Yangi Odam"})
        self.assertEqual(resp.status_code, 403)
        self.client.force_authenticate(self.admin)
        resp = self.client.post("/api/evaluations/candidates/",
                                {"campaign": self.campaign.id, "direction": "STAFF", "full_name": "Yangi Odam"})
        self.assertEqual(resp.status_code, 201)

    def test_candidates_visible_to_voter_only(self):
        url = f"/api/evaluations/candidates/?campaign={self.campaign.id}&direction=STAFF"
        self.client.force_authenticate(self.kadr_head)
        self.assertEqual(len(self.client.get(url).data), 7)
        # Kadrlar faqat STAFF baholaydi — TEACHER ro'yxati ko'rinmaydi
        self.assertEqual(self.client.get(url.replace("STAFF", "TEACHER")).data, [])
        self.client.force_authenticate(self.staff_users[0])
        self.assertEqual(self.client.get(url).data, [])

    def test_voted_candidate_cannot_be_deleted(self):
        self._submit(self.kadr_head, self.ev_kadr, self.staff[:3])
        self.client.force_authenticate(self.admin)
        resp = self.client.delete(f"/api/evaluations/candidates/{self.staff[0].id}/")
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post("/api/evaluations/candidates/clear/",
                                {"campaign": self.campaign.id, "direction": "STAFF"}, format="json")
        self.assertEqual(resp.status_code, 200)
        left = set(EvaluationCandidate.objects.filter(campaign=self.campaign, direction="STAFF"))
        self.assertEqual(left, set(self.staff[:3]))

    # ── Ovoz berish ─────────────────────────────────────────────

    def test_my_lists_only_own_department(self):
        self.client.force_authenticate(self.kadr_head)
        resp = self.client.get("/api/evaluations/evaluators/my/")
        self.assertEqual([r["id"] for r in resp.data], [self.ev_kadr.id])
        # is_head bayrog'i ham bo'lim boshlig'i hisoblanadi
        self.client.force_authenticate(self.devon_head)
        self.assertEqual([r["id"] for r in self.client.get("/api/evaluations/evaluators/my/").data],
                         [self.ev_devon.id])
        # Oddiy xodim ovoz bermaydi
        self.client.force_authenticate(self.staff_users[0])
        self.assertEqual(self.client.get("/api/evaluations/evaluators/my/").data, [])

    def test_responsible_user_votes_instead_of_head(self):
        self.client.force_authenticate(self.press)
        ids = [r["id"] for r in self.client.get("/api/evaluations/evaluators/my/").data]
        self.assertEqual(ids, [self.ev_press.id])
        self.assertEqual(self._submit(self.press, self.ev_press, self.staff[:3]).status_code, 200)

    def test_cannot_submit_for_other_department(self):
        resp = self._submit(self.kadr_head, self.ev_devon, self.staff[:3])
        self.assertEqual(resp.status_code, 404)

    def test_submit_rules(self):
        # 3 o'rin shart
        self.assertEqual(self._submit(self.kadr_head, self.ev_kadr, self.staff[:2]).status_code, 400)
        # bitta nomzod ikki marta
        dup = [self.staff[0], self.staff[0], self.staff[1]]
        self.assertEqual(self._submit(self.kadr_head, self.ev_kadr, dup).status_code, 400)
        # o'ziga ovoz
        own = [self.cand[(self.kadr_head.id, "STAFF")], self.staff[0], self.staff[1]]
        self.assertEqual(self._submit(self.kadr_head, self.ev_kadr, own).status_code, 400)
        # boshqa yo'nalish nomzodi
        teacher = [self.cand[(self.teacher.id, "TEACHER")], self.staff[0], self.staff[1]]
        self.assertEqual(self._submit(self.kadr_head, self.ev_kadr, teacher).status_code, 400)
        # boshqa davr nomzodi
        other = EvaluationCampaign.objects.create(name="Eski", year=2025)
        foreign = EvaluationCandidate.objects.create(campaign=other, direction="STAFF", full_name="Begona Odam")
        self.assertEqual(self._submit(self.kadr_head, self.ev_kadr, [foreign, *self.staff[:2]]).status_code, 400)
        # o'z bo'limi xodimiga ovoz berish mumkin
        self.assertEqual(self._submit(self.devon_head, self.ev_devon, self.staff[:3]).status_code, 200)

    def test_closed_or_expired_campaign_rejects_votes(self):
        self.campaign.deadline = datetime.date(2020, 1, 1)
        self.campaign.save()
        self.assertEqual(self._submit(self.kadr_head, self.ev_kadr, self.staff[:3]).status_code, 400)
        self.campaign.deadline = None
        self.campaign.status = "CLOSED"
        self.campaign.save()
        self.assertEqual(self._submit(self.kadr_head, self.ev_kadr, self.staff[:3]).status_code, 400)
        self.client.force_authenticate(self.kadr_head)
        self.assertEqual(self.client.get("/api/evaluations/evaluators/my/").data, [])

    # ── Natijalar ───────────────────────────────────────────────

    def test_results_points_and_ranking(self):
        a, b, c, d = self.staff
        self._submit(self.kadr_head, self.ev_kadr, [a, b, c])    # a10 b8 c5
        self._submit(self.devon_head, self.ev_devon, [b, a, d])  # b10 a8 d5
        self._submit(self.press, self.ev_press, [c, d, a])       # c10 d8 a5
        self.client.force_authenticate(self.rector)
        rows = self.client.get(f"/api/evaluations/campaigns/{self.campaign.id}/results/?direction=STAFF").data
        points = {r["candidate_id"]: (r["rank"], r["points"]) for r in rows}
        self.assertEqual(points[a.id], (1, 23))
        self.assertEqual(points[b.id], (2, 18))
        self.assertEqual(points[c.id], (3, 15))
        self.assertEqual(points[d.id], (4, 13))
        self.assertEqual(rows[0]["unit_name"], "Devonxona")

    def test_results_visibility(self):
        url = f"/api/evaluations/campaigns/{self.campaign.id}/results/"
        self.client.force_authenticate(self.staff_users[0])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_authenticate(self.kadr_head)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.campaign.results_public = True
        self.campaign.save()
        self.client.force_authenticate(self.staff_users[0])
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_only_super_admin_manages(self):
        self.client.force_authenticate(self.rector)
        self.assertEqual(self.client.post("/api/evaluations/campaigns/", {"name": "X", "year": 2027}).status_code,
                         403)
        self.assertEqual(self.client.get("/api/evaluations/evaluators/", {"campaign": self.campaign.id})
                         .status_code, 200)
        self.client.force_authenticate(self.admin)
        resp = self.client.post("/api/evaluations/campaigns/", {"name": "X", "year": 2027, "status": "OPEN"})
        self.assertEqual(resp.status_code, 400)  # bitta ochiq davr
        resp = self.client.post("/api/evaluations/campaigns/", {"name": "X", "year": 2027})
        self.assertEqual(resp.status_code, 201)

    # ── Yo'nalishlar: bo'limlar ─────────────────────────────────

    def test_department_direction_system_import_and_self_vote(self):
        add_candidates(self.campaign, "DEPARTMENT", system_candidates("DEPARTMENT"))
        cands = {c.department_id: c for c in EvaluationCandidate.objects.filter(campaign=self.campaign,
                                                                                 direction="DEPARTMENT")}
        self.assertEqual(set(cands), {self.kadr.id, self.devon.id, self.matbuot.id})  # filial bo'limi yo'q
        ev = Evaluator.objects.create(campaign=self.campaign, department=self.kadr, direction="DEPARTMENT",
                                      criteria="Intizom")
        own = [cands[self.kadr.id], cands[self.devon.id], cands[self.matbuot.id]]
        self.assertEqual(self._submit(self.kadr_head, ev, own).status_code, 400)  # o'z bo'limiga
        other = EvaluationCandidate.objects.create(campaign=self.campaign, direction="DEPARTMENT", full_name="Boshqa bo'lim")
        resp = self._submit(self.kadr_head, ev, [cands[self.devon.id], other, cands[self.matbuot.id]])
        self.assertEqual(resp.status_code, 200)

    def test_department_candidates_only_from_system(self):
        self.client.force_authenticate(self.admin)
        file = xlsx([["Bo'lim"], ["Kadrlar bo'limi"]])
        resp = self.client.post("/api/evaluations/candidates/import-excel/",
                                {"campaign": self.campaign.id, "direction": "DEPARTMENT", "file": file})
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post("/api/evaluations/candidates/", {
            "campaign": self.campaign.id, "direction": "DEPARTMENT", "full_name": "Qo'lda bo'lim"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_department_candidates_synced_on_campaign_save(self):
        self.client.force_authenticate(self.admin)
        resp = self.client.post("/api/evaluations/campaigns/", {
            "name": "2027", "year": 2027, "directions": ["STAFF", "TEACHER"]}, format="json")
        cid = resp.data["id"]
        dept_qs = EvaluationCandidate.objects.filter(campaign_id=cid, direction="DEPARTMENT")
        self.assertFalse(dept_qs.exists())
        self.client.patch(f"/api/evaluations/campaigns/{cid}/", {"directions": ["DEPARTMENT", "TEACHER"]}, format="json")
        self.assertEqual(set(dept_qs.values_list("department_id", flat=True)),
                         {self.kadr.id, self.devon.id, self.matbuot.id})
        resp = self.client.post("/api/evaluations/campaigns/", {"name": "2028", "year": 2028}, format="json")
        self.assertEqual(EvaluationCandidate.objects.filter(campaign_id=resp.data["id"], direction="DEPARTMENT").count(), 3)

    def test_campaign_directions_rules(self):
        self.client.force_authenticate(self.admin)
        resp = self.client.post("/api/evaluations/campaigns/", {"name": "X", "year": 2027}, format="json")
        self.assertEqual(resp.data["directions"], ["DEPARTMENT", "TEACHER"])  # standart
        cid = resp.data["id"]
        url = f"/api/evaluations/campaigns/{cid}/"
        self.assertEqual(self.client.patch(url, {"directions": []}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(url, {"directions": ["BAD"]}, format="json").status_code, 400)
        resp = self.client.patch(url, {"directions": ["TEACHER", "STAFF"]}, format="json")
        self.assertEqual(resp.data["directions"], ["STAFF", "TEACHER"])
        # Tanlanmagan yo'nalishga baholovchi / nomzod qo'shib bo'lmaydi
        resp = self.client.post("/api/evaluations/evaluators/", {
            "campaign": cid, "department": self.kadr.id, "direction": "DEPARTMENT", "criteria": "x"}, format="json")
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post("/api/evaluations/candidates/import-system/",
                                {"campaign": cid, "direction": "DEPARTMENT"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_cannot_remove_direction_with_votes(self):
        self._submit(self.kadr_head, self.ev_kadr, self.staff[:3])
        self.client.force_authenticate(self.admin)
        resp = self.client.patch(f"/api/evaluations/campaigns/{self.campaign.id}/",
                                 {"directions": ["DEPARTMENT", "TEACHER"]}, format="json")
        self.assertEqual(resp.status_code, 400)

    # ── Rahbariyat ──────────────────────────────────────────────

    def test_leadership(self):
        self.client.force_authenticate(self.admin)
        resp = self.client.get("/api/evaluations/campaigns/leader-options/")
        self.assertEqual([o["id"] for o in resp.data], [self.rector.id])  # bo'limsiz, super admin emas
        url = f"/api/evaluations/campaigns/{self.campaign.id}/"
        criteria = {"DEPARTMENT": "Eng katta hissa", "STAFF": "Eng katta hissa", "TEACHER": "Eng katta hissa"}
        # bo'limga biriktirilgan foydalanuvchi rahbariyat bo'la olmaydi; mezonsiz ham bo'lmaydi
        self.assertEqual(self.client.patch(url, {"leaders": [self.kadr_head.id], "leader_criteria": criteria},
                                           format="json").status_code, 400)
        self.assertEqual(self.client.patch(url, {"leaders": [self.rector.id]}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(url, {"leader_points": [5, 10, 1]}, format="json").status_code, 400)
        resp = self.client.patch(url, {"leaders": [self.rector.id], "leader_criteria": criteria}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["leaders_info"], [{"id": self.rector.id, "full_name": self.rector.full_name}])
        leader_evs = Evaluator.objects.filter(campaign=self.campaign, department=None)
        self.assertEqual(set(leader_evs.values_list("direction", flat=True)), {"DEPARTMENT", "STAFF", "TEACHER"})

        # rahbariyat baholovchisi umumiy CRUD orqali o'zgarmaydi
        ev = leader_evs.get(direction="STAFF")
        self.assertEqual(self.client.delete(f"/api/evaluations/evaluators/{ev.id}/").status_code, 400)
        self.assertEqual(self.client.patch(f"/api/evaluations/evaluators/{ev.id}/", {"criteria": "x"},
                                           format="json").status_code, 400)

        self.client.force_authenticate(self.rector)
        my = self.client.get("/api/evaluations/evaluators/my/").data
        self.assertEqual(len(my), 3)
        self.assertTrue(all(e["is_leader"] and e["place_points"] == [15, 12, 8] for e in my))
        self.assertEqual(self._submit(self.rector, ev, self.staff[:3]).status_code, 200)
        self.assertEqual(sorted(ev.votes.values_list("points", flat=True)), [8, 12, 15])
        self._submit(self.kadr_head, self.ev_kadr, self.staff[:3])

        self.client.force_authenticate(self.admin)
        rows = self.client.get(f"/api/evaluations/campaigns/{self.campaign.id}/results/?direction=STAFF").data
        self.assertEqual((rows[0]["candidate_id"], rows[0]["points"], rows[0]["leader_points"]),
                         (self.staff[0].id, 25, 15))
        # ballar o'zgarsa — berilgan ovozlar qayta hisoblanadi
        self.client.patch(url, {"leader_points": [20, 10, 5]}, format="json")
        rows = self.client.get(f"/api/evaluations/campaigns/{self.campaign.id}/results/?direction=STAFF").data
        self.assertEqual((rows[0]["points"], rows[0]["leader_points"]), (30, 20))
        # ovoz bergan rahbarni olib tashlab bo'lmaydi
        self.assertEqual(self.client.patch(url, {"leaders": []}, format="json").status_code, 400)

    # ── Filiallar, kafedralar, nominatsiyalar ───────────────────

    def test_branch_candidates_only_from_system(self):
        self.client.force_authenticate(self.admin)
        url = f"/api/evaluations/campaigns/{self.campaign.id}/"
        resp = self.client.patch(url, {"directions": ["DEPARTMENT", "STAFF", "TEACHER", "BRANCH"]}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        names = list(EvaluationCandidate.objects.filter(campaign=self.campaign, direction="BRANCH")
                     .values_list("full_name", flat=True))
        self.assertEqual(names, ["Filial"])
        resp = self.client.post("/api/evaluations/candidates/", {
            "campaign": self.campaign.id, "direction": "BRANCH", "full_name": "Boshqa filial",
        }, format="json")
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post("/api/evaluations/candidates/import-excel/", {
            "campaign": self.campaign.id, "direction": "BRANCH", "file": xlsx([["F.I.Sh."], ["Boshqa filial"]]),
        }, format="multipart")
        self.assertEqual(resp.status_code, 400)

    def test_chair_evaluator(self):
        chair = Chair.objects.get(name="Sport kafedrasi")
        head = User.objects.create_user(email="mudir@test.uz", password="Parol-12345", first_name="Mudir",
                                        last_name="T", is_active=True)
        UserRoleAssignment.objects.create(user=head, role=Role.CHAIR_HEAD, organization=self.org, chair=chair)
        add_candidates(self.campaign, "DEPARTMENT", system_candidates("DEPARTMENT"))

        self.client.force_authenticate(self.admin)
        # bo'lim ham, kafedra ham bo'lmasa — xato
        resp = self.client.post("/api/evaluations/evaluators/", {
            "campaign": self.campaign.id, "direction": "DEPARTMENT", "criteria": "Hujjatlar",
        }, format="json")
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post("/api/evaluations/evaluators/add-chairs/", {
            "campaign": self.campaign.id, "direction": "DEPARTMENT", "criteria": "Hujjatlar",
        }, format="json")
        self.assertEqual(resp.data, {"created": 1, "skipped": 0})
        ev = Evaluator.objects.get(campaign=self.campaign, chair=chair)
        self.assertEqual(ev.kind, "CHAIR")
        listed = self.client.get(f"/api/evaluations/evaluators/?campaign={self.campaign.id}").data
        row = next(e for e in listed if e["id"] == ev.id)
        self.assertEqual((row["department_name"], row["voters"]), ("Sport kafedrasi", [head.full_name]))
        # takroriy qo'shilmaydi
        resp = self.client.post("/api/evaluations/evaluators/add-chairs/", {
            "campaign": self.campaign.id, "direction": "DEPARTMENT", "criteria": "Hujjatlar",
        }, format="json")
        self.assertEqual(resp.data, {"created": 0, "skipped": 1})

        self.client.force_authenticate(head)
        my = self.client.get("/api/evaluations/evaluators/my/").data
        self.assertEqual([e["department_name"] for e in my], ["Sport kafedrasi"])
        depts = list(EvaluationCandidate.objects.filter(campaign=self.campaign, direction="DEPARTMENT")[:3])
        self.assertEqual(self._submit(head, ev, depts).status_code, 200)
        # boshqa foydalanuvchi kafedra nomidan ovoz bera olmaydi
        self.assertEqual(self._submit(self.kadr_head, ev, depts).status_code, 404)

    def test_guess_gender(self):
        from apps.evaluations.candidates import guess_gender

        def g(first, last):
            return guess_gender(User(first_name=first, last_name=last))
        self.assertEqual(g("Dilnoza", "Karimova"), "F")
        self.assertEqual(g("Aziz", "Karimov"), "M")
        self.assertEqual(g("Гулнора", "Юсупова"), "F")
        self.assertEqual(g("Шерзод", "Алиев"), "M")
        self.assertEqual(g("Malika", "Tursun"), "F")
        self.assertEqual(g("Musa", "Tursun"), None)
        self.assertEqual(g("Bobur", "Tursun"), None)

    def test_nominations(self):
        def rename(u, first, last):
            u.first_name, u.last_name = first, last
            u.save(update_fields=["first_name", "last_name"])
        rename(self.staff_users[0], "Aziz", "Karimov")
        rename(self.staff_users[1], "Bobur", "Aliyev")
        rename(self.staff_users[2], "Dilnoza", "Karimova")
        rename(self.staff_users[3], "Malika", "Yusupova")
        rename(self.teacher, "Sardor", "Rahimov")
        rename(self.kadr_head, "Nodira", "Saidova")

        self.client.force_authenticate(self.admin)
        url = f"/api/evaluations/campaigns/{self.campaign.id}/"
        directions = ["DEPARTMENT", "STAFF", "TEACHER", "MALE", "FEMALE"]
        criteria = {"DEPARTMENT": "Hissa", "STAFF": "Hissa", "TEACHER": "Hissa"}
        resp = self.client.patch(url, {"directions": directions, "leaders": [self.rector.id],
                                       "leader_criteria": criteria}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)  # nominatsiyaga rahbariyat mezoni shart emas
        for direction in ("MALE", "FEMALE"):
            resp = self.client.post("/api/evaluations/candidates/import-system/",
                                    {"campaign": self.campaign.id, "direction": direction}, format="json")
            self.assertEqual(resp.status_code, 200, resp.data)
        self.assertGreater(resp.data["unknown"], 0)  # "T" familiyalilar aniqlanmadi
        male = {c.user_id: c for c in EvaluationCandidate.objects.filter(campaign=self.campaign, direction="MALE")}
        female = {c.user_id: c for c in EvaluationCandidate.objects.filter(campaign=self.campaign, direction="FEMALE")}
        self.assertEqual(set(male), {self.staff_users[0].id, self.staff_users[1].id, self.teacher.id})
        self.assertEqual(set(female), {self.staff_users[2].id, self.staff_users[3].id, self.kadr_head.id})
        # nominatsiyaga bo'lim baholovchi qo'shilmaydi
        resp = self.client.post("/api/evaluations/evaluators/", {
            "campaign": self.campaign.id, "department": self.kadr.id, "direction": "MALE", "criteria": "x",
        }, format="json")
        self.assertEqual(resp.status_code, 400)

        # oddiy xodim: birinchi kirganda ikkita shaxsiy byulleten
        voter = self.staff_users[1]
        self.client.force_authenticate(voter)
        my = self.client.get("/api/evaluations/evaluators/my/").data
        self.assertEqual(sorted(e["direction"] for e in my), ["FEMALE", "MALE"])
        self.assertTrue(all(e["kind"] == "EMPLOYEE" and e["place_points"] == [10, 8, 5] for e in my))
        self.client.get("/api/evaluations/evaluators/my/")  # qayta yaratilmaydi
        self.assertEqual(Evaluator.objects.filter(responsible_user=voter).count(), 2)
        ev_male = Evaluator.objects.get(responsible_user=voter, direction="MALE")
        # o'ziga ovoz bera olmaydi
        resp = self._submit(voter, ev_male, [male[voter.id], male[self.teacher.id], male[self.staff_users[0].id]])
        self.assertEqual(resp.status_code, 400)
        # 3 nafardan kam erkak nomzod — qo'lda qo'shiladi
        extra = EvaluationCandidate.objects.create(campaign=self.campaign, direction="MALE", full_name="Qo'shimcha")
        resp = self._submit(voter, ev_male, [male[self.teacher.id], male[self.staff_users[0].id], extra])
        self.assertEqual(resp.status_code, 200, resp.data)

        # bo'lim boshlig'i: bo'lim byulleteni + shaxsiy byulletenlar
        self.client.force_authenticate(self.kadr_head)
        kinds = sorted(e["kind"] for e in self.client.get("/api/evaluations/evaluators/my/").data)
        self.assertEqual(kinds, ["DEPARTMENT", "EMPLOYEE", "EMPLOYEE"])
        # filial xodimi qatnashmaydi; rahbar — rahbariyat byulleteni bilan
        self.client.force_authenticate(self.branch_staff)
        self.assertEqual(self.client.get("/api/evaluations/evaluators/my/").data, [])
        self.client.force_authenticate(self.rector)
        my = self.client.get("/api/evaluations/evaluators/my/").data
        nominated = [e for e in my if e["direction"] in ("MALE", "FEMALE")]
        self.assertTrue(len(nominated) == 2 and all(e["is_leader"] for e in nominated))
        ev_leader = Evaluator.objects.get(responsible_user=self.rector, direction="MALE")
        self._submit(self.rector, ev_leader, [male[self.teacher.id], extra, male[voter.id]])

        # admin ro'yxati va natijalar: xodim byulletenlari nomma-nom ko'rinmaydi
        self.client.force_authenticate(self.admin)
        listed = self.client.get(f"/api/evaluations/evaluators/?campaign={self.campaign.id}").data
        self.assertFalse(any(e["kind"] == "EMPLOYEE" for e in listed))
        campaign = self.client.get(url).data
        self.assertEqual(campaign["employees_voted"], 1)
        self.assertEqual(campaign["employees_total"], 8)  # asosiy institut bo'lim + kafedra xodimlari
        rows = self.client.get(f"/api/evaluations/campaigns/{self.campaign.id}/results/?direction=MALE").data
        top = rows[0]
        self.assertEqual((top["candidate_id"], top["points"], top["leader_points"], top["employee_votes"]),
                         (male[self.teacher.id].id, 25, 15, 1))
        self.assertEqual([v["department_name"] for v in top["votes"]], [f"Rahbariyat: {self.rector.full_name}"])

    def test_leader_takes_over_employee_ballot(self):
        """Xodim sifatida ovoz bergan foydalanuvchi keyin rahbariyatga qo'shilsa — ovozi rahbariyat balliga o'tadi."""
        UserRoleAssignment.objects.create(user=self.rector, role=Role.EMPLOYEE, organization=self.org,
                                          department=self.kadr)
        self.campaign.directions = ["STAFF", "MALE"]
        self.campaign.save()
        add_candidates(self.campaign, "MALE", [
            {"full_name": f"Nomzod {i}", "unit_name": "", "position": ""} for i in range(3)])
        cands = list(EvaluationCandidate.objects.filter(campaign=self.campaign, direction="MALE"))
        self.client.force_authenticate(self.rector)
        self.client.get("/api/evaluations/evaluators/my/")
        ev = Evaluator.objects.get(responsible_user=self.rector, direction="MALE")
        self.assertEqual(self._submit(self.rector, ev, cands).status_code, 200)
        # leader_options faqat bo'limsizlar — rektorni to'g'ridan sync orqali qo'shamiz
        from apps.evaluations.services import sync_leaders
        self.campaign.leader_criteria = {"STAFF": "Hissa"}
        self.campaign.save()
        sync_leaders(self.campaign, [self.rector.id])
        ev.refresh_from_db()
        self.assertEqual(ev.kind, "LEADER")
        self.assertEqual(sorted(ev.votes.values_list("points", flat=True)), [8, 12, 15])
