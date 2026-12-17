from pathlib import Path
from datetime import timedelta
import os
import dj_database_url
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.getenv('SECRET_KEY', 'django-insecure-2t5zz@1*d6tutw$rym0-d6e$x%*9lyfj973gxw-qu-2dweqz6_')
DEBUG = os.getenv('DEBUG', 'True') == 'True'
ALLOWED_HOSTS = os.getenv('ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    'users',
    'stores',
    'events',
    'participants',
    'ehs',
    'archivio',
    'guida',
    'assistenza',
    'gwu',
    'posta',
    'matrix',
    'avvisi',
    'django_filters',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'django.middleware.csp.ContentSecurityPolicyMiddleware',
    'users.middleware.PermissionsPolicyMiddleware',
    'users.middleware.SolaLetturaMiddleware',
    'users.middleware.SolaVisioneEHSMiddleware',
    'ehs.middleware.AutomatismiGiornalieriMiddleware',
    'users.middleware.AuditMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

DATABASE_URL = os.getenv('DATABASE_URL')
if DATABASE_URL:
    DATABASES = {'default': dj_database_url.config(default=DATABASE_URL, conn_max_age=600)}
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }

AUTH_USER_MODEL = 'users.User'

# Password di primo accesso: solo come variabile d'ambiente, mai nel codice.
KOLLEGAS_PASSWORD_COMUNE = os.getenv('KOLLEGAS_PASSWORD_COMUNE', '')

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'it-it'
TIME_ZONE = 'Europe/Rome'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
# I file caricati (registri, attestati, foto, documenti utente) vanno nel database:
# su Render il disco del server si azzera a ogni deploy. Lo storage dei file statici
# resta quello standard (l'impostazione STATICFILES_STORAGE non esiste più da Django 5.1).
STORAGES = {
    'default': {'BACKEND': 'archivio.storage.DatabaseStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'users.accesso.AccessoJWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 50,
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(hours=8),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
    'USER_AUTHENTICATION_RULE': 'users.accesso.ha_accesso',
}

CORS_ALLOWED_ORIGINS = os.getenv(
    'CORS_ALLOWED_ORIGINS',
    'http://localhost:5173,http://localhost:3000'
).split(',')

CORS_ALLOWED_ORIGIN_REGEXES = [
    r'^https://.*\.kollegas\.it$',
    r'^https://kollegas\.it$',
]
CORS_ALLOW_CREDENTIALS = True
# X-Negozio: il negozio scelto dal People&Culture (vedi users/negozio.py).
from corsheaders.defaults import default_headers  # noqa: E402
CORS_ALLOW_HEADERS = (*default_headers, 'x-negozio', 'x-pin')

# --- Email ---
# Le notifiche EHS (nuove richieste al fornitore, date proposte, conferme con link alla
# call, ecc.) partono via SMTP quando EMAIL_HOST è impostato (es. Office 365:
# smtp.office365.com, porta 587, TLS). Senza EMAIL_HOST le email vengono solo stampate
# in console: l'invio non è mai bloccante per le azioni in app (vedi ehs/services.py).
EMAIL_HOST = os.getenv('EMAIL_HOST', '')
if EMAIL_HOST:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587'))
    EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
    EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
    EMAIL_USE_TLS = os.getenv('EMAIL_USE_TLS', 'True') == 'True'
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', EMAIL_HOST_USER if EMAIL_HOST else 'noreply@kollegas.it')
# URL del frontend, usato nei link delle email.
FRONTEND_URL = os.getenv('FRONTEND_URL', 'https://kollegas.it')

# --- EHS ---
# Destinatario fisso per la copia automatica dei documenti di chiusura aula e
# dell'avviso di attestati caricati (§5bis).
EHS_EMAIL_ATTESTATI = os.getenv('EHS_EMAIL_ATTESTATI', 'vspampinato@primark.it')
# Interruttore generale delle email EHS (notifiche e invio documenti): per ora
# bloccate. Per attivarle impostare EHS_EMAIL_ATTIVE=True (oltre all'SMTP).
EHS_EMAIL_ATTIVE = os.getenv('EHS_EMAIL_ATTIVE', 'False') == 'True'
# Chiave Fernet per i dati degli attestati EHS (ehs/dati_attestato.py). Se manca si ricava dalla SECRET_KEY.
EHS_DATI_CHIAVE = os.getenv('EHS_DATI_CHIAVE', '')


# ── Header di sicurezza ──
# Il backend non deve mai essere incorniciato e non usa fotocamera, microfono, posizione, ecc.
from django.utils.csp import CSP  # noqa: E402
X_FRAME_OPTIONS = 'DENY'
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'
SECURE_CSP = {
    'default-src': [CSP.SELF],
    'script-src': [CSP.SELF],
    'style-src': [CSP.SELF, CSP.UNSAFE_INLINE],
    'img-src': [CSP.SELF, 'data:'],
    'font-src': [CSP.SELF, 'data:'],
    'object-src': [CSP.NONE],
    'base-uri': [CSP.SELF],
    'form-action': [CSP.SELF],
    'frame-ancestors': [CSP.NONE],
}
PERMISSIONS_POLICY = 'camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()'
if not DEBUG:
    # Render termina l'HTTPS davanti all'app: ci fidiamo del suo X-Forwarded-Proto.
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# PIN dell'Area Riservata (gwu/pin.py). Nei test generici è spento: i test del PIN lo riaccendono.
import sys  # noqa: E402
PIN_AREA_RISERVATA = 'test' not in sys.argv
