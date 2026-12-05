from django.db import models
from rest_framework.permissions import BasePermission
from .models import UserRoleAssignment


class IsSuperAdmin(BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user and request.user.is_authenticated and request.user.is_super_admin()
        )


class HasActiveRole(BasePermission):
    """Kamida bitta faol rolga ega foydalanuvchi (yoki super admin).
    Faollashtirilgan, lekin hali rol berilmagan hisob ma'lumot ko'rmasligi uchun (pentest K3)."""
    message = "Sizga hali rol biriktirilmagan. Administratorga murojaat qiling."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return user.is_super_admin() or user.role_assignments.filter(is_active=True).exists()


class IsTaskController(BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user and request.user.is_authenticated and request.user.is_task_controller()
        )


class IsInstituteLeader(BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.is_institute_leader()
        )


class CanViewAllReports(BasePermission):
    """TASK_CONTROLLER, INSTITUTE_LEADER, BRANCH_LEADER, SCIENTIFIC_COUNCIL_SECRETARY yoki SUPER_ADMIN"""
    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        return (
            request.user.is_super_admin()
            or request.user.is_task_controller()
            or request.user.is_institute_leader()
            or request.user.is_branch_leader()
            or request.user.is_scientific_council_secretary()
        )


class CanCreateTask(BasePermission):
    """TASK_CONTROL bo'lim xodimlari, can_create_tasks=True bo'limi xodimlari,
    institut rahbari yoki filial rahbari"""
    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if (
            request.user.is_super_admin()
            or request.user.is_task_controller()
            or request.user.is_institute_leader()
            or request.user.is_branch_leader()
        ):
            return True
        return UserRoleAssignment.objects.filter(
            user=request.user,
            is_active=True,
        ).filter(
            models.Q(can_create_tasks=True)
            | models.Q(department__can_create_tasks=True)
            | models.Q(department__dept_type="TASK_CONTROL")
        ).exists()


class CanCreateOrder(BasePermission):
    """ORDER_CONTROL bo'lim xodimlari, TASK_CONTROL, SUPER_ADMIN va Ilmiy kengash kotibi"""
    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if request.user.is_super_admin() or request.user.is_task_controller():
            return True
        if request.user.is_scientific_council_secretary():
            return True
        return UserRoleAssignment.objects.filter(
            user=request.user,
            is_active=True,
        ).filter(
            models.Q(department__dept_type="ORDER_CONTROL")
            | models.Q(department__dept_type="TASK_CONTROL")
            | models.Q(can_create_tasks=True)
            | models.Q(department__can_create_tasks=True)
        ).exists()


def can_manage_order(user):
    """Buyruqni tahrirlash/o'chirish: super admin va Buyruqlar bo'limi (ORDER_CONTROL) xodimlari."""
    if not (user and user.is_authenticated):
        return False
    if user.is_super_admin():
        return True
    return UserRoleAssignment.objects.filter(
        user=user, is_active=True, department__dept_type="ORDER_CONTROL",
    ).exists()


class CanAssignCrossBranch(BasePermission):
    """Faqat TASK_CONTROL bo'lim xodimlari"""
    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if request.user.is_super_admin():
            return True
        return UserRoleAssignment.objects.filter(
            user=request.user,
            is_active=True,
            department__can_assign_cross_branch=True,
        ).exists()


class IsTaskRelated(BasePermission):
    """Task bilan bog'liq foydalanuvchi (creator, assignee, task controller)"""
    def has_object_permission(self, request, view, obj):
        if not (request.user and request.user.is_authenticated):
            return False
        if request.user.is_super_admin() or request.user.is_task_controller():
            return True
        if obj.creator == request.user:
            return True
        # Ilmiy kengash kotibi IK topshiriqlarini ko'ra va tahrir qila oladi
        if (request.user.is_scientific_council_secretary()
                and obj.task_type == "ILMIY_KENGASH"):
            return True
        return obj.assignees.filter(user=request.user).exists()
