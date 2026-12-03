from pathlib import Path
from datetime import timedelta
import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY")
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost"])

# Django admin manzili. Bo'sh qiymat — admin o'chirilgan (production standarti, pentest Y1).
# Kerak bo'lsa .env da maxfiy manzil bering: ADMIN_URL=boshqaruv-x7k2/
ADMIN_URL = env("ADMIN_URL", default="admin/")

# Admin faqat shu IP/tarmoqlardan ochiladi (boshqalarga 404). Pentest Y1.
# 192.168.10.0/24 — tashkilot ichki tarmog'i (ichkaridan kirganlar server'ga LAN IP bilan keladi),
# 195.158.30.179 — tashkilotning global (statik) IP'si.
ADMIN_ALLOWED_IPS = env.list(
    "ADMIN_ALLOWED_IPS",
    default=["127.0.0.1", "::1", "192.168.10.0/24", "195.158.30.179"],
)
# Ishonchli proksilar — mijoz IP'si X-Forwarded-For'dan shular tashlab aniqlanadi.
# 192.168.10.21 — tashqi nginx (u ham LAN'da, lekin hech qachon mijoz deb hisoblanmaydi).
TRUSTED_PROXY_IPS = env.list("TRUSTED_PROXY_IPS", default=["192.168.10.21"])

DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "django_filters",
    "axes",
]

LOCAL_APPS = [
    "apps.core",
    "apps.accounts",
    "apps.organizations",
    "apps.tasks",
    "apps.reports",
    "apps.notifications",
    "apps.plans",
    "apps.orders",
    "apps.evaluations",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "apps.core.middleware.AdminIPWhitelistMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # django-axes — ro'yxat oxirida bo'lishi shart
    "axes.middleware.AxesMiddleware",
]

# ── Login brute force himoyasi (django-axes, pentest Y2) ─────────────
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",  # birinchi bo'lishi shart
    "django.contrib.auth.backends.ModelBackend",
]
AXES_FAILURE_LIMIT = 5                       # 5 ta noto'g'ri urinish
AXES_COOLOFF_TIME = timedelta(minutes=15)    # ...dan keyin 15 daqiqa blok
AXES_RESET_ON_SUCCESS = True                 # to'g'ri login hisoblagichni nolga tushiradi
# Faqat email bo'yicha blok: barcha so'rovlar bitta proksi IP'sidan (192.168.10.21) keladi —
# IP bo'yicha blok butun universitetni bloklab qo'yadi.
AXES_LOCKOUT_PARAMETERS = ["username"]
AXES_USERNAME_FORM_FIELD = "email"
# API (`email`) va Django admin (`username`) — ikkalasi bitta email kalitiga
AXES_USERNAME_CALLABLE = "apps.accounts.axes_utils.get_axes_username"
AXES_HTTP_RESPONSE_CODE = 429

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("DB_NAME", default="buyruqsportedu"),
        "USER": env("DB_USER", default="postgres"),
        "PASSWORD": env("DB_PASSWORD", default="Cilver25"),
        "HOST": env("DB_HOST", default="localhost"),
        "PORT": env("DB_PORT", default="5432"),
        "CONN_MAX_AGE": 60,
        "OPTIONS": {
            "connect_timeout": 10,
        },
    }
}

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "uz"
TIME_ZONE = "Asia/Tashkent"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = env("MEDIA_URL", default="/media/")
MEDIA_ROOT = BASE_DIR / env("MEDIA_ROOT", default="media")

# Himoyalangan fayllar (apps/core/files.py). /media/ nginx'da yopiq — fayllar faqat
# imzolangan havola (/api/files/<imzo>/) yoki ruxsat tekshiruvchi download orqali beriladi.
PROTECTED_MEDIA_MAX_AGE = 12 * 60 * 60                 # imzolangan havola amal qilish muddati (soniya)
USE_X_ACCEL_REDIRECT = env.bool("USE_X_ACCEL_REDIRECT", default=False)  # production'da True
PROTECTED_MEDIA_INTERNAL_PREFIX = "/protected-media/"  # nginx: location /protected-media/ { internal; }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Audit log (apps/core/audit.py): kirishlar, faollashtirish/rol, admin paneldagi o'zgarishlar.
# Standart: stderr → gunicorn → journald (`journalctl -u ijrosportedu.service | grep AUDIT`).
# AUDIT_LOG_FILE berilsa — qo'shimcha aylanuvchi fayl (10 MB × 10). Papka mavjud va yozish huquqi bo'lishi kerak.
AUDIT_LOG_FILE = env("AUDIT_LOG_FILE", default="")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"audit": {"format": "%(asctime)s %(message)s"}},
    "handlers": {
        "audit_console": {"class": "logging.StreamHandler", "formatter": "audit"},
        **({"audit_file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": AUDIT_LOG_FILE,
            "maxBytes": 10 * 1024 * 1024,
            "backupCount": 10,
            "encoding": "utf-8",
            "formatter": "audit",
        }} if AUDIT_LOG_FILE else {}),
    },
    "loggers": {
        "audit": {
            "handlers": ["audit_console"] + (["audit_file"] if AUDIT_LOG_FILE else []),
            "level": "INFO",
            "propagate": False,
        },
    },
}

# DRF
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_PAGINATION_CLASS": "apps.core.pagination.StandardPagination",
    "PAGE_SIZE": 20,
}

# JWT
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("ACCESS_TOKEN_LIFETIME_MINUTES", default=60)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env.int("REFRESH_TOKEN_LIFETIME_DAYS", default=7)),
    "ROTATE_REFRESH_TOKENS": True,
    # Logout refresh tokenni bekor qiladi (token_blacklist, /api/auth/logout/).
    # Rotatsiyadan keyin eski refresh'ni bekor qilish — 2-bosqich: eski frontend nusxalari
    # (rotatsiyalangan refresh'ni saqlamaydigan) yangilangach .env da BLACKLIST_AFTER_ROTATION=True.
    "BLACKLIST_AFTER_ROTATION": env.bool("BLACKLIST_AFTER_ROTATION", default=False),
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

# CORS
CORS_ALLOWED_ORIGINS = env.list(
    "CORS_ALLOWED_ORIGINS",
    default=["http://localhost:5173", "http://localhost:3000"],
)
CORS_ALLOW_CREDENTIALS = True

# Redis & Celery
REDIS_URL = env("REDIS_URL", default="redis://localhost:6379/0")

CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": REDIS_URL,
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
        },
    }
}

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE

# Email
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = env("EMAIL_HOST", default="smtp.gmail.com")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="BuyruqSportedu <noreply@example.com>")

FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:5173")

# Web Push VAPID
VAPID_PUBLIC_KEY  = env("VAPID_PUBLIC_KEY",  default="")
VAPID_PRIVATE_KEY = env("VAPID_PRIVATE_KEY", default="")
VAPID_ADMIN_EMAIL = env("VAPID_ADMIN_EMAIL", default="admin@sportedu.uz")

# Google OAuth
GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID", default="")

# File upload
MAX_UPLOAD_SIZE = 10 * 1024 * 1024  # 10 MB
