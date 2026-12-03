from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static

from apps.core.views import protected_file

urlpatterns = [
    # Himoyalangan fayllar — imzolangan havola (apps/core/files.py)
    path("api/files/<str:token>/", protected_file, name="protected-file"),
    path("api/auth/", include("apps.accounts.urls")),
    path("api/admin/", include("apps.organizations.urls_admin")),
    path("api/organizations/", include("apps.organizations.urls")),
    path("api/tasks/", include("apps.tasks.urls")),
    path("api/reports/", include("apps.reports.urls")),
    path("api/notifications/", include("apps.notifications.urls")),
    path("api/plans/", include("apps.plans.urls")),
    path("api/orders/", include("apps.orders.urls")),
    path("api/evaluations/", include("apps.evaluations.urls")),
]

# Django admin — faqat ADMIN_URL berilganda (production'da standart: o'chirilgan)
_admin_url = settings.ADMIN_URL.strip("/")
if _admin_url:
    urlpatterns.insert(0, path(f"{_admin_url}/", admin.site.urls))

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    try:
        import debug_toolbar
        urlpatterns += [path("__debug__/", include(debug_toolbar.urls))]
    except ImportError:
        pass
