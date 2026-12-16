"""
Topshiriq statusini kim o'zgartira oladi.

Zanjir: CREATED → ACCEPTED → IN_PROGRESS → SUBMITTED → APPROVED → CLOSED (+ RETURNED).
- ACCEPTED / IN_PROGRESS: ijrochi yoki topshiriq biriktirilgan bo'lim a'zosi.
- SUBMITTED: faqat asosiy ijrochi.
- APPROVED: topshiriq biriktirilgan bo'lim boshlig'i / kafedra mudiri, monitoring (yaratgan) bo'lim,
  super admin yoki topshiriq nazoratchisi.
- CLOSED: monitoring bo'lim, super admin yoki topshiriq nazoratchisi.
- Hisobotni topshirgan asosiy ijrochi o'z hisobotini tasdiqlay / yopa olmaydi (super admindan tashqari):
  boshliqning o'zi topshirgan bo'lsa — monitoring bo'lim tasdiqlaydi.
- Bir nechta asosiy ijrochi bo'lsa, topshiriq ularning bir qismi uchun yopilishi mumkin (Task.close_for):
  o'zi uchun yopilgan ijrochi endi ijro bosqichlarini o'zgartira olmaydi.
- RETURNED: CREATED da — ijrochi rad etadi; SUBMITTED da — tasdiqlay oladiganlar; boshqa holatlarda —
  monitoring bo'lim va admin.
"""
from django.db.models import Q

from apps.accounts.models import UserRoleAssignment

from .models import Task

HEAD_ROLES = [UserRoleAssignment.Role.DEPT_HEAD, UserRoleAssignment.Role.CHAIR_HEAD]


def _active_roles(user):
    return user.role_assignments.filter(is_active=True)


def _target_units(task):
    """Topshiriq biriktirilgan bo'limlar va kafedralar (asosiy maydon + org_targets)."""
    departments = {task.target_department_id} if task.target_department_id else set()
    chairs = set()
    for target in task.org_targets.all():
        if target.department_id:
            departments.add(target.department_id)
        if target.chair_id:
            chairs.add(target.chair_id)
    return departments, chairs


def _is_target_head(user, task):
    departments, chairs = _target_units(task)
    if not departments and not chairs:
        return False
    return _active_roles(user).filter(Q(role__in=HEAD_ROLES) | Q(is_head=True)).filter(
        Q(department_id__in=departments) | Q(chair_id__in=chairs)
    ).exists()


def _is_target_member(user, task):
    departments, chairs = _target_units(task)
    if not departments and not chairs:
        return False
    return _active_roles(user).filter(Q(department_id__in=departments) | Q(chair_id__in=chairs)).exists()


def _is_creating_dept(user, task):
    return bool(task.creating_department_id) and _active_roles(user).filter(
        department_id=task.creating_department_id
    ).exists()


def _is_manager(user):
    return user.is_super_admin() or user.is_task_controller()


def _is_primary_assignee(user, task):
    """Topshiriq hali o'zi uchun yopilmagan asosiy ijrochi."""
    return task.assignees.filter(user=user, is_primary=True, closed_at__isnull=True).exists()


def can_approve(user, task):
    """Hisobotni tasdiqlash (SUBMITTED → APPROVED) yoki rad etish."""
    if user.is_super_admin():
        return True
    if _is_primary_assignee(user, task):
        return False
    return user.is_task_controller() or _is_creating_dept(user, task) or _is_target_head(user, task)


def status_change_error(user, task, new_status):
    """Ruxsat bo'lmasa — o'zbekcha xabar, bo'lsa — None."""
    S = Task.Status
    if new_status in (S.ACCEPTED, S.IN_PROGRESS, S.SUBMITTED) and task.assignees.filter(
        user=user, closed_at__isnull=False
    ).exists():
        return "Topshiriq siz uchun yopilgan"

    if new_status in (S.ACCEPTED, S.IN_PROGRESS):
        if task.assignees.filter(user=user).exists() or _is_target_member(user, task):
            return None
        return "Siz bu topshiriqning ijrochisi emassiz"

    if new_status == S.SUBMITTED:
        if _is_primary_assignee(user, task):
            return None
        return "Hisobot faqat asosiy ijrochi tomonidan topshirilishi mumkin"

    if new_status == S.APPROVED:
        if can_approve(user, task):
            return None
        if _is_primary_assignee(user, task):
            return "O'zingiz topshirgan hisobotni tasdiqlay olmaysiz"
        return "Hisobotni bo'lim boshlig'i yoki monitoring bo'limi tasdiqlaydi"

    if new_status == S.CLOSED:
        if user.is_super_admin():
            return None
        if _is_primary_assignee(user, task):
            return "O'zingiz topshirgan topshiriqni yopa olmaysiz"
        if user.is_task_controller() or _is_creating_dept(user, task):
            return None
        return "Topshiriqni faqat monitoring bo'limi yopadi"

    if new_status == S.RETURNED:
        if _is_manager(user) or _is_creating_dept(user, task):
            return None
        if task.status in (S.CREATED, S.ASSIGNED):
            if task.assignees.filter(user=user).exists() or _is_target_member(user, task):
                return None
        elif task.status in (S.SUBMITTED, S.REVIEWING):
            if can_approve(user, task):
                return None
        return "Topshiriqni qaytarishga ruxsat yo'q"

    return "Ruxsat yo'q"
