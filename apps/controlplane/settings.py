"""
Настройки Control Plane (Django 6.1).

ТЗ п.3.2: Django 5 + DRF, PostgreSQL 15+, схема public.

Ключевые решения:

* Секреты и параметры подключения читаются из переменных окружения.
  Значения по умолчанию подходят только для локальной разработки —
  в продакшене Django обязан их прервать (см. проверку ниже).
* Драйвер PostgreSQL — psycopg (LGPL-3.0-only), исключение из п.7.1.6,
  утверждённое заказчиком 02.10.2026. Django не поддерживает драйверы
  на чистом Python: pg8000 лицензионно чист, но бэкенд его не принимает.
* RLS в PostgreSQL включается на этапе командной работы (ТЗ п.3.2);
  для одиночного стенда достаточно прав на уровне Django.
* CORS для локальной разработки редактора (порт 5173).
"""

import os
from datetime import timedelta
from pathlib import Path
import tempfile

from controlplane import caching

BASE_DIR = Path(__file__).resolve().parent.parent


def env(key: str, default: str | None = None) -> str:
    value = os.environ.get(key, default)
    if value is None:
        raise RuntimeError(f'не задана переменная окружения {key}')
    return value


def env_bool(key: str, default: bool = False) -> bool:
    return os.environ.get(key, str(default)).lower() in {'1', 'true', 'yes', 'on'}


def env_flag(key: str, default: bool) -> bool:
    """Флаг с честным «не задано».

    В docker-compose переменную нужно перечислить, даже когда значение
    приходит по умолчанию из режима. Пустая строка там означает «не
    задавали», а не «выключено»: иначе `${ALLOW_REGISTRATION:-}` в
    облачном compose закрывал бы регистрацию.
    """
    raw = os.environ.get(key)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {'1', 'true', 'yes', 'on'}


def env_list(key: str, default: str = '') -> list[str]:
    return [item.strip() for item in os.environ.get(key, default).split(',') if item.strip()]


# --- Режим развёртывания (ТЗ п.16.4) ------------------------------------
# Cloud и self-hosted — это один код в двух режимах, а не два продукта.
# Ветвиться по режиму в приложениях пришлось бы в десятке мест, и любая
# новая проверка тарифа забыла бы про self-hosted. Поэтому режим
# превращается здесь в два понятных флага, а приложения спрашивают их.
#
# Опечатка в DEPLOYMENT_MODE опаснее, чем падение при старте: сервер с
# «selfhosted» вместо «self-hosted» молча открыл бы регистрацию и
# включил тарифные ограничения, то есть повёл бы себя как чужой режим.
DEPLOYMENT_MODE = os.environ.get('DEPLOYMENT_MODE', 'cloud').strip().lower()
if DEPLOYMENT_MODE not in {'cloud', 'self-hosted'}:
    raise RuntimeError(
        'DEPLOYMENT_MODE принимает только cloud или self-hosted, '
        f'получено: {DEPLOYMENT_MODE!r}',
    )

SELF_HOSTED = DEPLOYMENT_MODE == 'self-hosted'

#: Публичная регистрация. В self-hosted аккаунты создаёт администратор:
#: установка принадлежит одной организации, и посторонний не должен
#: получить в ней проект. Значение можно вернуть через окружение, но по
#: умолчанию режим закрыт.
REGISTRATION_OPEN = env_flag('ALLOW_REGISTRATION', not SELF_HOSTED)

#: Тарифные проверки. В self-hosted тарифов нет: заказчик уже заплатил
#: за установку. Технические лимиты (LIMITS ниже) при этом остаются —
#: они защищают платформу, а не продают место.
BILLING_ENABLED = env_flag('BILLING_ENABLED', not SELF_HOSTED)

#: Платёжный провайдер. Пока его нет, смена тарифа в облаке закрыта:
#: иначе любой пользователь бесплатно получал бы Business, то есть
#: платная возможность выдавалась бы без оплаты. Флаг отдельный от
#: BILLING_ENABLED: тарифы и лимиты работают, а менять их самому нельзя.
PAYMENTS_ENABLED = env_flag('PAYMENTS_ENABLED', False)

#: Вебхуки на внутренние адреса. По умолчанию запрещены: вебхук — это
#: запрос от имени платформы, и адрес задаёт участник проекта. Без
#: запрета через него можно было бы ходить на 127.0.0.1:8000, во
#: внутренние сервисы и на метаданные облака (SSRF). Флаг нужен
#: установкам, где приёмники живут в закрытой сети; включать его стоит
#: только когда все участники проектов — доверенные сотрудники.
WEBHOOK_ALLOW_PRIVATE_NETWORKS = env_flag(
    'WEBHOOK_ALLOW_PRIVATE_NETWORKS', False,
)

# --- ИИ-помощник --------------------------------------------------------
# Провайдер — часть настройки, а не кода: локальные правила работают
# офлайн и без ключа, внешние модели подключаются окружением. Значение
# auto выбирает внешнюю модель только когда её ключи заданы, поэтому
# стенд и self-hosted не требуют внешней сети. Порядок auto описан в
# apps/assistant/providers.py: сначала GigaChat, затем YandexGPT.
AI_PROVIDER = os.environ.get('AI_PROVIDER', 'auto').strip().lower()
if AI_PROVIDER not in {'auto', 'local', 'yandex', 'gigachat'}:
    raise RuntimeError(
        'AI_PROVIDER принимает только auto, local, yandex или gigachat, '
        f'получено: {AI_PROVIDER!r}',
    )

YANDEX_GPT_API_KEY = os.environ.get('YANDEX_GPT_API_KEY', '')
YANDEX_GPT_FOLDER_ID = os.environ.get('YANDEX_GPT_FOLDER_ID', '')
YANDEX_GPT_MODEL = os.environ.get('YANDEX_GPT_MODEL', 'yandexgpt-lite')

# Ключ авторизации GigaChat — base64-строка «client_id:client_secret» из
# личного кабинета. Это не токен доступа: токен провайдер получает сам и
# держит в памяти процесса, ключ нужен только для этого обмена.
GIGACHAT_AUTH_KEY = os.environ.get('GIGACHAT_AUTH_KEY', '')
# Область доступа выдаётся вместе с ключом: физлицам — GIGACHAT_API_PERS,
# юрлицам — GIGACHAT_API_B2B, корпоративным — GIGACHAT_API_CORP.
GIGACHAT_SCOPE = os.environ.get('GIGACHAT_SCOPE', 'GIGACHAT_API_PERS')
GIGACHAT_MODEL = os.environ.get('GIGACHAT_MODEL', 'GigaChat')
# Сертификат GigaChat подписан корневым сертификатом Минцифры, которого
# нет в стандартном наборе. Путь к файлу .cer/.pem указывается здесь;
# пусто — используется системное хранилище.
GIGACHAT_CA_BUNDLE = os.environ.get('GIGACHAT_CA_BUNDLE', '')

# --- Безопасность -------------------------------------------------------

# В разработке ключ лежит в .env; в продакшене переменная обязательна.
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY', 'dev-only-insecure-key-change-me')
DEBUG = env_bool('DJANGO_DEBUG', True)

ALLOWED_HOSTS = env_list('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1')

if not DEBUG and SECRET_KEY == 'dev-only-insecure-key-change-me':
    raise RuntimeError(
        'DJANGO_SECRET_KEY должен быть задан в продакшене: '
        'значение по умолчанию небезопасно'
    )

if SELF_HOSTED and SECRET_KEY == 'dev-only-insecure-key-change-me':
    # Self-hosted ставится на сервер заказчика и сразу доступен сети.
    # В отличие от облака, здесь нет внешнего контура, который заметит
    # dev-ключ, поэтому установка с ключом по умолчанию не должна
    # подняться даже с DJANGO_DEBUG=1.
    raise RuntimeError(
        'в self-hosted задайте DJANGO_SECRET_KEY: '
        'значение по умолчанию небезопасно'
    )

CSRF_TRUSTED_ORIGINS = env_list('DJANGO_CSRF_TRUSTED_ORIGINS')

# --- Продакшен-безопасность (ТЗ п.7.7) ---
# В разработке эти параметры мешают: редирект на HTTPS уводит на
# несуществующий домен, а HSTS запоминает адрес без срока действия.
# Поэтому они включаются только при DEBUG=0, а значения приходят
# из окружения — иначе сервер встанет с неверными настройками TLS.

if not DEBUG:
    SECURE_SSL_REDIRECT = env_bool('DJANGO_SECURE_SSL_REDIRECT', True)
    SECURE_HSTS_SECONDS = int(os.environ.get('DJANGO_SECURE_HSTS_SECONDS', '31536000'))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool('DJANGO_HSTS_INCLUDE_SUBDOMAINS', True)
    SECURE_HSTS_PRELOAD = env_bool('DJANGO_HSTS_PRELOAD', True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = 'same-origin'
    X_FRAME_OPTIONS = 'DENY'

# Django почти всегда стоит за обратным прокси (nginx,ingress,балансировщик),
# и TLS терминируется на нём. Без этого заголовка Django считает соединение
# незащищённым и редиректит каждый запрос на https — то есть в ответ на
# редирект прокси снова передаёт http, и клиент зацикливается.
#
# Флаг выключен по умолчанию намеренно: заголовок X-Forwarded-Proto
# приходит от клиента, и если Django доступен напрямую (без прокси),
# любой может подделать его и обойти редирект на https. Включать только
# когда доступ к Django закрыт прокси — в docker-compose порт 8000 для
# этого и не публикуется наружу.
if env_bool('DJANGO_TRUST_FORWARDED_PROTO', False):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# --- Приложения ---------------------------------------------------------

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'projects',
    'accounts',
    'data_sources',
    'logic',
    'component_library',
    'assets',
    'billing',
    'assistant',
    'secretstore',
    'telegram',
    'deploying',
    'publications',
    'analytics',
    'api_v1',
    'academy',
    'webhooks',
    # Резервное копирование платформы: команды backup_platform и
    # restore_platform. Приложение без моделей — в REST_FRAMEWORK и
    # миграциях ему делать нечего.
    'maintenance',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'controlplane.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'controlplane.wsgi.application'

# --- База данных --------------------------------------------------------

if env_bool('USE_SQLITE'):
    # Только для тестов и запуска без PostgreSQL на машине разработчика.
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': env('POSTGRES_DB', 'aurabuilder'),
            'USER': env('POSTGRES_USER', 'aurabuilder'),
            'PASSWORD': env('POSTGRES_PASSWORD', ''),
            'HOST': env('POSTGRES_HOST', '127.0.0.1'),
            'PORT': env('POSTGRES_PORT', '5432'),
            # psycopg-binary ставит libpq под Windows; на сервере Linux
            # достаточно psycopg без бинарной сборки.
            'OPTIONS': {'client_encoding': 'UTF8'},
            'CONN_MAX_AGE': 60,
        }
    }

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# --- Кэш ----------------------------------------------------------------
# Общий на все воркеры, иначе счётчик попыток входа делится между ними
# и лимит становится втрое мягче (подробности — controlplane/caching.py).
CACHES = caching.cache_settings(os.environ.get('VALKEY_URL', ''))

# --- Доверие к прокси ---------------------------------------------------
# X-Forwarded-For клиент присылает сам, и подделать его — одна строка в
# curl. nginx с $proxy_add_x_forwarded_for не заменяет заголовок, а
# дописывает настоящий адрес в конец. Поэтому адрес клиента берётся с
# конца — столько раз, сколько прокси стоит перед приложением.
#
# 0 — перед приложением нет прокси, адрес берётся из REMOTE_ADDR.
# Значение больше 1 нужно за балансировщиком перед nginx: тогда последние
# N адресов дописаны инфраструктурой, а всё левее — от клиента.
TRUSTED_PROXY_COUNT = int(os.environ.get('TRUSTED_PROXY_COUNT', '1'))
if TRUSTED_PROXY_COUNT < 0:
    raise RuntimeError(
        'TRUSTED_PROXY_COUNT не может быть отрицательным: '
        f'получено {TRUSTED_PROXY_COUNT}',
    )

# --- DRF ----------------------------------------------------------------

# Права по умолчанию — только для чтения и только аутентифицированным.
# ВсеAllow раньше позволял любому читать и переписывать чужой проект;
# теперь закрытыми остаются и каталог модулей (он публичный), и всё
# остальное.
REST_FRAMEWORK = {
    'DEFAULT_RENDERER_CLASSES': ['rest_framework.renderers.JSONRenderer'],
    'DEFAULT_PARSER_CLASSES': ['rest_framework.parsers.JSONParser'],
    # Ошибки публичного API приводятся к общему конверту. Перехватчик
    # сам пропускает остальные пути: внутренний API редактора уже
    # отдаёт свою форму, и менять её нельзя без правки клиента.
    'EXCEPTION_HANDLER': 'api_v1.errors.exception_handler',
    'UNAUTHENTICATED_USER': None,
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework_simplejwt.authentication.JWTAuthentication',
        # Скачивание идёт переходом браузера по ссылке, где нет заголовка
        # Authorization. Тикет в query действует только на чтение и только
        # на адреса архивов (accounts/downloads.py).
        'accounts.downloads.DownloadTicketAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    # Ограничения частоты (ТЗ п.7.7). Считаются по IP в Valkey, а в
    # разработке — в памяти процесса: при нескольких воркерах gunicorn
    # счётчик делится между ними, и лимит становится в разы мягче.
    'DEFAULT_THROTTLE_RATES': {
        # Пороги из окружения: стенду и CI они нужны выше. Браузерная
        # проверка делает сотни запросов за прогон, и при жёстком
        # лимите она падала бы с 429 на середине — а это выглядело бы
        # как поломка платформы, а не как ограничение частоты.
        'anon': os.environ.get('THROTTLE_ANON_RATE', '100/hour'),
        'user': os.environ.get('THROTTLE_USER_RATE', '1000/hour'),
        # Заявки с опубликованного сайта: 30 в минуту с одного адреса.
        # Форма — не API редактора, и лимит у неё свой (см.
        # analytics.throttling).
        'forms': os.environ.get('FORM_THROTTLE_RATE', '30/min'),
    },
    # Сколько прокси стоит перед приложением: DRF по этому числу
    # выбирает адрес из X-Forwarded-For (подробности — выше, у
    # TRUSTED_PROXY_COUNT). Без него счётчик считался бы по подделанному
    # клиентом адресу, и лимит обходился бы сменой заголовка.
    'NUM_PROXIES': TRUSTED_PROXY_COUNT,
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
        # Вход и регистрация: окно в минутах DRF не выражает, поэтому
        # лимит задаёт accounts.throttling.LoginRateThrottle.
        'accounts.throttling.LoginRateThrottle',
    ],
}

#: 5 попыток входа за 10 минут (ТЗ п.7.7). Значения вынесены в
#: настройки, чтобы менять лимит можно было из окружения стенда, не
#: правя код и не пересобирая образ.
LOGIN_ATTEMPT_LIMIT = int(os.environ.get('LOGIN_ATTEMPT_LIMIT', '5'))
LOGIN_ATTEMPT_WINDOW_MINUTES = int(
    os.environ.get('LOGIN_ATTEMPT_WINDOW_MINUTES', '10')
)

# --- Технические лимиты (ТЗ п.4.11) --------------------------------------
# Потолки, выше которых запрос отклоняется, а не обрезается. Обрезание
# молча портит данные: пользователь не узнает, что потерял часть
# содержимого, и обнаружит это на опубликованном сайте.
#
# Тарифы (ТЗ п.17.1) ограничивают коммерчески, лимиты ограничивают
# технически. Совпадение значений не обязательно: тариф может
# разрешать больше, чем держит платформа, — тогда верхняя граница
# всё равно техническая.
#
# Значения выбраны по тому, что платформа обязана вывозить целиком за
# один запрос при статической выгрузке. Выгрузка читает проект одним
# проходом, поэтому лимит на модули и записи — это ещё и лимит размера
# выгрузки.
# Кольцо ключей шифрования секретов (ТЗ п.7.3, ADR-0007).
#
# Формат: идентификатор:ключ в base64url, через запятую. Первый ключ
# используется для шифрования, все — для расшифровки, и это и есть
# ротация: новый ключ добавляется первым, старые остаются, пока
# данные перешифрованы командой rotate_secrets.
#
# Ключа нет — платформа не хранит чужие пароли вовсе и отвечает 503
# с объяснением. Это осознанный отказ: сохранить их открытыми значило
# бы вернуть ровно то, что шифрование убирает.
# Адрес платформы в открытом мире: он попадает в ссылки из писем
# (/confirm-email/, /reset-password/), в ссылку Mini App и в настройку
# кнопки меню бота, поэтому задаётся явно — иначе письмо получило бы
# относительный путь, а бот — ссылку на 127.0.0.1, и оба молча не работали.
PLATFORM_BASE_URL = os.environ.get('PLATFORM_BASE_URL', '')

DJANGO_SECRET_ENCRYPTION_KEYS = os.environ.get(
    'DJANGO_SECRET_ENCRYPTION_KEYS', '',
)

LIMITS = {
    # Модулей в проекте. Холст редактора остаётся пригодным для работы
    # до этой границы: 400 блоков — примерно 40 экранов.
    'MAX_MODULES_PER_PROJECT': int(os.environ.get('LIMIT_MODULES_PER_PROJECT', '400')),
    # Блоки в одном модуле-секции: древо блоков внутри модуля.
    'MAX_BLOCKS_PER_MODULE': int(os.environ.get('LIMIT_BLOCKS_PER_MODULE', '200')),
    # Записей в узле данных. Выгрузка содержит все записи узла.
    'MAX_RECORDS_PER_SOURCE': int(os.environ.get('LIMIT_RECORDS_PER_SOURCE', '10000')),
    # Участников проекта: один Owner и остальные роли из ТЗ п.11.1.
    'MAX_MEMBERS_PER_PROJECT': int(os.environ.get('LIMIT_MEMBERS_PER_PROJECT', '50')),
    # Проектов на пользователя.
    'MAX_PROJECTS_PER_USER': int(os.environ.get('LIMIT_PROJECTS_PER_USER', '100')),
    # Размер одного файла, загружаемого в медиатеку.
    'MAX_UPLOAD_BYTES': int(os.environ.get('LIMIT_UPLOAD_BYTES', str(10 * 1024 * 1024))),
}

#: Порог, после которого выгрузка проекта считается слишком большой.
#: Совпадает с лимитом записей: выгрузка растёт вместе с данными, и
#: проект упирается в него раньше, чем в остальные границы.
EXPORT_MAX_RECORDS = LIMITS['MAX_RECORDS_PER_SOURCE']

# --- JWT (ТЗ п.7.7) -----------------------------------------------------

SIMPLE_JWT = {
    # 15 минут: access-токен живёт недолго, потому что при утечке его
    # нельзя отозвать — только дождаться истечения.
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=15),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=14),
    'ROTATE_REFRESH_TOKENS': True,
    # Старый refresh после ротации перестаёт работать: повторное
    # использование — признак кражи, и можно отозвать всё семейство.
    'BLACKLIST_AFTER_ROTATION': True,
    'UPDATE_LAST_LOGIN': False,
    'ALGORITHM': 'HS256',
    'SIGNING_KEY': env(
        'JWT_SIGNING_KEY',
        # В разработке ключ совпадает с SECRET_KEY, в продакшене
        # задаётся отдельно: иначе отзыв SECRET_KEY обесценил бы
        # и выпущенные токены.
        SECRET_KEY if not DEBUG else 'dev-only-jwt-key-change-me',
    ),
    'AUTH_HEADER_TYPES': ('Bearer',),
}

if 'rest_framework_simplejwt.token_blacklist' not in INSTALLED_APPS:
    INSTALLED_APPS.append('rest_framework_simplejwt.token_blacklist')

# --- Пароли (ТЗ п.7.3) -------------------------------------------------

# Argon2id обязателен: PBKDF2 перебирается на GPU на порядки быстрее,
# и требование п.7.3 здесь не про вкус, а про стойкость к перебору.
PASSWORD_HASHERS = [
    'django.contrib.auth.hashers.Argon2PasswordHasher',
    'django.contrib.auth.hashers.PBKDF2PasswordHasher',
    'django.contrib.auth.hashers.ScryptPasswordHasher',
]

# --- Пароли -------------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# --- Локализация --------------------------------------------------------

# Интерфейс платформы — русский (ТЗ п.1.2).
LANGUAGE_CODE = 'ru'
TIME_ZONE = env('DJANGO_TIME_ZONE', 'Europe/Moscow')
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

# --- Раздача статики ---
# В контейнере отдельный сервис статики не нужен: whitenoise отдаёт
# /static из приложения со сжатием brotli и gzip. Отдельный nginx ради
# файлов админки — лишняя точка отказа и лишняя настройка.
#
# В разработке (vite отдаёт фронт сам, файлов мало) пакет выключен
# лишним требованием: WHITENOISE_ENABLED управляет этим явно, чтобы
# поведение не зависело от DEBUG.

WHITENOISE_ENABLED = env_bool('WHITENOISE_ENABLED', not DEBUG)

if WHITENOISE_ENABLED:
    INSTALLED_APPS.insert(
        INSTALLED_APPS.index('django.contrib.staticfiles') + 1,
        'whitenoise.runserver_nostatic',
    )
    MIDDLEWARE.insert(1, 'whitenoise.middleware.WhiteNoiseMiddleware')
    STORAGES = {
        'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
        'staticfiles': {
            'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage',
        },
    }
    # Хеш в имени файла позволяет отдавать статику навсегда: браузер
    # не переспрашивает её после первого раза, и страница не ждёт сеть.
    WHITENOISE_MAX_AGE = int(os.environ.get('WHITENOISE_MAX_AGE', '31536000'))
    WHITENOISE_MIMETYPES = {
        # Смысловое имя для отчётов и логов веб-сервера вместо woff2.
        '.woff2': 'font/woff2',
        '.json': 'application/json',
        '.webmanifest': 'application/manifest+json',
    }

# --- CORS ---------------------------------------------------------------

# Редактор в разработке живёт на 5173, Control Plane — на 8000.
# django-cors-headers ставится только при DEBUG: в продакшене фронт
# и API должны отдаваться с одного домена.
if DEBUG and env_bool('DJANGO_CORS_ENABLED', True):
    INSTALLED_APPS.append('corsheaders')
    MIDDLEWARE.insert(1, 'corsheaders.middleware.CorsMiddleware')
    CORS_ALLOWED_ORIGINS = env_list(
        'DJANGO_CORS_ALLOWED_ORIGINS', 'http://localhost:5173,http://127.0.0.1:5173'
    )

# --- Email ---------------------------------------------------------------

# Яндекс 360 SMTP — основной провайдер (ТЗ п.7.6). В разработке без
# переменной письма печатаются в консоль, а в продакшене (DEBUG=0)
# уходят через SMTP: console backend там означал бы, что письмо о
# восстановлении пароля или подтверждении адреса никто не получит.
EMAIL_BACKEND = os.environ.get(
    'DJANGO_EMAIL_BACKEND',
    'django.core.mail.backends.console.EmailBackend'
    if DEBUG
    else 'django.core.mail.backends.smtp.EmailBackend',
)
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'smtp.yandex.ru')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '465'))
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_SSL = env_bool('EMAIL_USE_SSL', True)
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'no-reply@aurabuilder.ru')

# Куда уходит письмо, когда основной SMTP не отвечает три раза подряд
# (accounts/emails.py). По умолчанию — в память процесса: без настроенного
# relay письмо не теряется молча, но и не уходит наружу. В эксплуатации
# здесь должен стоять локальный relay (sendmail/файл/Mailpit), если он есть.
EMAIL_FALLBACK_BACKEND = os.environ.get(
    'EMAIL_FALLBACK_BACKEND',
    'django.core.mail.backends.locmem.EmailBackend',
)

# Подтверждение email при регистрации (ТЗ п.9.3). В облаке включено по
# умолчанию: пока адрес не подтверждён, вход не выдаёт токенов. В
# self-hosted регистрация закрыта, подтверждать нечего, поэтому там флаг
# выключен. Явное REQUIRE_EMAIL_VERIFICATION=0/1 перекрывает оба режима.
REQUIRE_EMAIL_VERIFICATION = env_flag(
    'REQUIRE_EMAIL_VERIFICATION', not DEBUG and not SELF_HOSTED,
)

# Двухфакторная аутентификация администраторов платформы (ТЗ п.7.7.3).
# В облаке при DEBUG=0 обязательна: суперпользователь без TOTP получает
# только challenge на настройку. В self-hosted и разработке по умолчанию
# выключена, чтобы установщик после createsuperuser не остался без входа.
# Остальные пользователи могут включить 2FA добровольно.
REQUIRE_2FA_FOR_STAFF = env_flag(
    'REQUIRE_2FA_FOR_STAFF', not DEBUG and not SELF_HOSTED,
)

# Сколько живёт подписанный challenge между паролем и кодом TOTP.
# Пять минут: человек успевает открыть приложение, а украденный
# challenge не остаётся полезным надолго.
TWO_FACTOR_CHALLENGE_MAX_AGE = 300

# --- Логирование --------------------------------------------------------

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'standard': {'format': '{asctime} {levelname} {name}: {message}', 'style': '{'},
    },
    'handlers': {
        'console': {'class': 'logging.StreamHandler', 'formatter': 'standard'},
    },
    'root': {
        'handlers': ['console'],
        'level': os.environ.get('DJANGO_LOG_LEVEL', 'INFO'),
    },
}

# --- Публикация (сценарий 1, ТЗ п.16.3) --------------------------------

#: Куда складываются опубликованные сайты. В эксплуатации это отдельный
#: том, который отдаётся через nginx или CDN; в стенде — каталог.
PUBLISH_ROOT = Path(
    os.environ.get('PUBLISH_ROOT', str(Path(tempfile.gettempdir()) / 'aurabuilder-sites'))
)

#: Как выглядит адрес публикации. Пусто — префикс /sites/<адрес>/.
#: В эксплуатации здесь домен платформы: код раздачи не меняется.
PUBLICATION_BASE_URL = os.environ.get('PUBLICATION_BASE_URL', '')

# --- Медиатека проекта (ТЗ п.4.3) ---------------------------------------

#: Каталог загруженных картинок. В эксплуатации это том рядом с
#: PUBLISH_ROOT: файлы должны переживать пересборку контейнера, иначе
#: вместе с контейнером пропадут все картинки проектов. Каталог вне
#: репозитория и не коммитится — это пользовательские файлы.
ASSET_ROOT = Path(
    os.environ.get('ASSET_ROOT', str(Path(tempfile.gettempdir()) / 'aurabuilder-assets'))
)
